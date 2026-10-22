"""Phase 4 end to end: what reaches the model comes from the deployment's files, the provider's
one retry layer, and cost on the record. The real agent process, a scripted model."""

from __future__ import annotations

import pytest
import yaml

from agent import config, provider
from agent.tests.conftest import query
from agent.tests.fake_anthropic import error, text
from agent.tests.test_prompts import reference_system_prompt
from agent.tests.test_search_conversation import (HAIKU, LOW, REPLY_MODEL, SEARCH, by_model, grades, graders,
                                                  model_steps, rewrites, search, search_row)

OPENING = "I was charged twice for September. Can I get a refund?"
NO_BACKOFF = {"provider": {"backoff_s": 0}}


def template(cfg: config.Config, key: str) -> str:
    return (cfg.base / cfg["prompts"][key]).read_text().rstrip("\n")


# The system prompt

def test_every_reply_request_carries_the_rendered_system_prompt(agent, fake):
    fake.script(text("Hello, I'm Nora."), text("Sure."), text("Anything else?"))
    created = agent.create()
    for said in ("hi", "can you help with my bill", "thanks"):
        assert agent.send(created["id"], said).done == {"status": "active"}
    expected = reference_system_prompt(config.load())
    bodies = by_model(fake, REPLY_MODEL)
    assert len(bodies) == 3 == len(fake.requests)
    for body in bodies:
        assert body["model"] == "claude-sonnet-5-5" and "temperature" not in body
        assert [b["text"] for b in body["system"]] == [expected]
        assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert len({body["system"][0]["text"].encode() for body in bodies}) == 1
    assert created["config_hash"] == config.load().hash


@pytest.mark.parametrize("overrides,present,absent", [
    ({"persona": {"name": "Ava"}}, "You are Ava,", "Nora"),
    ({"escalation": {"after_failed_verifications": 3}}, "failed 3 times", "failed 2 times"),
])
def test_overrides_reach_the_system_prompt(agent_overrides, fake, overrides, present, absent):
    fake.script(text("Hello."))
    created = agent_overrides.create(overrides=overrides)
    assert created["config_hash"] != config.load().hash
    agent_overrides.send(created["id"], "hi")
    [request] = fake.requests
    system = request["body"]["system"][0]["text"]
    assert system == reference_system_prompt(config.load(overrides))
    assert present in system and absent not in system


def test_a_reply_temperature_is_refused_before_any_request(agent_overrides, fake):
    created = agent_overrides.create(overrides={"models": {"reply": {"temperature": 0}}})
    turn = agent_overrides.send(created["id"], "hi")
    assert turn.done == {"status": "error", "error": "ValueError"}
    assert fake.requests == []


# Search requests come from the prompt files

def passages(cid: str) -> str:
    ids = [c["id"] for c in search_row(cid)["steps"][1]["chunks"]]
    rows = {r["id"]: r for r in query(
        "SELECT c.id, d.title, c.text FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id WHERE c.id = ANY(%s)",
        (ids,))}
    return "\n\n".join(f"[{i}] {rows[cid]['title']}\n{rows[cid]['text']}" for i, cid in enumerate(ids, start=1))


def test_search_requests_are_rendered_from_the_prompt_files(agent, fake):
    fake.script(search(section="policy"), text("duplicate charge refund window"), grades(0.9, 0.2, 0.1, 0.1, 0.1),
                text("Duplicate charges are refundable [doc:refund-policy-2026]."))
    cid = agent.create()["id"]
    agent.send(cid, OPENING)
    cfg = config.load()
    [rw], [gr] = rewrites(fake), graders(fake)

    assert rw["system"] == [{"type": "text", "text": cfg.prompt("rewrite")}]
    assert rw["messages"] == [{"role": "user", "content": (
        template(cfg, "rewrite_input").replace("{conversation}", f"Customer: {OPENING}")
        .replace("{query}", "refund for duplicate charge").replace("{section}", "policy")
        .replace("{tried}", "(none)"))}]

    assert gr["system"] == [{"type": "text", "text": cfg.prompt("grader")}]
    assert gr["messages"] == [{"role": "user", "content": (
        template(cfg, "grader_input").replace("{query}", "refund for duplicate charge")
        .replace("{passages}", passages(cid)))}]
    assert gr["tools"] == yaml.safe_load(cfg.prompt("grader_tool"))
    assert gr["tool_choice"] == {"type": "tool", "name": "record_grades"}
    for body in (rw, gr):
        assert "temperature" not in body and "cache_control" not in str(body)


EXHAUSTED = (search("static ip for gaming"), text("static IP address request"), LOW,
             text("static IP availability"), LOW, text("fixed public IP"), LOW, text("I don't have that."))


def test_an_exhausted_search_returns_the_configured_message(agent, fake):
    fake.script(*EXHAUSTED)
    turn = agent.send(agent.create()["id"], "Can I get a static IP for gaming?")
    assert turn.of("tool_result")[0]["result"]["message"] == config.load()["messages"]["no_results"]


def test_an_overridden_no_results_message_reaches_the_model(agent_overrides, fake):
    fake.script(*EXHAUSTED)
    cid = agent_overrides.create(overrides={"messages": {"no_results": "nothing in the knowledge base"}})["id"]
    turn = agent_overrides.send(cid, "Can I get a static IP for gaming?")
    assert turn.of("tool_result")[0]["result"]["message"] == "nothing in the knowledge base"
    assert "nothing in the knowledge base" in str(by_model(fake, REPLY_MODEL)[-1]["messages"][-1])


# One retry layer

@pytest.mark.parametrize("failures,requests", [(error(500, times=2), 3), (error(429), 2)])
def test_retryable_errors_then_success(agent_overrides, fake, failures, requests):
    fake.script(search(), failures, text("duplicate charge refund"), grades(0.9, 0.1, 0.1, 0.1, 0.1), text("Done."))
    cid = agent_overrides.create(overrides=NO_BACKOFF)["id"]
    turn = agent_overrides.send(cid, OPENING)
    assert turn.of("tool_result")[0]["ok"] is True
    assert len(rewrites(fake)) == requests
    assert [s for s, _ in model_steps(cid)].count("rewrite") == 1


@pytest.mark.parametrize("failures,requests", [(error(500, times=3), 3), (error(400), 1)])
def test_failures_end_in_model_error(agent_overrides, fake, failures, requests):
    fake.script(search(), failures, text("I can't search right now."))
    cid = agent_overrides.create(overrides=NO_BACKOFF)["id"]
    turn = agent_overrides.send(cid, OPENING)
    [result] = turn.of("tool_result")
    assert result["name"] == SEARCH and result["ok"] is False and result["result"]["error"] == "model_error"
    assert len(rewrites(fake)) == requests
    assert turn.done == {"status": "active"}


# Cost on the record

def test_the_record_reports_cost_from_recorded_usage(agent, fake):
    fake.script(search(), text("duplicate charge refund"), grades(0.9, 0.1, 0.1, 0.1, 0.1), text("Done."))
    cid = agent.create()["id"]
    agent.send(cid, OPENING)
    rec = agent.get(cid)
    pricing = provider.load_pricing(config.deployment_dir())
    assert [c["model"] for c in rec["model_calls"]] == [REPLY_MODEL, HAIKU, HAIKU, REPLY_MODEL]
    for call in rec["model_calls"]:
        assert call["cost_usd"] == pytest.approx(provider.Usage.from_stored(call["usage"]).cost(call["model"], pricing))
    # The fake bills 100 input and 20 output tokens a call: $0.0004 per Sonnet 5.5 call, $0.00002 per Haiku 5.5.
    assert rec["model_calls"][1]["cost_usd"] == pytest.approx(0.00002)
    assert rec["cost_usd"] == pytest.approx(sum(c["cost_usd"] for c in rec["model_calls"])) == pytest.approx(0.00084)
