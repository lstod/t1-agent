"""Graph helpers that don't need a running conversation."""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from langgraph.checkpoint.memory import InMemorySaver

from agent.langgraph.graph import build_graph, first_tool_call_only, unanswered_tool_calls


def test_search_runs_as_rewrite_retrieve_grade_with_a_retry_edge():
    graph = build_graph(InMemorySaver(), backend=object()).get_graph()
    assert {"rewrite", "retrieve", "grade"} <= set(graph.nodes)
    edges = {(e.source, e.target) for e in graph.edges}
    assert {("route", "rewrite"), ("rewrite", "retrieve"), ("retrieve", "grade"), ("grade", "rewrite"),
            ("grade", "route"), ("rewrite", "route")} <= edges


def test_parallel_tool_calls_are_cut_to_the_first():
    ai = AIMessage(
        content=[{"type": "text", "text": "Checking."},
                 {"type": "tool_use", "id": "toolu_1", "name": "get_account", "input": {}},
                 {"type": "tool_use", "id": "toolu_2", "name": "check_outage", "input": {}}],
        tool_calls=[{"id": "toolu_1", "name": "get_account", "args": {}},
                    {"id": "toolu_2", "name": "check_outage", "args": {}}])
    one = first_tool_call_only(ai)
    assert [c["id"] for c in one.tool_calls] == ["toolu_1"]
    assert [b.get("id") for b in one.content if b["type"] == "tool_use"] == ["toolu_1"]
    assert one.content[0]["text"] == "Checking."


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
