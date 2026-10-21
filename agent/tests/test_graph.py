"""Graph helpers that don't need a running conversation."""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.langgraph.graph import unanswered_tool_calls


def test_a_tool_call_left_unanswered_gets_an_error_result():
    ai = AIMessage(content="", tool_calls=[{"id": "toolu_1", "name": "get_account", "args": {}}])
    repairs = unanswered_tool_calls([HumanMessage(content="hi"), ai])
    assert len(repairs) == 1
    assert repairs[0].tool_call_id == "toolu_1" and repairs[0].status == "error"
    assert json.loads(repairs[0].content)["error"] == "tool_interrupted"


def test_nothing_to_repair_after_a_reply_or_a_result():
    assert unanswered_tool_calls([]) == []
    assert unanswered_tool_calls([AIMessage(content="Hello")]) == []
    assert unanswered_tool_calls([ToolMessage(content="{}", tool_call_id="toolu_1")]) == []
