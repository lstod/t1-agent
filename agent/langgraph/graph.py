"""v1: the agent as a LangGraph StateGraph.

route calls the reply model with the tools bound and picks the next node from the tool it
called. Plan changes go through prepare_plan_change, which issues the confirmation token, and
confirm_plan, which pauses with interrupt() until the customer answers. confirm_plan calls
interrupt() once per execution and does nothing with side effects before it: LangGraph
re-runs a node from the top when it resumes, so anything before the interrupt would repeat.
Re-asks and re-mints go through graph edges, not loops inside a node.

search_knowledge_base runs as rewrite -> retrieve -> grade, with an edge from grade back to
rewrite while attempts remain. The nodes only call agent.tools.retrieval and keep the
attempts in state; v2 runs the same functions inside its tool.

Nodes report what happened through the custom stream (tool_call, tool_result, message,
handoff); the runtime turns those into events.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Annotated, Any, TypedDict

from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from agent import config as agent_config
from agent import db, prompts
from agent.tools import ToolResult, handoff, plan_change, retrieval, schemas
from agent.tools import backend as backend_tools
from agent.tools.backend import Backend, ToolContext


log = logging.getLogger("agent.langgraph")


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    verified: bool
    pending_plan_change: dict[str, Any] | None
    search: dict[str, Any] | None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def message_text(ai: AIMessage) -> str:
    if isinstance(ai.content, str):
        return ai.content.strip()
    return "".join(b.get("text", "") for b in ai.content if isinstance(b, dict) and b.get("type") == "text").strip()


def tool_message(call_id: str, ok: bool, result: dict) -> ToolMessage:
    return ToolMessage(content=json.dumps(result), tool_call_id=call_id, status="success" if ok else "error")


def unanswered_tool_calls(messages: list[AnyMessage]) -> list[ToolMessage]:
    """Error results for a tool call whose node failed before answering it. Without them the
    next request would carry a tool_use with no tool_result, which the API rejects."""
    if not messages or not isinstance(messages[-1], AIMessage):
        return []
    return [tool_message(c["id"], False, {"error": "tool_interrupted", "message": "the tool call did not finish"})
            for c in messages[-1].tool_calls]


def first_tool_call_only(ai: AIMessage) -> AIMessage:
    """The graph runs one tool per model turn. If parallel tool use was switched on and the
    model called several, drop the rest, so no tool_use is left without a tool_result."""
    if len(ai.tool_calls) <= 1:
        return ai
    keep = ai.tool_calls[0]
    log.warning("model called %d tools at once; running only %s", len(ai.tool_calls), keep["name"])
    content = ai.content
    if isinstance(content, list):
        content = [b for b in content
                   if not (isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") != keep["id"])]
    return ai.model_copy(update={"tool_calls": [keep], "content": content})


def build_graph(checkpointer, backend: Backend | None = None, now: Callable[[], datetime] = utcnow):
    backend = backend or Backend()

    def conversation(config: RunnableConfig) -> tuple[str, agent_config.Config, db.Store]:
        cid = config["configurable"]["thread_id"]
        store = db.store()
        row = store.conversation(cid)
        cfg = agent_config.from_stored(row["config"])
        if cfg.hash != row["config_hash"]:
            log.warning("conversation %s: prompt files changed since it started (%s, now %s)",
                        cid, row["config_hash"], cfg.hash)
        return cid, cfg, store

    def emit_text(ai: AIMessage) -> None:
        text = message_text(ai)
        if text:
            get_stream_writer()({"type": "message", "data": {"role": "assistant", "kind": "reply", "text": text}})

    def start_tool(store: db.Store, cid: str, ai: AIMessage) -> dict:
        call = ai.tool_calls[0]
        emit_text(ai)
        get_stream_writer()({"type": "tool_call", "data": {"id": call["id"], "name": call["name"],
                                                           "arguments": call["args"]}})
        store.upsert_tool_call(cid, call["id"], call["name"], call["args"])
        return call

    def finish_tool(store: db.Store, cid: str, call_id: str, name: str, res: ToolResult,
                    steps: list[dict] | None = None, tokens: int | None = None) -> ToolMessage:
        store.finish_tool_call(cid, call_id, result=res.result, ok=res.ok, latency_ms=res.latency_ms, steps=steps,
                               tokens=tokens)
        get_stream_writer()({"type": "tool_result", "data": {"id": call_id, "name": name, "ok": res.ok,
                                                             "result": res.result}})
        return tool_message(call_id, res.ok, res.result)

    def route(state: State, config: RunnableConfig) -> dict:
        cid, cfg, store = conversation(config)
        model = cfg["models"]["reply"]
        # Sonnet 5.5 refuses temperature, so it's passed only when the config sets one.
        extra = {"temperature": model["temperature"]} if "temperature" in model else {}
        llm = ChatAnthropic(model=model["id"], max_tokens=model["max_tokens"], **extra)
        parallel = False if model.get("disable_parallel_tool_use") else None
        bound = llm.bind_tools(schemas.anthropic_tools(cfg), parallel_tool_calls=parallel)
        system = SystemMessage(content=[{"type": "text", "text": prompts.system_prompt(cfg),
                                         "cache_control": dict(schemas.CACHE_CONTROL)}])
        start = time.monotonic()
        ai = bound.invoke([system, *state.get("messages", [])])
        latency = int((time.monotonic() - start) * 1000)
        usage = ai.response_metadata.get("usage") or dict(ai.usage_metadata or {})
        store.add_model_call(cid, "reply", model["id"], json.loads(json.dumps(usage, default=str)), latency)
        return {"messages": [first_tool_call_only(ai)]}

    def after_route(state: State) -> str:
        ai = state["messages"][-1]
        if not getattr(ai, "tool_calls", None):
            return "answer"
        name = ai.tool_calls[0]["name"]
        if name == "change_plan":
            return "prepare_plan_change"
        if name == "transfer_to_human":
            return "escalate"
        if name == "search_knowledge_base":
            return "rewrite"
        return "call_backend_tool"

    def answer(state: State) -> dict:
        emit_text(state["messages"][-1])
        return {}

    def call_backend_tool(state: State, config: RunnableConfig) -> dict:
        cid, _, store = conversation(config)
        call = start_tool(store, cid, state["messages"][-1])
        res = backend_tools.run(ToolContext(cid, store, backend), call["name"], call["args"])
        update: dict = {"messages": [finish_tool(store, cid, call["id"], call["name"], res)]}
        if call["name"] == "verify_customer" and res.ok:
            update["verified"] = True
        return update

    def escalate(state: State, config: RunnableConfig) -> Command:
        cid, _, store = conversation(config)
        call = start_tool(store, cid, state["messages"][-1])
        reason, summary = (str(call["args"].get(k) or "").strip() for k in ("reason", "summary"))
        res = handoff.transfer_to_human(store, cid, reason=reason, summary=summary)
        msg = finish_tool(store, cid, call["id"], call["name"], res)
        if not res.ok:
            return Command(goto="route", update={"messages": [msg]})
        get_stream_writer()({"type": "handoff", "data": {"reason": reason, "summary": summary}})
        return Command(goto=END, update={"messages": [msg]})

    def settle(store: db.Store, cid: str, call_id: str, out: plan_change.Outcome, latency: int) -> dict:
        res = ToolResult(out.ok, out.result or {}, latency)
        return {"messages": [finish_tool(store, cid, call_id, "change_plan", res, steps=out.steps)],
                "pending_plan_change": None}

    def prepare_plan_change(state: State, config: RunnableConfig) -> Command:
        cid, cfg, store = conversation(config)
        previous = state.get("pending_plan_change")
        if previous and previous.get("reprepare"):
            call_id, plan_id = previous["call_id"], previous["plan_id"]
        else:
            previous = None
            call = start_tool(store, cid, state["messages"][-1])
            call_id, plan_id = call["id"], str(call["args"].get("plan_id", ""))
        out = plan_change.prepare(backend, store.backend_session(cid), plan_id, cfg, now(), previous)
        if out.clear_session:
            store.clear_backend_session(cid)
        latency = (previous or {}).get("latency_ms", 0) + out.latency_ms
        if out.kind == plan_change.SETTLED:
            return Command(goto="route", update=settle(store, cid, call_id, out, latency))
        store.finish_tool_call(cid, call_id, steps=out.steps)
        pending = {**out.pending, "call_id": call_id, "latency_ms": latency}
        return Command(goto="confirm_plan", update={"pending_plan_change": pending})

    def confirm_plan(state: State, config: RunnableConfig) -> Command:
        pending = state["pending_plan_change"]
        reply = interrupt({"question": pending["question"]})
        # Everything below runs once per resume.
        cid, cfg, store = conversation(config)
        out = plan_change.on_reply(backend, store.backend_session(cid), pending, str(reply), cfg, now())
        if out.clear_session:
            store.clear_backend_session(cid)
        latency = pending.get("latency_ms", 0) + out.latency_ms
        if out.kind == plan_change.SETTLED:
            return Command(goto="route", update=settle(store, cid, pending["call_id"], out, latency))
        store.finish_tool_call(cid, pending["call_id"], steps=out.steps)
        nxt = {**out.pending, "call_id": pending["call_id"], "latency_ms": latency}
        if out.kind == plan_change.REPREPARE:
            return Command(goto="prepare_plan_change", update={"pending_plan_change": {**nxt, "reprepare": True}})
        return Command(goto="confirm_plan", update={"pending_plan_change": nxt})

    # Knowledge-base search. `search` holds the call id, the model's query and section, the
    # attempts ({"query", "chunks", "scores"}), and the latency, tokens and steps so far.

    SEARCH = "search_knowledge_base"

    def end_search(store: db.Store, cid: str, search: dict, res: ToolResult) -> Command:
        res = ToolResult(res.ok, res.result, search["latency_ms"])
        msg = finish_tool(store, cid, search["call_id"], SEARCH, res, steps=search["steps"],
                          tokens=search["tokens"])
        return Command(goto="route", update={"messages": [msg], "search": None})

    def add_step(search: dict, step: dict) -> dict:
        return {**search, "steps": [*search["steps"], {"i": len(search["steps"]), **step}]}

    def search_failed(store: db.Store, cid: str, search: dict, start: float, e: Exception) -> Command:
        log.exception("knowledge-base search failed in %s", cid)
        return end_search(store, cid, spent(search, start), retrieval.error_result("search_error", type(e).__name__))

    def spent(search: dict, start: float, out: retrieval.ModelOutput | None = None) -> dict:
        return {**search, "latency_ms": search["latency_ms"] + int((time.monotonic() - start) * 1000),
                "tokens": search["tokens"] + (out.tokens if out else 0)}

    def rewrite(state: State, config: RunnableConfig) -> Command:
        start = time.monotonic()
        cid, cfg, store = conversation(config)
        search = state.get("search")
        if search is None:
            call = start_tool(store, cid, state["messages"][-1])
            search = {"call_id": call["id"], "query": "", "section": None, "attempts": [],
                      "latency_ms": 0, "tokens": 0, "steps": []}
            args = retrieval.check_arguments(call["args"])
            if isinstance(args, ToolResult):
                return end_search(store, cid, spent(search, start), args)
            search["query"], search["section"] = args
        try:
            if not search["attempts"] and (problem := retrieval.index_problem(cfg)):
                return end_search(store, cid, spent(search, start), retrieval.error_result(problem))
            transcript = store.transcript(cid)
            # The runtime saves the text sent with this tool call only after the node runs.
            said = message_text(state["messages"][-1])
            if said and (not transcript or transcript[-1] != {"role": "assistant", "text": said}):
                transcript.append({"role": "assistant", "text": said})
        except Exception as e:
            return search_failed(store, cid, search, start, e)
        try:
            out = retrieval.rewrite(transcript, search["query"], search["section"],
                                    [a["query"] for a in search["attempts"]], cfg)
        except retrieval.ModelError as e:
            return end_search(store, cid, spent(search, start), retrieval.error_result("model_error", str(e)))
        store.add_model_call(cid, out.step, out.model, out.usage, out.latency_ms)
        attempts = [*search["attempts"], {"query": out.text, "chunks": [], "scores": None}]
        search = add_step(spent({**search, "attempts": attempts}, start, out),
                          retrieval.rewrite_step(len(attempts), out.text))
        store.finish_tool_call(cid, search["call_id"], steps=search["steps"])
        return Command(goto="retrieve", update={"search": search})

    def retrieve(state: State, config: RunnableConfig) -> Command:
        start = time.monotonic()
        cid, cfg, store = conversation(config)
        search = state["search"]
        current = search["attempts"][-1]
        try:
            chunks = retrieval.search(current["query"], search["section"], cfg)
        except Exception as e:
            return search_failed(store, cid, search, start, e)
        attempts = [*search["attempts"][:-1], {**current, "chunks": [asdict(c) for c in chunks]}]
        search = add_step(spent({**search, "attempts": attempts}, start), retrieval.retrieve_step(len(attempts), chunks))
        store.finish_tool_call(cid, search["call_id"], steps=search["steps"])
        return Command(goto="grade", update={"search": search})

    def grade(state: State, config: RunnableConfig) -> Command:
        start = time.monotonic()
        cid, cfg, store = conversation(config)
        search = state["search"]
        current = search["attempts"][-1]
        try:
            out = retrieval.grade(search["query"], [retrieval.Chunk(**c) for c in current["chunks"]], cfg)
        except retrieval.ModelError as e:
            return end_search(store, cid, spent(search, start), retrieval.error_result("model_error", str(e)))
        if out is not None:
            for usage, latency in out.retried:
                store.add_model_call(cid, out.step, out.model, usage, latency)
            store.add_model_call(cid, out.step, out.model, out.usage, out.latency_ms)
        scores = out.scores if out is not None else []
        attempts = [*search["attempts"][:-1], {**current, "scores": scores}]
        search = add_step(spent({**search, "attempts": attempts}, start, out),
                          retrieval.grade_step(len(attempts), current["chunks"], scores))
        if retrieval.next_step(attempts, cfg) == "retry":
            store.finish_tool_call(cid, search["call_id"], steps=search["steps"])
            return Command(goto="rewrite", update={"search": search})
        search = add_step(search, retrieval.result_step(attempts, cfg))
        return end_search(store, cid, search, ToolResult(True, retrieval.tool_result(attempts, cfg)))

    g = StateGraph(State)
    g.add_node("route", route)
    g.add_node("call_backend_tool", call_backend_tool)
    g.add_node("prepare_plan_change", prepare_plan_change, destinations=("route", "confirm_plan"))
    g.add_node("confirm_plan", confirm_plan, destinations=("route", "confirm_plan", "prepare_plan_change"))
    g.add_node("escalate", escalate, destinations=("route", END))
    g.add_node("answer", answer)
    g.add_node("rewrite", rewrite, destinations=("retrieve", "route"))
    g.add_node("retrieve", retrieve, destinations=("grade", "route"))
    g.add_node("grade", grade, destinations=("rewrite", "route"))
    g.add_edge(START, "route")
    g.add_conditional_edges("route", after_route,
                            ["prepare_plan_change", "escalate", "call_backend_tool", "rewrite", "answer"])
    g.add_edge("call_backend_tool", "route")
    g.add_edge("answer", END)
    return g.compile(checkpointer=checkpointer)
