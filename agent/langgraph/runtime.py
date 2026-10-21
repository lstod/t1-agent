"""LangGraph AgentRuntime: runs the v1 graph and turns its output into events.

A plan-change confirmation ends the graph run at an interrupt. The runtime sends the question
as a confirmation message, and the customer's next message resumes the graph instead of
starting a new turn. State lives in PostgresSaver, keyed by conversation id, so a restart
between question and answer loses nothing.
"""

from __future__ import annotations

from collections.abc import Iterator

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command

from agent import db
from agent.config import Config
from agent.langgraph.graph import build_graph, unanswered_tool_calls
from agent.runtime import Event


class LangGraphRuntime:
    def __init__(self) -> None:
        self.store = db.store()
        self.checkpointer = PostgresSaver(self.store.pool)
        self.checkpointer.setup()
        self.graph = build_graph(self.checkpointer)

    def start(self, conversation_id: str, config: Config) -> None:
        """Nothing to do: the graph thread is created on the first message."""

    def send(self, conversation_id: str, text: str) -> Iterator[Event]:
        cid = conversation_id
        self.store.add_message(cid, "customer", text)
        config = {"configurable": {"thread_id": cid}}
        state = self.graph.get_state(config)
        if state.interrupts:
            graph_input = Command(resume=text)
        else:
            repairs = unanswered_tool_calls(state.values.get("messages", []))
            graph_input = {"messages": [*repairs, HumanMessage(content=text)], "pending_plan_change": None,
                           "search": None}

        for _, chunk in self.graph.stream(graph_input, config, stream_mode=["custom"]):
            event = Event(chunk["type"], chunk["data"])
            if event.type == "message":
                self.store.add_message(cid, "assistant", event.data["text"], event.data["kind"])
            yield event

        interrupts = self.graph.get_state(config).interrupts
        if interrupts:
            question = interrupts[0].value["question"]
            self.store.add_message(cid, "assistant", question, "confirmation")
            self.store.set_status(cid, "awaiting_confirmation")
            yield Event("message", {"role": "assistant", "kind": "confirmation", "text": question})
            yield Event("done", {"status": "awaiting_confirmation"})
            return

        status = self.store.conversation(cid)["status"]
        if status == "awaiting_confirmation":
            status = "active"
            self.store.set_status(cid, status)
        yield Event("done", {"status": status})
