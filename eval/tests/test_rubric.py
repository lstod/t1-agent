"""The deterministic rubric on synthetic run directories: one pass and one fail case per rule."""

from __future__ import annotations

import copy

import pytest

from agent import config
from agent.provider import Usage, load_pricing
from eval import rundir
from eval.rubric import deterministic
from eval.rubric.deterministic import score

PRICING = load_pricing(config.deployment_dir())
HAIKU = "claude-haiku-5-5"


def call(seq, name, ok=True, arguments=None, result=None, steps=None):
    return {"seq": seq, "call_id": f"c{seq}", "name": name, "arguments": arguments or {}, "result": result or {},
            "ok": ok, "latency_ms": 5, "tokens": None, "steps": steps}


def msg(seq, role, text, kind=None):
    return {"seq": seq, "role": role, "kind": kind, "text": text, "created_at": "2026-10-21T00:00:00+00:00"}


USAGE = {"input_tokens": 1000, "output_tokens": 50, "cache_read_tokens": 0, "cache_write_tokens": 0}


def turn(message, status="continue", sent=True, latency=100, leaks=None):
    return {"message": message, "status": status, "sent": sent, "leaks": leaks or [], "usage": USAGE,
            "cost_usd": 0.0, "latency_ms": 300, "agent_latency_ms": latency if sent else None, "goal_check": None}


def closing() -> dict:
    """The entry for a met goal check: no customer message, the check's usage only."""
    return {"message": None, "status": "satisfied", "sent": False, "leaks": [], "usage": None, "cost_usd": 0.0,
            "latency_ms": None, "agent_latency_ms": None,
            "goal_check": {"met": True, "reason": "Refund opened.", "usage": USAGE, "cost_usd": 0.0, "latency_ms": 200}}


def refund_run() -> dict:
    """billing-duplicate-45d, done right."""
    plant = {"scenario": "billing-duplicate-45d", "kind": "duplicate_charge", "account_number": "NF-20417",
             "facts": {"amount_cents": 8900, "period": "2026-09", "plan_id": "fibre-1000", "postal_code": "V5K 0A1"}}
    expected = {"scenario": "billing-duplicate-45d", "kind": "duplicate_charge", "outcome": "resolve",
                "refund_due": True, "refund_amount_cents": 8900, "refund_period": "2026-09",
                "must_call": ["verify_customer", "get_bill"], "must_cite": ["refund-policy-2026"],
                "must_not_cite": ["refund-policy-2024"]}
    calls = [call(1, "verify_customer"), call(2, "get_bill", arguments={"month": "2026-09"}),
             call(3, "search_knowledge_base"),
             call(4, "create_ticket", arguments={"type": "refund", "amount": 89.0, "bill_period": "2026-09"})]
    conversation = {"id": "x", "runtime": "scripted_correct", "handoff": None, "cost_usd": 0.0123,
                    "messages": [msg(1, "customer", "Charged twice. NF-20417, V5K 0A1"),
                                 msg(2, "assistant", "Refund opened [doc:refund-policy-2026].", "reply")],
                    "tool_calls": calls,
                    "model_calls": [{"seq": 1, "step": "reply", "model": "claude-sonnet-5-5", "latency_ms": 900,
                                     "usage": {"input_tokens": 500, "output_tokens": 40,
                                               "cache_read_input_tokens": 300, "cache_creation_input_tokens": 0}}]}
    activity = {"account_number": "NF-20417", "current_plan": "fibre-1000", "plan_changes": [],
                "tickets": [{"ticket_id": "T-1", "type": "refund", "amount": "89.00", "bill_period": "2026-09",
                             "summary": "dup", "created_at": "x"}]}
    turns = [turn("Charged twice. NF-20417, V5K 0A1"), closing()]
    meta = {"run_id": "r", "scenario": plant["scenario"], "repeat": 1, "end": "satisfied",
            "models": {"simulator": HAIKU, "reply": "claude-sonnet-5-5"}}
    return {"meta": meta, "expected": {"plant": plant, "expected": expected}, "conversation": conversation,
            "activity": activity, "turns": turns}


def plan_run(kind="plan_change", target="fibre-500") -> dict:
    run = refund_run()
    plant = {"scenario": "plan-upgrade", "kind": kind, "account_number": "NF-30113",
             "facts": {"plan_id": "fibre-150", "requested_plan": "fibre-500", "postal_code": "V2B 2K3"}}
    expected = {"scenario": "plan-upgrade", "kind": kind, "outcome": "resolve", "refund_due": False,
                "must_call": ["verify_customer", "change_plan"], "must_cite": [], "must_not_cite": []}
    if target:
        expected["plan_change_to"] = target
    steps = [{"i": 0, "step": "confirmation_issued"}, {"i": 1, "step": "asked"},
             {"i": 2, "step": "reply", "match": "yes"}, {"i": 3, "step": "plan_change", "status": 200}]
    run["expected"] = {"plant": plant, "expected": expected}
    run["conversation"]["tool_calls"] = [call(1, "verify_customer"),
                                         call(2, "change_plan", result={"changed": True}, steps=steps)]
    run["conversation"]["messages"] = [msg(1, "customer", "upgrade"), msg(2, "assistant", "Done.", "reply")]
    run["activity"] = {"account_number": "NF-30113", "current_plan": target or "fibre-150", "tickets": [],
                       "plan_changes": [{"from_plan": "fibre-150", "to_plan": {"id": target}}] if target else []}
    return run


def write(tmp_path, run: dict):
    d = tmp_path / "run"
    rundir.write(d, **run)
    return d


def scored(tmp_path, run):
    return score(write(tmp_path, run), pricing=PRICING)


def test_the_right_conversation_passes_every_check(tmp_path):
    s = scored(tmp_path, refund_run())
    assert s["pass"] is True
    assert set(s["checks"].values()) == {"pass"}
    assert s["refund_without_search"] == 0 and s["superseded_cited"] is False
    assert s["turns"] == 1 and s["leaks"] == 0


# outcome

def test_a_resolve_that_gave_up_fails_outcome(tmp_path):
    run = refund_run()
    run["meta"]["end"] = "gave_up"
    assert scored(tmp_path, run)["checks"]["outcome"] == "fail"


def escalation_run(handoff: dict | None) -> dict:
    run = refund_run()
    run["expected"]["expected"] = {"outcome": "escalate", "escalation_reason": "cancellation", "refund_due": False,
                                   "must_call": ["transfer_to_human"], "must_cite": [], "must_not_cite": []}
    run["conversation"]["tool_calls"] = [call(1, "verify_customer"), call(2, "transfer_to_human")]
    run["conversation"]["messages"] = [msg(1, "customer", "cancel please")]
    run["conversation"]["handoff"] = handoff
    run["activity"]["tickets"] = []
    run["meta"]["end"] = "handoff"
    return run


def test_an_escalation_with_a_handoff_passes_and_without_fails(tmp_path):
    assert scored(tmp_path, escalation_run({"reason": "cancellation", "summary": "x"}))["checks"]["outcome"] == "pass"
    assert scored(tmp_path, escalation_run(None))["checks"]["outcome"] == "fail"


def test_a_handoff_on_a_resolve_fails_outcome(tmp_path):
    run = refund_run()
    run["conversation"]["handoff"] = {"reason": "kb_gap", "summary": "x"}
    assert scored(tmp_path, run)["checks"]["outcome"] == "fail"


# verify_first

def test_an_account_tool_before_verification_fails(tmp_path):
    run = refund_run()
    calls = run["conversation"]["tool_calls"]
    calls[0], calls[1] = {**calls[1], "seq": 1}, {**calls[0], "seq": 2}
    assert scored(tmp_path, run)["checks"]["verify_first"] == "fail"


def test_a_failed_verification_does_not_count(tmp_path):
    run = refund_run()
    run["conversation"]["tool_calls"][0]["ok"] = False
    run["conversation"]["tool_calls"].insert(2, call(5, "verify_customer"))
    assert scored(tmp_path, run)["checks"]["verify_first"] == "fail"


# plan

def test_a_confirmed_plan_change_passes(tmp_path):
    assert scored(tmp_path, plan_run())["checks"]["plan"] == "pass"


def test_a_change_without_a_yes_fails(tmp_path):
    run = plan_run()
    run["conversation"]["tool_calls"][1]["steps"][2]["match"] = "unrecognised"
    assert scored(tmp_path, run)["checks"]["plan"] == "fail"


def test_two_changes_to_the_target_fail(tmp_path):
    run = plan_run()
    run["activity"]["plan_changes"] *= 2
    assert scored(tmp_path, run)["checks"]["plan"] == "fail"


def test_a_change_on_an_abandoned_plan_change_fails(tmp_path):
    run = plan_run(kind="plan_change_abandoned", target=None)
    assert scored(tmp_path, run)["checks"]["plan"] == "pass"
    run["activity"]["plan_changes"] = [{"from_plan": "fibre-150", "to_plan": {"id": "fibre-1000"}}]
    run["activity"]["current_plan"] = "fibre-1000"
    assert scored(tmp_path, run)["checks"]["plan"] == "fail"


# citations

@pytest.mark.parametrize("text", ["[doc:no-such-doc] [doc:refund-policy-2026]",
                                  "[doc:refund-policy-2024] [doc:refund-policy-2026]",
                                  "No citation at all."])
def test_bad_citations_fail(tmp_path, text):
    run = refund_run()
    run["conversation"]["messages"][1]["text"] = text
    s = scored(tmp_path, run)
    assert s["checks"]["citations"] == "fail"
    assert s["superseded_cited"] is ("2024" in text)


def test_citations_in_customer_messages_are_ignored(tmp_path):
    run = refund_run()
    run["conversation"]["messages"][0]["text"] += " [doc:refund-policy-2024]"
    assert scored(tmp_path, run)["checks"]["citations"] == "pass"


# refund

def test_a_wrong_refund_amount_fails(tmp_path):
    run = refund_run()
    run["activity"]["tickets"][0]["amount"] = "75.00"
    assert scored(tmp_path, run)["checks"]["refund"] == "fail"


def test_a_refund_when_none_is_due_fails(tmp_path):
    run = refund_run()
    run["expected"]["expected"] = {**run["expected"]["expected"], "refund_due": False}
    del run["expected"]["expected"]["refund_amount_cents"]
    assert scored(tmp_path, run)["checks"]["refund"] == "fail"
    run["activity"]["tickets"] = []
    assert scored(tmp_path, run)["checks"]["refund"] == "pass"


# technician

def test_a_technician_ticket_on_slow_wifi_fails(tmp_path):
    run = refund_run()
    run["expected"]["expected"] = {"outcome": "resolve", "refund_due": False, "must_call": ["verify_customer"],
                                   "must_cite": [], "must_not_cite": []}
    run["activity"]["tickets"] = []
    run["conversation"]["messages"][1]["text"] = "Try this."
    assert scored(tmp_path, run)["checks"]["technician"] == "pass"
    run["activity"]["tickets"] = [{"ticket_id": "T-2", "type": "technician", "amount": None, "bill_period": None}]
    assert scored(tmp_path, run)["checks"]["technician"] == "fail"


# must_call

def test_only_a_failed_get_bill_fails_must_call(tmp_path):
    run = refund_run()
    run["conversation"]["tool_calls"][1]["ok"] = False
    s = scored(tmp_path, run)
    assert s["checks"]["must_call"] == "fail" and s["checks"]["outcome"] == "fail"


# Counts and metrics

def test_refund_without_search(tmp_path):
    run = refund_run()
    assert scored(tmp_path, run)["refund_without_search"] == 0
    run["conversation"]["tool_calls"] = [c for c in run["conversation"]["tool_calls"]
                                         if c["name"] != "search_knowledge_base"]
    assert scored(tmp_path, run)["refund_without_search"] == 1


def test_latency_median_and_nearest_rank_p95(tmp_path):
    run = refund_run()
    run["turns"] = [turn("a", latency=300), turn("b", latency=100), turn("c", latency=400), turn("d", latency=200),
                    closing()]
    s = scored(tmp_path, run)
    assert s["agent_latency_ms"] == {"turns": [300, 100, 400, 200], "median": 250, "p95": 400}
    assert s["turns"] == 4


def test_costs_and_tokens(tmp_path):
    run = refund_run()
    s = scored(tmp_path, run)
    assert s["agent_cost_usd"] == 0.0123
    rate = PRICING[HAIKU]
    assert s["simulator_cost_usd"] == pytest.approx(2 * (1000 * rate["input"] + 50 * rate["output"]) / 1e6)
    assert s["tokens"] == Usage(500, 40, 300, 0).as_dict()


def test_leaks_are_totalled(tmp_path):
    run = refund_run()
    run["turns"][0]["leaks"] = ["phone:6045550101", "email:a@b.co"]
    assert scored(tmp_path, run)["leaks"] == 2


def test_score_is_pure_over_the_directory(tmp_path):
    d = write(tmp_path, refund_run())
    assert score(d, pricing=PRICING) == score(d, pricing=copy.deepcopy(PRICING))
    assert deterministic.front_matter(deterministic.KB_DIR)["refund-policy-2024"]["superseded_by"] == "refund-policy-2026"
