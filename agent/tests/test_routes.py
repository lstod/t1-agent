"""The HTTP routes, in-process, against a stub runtime. The routes must not know which
runtime they're talking to."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import config, runtime
from agent.app import app
from agent.runtime import Event
from agent.tests.conftest import parse_sse, query

STUB = "stub-test"


class StubRuntime:
    def __init__(self) -> None:
        self.started: list[str] = []

    def start(self, conversation_id, cfg) -> None:
        self.started.append(conversation_id)

    def send(self, conversation_id, text):
        yield Event("tool_call", {"id": "t1", "name": "get_account", "arguments": {}})
        yield Event("tool_result", {"id": "t1", "name": "get_account", "ok": True, "result": {}})
        yield Event("message", {"role": "assistant", "kind": "reply", "text": f"echo {text}"})
        yield Event("done", {"status": "active"})


@pytest.fixture(scope="module")
def client():
    runtime.register_runtime(STUB, StubRuntime)
    with TestClient(app) as c:
        yield c


def count_conversations() -> int:
    return query("SELECT count(*) AS n FROM conversations")[0]["n"]


def test_app_does_not_import_langgraph():
    source = (Path(__file__).resolve().parents[1] / "app.py").read_text()
    assert not re.search(r"^\s*(from|import)\s+\S*langgraph", source, re.M)


def test_create_without_body(client):
    resp = client.post("/conversations")
    assert resp.status_code == 201
    body = resp.json()
    assert body["runtime"] == "langgraph" and body["status"] == "active"
    assert body["config_hash"] == config.load().hash
    uuid.UUID(body["id"])


def test_scenario_must_be_a_string(client):
    before = count_conversations()
    resp = client.post("/conversations", json={"scenario": {"a": 1}})
    assert resp.status_code == 400 and resp.json() == {"error": "bad_scenario"}
    assert count_conversations() == before


def test_overrides_are_refused_unless_enabled(client, monkeypatch):
    monkeypatch.delenv("AGENT_ALLOW_OVERRIDES", raising=False)
    before = count_conversations()
    resp = client.post("/conversations", json={"overrides": {"models": {"reply": {"max_tokens": 10}}}})
    assert resp.status_code == 403 and resp.json() == {"error": "overrides_disabled"}
    assert count_conversations() == before


def test_overrides_when_enabled(client, monkeypatch):
    monkeypatch.setenv("AGENT_ALLOW_OVERRIDES", "1")
    resp = client.post("/conversations", json={"overrides": {"models": {"reply": {"max_tokens": 10}}}})
    assert resp.status_code == 201
    cid = resp.json()["id"]
    stored = query("SELECT config, config_hash FROM conversations WHERE id = %s", (cid,))[0]
    assert stored["config"]["models"]["reply"]["max_tokens"] == 10
    assert stored["config"]["models"]["reply"]["id"] == "claude-sonnet-4-5-20250929"
    assert stored["config_hash"] == resp.json()["config_hash"] != config.load().hash


@pytest.mark.parametrize("overrides,status,expected", [
    ({"prompts": {"system": "../../../.env"}}, 400, {"error": "bad_prompt_path", "key": "prompts.system"}),
    ({"prompts": {"tools": "/etc/passwd"}}, 400, {"error": "bad_prompt_path", "key": "prompts.tools"}),
    ({"plan_confirmation": {"accept": {"yes": ["maybe"]}}}, 400,
     {"error": "override_not_allowed", "key": "plan_confirmation"}),
    ({"prompts": {"plan_confirmation": "prompts/system.md"}}, 400,
     {"error": "override_not_allowed", "key": "prompts.plan_confirmation"}),
    ({"runtime": "nope"}, 400, {"error": "unknown_runtime"}),
    ({"retrieval": {"rerank": True}}, 400, {"error": "bad_setting", "key": "retrieval.rerank"}),
    ({"retrieval": {"top_k": 50}}, 400, {"error": "bad_setting", "key": "retrieval.top_k"}),
    ({"retrieval": {"reranker_model": "x"}}, 400, {"error": "bad_setting", "key": "retrieval.reranker_model"}),
])
def test_bad_overrides_create_nothing(client, monkeypatch, overrides, status, expected):
    monkeypatch.setenv("AGENT_ALLOW_OVERRIDES", "1")
    before = count_conversations()
    resp = client.post("/conversations", json={"overrides": overrides})
    assert resp.status_code == status and resp.json() == expected
    assert count_conversations() == before


def stub_conversation(client, monkeypatch) -> str:
    monkeypatch.setenv("AGENT_ALLOW_OVERRIDES", "1")
    resp = client.post("/conversations", json={"overrides": {"runtime": STUB}, "scenario": "plan-upgrade"})
    assert resp.status_code == 201 and resp.json()["runtime"] == STUB
    return resp.json()["id"]


def test_routes_stream_whatever_the_runtime_yields(client, monkeypatch):
    cid = stub_conversation(client, monkeypatch)
    assert cid in runtime.get_runtime(STUB).started
    resp = client.post(f"/conversations/{cid}/messages", json={"text": "hi"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    assert [t for t, _ in events] == ["tool_call", "tool_result", "message", "done"]
    assert events[2][1]["text"] == "echo hi"


def test_get_shape_and_errors(client, monkeypatch):
    cid = stub_conversation(client, monkeypatch)
    rec = client.get(f"/conversations/{cid}").json()
    assert set(rec) == {"id", "runtime", "status", "scenario", "run_id", "config_hash", "config", "messages",
                        "tool_calls", "model_calls", "handoff"}
    assert rec["runtime"] == STUB and rec["scenario"] == "plan-upgrade" and rec["handoff"] is None
    assert "backend_session" not in rec
    for bad in (str(uuid.uuid4()), "not-a-uuid"):
        resp = client.get(f"/conversations/{bad}")
        assert resp.status_code == 404 and resp.json() == {"error": "unknown_conversation"}
        resp = client.post(f"/conversations/{bad}/messages", json={"text": "hi"})
        assert resp.status_code == 404


def test_closed_conversation_refuses_messages(client, monkeypatch):
    cid = stub_conversation(client, monkeypatch)
    query("UPDATE conversations SET status = 'handed_off' WHERE id = %s RETURNING id", (cid,))
    resp = client.post(f"/conversations/{cid}/messages", json={"text": "hi"})
    assert resp.status_code == 409 and resp.json() == {"error": "conversation_closed"}


def test_a_failing_runtime_still_ends_with_one_done(client, monkeypatch):
    class Broken(StubRuntime):
        def send(self, conversation_id, text):
            yield Event("message", {"role": "assistant", "kind": "reply", "text": "partial"})
            raise RuntimeError("model unavailable")

    runtime.register_runtime("broken-test", Broken)
    monkeypatch.setenv("AGENT_ALLOW_OVERRIDES", "1")
    cid = client.post("/conversations", json={"overrides": {"runtime": "broken-test"}}).json()["id"]
    events = parse_sse(client.post(f"/conversations/{cid}/messages", json={"text": "hi"}).text)
    assert [t for t, _ in events] == ["message", "done"]
    assert events[-1][1] == {"status": "error", "error": "RuntimeError"}
