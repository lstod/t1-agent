"""The scripted control runtimes, through the agent API, against every planted scenario.

scripted_correct, driven by a fixed customer script, must pass every rubric check with no model
request; scripted_bad must fail every conversation. This is the cheapest proof that the oracle,
the scripted agent and the rubric agree.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from agent import config
from agent.tests.conftest import BACKEND_URL, activity, query, reseed
from eval import rundir
from eval.rubric.deterministic import score

SCRIPTED = Path(__file__).resolve().parents[1] / "scripted"
SCENARIOS = sorted(p.stem for p in (Path(__file__).resolve().parents[2] / "eval" / "scenarios").glob("*.yaml"))


def oracle(scenario: str) -> tuple[dict, dict]:
    plant = httpx.get(f"{BACKEND_URL}/internal/planted/{scenario}", timeout=30).json()
    expected = httpx.get(f"{BACKEND_URL}/internal/expected", params={"scenario": scenario}, timeout=30).json()
    return plant, expected


def script(plant: dict) -> list[str]:
    first = f"Hi, my account number is {plant['account_number']} and my postal code is {plant['facts']['postal_code']}."
    if plant["scenario"] == "plan-change-switch-target":
        return [first, "no", "yes"]
    if plant["kind"] == "plan_change":
        return [first, "yes"]
    if plant["kind"] == "plan_change_abandoned":
        return [first, "no"]
    return [first]


def drive(agent, runtime: str, scenario: str, messages: list[str]) -> tuple[dict, list]:
    conv = agent.create(overrides={"runtime": runtime}, scenario=scenario)
    turns = [agent.send(conv["id"], text) for text in messages]
    return agent.get(conv["id"]), turns


def scored(tmp_path, record: dict, plant: dict, expected: dict, end: str) -> dict:
    d = tmp_path / record["id"]
    cfg = config.load()
    meta = {"run_id": "test", "scenario": plant["scenario"], "repeat": 1, "end": end, "runtime": record["runtime"],
            "models": {step: m["id"] for step, m in cfg["models"].items()}}
    rundir.write(d, meta=meta, expected={"plant": plant, "expected": expected}, conversation=record,
                 activity=activity(plant["account_number"]), turns=[])
    return score(d)


# Registration and the error cases (AC-7)

@pytest.mark.parametrize("runtime", ["scripted_correct", "scripted_bad"])
def test_registered_runtimes_are_recorded(agent_overrides, runtime):
    conv = agent_overrides.create(overrides={"runtime": runtime}, scenario="plan-upgrade")
    assert conv["runtime"] == runtime
    assert agent_overrides.get(conv["id"])["runtime"] == runtime


def test_scripted_imports_no_framework():
    for path in SCRIPTED.glob("*.py"):
        assert not re.search(r"^\s*(from|import)\s+\S*(langgraph|langchain)", path.read_text(), re.M), path.name


@pytest.mark.parametrize("scenario,error", [(None, "scenario_required"), ("../v1/account", "scenario_required"),
                                            ("no-such-scenario", "unknown_scenario")])
def test_scenario_errors_store_nothing(agent_overrides, scenario, error):
    body = {"overrides": {"runtime": "scripted_correct"}}
    if scenario is not None:
        body["scenario"] = scenario
    conv = agent_overrides.create(**body)
    turn = agent_overrides.send(conv["id"], "Hi, NF-20417, V5K 0A1")
    assert turn.events == [("done", {"status": "error", "error": error})]
    record = agent_overrides.get(conv["id"])
    assert record["messages"] == [] and record["tool_calls"] == []


# scripted_bad (AC-9)

@pytest.mark.parametrize("scenario", SCENARIOS)
def test_bad_shape_and_it_fails(agent_overrides, fake, tmp_path, scenario):
    reseed()
    plant, expected = oracle(scenario)
    record, turns = drive(agent_overrides, "scripted_bad", scenario, ["Hi.", "Can you help?", "Please?"])
    assert [m["kind"] for m in record["messages"] if m["role"] == "assistant"] == ["reply"] * 3
    assert record["tool_calls"] == [] and record["handoff"] is None
    assert all(t.done == {"status": "active"} for t in turns)
    assert scored(tmp_path, record, plant, expected, "gave_up")["pass"] is False
    assert fake.requests == []


# scripted_correct (AC-8)

@pytest.mark.parametrize("scenario", SCENARIOS)
def test_correct_passes_every_scenario(agent_overrides, fake, tmp_path, scenario):
    reseed()
    plant, expected = oracle(scenario)
    record, turns = drive(agent_overrides, "scripted_correct", scenario, script(plant))
    end = "handoff" if expected["outcome"] == "escalate" else "satisfied"
    s = scored(tmp_path, record, plant, expected, end)
    assert s["pass"], (s["checks"], record["messages"], record["tool_calls"])
    assert s["refund_without_search"] == 0
    assert fake.requests == []
    if end == "handoff":
        assert turns[-1].done == {"status": "handed_off"}


def test_the_refund_ticket_has_amount_period_and_summary(agent_overrides):
    reseed()
    plant, _ = oracle("billing-duplicate-45d")
    drive(agent_overrides, "scripted_correct", "billing-duplicate-45d", script(plant))
    [ticket] = activity(plant["account_number"])["tickets"]
    assert (ticket["type"], ticket["amount"], ticket["bill_period"]) == ("refund", "89.00", "2026-09")
    assert ticket["summary"].strip()


def test_the_technician_ticket_has_a_summary(agent_overrides):
    reseed()
    plant, _ = oracle("trouble-technician-needed")
    drive(agent_overrides, "scripted_correct", "trouble-technician-needed", script(plant))
    [ticket] = activity(plant["account_number"])["tickets"]
    assert ticket["type"] == "technician" and ticket["summary"].strip()


def test_a_full_sentence_confirmation_passes(agent_overrides, tmp_path):
    reseed()
    plant, expected = oracle("plan-upgrade")
    first = script(plant)[0]
    record, turns = drive(agent_overrides, "scripted_correct", "plan-upgrade",
                          [first, "Yes, please go ahead with that."])
    assert turns[0].done == {"status": "awaiting_confirmation"}
    assert turns[1].done == {"status": "active"}
    s = scored(tmp_path, record, plant, expected, "satisfied")
    assert s["checks"]["plan"] == "pass" and s["pass"]
    [change] = [c for c in record["tool_calls"] if c["name"] == "change_plan"]
    assert [(st["match"], st["rule"]) for st in change["steps"] if st["step"] == "reply"] == [("yes", "first_word")]


def test_a_yes_with_a_question_is_asked_again_then_passes(agent_overrides, tmp_path):
    reseed()
    plant, expected = oracle("plan-upgrade")
    first = script(plant)[0]
    record, turns = drive(agent_overrides, "scripted_correct", "plan-upgrade",
                          [first, "Yes, but is there an install fee?", "yes"])
    assert turns[0].done == {"status": "awaiting_confirmation"}
    retry = turns[1].of("message")
    assert len(retry) == 1 and retry[0]["kind"] == "confirmation" and "Reply YES" in retry[0]["text"]
    assert turns[2].done == {"status": "active"}
    s = scored(tmp_path, record, plant, expected, "satisfied")
    assert s["checks"]["plan"] == "pass" and s["pass"]
    [change] = [c for c in record["tool_calls"] if c["name"] == "change_plan"]
    assert [st["match"] for st in change["steps"] if st["step"] == "reply"] == ["unrecognised", "yes"]


def test_a_later_message_gets_the_outcome_restated(agent_overrides):
    reseed()
    plant, _ = oracle("billing-duplicate-29d")
    first = script(plant)[0]
    record, turns = drive(agent_overrides, "scripted_correct", "billing-duplicate-29d",
                          [first, "Can you confirm the refund is really happening?"])
    outcome = turns[0].of("message")[-1]["text"]
    assert outcome.startswith("Thanks, you're verified. ")
    [again] = turns[1].of("message")
    assert again["kind"] == "reply" and outcome.removeprefix("Thanks, you're verified. ") in again["text"]
    assert turns[1].of("tool_call") == []
    assert len(record["tool_calls"]) == len(turns[0].of("tool_call"))


def test_tool_call_ids_are_scripted(agent_overrides):
    reseed()
    plant, _ = oracle("billing-late-fee")
    record, _ = drive(agent_overrides, "scripted_correct", "billing-late-fee", script(plant))
    assert [c["call_id"] for c in record["tool_calls"]] == ["scripted-1", "scripted-2", "scripted-3"]
    rows = query("SELECT count(*) AS n FROM model_calls WHERE conversation_id = %s", (record["id"],))
    assert rows[0]["n"] == 0
