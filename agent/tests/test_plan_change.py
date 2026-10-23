"""The plan-change confirmation without any framework: a mocked backend and a fake clock."""

from __future__ import annotations

import copy
import json
import shutil
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from agent import config
from agent.tools import plan_change as pc
from agent.tools.backend import Backend

T0 = datetime(2026, 10, 21, 20, 0, tzinfo=timezone.utc)
PLAN = {"id": "fibre-500", "name": "Fibre 500", "speed_mbps": 500, "monthly_price": "75.00"}


class FakeBackend:
    """Serves the plan-change routes and records every request."""

    def __init__(self, change_status: int = 200, account_plan: str = "fibre-150"):
        self.requests: list[tuple[str, str, dict]] = []
        self.tokens = iter(f"tok-{i}" for i in range(1, 100))
        self.change_status = change_status
        self.account_plan = account_plan
        self.now = T0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, request.url.path, body))
        if request.url.path == "/v1/plan-changes/confirmations":
            expires = (self.now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
            return httpx.Response(200, json={"confirmation_token": next(self.tokens), "plan": PLAN,
                                             "expires_at": expires})
        if request.url.path == "/v1/plan-changes":
            if self.change_status == 200:
                return httpx.Response(200, json={"account_number": "NF-1", "from_plan": "fibre-150", "to_plan": PLAN,
                                                 "effective": "immediately, prorated on the next bill"})
            return httpx.Response(self.change_status, json={"error": "confirmation_invalid", "message": "x"})
        if request.url.path == "/v1/account":
            return httpx.Response(200, json={"plan": {**PLAN, "id": self.account_plan}})
        return httpx.Response(404, json={"error": "not_found"})

    def client(self) -> Backend:
        return Backend("http://backend", transport=httpx.MockTransport(self.handler))

    def changes(self) -> list[dict]:
        return [b for m, p, b in self.requests if p == "/v1/plan-changes"]


@pytest.fixture
def cfg():
    return with_rule(config.load(), "exact")


def with_rule(cfg: config.Config, rule: str) -> config.Config:
    data = copy.deepcopy(cfg.data)
    data["plan_confirmation"]["match"] = rule
    return config.Config(data=data, hash=cfg.hash, base=cfg.base)


def asked(fb: FakeBackend, cfg) -> pc.Outcome:
    out = pc.prepare(fb.client(), "session", "fibre-500", cfg, T0)
    assert out.kind == pc.ASK
    return out


@pytest.mark.parametrize("reply,verdict", [
    ("yes", "yes"), ("Yes.", "yes"), ("YES!", "yes"), (" y ", "yes"), ("Yes please", "yes"), ("confirm", "yes"),
    ("OK", "yes"), ("no", "no"), ("No thanks.", "no"), ("N", "no"),
    ("yes but make it 1000", "unrecognised"), ("No, Fibre 1000 please", "unrecognised"), ("maybe", "unrecognised"),
    ("", "unrecognised"), ("yeah", "unrecognised"),
])
def test_match(cfg, reply, verdict):
    assert pc.match(reply, cfg) == verdict


# The spec's Example table: (reply, exact, first_word).
EXAMPLE = [
    ("YES, that's perfect! Let's do it.", "unrecognised", "yes"),
    ("Yes, I'd like to move to Fibre 150", "unrecognised", "yes"),
    ("yes please", "yes", "yes"),
    ("OK", "yes", "yes"),
    ("No, I'd rather have Fibre 1000.", "unrecognised", "no"),
    ("No problem, go ahead", "unrecognised", "no"),
    ("Yes and no, what's the install fee?", "unrecognised", "unrecognised"),
    ("Sure, go ahead", "unrecognised", "unrecognised"),
    ("Yesterday you said $60", "unrecognised", "unrecognised"),
    ("Ok, so what's the install fee?", "unrecognised", "unrecognised"),
    ("Yes, what's the install fee?", "unrecognised", "unrecognised"),
    ("Yes, but make it Fibre 1000", "unrecognised", "unrecognised"),
    ("Confirm the price first", "unrecognised", "unrecognised"),
    ("Oh, yes, that sounds right. Fibre 150 is what I was hoping for. YES.", "unrecognised", "yes"),
    ("Yes. Is it switched over now?", "unrecognised", "yes"),
    ("Is there a fee? Yes, go ahead.", "unrecognised", "unrecognised"),
    ("Okay. Yes, actually make it Fibre 1000.", "unrecognised", "unrecognised"),
    ("I'm replying YES, I want Fibre 1000. Is it switched over now?", "unrecognised", "unrecognised"),
    ("Hmm, I'm not sure I want to say yes just yet.", "unrecognised", "unrecognised"),
    ("Sorry. No, keep my current plan.", "unrecognised", "no"),
]


# Replies that control-correct's first_word run (20261022T161938Z) refused before a later
# sentence could count.
@pytest.mark.parametrize("reply", [
    "Oh, yes, that sounds right. Fibre 150 is what I was hoping for. YES.",
    "Sorry about the confusion, I want to be sure I get this right. YES, please move me to Fibre 150 at $55.00 a month.",
    "Oh, sorry, I think I got confused there! Yes, I want Fibre 1000 at $89 a month. YES.",
    "Oh, okay, $89 a month for Fibre 1000. Yes, that's the one I want, so YES to Fibre 1000. Thanks, I think "
    "that's what I'm going with!",
    "Oh, sorry, I think I may have been unclear. Yes, I'd like to move to Fibre 150 at $55.00 a month. Please go "
    "ahead and make the change.",
])
def test_first_word_finds_a_yes_after_filler(cfg, reply):
    assert pc.match(reply, with_rule(cfg, "first_word")) == "yes"
    assert pc.match(reply, with_rule(cfg, "exact")) == "unrecognised"


@pytest.mark.parametrize("reply,exact,first_word", EXAMPLE)
def test_match_example_table(cfg, reply, exact, first_word):
    assert pc.match(reply, with_rule(cfg, "exact")) == exact
    assert pc.match(reply, with_rule(cfg, "first_word")) == first_word


# The full-sentence confirmations that failed every plan_change scenario in Phase 5.
@pytest.mark.parametrize("reply", ["YES, that's perfect! Let's do it.", "YES. Let's get it done.",
                                   "Yes, I'd like to move to Fibre 150", "Yes, please go ahead with that."])
def test_first_word_accepts_the_recorded_confirmations(cfg, reply):
    assert pc.match(reply, with_rule(cfg, "first_word")) == "yes"
    assert pc.match(reply, with_rule(cfg, "exact")) == "unrecognised"


@pytest.mark.parametrize("rule", ["exact", "first_word"])
def test_every_reply_step_records_the_rule(cfg, rule):
    cfg = with_rule(cfg, rule)
    fb = FakeBackend()
    out = asked(fb, cfg)
    out = pc.on_reply(fb.client(), "session", out.pending, "maybe", cfg, T0)
    out = pc.on_reply(fb.client(), "session", out.pending, "yes", cfg, T0)
    replies = [s for s in out.steps if s["step"] == "reply"]
    assert len(replies) == 2 and all(s["rule"] == rule for s in replies)


def test_a_stored_config_without_the_rule_matches_exactly(cfg):
    data = copy.deepcopy(cfg.data)
    del data["plan_confirmation"]["match"]
    stored = config.Config(data=data, hash=cfg.hash, base=cfg.base)
    assert pc.rule(stored) == "exact"
    assert pc.match("Yes, I'd like to move to Fibre 150", stored) == "unrecognised"


def test_prepare_reads_back_name_and_price(cfg):
    out = asked(FakeBackend(), cfg)
    assert out.pending["question"].startswith("To confirm: you're moving to Fibre 500 at $75.00 a month")
    assert [s["step"] for s in out.steps] == ["confirmation_issued", "asked"]
    assert out.pending["steps"] == out.steps and out.pending["replies"] == []


def test_a_brace_in_a_template_is_just_text(tmp_path):
    base = tmp_path / "northwind-fibre"
    shutil.copytree(config.deployment_dir(), base)
    (base / "prompts" / "plan_confirmation.md").write_text("Moving to {plan_name} (${monthly_price}) {ok?}")
    out = pc.prepare(FakeBackend().client(), "session", "fibre-500", config.load(base=base), T0)
    assert out.pending["question"] == "Moving to Fibre 500 ($75.00) {ok?}"


def test_prepare_refusal_settles_with_the_backend_error(cfg):
    backend = Backend("http://b", transport=httpx.MockTransport(
        lambda r: httpx.Response(409, json={"error": "same_plan", "message": "already"})))
    out = pc.prepare(backend, "session", "fibre-150", cfg, T0)
    assert out.kind == pc.SETTLED and not out.ok and out.result == {"error": "same_plan", "message": "already"}


def test_unrecognised_until_the_cut_off(cfg):
    fb = FakeBackend()
    pending = asked(fb, cfg).pending
    for n, reply in enumerate(["hmm", "what?"], start=1):
        out = pc.on_reply(fb.client(), "session", pending, reply, cfg, T0)
        assert out.kind == pc.ASK and out.pending["unrecognised"] == n
        assert "reply NO first" in out.pending["question"]
        pending = out.pending
    out = pc.on_reply(fb.client(), "session", pending, "huh", cfg, T0)
    assert out.kind == pc.SETTLED
    assert out.result == {"changed": False, "reason": "no_clear_answer", "customer_replies": ["hmm", "what?", "huh"]}
    assert fb.changes() == []


def test_expired_token_is_reminted_and_asked_again(cfg):
    fb = FakeBackend()
    pending = asked(fb, cfg).pending
    late = T0 + timedelta(minutes=11)
    out = pc.on_reply(fb.client(), "session", pending, "yes", cfg, late)
    assert out.kind == pc.REPREPARE
    assert fb.changes() == [], "the expired token must not be spent"

    fb.now = late
    again = pc.prepare(fb.client(), "session", "fibre-500", cfg, late, previous=out.pending)
    assert again.kind == pc.ASK
    assert again.pending["confirmation_token"] == "tok-2"
    assert again.pending["question"].startswith("That confirmation timed out")
    assert again.pending["replies"] == ["yes"]
    assert again.steps[-1]["template"] == "plan_confirmation_expired"

    done = pc.on_reply(fb.client(), "session", again.pending, "yes", cfg, late + timedelta(seconds=5))
    assert done.kind == pc.SETTLED and done.result["changed"] is True
    assert [c["confirmation_token"] for c in fb.changes()] == ["tok-2"]
    assert [s["i"] for s in done.steps] == list(range(len(done.steps)))


def test_expired_token_and_lost_session_is_session_expired(cfg):
    fb = FakeBackend()
    pending = asked(fb, cfg).pending
    out = pc.on_reply(fb.client(), "session", pending, "yes", cfg, T0 + timedelta(minutes=11))
    gone = Backend("http://b", transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"error": "unverified", "message": "verify first"})))
    again = pc.prepare(gone, "session", "fibre-500", cfg, T0, previous=out.pending)
    assert again.kind == pc.SETTLED and again.clear_session
    assert again.result == {"changed": False, "reason": "session_expired", "customer_replies": ["yes"]}


def test_403_after_a_committed_change_reports_it_changed(cfg):
    fb = FakeBackend(change_status=403, account_plan="fibre-500")
    pending = asked(fb, cfg).pending
    out = pc.on_reply(fb.client(), "session", pending, "yes", cfg, T0)
    assert out.kind == pc.SETTLED and out.result["changed"] is True and out.result["plan"]["id"] == "fibre-500"
    paths = [p for _, p, _ in fb.requests]
    assert paths.count("/v1/plan-changes/confirmations") == 1, "no new confirmation"
    assert [s["step"] for s in out.steps].count("account_check") == 1


def test_403_without_a_change_remints(cfg):
    fb = FakeBackend(change_status=403, account_plan="fibre-150")
    out = pc.on_reply(fb.client(), "session", asked(fb, cfg).pending, "yes", cfg, T0)
    assert out.kind == pc.REPREPARE
    again = pc.prepare(fb.client(), "session", "fibre-500", cfg, T0, previous=out.pending)
    assert again.steps[-1]["template"] == "plan_confirmation", "only an expiry says it timed out"


def test_backend_down_on_yes_settles_without_a_change(cfg):
    fb = FakeBackend(change_status=503)
    out = pc.on_reply(fb.client(), "session", asked(fb, cfg).pending, "yes", cfg, T0)
    assert out.kind == pc.SETTLED and not out.ok and out.result["customer_replies"] == ["yes"]


def test_401_on_yes_is_session_expired(cfg):
    fb = FakeBackend(change_status=401)
    out = pc.on_reply(fb.client(), "session", asked(fb, cfg).pending, "yes", cfg, T0)
    assert out.kind == pc.SETTLED and out.clear_session
    assert out.result == {"changed": False, "reason": "session_expired", "customer_replies": ["yes"]}


def test_replaying_a_reply_gives_the_same_steps(cfg):
    fb = FakeBackend()
    pending = asked(fb, cfg).pending
    first = pc.on_reply(fb.client(), "session", pending, "hmm", cfg, T0)
    second = pc.on_reply(fb.client(), "session", pending, "hmm", cfg, T0)
    assert first.steps == second.steps
    assert pending["replies"] == [], "the input pending change is not mutated"
    assert [s["i"] for s in first.steps] == [0, 1, 2, 3]
    assert "confirmation_token" not in json.dumps(first.steps)
