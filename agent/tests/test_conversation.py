"""End-to-end conversations: the real agent process, the real backend, a scripted model."""

from __future__ import annotations

import json

import httpx
import pytest

from agent.runtime import EVENT_TYPES
from agent.tests.conftest import activity, query, reseed, table_dump
from agent.tests.fake_anthropic import text, tool

TOOL_NAMES = {"verify_customer", "get_account", "get_bill", "check_outage", "create_ticket", "change_plan",
              "transfer_to_human", "search_knowledge_base"}


def verify(account: dict) -> dict:
    return tool("verify_customer", account_number=account["account"], postal_code=account["postal"])


def opening(account: dict) -> str:
    return f"Hi, account {account['account']}, postal {account['postal']}. I'd like Fibre 500."


def ask(agent, fake, account: dict, plan_id: str = "fibre-500") -> tuple[str, object]:
    fake.script(verify(account), tool("change_plan", plan_id=plan_id))
    cid = agent.create(scenario="plan-upgrade")["id"]
    return cid, agent.send(cid, opening(account))


def assert_tool_results_follow_tool_uses(body: dict) -> None:
    messages = body["messages"]
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant" or isinstance(msg["content"], str):
            continue
        uses = [b["id"] for b in msg["content"] if b.get("type") == "tool_use"]
        if not uses:
            continue
        nxt = messages[i + 1]
        assert nxt["role"] == "user", messages
        results = [b["tool_use_id"] for b in nxt["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
        assert results[: len(uses)] == uses, messages


def plan_changes(account: dict) -> list:
    return activity(account["account"])["plan_changes"]


def change_plan_row(cid: str) -> dict:
    return query("SELECT * FROM tool_calls WHERE conversation_id = %s AND name = 'change_plan' ORDER BY seq",
                 (cid,))[0]


# Turns without a confirmation

def test_stream_has_known_events_and_one_trailing_done(agent, fake, upgrade):
    fake.script(verify(upgrade), tool("get_account"), text("You're on Fibre 150."))
    cid = agent.create()["id"]
    turn = agent.send(cid, opening(upgrade))
    assert turn.content_type.startswith("text/event-stream")
    assert {t for t, _ in turn.events} <= set(EVENT_TYPES)
    assert [t for t, _ in turn.events].count("done") == 1
    assert turn.events[-1][0] == "done" and turn.done["status"] == "active"
    assert [d["name"] for d in turn.of("tool_call")] == ["verify_customer", "get_account"]
    assert turn.of("tool_result")[1]["result"]["plan"]["id"] == "fibre-150"
    assert turn.of("message")[-1] == {"role": "assistant", "kind": "reply", "text": "You're on Fibre 150."}


def test_model_request_shape(agent, fake, upgrade):
    fake.script(verify(upgrade), tool("get_account"), text("Done."))
    cid = agent.create()["id"]
    agent.send(cid, opening(upgrade))
    assert len(fake.requests) == 3
    for req in fake.requests:
        body = req["body"]
        assert body["model"] == "claude-sonnet-5-5"
        assert isinstance(body["system"], list)
        assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}
        assert body["tools"][-1]["cache_control"] == {"type": "ephemeral"}
        assert all("cache_control" not in t for t in body["tools"][:-1])
        assert {t["name"] for t in body["tools"]} == TOOL_NAMES
        assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
        assert_tool_results_follow_tool_uses(body)


def test_session_token_never_leaves_the_conversation_row(agent, fake, upgrade):
    fake.script(verify(upgrade), tool("get_account"), text("Done."))
    cid = agent.create()["id"]
    turn = agent.send(cid, opening(upgrade))
    token = query("SELECT backend_session FROM conversations WHERE id = %s", (cid,))[0]["backend_session"]
    assert token and len(token) >= 32
    assert turn.of("tool_result")[0]["result"] == {"verified": True, "account_number": upgrade["account"]}
    assert token not in json.dumps([r["body"] for r in fake.requests])
    assert token not in turn.raw
    assert token not in json.dumps(agent.get(cid))
    blobs = "\n".join(table_dump(t, "WHERE thread_id = %s", (cid,)) for t in ("checkpoint_blobs", "checkpoint_writes"))
    # The decoded blobs carry the conversation itself, so the search below can see into them.
    assert upgrade["postal"] in blobs
    assert token not in blobs + table_dump("checkpoints", "WHERE thread_id = %s", (cid,))


def test_handoff_closes_the_conversation(agent, fake, upgrade):
    fake.script(verify(upgrade), tool("transfer_to_human", reason="billing dispute",
                                      summary="Verified customer disputes a charge."))
    cid = agent.create()["id"]
    turn = agent.send(cid, opening(upgrade))
    assert turn.of("handoff") == [{"reason": "billing dispute", "summary": "Verified customer disputes a charge."}]
    assert turn.done == {"status": "handed_off"}
    assert query("SELECT count(*) AS n FROM handoffs WHERE conversation_id = %s", (cid,))[0]["n"] == 1
    resp = agent.http.post(f"/conversations/{cid}/messages", json={"text": "hello?"})
    assert resp.status_code == 409 and resp.json()["error"] == "conversation_closed"
    assert agent.get(cid)["handoff"]["reason"] == "billing dispute"


# The plan-change confirmation

@pytest.mark.plan_change
def test_question_reads_back_plan_and_price_then_yes_changes_once(agent, fake, upgrade):
    cid, turn = ask(agent, fake, upgrade)
    confirmations = [d for d in turn.of("message") if d["kind"] == "confirmation"]
    assert len(confirmations) == 1
    assert "Fibre 500" in confirmations[0]["text"] and "$75.00" in confirmations[0]["text"]
    assert turn.done == {"status": "awaiting_confirmation"}
    assert agent.get(cid)["status"] == "awaiting_confirmation"
    assert plan_changes(upgrade) == []

    fake.script(text("Done. You're on Fibre 500 now."))
    turn = agent.send(cid, "Yes.")
    result = turn.of("tool_result")[0]["result"]
    assert result["changed"] is True and result["plan"]["id"] == "fibre-500"
    assert result["customer_replies"] == ["Yes."]
    changes = plan_changes(upgrade)
    assert len(changes) == 1 and changes[0]["to_plan"]["id"] == "fibre-500"
    assert turn.done == {"status": "active"}
    assert agent.get(cid)["status"] == "active"


@pytest.mark.plan_change
@pytest.mark.parametrize("reply", ["no", "No thanks!", " N "])
def test_no_changes_nothing(agent, fake, upgrade, reply):
    cid, _ = ask(agent, fake, upgrade)
    fake.script(text("Okay, your plan stays as it is."))
    turn = agent.send(cid, reply)
    assert turn.of("tool_result")[0]["result"] == {
        "changed": False, "reason": "customer_declined", "customer_replies": [reply]}
    assert plan_changes(upgrade) == []
    assert activity(upgrade["account"])["current_plan"] == "fibre-150"


@pytest.mark.plan_change
def test_unrecognised_replies_reask_without_the_model_then_count_as_no(agent, fake, upgrade):
    cid, _ = ask(agent, fake, upgrade)
    calls = len(fake.requests)
    for reply in ("hmm, how fast is it?", "maybe"):
        turn = agent.send(cid, reply)
        assert len(fake.requests) == calls, "an unrecognised reply must not call the model"
        assert turn.of("tool_result") == []
        question = turn.of("message")[0]
        assert question["kind"] == "confirmation" and "reply NO first" in question["text"]
        assert turn.done == {"status": "awaiting_confirmation"}
    fake.script(text("No change made. It runs at 500 Mbps."))
    turn = agent.send(cid, "what?")
    assert turn.of("tool_result")[0]["result"] == {
        "changed": False, "reason": "no_clear_answer",
        "customer_replies": ["hmm, how fast is it?", "maybe", "what?"]}
    assert plan_changes(upgrade) == []
    # The model then sees the replies inside the tool result, right after its tool_use.
    last = fake.requests[-1]["body"]
    assert_tool_results_follow_tool_uses(last)
    assert "hmm, how fast is it?" in json.dumps(last["messages"][-1])


@pytest.mark.plan_change
def test_switch_target_through_no(agent, fake):
    reseed()
    from agent.tests.conftest import planted
    account = planted("plan-change-switch-target")
    cid, _ = ask(agent, fake, account)
    agent.send(cid, "No, Fibre 1000 please")
    fake.script(tool("change_plan", plan_id="fibre-1000"))
    turn = agent.send(cid, "no")
    assert turn.of("tool_result")[0]["result"]["customer_replies"] == ["No, Fibre 1000 please", "no"]
    question = [d for d in turn.of("message") if d["kind"] == "confirmation"][0]
    assert "Fibre 1000" in question["text"] and "$89.00" in question["text"]
    fake.script(text("You're on Fibre 1000."))
    agent.send(cid, "yes please")
    changes = plan_changes(account)
    assert len(changes) == 1 and changes[0]["to_plan"]["id"] == "fibre-1000"
    for req in fake.requests:
        assert_tool_results_follow_tool_uses(req["body"])


@pytest.mark.plan_change
@pytest.mark.parametrize("plan_id,code", [("fibre-150", "same_plan"), ("fibre-9999", "unknown_plan")])
def test_backend_refusal_goes_to_the_model_without_a_question(agent, fake, upgrade, plan_id, code):
    fake.script(verify(upgrade), tool("change_plan", plan_id=plan_id), text("That didn't work."))
    cid = agent.create()["id"]
    turn = agent.send(cid, opening(upgrade))
    refusal = turn.of("tool_result")[-1]
    assert refusal["ok"] is False and refusal["result"]["error"] == code
    assert [d for d in turn.of("message") if d["kind"] == "confirmation"] == []
    assert turn.done == {"status": "active"}


@pytest.mark.plan_change
def test_reseed_before_yes_expires_the_session(agent, fake, upgrade):
    cid, _ = ask(agent, fake, upgrade)
    reseed()
    fake.script(text("Your session ended; please verify again."))
    turn = agent.send(cid, "yes")
    assert turn.of("tool_result")[0]["result"] == {
        "changed": False, "reason": "session_expired", "customer_replies": ["yes"]}
    assert query("SELECT backend_session FROM conversations WHERE id = %s", (cid,))[0]["backend_session"] is None
    assert plan_changes(upgrade) == []


@pytest.mark.plan_change
def test_unverified_account_tool_clears_the_session(agent, fake, upgrade):
    fake.script(verify(upgrade), text("Verified."))
    cid = agent.create()["id"]
    agent.send(cid, opening(upgrade))
    reseed()
    fake.script(tool("get_account"), text("Please verify again."))
    turn = agent.send(cid, "What plan am I on?")
    assert turn.of("tool_result")[0]["ok"] is False
    assert turn.of("tool_result")[0]["result"]["error"] == "unverified"
    assert query("SELECT backend_session FROM conversations WHERE id = %s", (cid,))[0]["backend_session"] is None


@pytest.mark.plan_change
def test_steps_record_the_whole_confirmation(agent, fake, upgrade):
    cid, _ = ask(agent, fake, upgrade)
    agent.send(cid, "not sure")
    fake.script(text("Done."))
    agent.send(cid, "ok")
    steps = change_plan_row(cid)["steps"]
    assert [s["i"] for s in steps] == list(range(len(steps)))
    assert [s["step"] for s in steps] == ["confirmation_issued", "asked", "reply", "asked", "reply", "plan_change"]
    assert steps[0]["plan_id"] == "fibre-500" and steps[0]["expires_at"]
    assert steps[1]["template"] == "plan_confirmation" and steps[3]["template"] == "plan_confirmation_retry"
    assert steps[2]["match"] == "unrecognised" and steps[4]["match"] == "yes"
    assert steps[5]["status"] == 200
    assert "confirmation_token" not in json.dumps(steps)


@pytest.mark.plan_change
def test_get_returns_the_full_record(agent, fake, upgrade):
    cid, _ = ask(agent, fake, upgrade)
    fake.script(text("Done."))
    agent.send(cid, "yes")
    rec = agent.get(cid)
    assert set(rec) == {"id", "runtime", "status", "scenario", "run_id", "config_hash", "config", "messages",
                        "tool_calls", "model_calls", "cost_usd", "handoff"}
    assert rec["runtime"] == "langgraph" and rec["scenario"] == "plan-upgrade" and rec["run_id"] is None
    assert rec["config_hash"].startswith("sha256:") and rec["config"]["runtime"] == "langgraph"
    assert [m["seq"] for m in rec["messages"]] == list(range(1, len(rec["messages"]) + 1))
    assert [(m["role"], m["kind"]) for m in rec["messages"]] == [
        ("customer", None), ("assistant", "confirmation"), ("customer", None), ("assistant", "reply")]
    assert [t["name"] for t in rec["tool_calls"]] == ["verify_customer", "change_plan"]
    for t in rec["tool_calls"]:
        assert {"seq", "name", "arguments", "result", "ok", "latency_ms", "tokens", "steps"} <= set(t)
        assert t["ok"] is True and t["tokens"] is None and t["latency_ms"] >= 0
    assert len(rec["model_calls"]) == 3
    assert rec["model_calls"][0]["usage"]["input_tokens"] == 100
    assert rec["handoff"] is None
    assert httpx.get(agent.http.base_url.join("/conversations/00000000-0000-0000-0000-000000000000")).status_code == 404
