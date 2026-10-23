"""search_knowledge_base end to end: the real agent process and index, a scripted model.

The agent process runs with HF_HUB_OFFLINE=1 and HF_ENDPOINT pointing at a closed port, so
every search here also shows the embedding model comes from the image.
"""

from __future__ import annotations

import json
import os

import pytest

from agent import db
from agent.tests.conftest import ROOT, planted, query, reseed
from agent.tests.fake_anthropic import error, text, tool

SEARCH = "search_knowledge_base"
REPLY_MODEL = "claude-sonnet-5-5"
HAIKU = "claude-haiku-5-5"
TOP_K = 5


def search(q: str = "refund for duplicate charge", **kw) -> dict:
    return tool(SEARCH, query=q, **kw)


def grades(*scores: float) -> dict:
    return tool("record_grades", scores=[{"chunk": i, "score": s} for i, s in enumerate(scores, start=1)])


LOW = grades(*[0.1] * TOP_K)


def by_model(fake, model: str) -> list[dict]:
    return [r["body"] for r in fake.requests if r["body"]["model"] == model]


def rewrites(fake) -> list[dict]:
    return [b for b in by_model(fake, HAIKU) if "tool_choice" not in b]


def graders(fake) -> list[dict]:
    return [b for b in by_model(fake, HAIKU) if b.get("tool_choice", {}).get("name") == "record_grades"]


def search_row(cid: str) -> dict:
    return query("SELECT * FROM tool_calls WHERE conversation_id = %s AND name = %s ORDER BY seq", (cid, SEARCH))[0]


def model_steps(cid: str) -> list[tuple[str, str]]:
    return [(r["step"], r["model"]) for r in
            query("SELECT step, model FROM model_calls WHERE conversation_id = %s ORDER BY seq", (cid,))]


def test_search_tool_on_the_wire(agent, fake):
    fake.script(text("Hello."))
    agent.send(agent.create()["id"], "hi")
    [spec] = [t for t in fake.requests[0]["body"]["tools"] if t["name"] == SEARCH]
    assert spec["input_schema"]["required"] == ["query"]
    assert spec["input_schema"]["properties"]["section"]["enum"] == ["policy", "troubleshooting", "faq"]


def test_grounded_search(agent, fake):
    fake.script(search(section="policy"), text("duplicate charge refund window"), grades(0.9, 0.2, 0.1, 0.1, 0.1),
                text("Duplicate charges are refundable [doc:refund-policy-2026]."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "I was charged twice for September. Can I get a refund?")
    assert turn.done == {"status": "active"}
    [result] = turn.of("tool_result")
    assert result["ok"] is True and result["name"] == SEARCH
    assert result["result"]["attempts"] == 1
    [hit] = result["result"]["results"]
    assert set(hit) == {"doc_id", "title", "text"}

    [rw], [gr] = rewrites(fake), graders(fake)
    assert rw["model"] == gr["model"] == HAIKU
    assert rw["system"] == [{"type": "text", "text": (ROOT / "deployments/northwind-fibre/prompts/rewrite.md").read_text()}]
    assert "Customer: I was charged twice for September." in rw["messages"][0]["content"]
    assert "Section: policy" in rw["messages"][0]["content"]
    content = gr["messages"][0]["content"]
    assert "Question: refund for duplicate charge" in content
    assert all(f"[{i}] " in content for i in range(1, TOP_K + 1)) and f"[{TOP_K + 1}] " not in content

    assert model_steps(cid) == [("reply", REPLY_MODEL), ("rewrite", HAIKU), ("grader", HAIKU), ("reply", REPLY_MODEL)]
    row = search_row(cid)
    assert row["ok"] is True and row["tokens"] == 2 * (100 + 20)
    steps = row["steps"]
    assert [s["step"] for s in steps] == ["rewrite", "retrieve", "grade", "result"]
    assert [s["i"] for s in steps] == [0, 1, 2, 3]
    assert steps[0]["query"] == "duplicate charge refund window"
    assert len(steps[1]["chunks"]) == TOP_K
    assert [s["score"] for s in steps[2]["scores"]] == [0.9, 0.2, 0.1, 0.1, 0.1]
    assert steps[3] == {"i": 3, "step": "result", "outcome": "grounded", "chunk_ids": [steps[1]["chunks"][0]["id"]]}
    assert hit["doc_id"] == steps[1]["chunks"][0]["doc_id"]


def test_three_attempts_then_no_relevant_documents(agent, fake):
    fake.script(search("static ip for gaming"), text("static IP address request"), LOW,
                text("static IP availability"), LOW, text("fixed public IP"), LOW,
                text("I don't have that information."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "Can I get a static IP for gaming?")
    assert turn.done == {"status": "active"}
    assert turn.of("tool_result")[0]["result"] == {"results": [], "attempts": 3, "message": "no relevant documents"}
    assert turn.of("tool_result")[0]["ok"] is True
    rw = rewrites(fake)
    assert len(rw) == 3 and len(graders(fake)) == 3
    assert "(none)" in rw[0]["messages"][0]["content"]
    assert "- static IP address request" in rw[1]["messages"][0]["content"]
    assert all(q in rw[2]["messages"][0]["content"] for q in ("- static IP address request", "- static IP availability"))
    last = by_model(fake, REPLY_MODEL)[-1]
    assert "no relevant documents" in json.dumps(last["messages"][-1])
    assert search_row(cid)["steps"][-1]["outcome"] == "exhausted"


def test_a_pass_on_the_second_attempt_stops_there(agent, fake):
    fake.script(search(), text("refund policy"), LOW, text("duplicate charge refund"), grades(0.1, 0.8, 0.1, 0.1, 0.1),
                text("Here's the policy."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "Refund?")
    assert turn.of("tool_result")[0]["result"]["attempts"] == 2
    assert len(rewrites(fake)) == 2 and len(graders(fake)) == 2


def test_a_malformed_grade_fails_the_attempt_not_the_turn(agent, fake):
    fake.script(search(), text("refund policy"), text("1: 0.9"), text("duplicate charge refund"),
                grades(0.9, 0.1, 0.1, 0.1, 0.1), text("Here's the policy."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "Refund?")
    assert turn.done == {"status": "active"}
    steps = search_row(cid)["steps"]
    assert {"i": 2, "step": "grade", "attempt": 1, "error": "malformed"} in steps
    assert turn.of("tool_result")[0]["result"]["attempts"] == 2


def test_an_unforced_grader_asked_again_logs_each_attempt(agent_overrides, fake):
    fake.script(search(), text("refund policy"), text("Chunk 1 is relevant."), grades(0.9, 0.1, 0.1, 0.1, 0.1),
                text("Here's the policy."))
    cid = agent_overrides.create(overrides={"models": {"grader": {"id": REPLY_MODEL}}})["id"]
    agent_overrides.send(cid, "Refund?")
    assert model_steps(cid) == [("reply", REPLY_MODEL), ("rewrite", HAIKU), ("grader", REPLY_MODEL),
                                ("grader", REPLY_MODEL), ("reply", REPLY_MODEL)]


@pytest.mark.parametrize("failing", ["rewrite", "grader"])
def test_a_failed_model_call_is_a_tool_error(agent, fake, failing):
    before = [text("refund policy")] if failing == "grader" else []
    fake.script(search(), *before, error(500, times=3), text("Sorry, I couldn't search just now."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "Refund?")
    [result] = turn.of("tool_result")
    assert result["ok"] is False and result["result"]["error"] == "model_error"
    assert failing in result["result"]["message"]
    assert turn.of("message")[-1]["text"] == "Sorry, I couldn't search just now."
    assert turn.done == {"status": "active"}


@pytest.mark.parametrize("change,expected", [
    ("DELETE FROM kb_index", "index_missing"),
    ("UPDATE kb_index SET chunk_size = 128", "index_stale"),
    ("UPDATE kb_index SET embedding_model = 'BAAI/bge-base-en-v1.5'", "index_stale"),
    ("UPDATE kb_index SET chunker_version = chunker_version + 1", "index_stale"),
    ("UPDATE kb_index SET corpus_sha256 = 'edited'", "index_stale"),
])
def test_a_missing_or_stale_index_makes_no_model_call(agent, fake, kb_index_row, change, expected):
    query(change + " RETURNING 1")
    fake.script(search(), text("The knowledge base is unavailable."))
    turn = agent.send(agent.create()["id"], "Refund?")
    assert turn.of("tool_result")[0]["result"]["error"] == expected
    assert by_model(fake, HAIKU) == [] and len(fake.requests) == 2


def test_only_the_baseline_embedding_model_is_in_the_image():
    snapshots = [d for d in os.listdir("/opt/models") if d.startswith("models--")]
    assert snapshots == ["models--Qdrant--bge-small-en-v1.5-onnx-Q"]


@pytest.fixture
def broken_search():
    """The index row still matches, so the search itself is what fails."""
    with db.connect() as conn:
        conn.execute("ALTER TABLE kb_chunks RENAME COLUMN embedding TO embedding_moved")
        try:
            yield
        finally:
            conn.execute("ALTER TABLE kb_chunks RENAME COLUMN embedding_moved TO embedding")


def test_a_failed_search_is_a_tool_error(agent, fake, broken_search):
    fake.script(search(), text("rewritten"), text("Search is down, sorry."))
    cid = agent.create()["id"]
    turn = agent.send(cid, "Refund?")
    [result] = turn.of("tool_result")
    assert result["ok"] is False and result["result"]["error"] == "search_error"
    assert turn.done == {"status": "active"}
    assert search_row(cid)["ok"] is False


def test_bad_arguments_are_tool_errors(agent, fake):
    fake.script(search(section="billing"), text("Let me try again."))
    turn = agent.send(agent.create()["id"], "Refund?")
    assert turn.of("tool_result")[0]["result"]["error"] == "bad_section"
    assert by_model(fake, HAIKU) == []


def test_the_system_prompt_is_the_same_on_every_turn(agent, fake):
    fake.script(search(), text("refund policy"), grades(0.9, 0.1, 0.1, 0.1, 0.1), text("Refunds [doc:refund-policy-2026]."),
                text("You're welcome."))
    cid = agent.create()["id"]
    agent.send(cid, "Refund?")
    agent.send(cid, "Thanks")
    systems = [json.dumps(b["system"]) for b in by_model(fake, REPLY_MODEL)]
    assert len(systems) == 3 and len(set(systems)) == 1
    assert "[doc:" in systems[0]


def test_two_exhausted_searches_in_one_turn(agent, fake):
    reseed()
    dana = planted("billing-duplicate-45d")
    fake.script(tool("verify_customer", account_number=dana["account"], postal_code=dana["postal"]),
                tool("get_bill", month=dana["facts"]["period"]),
                search("refund window"), text("a"), LOW, text("b"), LOW, text("c"), LOW,
                search("duplicate charge policy"), text("d"), LOW, text("e"), LOW, text("f"), LOW,
                text("I couldn't find the policy, so I'll pass you to a colleague."))
    cid = agent.create(scenario="billing-duplicate-45d")["id"]
    turn = agent.send(cid, f"Hi, {dana['account']}, postal {dana['postal']}. I was charged twice.")
    assert turn.done == {"status": "active"}
    assert [d["name"] for d in turn.of("tool_call")] == ["verify_customer", "get_bill", SEARCH, SEARCH]
    assert len(by_model(fake, HAIKU)) == 12
    rw = rewrites(fake)
    assert "(none)" in rw[3]["messages"][0]["content"]
