"""The HTTP routes, in-process, against a stub runtime. The routes must not know which
runtime they're talking to."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent import codehash, config, db, runtime
from agent.app import app
from agent.runtime import Event
from agent.tests.conftest import parse_sse, query
from agent.tests.test_config import BAD_RETRIEVAL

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
    assert body["code_sha256"] == codehash.code_sha256()
    uuid.UUID(body["id"])


def test_the_code_hash_is_the_one_at_startup(client, monkeypatch):
    monkeypatch.setattr(codehash, "code_sha256", lambda root=None: "sha256:edited-since")
    assert client.post("/conversations").json()["code_sha256"] != "sha256:edited-since"


def test_scenario_must_be_a_string(client):
    before = count_conversations()
    resp = client.post("/conversations", json={"scenario": {"a": 1}})
    assert resp.status_code == 400 and resp.json() == {"error": "bad_scenario"}
    assert count_conversations() == before


def test_run_id_is_stored(client):
    resp = client.post("/conversations", json={"run_id": "r1"})
    assert resp.status_code == 201
    assert client.get(f"/conversations/{resp.json()['id']}").json()["run_id"] == "r1"


@pytest.mark.parametrize("run_id", [5, "", "r" * 101])
def test_a_bad_run_id_creates_nothing(client, run_id):
    before = count_conversations()
    resp = client.post("/conversations", json={"run_id": run_id})
    assert resp.status_code == 400 and resp.json() == {"error": "bad_run_id"}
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
    assert stored["config"]["models"]["reply"]["id"] == "claude-sonnet-5-5"
    assert stored["config_hash"] == resp.json()["config_hash"] != config.load().hash


def test_unknown_override_keys_are_stored(client, monkeypatch):
    monkeypatch.setenv("AGENT_ALLOW_OVERRIDES", "1")
    resp = client.post("/conversations", json={"overrides": {"notes": "exp2 variant b"}})
    assert resp.status_code == 201
    stored = query("SELECT config, config_hash FROM conversations WHERE id = %s", (resp.json()["id"],))[0]
    assert stored["config"]["notes"] == "exp2 variant b"
    assert stored["config_hash"] != config.load().hash


@pytest.mark.parametrize("overrides,status,expected", [
    ({"prompts": {"system": "../../../.env"}}, 400, {"error": "bad_prompt_path", "key": "prompts.system"}),
    ({"prompts": {"tools": "/etc/passwd"}}, 400, {"error": "bad_prompt_path", "key": "prompts.tools"}),
    ({"plan_confirmation": {"accept": {"yes": ["maybe"]}}}, 400,
     {"error": "override_not_allowed", "key": "plan_confirmation"}),
    ({"prompts": {"plan_confirmation": "prompts/system.md"}}, 400,
     {"error": "override_not_allowed", "key": "prompts.plan_confirmation"}),
    ({"runtime": "nope"}, 400, {"error": "unknown_runtime"}),
    *[({"retrieval": override}, 400, {"error": "bad_setting", "key": f"retrieval.{key}"})
      for override, key in BAD_RETRIEVAL],
    ({"models": {"reply": {"id": "claude-unknown-1"}}}, 400, {"error": "bad_setting", "key": "models.reply.id"}),
    ({"models": {"rewrite": {"temperature": 0.2}}}, 400,
     {"error": "bad_setting", "key": "models.rewrite.temperature"}),
    ({"max_turns": True}, 400, {"error": "bad_setting", "key": "max_turns"}),
    ({"prompts": {"system": "prompts/missing.md"}}, 400, {"error": "bad_prompt_path", "key": "prompts.system"}),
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
                        "tool_calls", "model_calls", "cost_usd", "handoff"}
    assert rec["runtime"] == STUB and rec["scenario"] == "plan-upgrade" and rec["handoff"] is None
    assert "backend_session" not in rec
    for bad in (str(uuid.uuid4()), "not-a-uuid"):
        resp = client.get(f"/conversations/{bad}")
        assert resp.status_code == 404 and resp.json() == {"error": "unknown_conversation"}
        resp = client.post(f"/conversations/{bad}/messages", json={"text": "hi"})
        assert resp.status_code == 404


def test_record_cost_from_stored_usage(client, monkeypatch):
    cid = stub_conversation(client, monkeypatch)
    store = db.store()
    store.add_model_call(cid, "rewrite", "claude-haiku-5-5", {"input_tokens": 100, "output_tokens": 20}, 5)
    store.add_model_call(cid, "reply", "claude-sonnet-5-5",
                         {"input_tokens": 1500, "output_tokens": 50, "input_token_details": {"cache_read": 1000}}, 5)
    rec = client.get(f"/conversations/{cid}").json()
    # Sonnet 5.5: 500 uncached input × $2 + 50 output × $10 + 1000 cache reads × $0.10, per million.
    assert [c["cost_usd"] for c in rec["model_calls"]] == pytest.approx([0.00002, 0.0016])
    assert rec["cost_usd"] == pytest.approx(0.00162)


def test_record_with_an_unpriced_model_reports_null_cost(client, monkeypatch):
    cid = stub_conversation(client, monkeypatch)
    store = db.store()
    store.add_model_call(cid, "rewrite", "claude-haiku-5-5", {"input_tokens": 100, "output_tokens": 20}, 5)
    store.add_model_call(cid, "reply", "claude-unknown-1", {"input_tokens": 100, "output_tokens": 20}, 5)
    resp = client.get(f"/conversations/{cid}")
    assert resp.status_code == 200
    rec = resp.json()
    assert [c["cost_usd"] for c in rec["model_calls"]] == [pytest.approx(0.00002), None]
    assert rec["cost_usd"] is None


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
