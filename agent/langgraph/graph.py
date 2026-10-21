"""v1: the agent as a LangGraph StateGraph.

route calls the reply model with the tools bound and picks the next node from the tool it
called. Plan changes go through prepare_plan_change, which issues the confirmation token, and
confirm_plan, which pauses with interrupt() until the customer answers. confirm_plan calls
interrupt() once per execution and does nothing with side effects before it: LangGraph
re-runs a node from the top when it resumes, so anything before the interrupt would repeat.
Re-asks and re-mints go through graph edges, not loops inside a node.

Nodes report what happened through the custom stream (tool_call, tool_result, message,
handoff); the runtime turns those into events.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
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
from agent import db
from agent.tools import ToolResult, handoff, plan_change, schemas
from agent.tools import backend as backend_tools
from agent.tools.backend import Backend, ToolContext


log = logging.getLogger("agent.langgraph")


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    verified: bool
    pending_plan_change: dict[str, Any] | None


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
                    steps: list[dict] | None = None) -> ToolMessage:
        store.finish_tool_call(cid, call_id, result=res.result, ok=res.ok, latency_ms=res.latency_ms, steps=steps)
        get_stream_writer()({"type": "tool_result", "data": {"id": call_id, "name": name, "ok": res.ok,
                                                             "result": res.result}})
        return tool_message(call_id, res.ok, res.result)

    def route(state: State, config: RunnableConfig) -> dict:
        cid, cfg, store = conversation(config)
        model = cfg["models"]["reply"]
        llm = ChatAnthropic(model=model["id"], max_tokens=model["max_tokens"], temperature=model["temperature"])
        parallel = False if model.get("disable_parallel_tool_use") else None
        bound = llm.bind_tools(schemas.anthropic_tools(cfg), parallel_tool_calls=parallel)
        system = SystemMessage(content=[{"type": "text", "text": cfg.prompt("system"),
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
        res = handoff.transfer_to_human(store, cid, **{k: call["args"].get(k, "") for k in ("reason", "summary")})
        msg = finish_tool(store, cid, call["id"], call["name"], res)
        if not res.ok:
            return Command(goto="route", update={"messages": [msg]})
        get_stream_writer()({"type": "handoff", "data": {"reason": call["args"]["reason"],
                                                         "summary": call["args"]["summary"]}})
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

    g = StateGraph(State)
    g.add_node("route", route)
    g.add_node("call_backend_tool", call_backend_tool)
    g.add_node("prepare_plan_change", prepare_plan_change, destinations=("route", "confirm_plan"))
    g.add_node("confirm_plan", confirm_plan, destinations=("route", "confirm_plan", "prepare_plan_change"))
    g.add_node("escalate", escalate, destinations=("route", END))
    g.add_node("answer", answer)
    g.add_edge(START, "route")
    g.add_conditional_edges("route", after_route,
                            ["prepare_plan_change", "escalate", "call_backend_tool", "answer"])
    g.add_edge("call_backend_tool", "route")
    g.add_edge("answer", END)
    return g.compile(checkpointer=checkpointer)
