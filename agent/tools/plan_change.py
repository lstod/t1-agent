"""The plan-change confirmation both runtimes share.

1. prepare(): ask the backend for a confirmation token. Its response carries the plan name and
   price, which the question reads back. Errors go straight back to the model.
2. The runtime puts the question to the customer and waits for the next message.
3. on_reply(): match that message against the configured yes and no replies, by the rule in
   plan_confirmation.match. No model is involved. Yes spends the token; no changes nothing;
   anything else asks again, until max_unrecognised replies in a row count as a no.

Every function here is pure apart from backend calls: it takes the pending change and returns
a new one, with the audit steps carried inside it. A runtime that replays a step gets the same
steps back, so writing them out never duplicates an entry.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent import prompts
from agent.config import Config
from agent.tools.backend import Backend, backend_error

ASK, SETTLED, REPREPARE = "ask", "settled", "reprepare"


@dataclass
class Outcome:
    kind: str
    pending: dict[str, Any] | None
    steps: list[dict] = field(default_factory=list)
    result: dict[str, Any] | None = None
    ok: bool = True
    clear_session: bool = False
    latency_ms: int = 0


def parse_time(value: str) -> datetime:
    """Parse the backend's RFC 3339 times, which can carry nanoseconds."""
    value = value.replace("Z", "+00:00")
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    return datetime.fromisoformat(value)


def add_step(steps: list[dict], now: datetime, step: str, **fields: Any) -> list[dict]:
    return [*steps, {"i": len(steps), "step": step, "at": now.isoformat(), **fields}]


WORD = re.compile(r"[a-z0-9']+")


def normalise(text: str) -> str:
    return text.strip().lower().rstrip(".!").strip()


def words(text: str) -> list[str]:
    return WORD.findall(text.lower())


def rule(cfg: Config) -> str:
    # Conversations stored before the setting existed matched exactly.
    return cfg["plan_confirmation"].get("match", "exact")


def _leads(reply: list[str], entry: list[str]) -> bool:
    return bool(entry) and reply[:len(entry)] == entry


def _appears(reply: list[str], entry: list[str]) -> bool:
    n = len(entry)
    return bool(entry) and any(reply[i:i + n] == entry for i in range(len(reply) - n + 1))


SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _first_led(text: str, yes: list[list[str]], no: list[list[str]]) -> tuple[str, int] | None:
    """The answer of the first sentence a listed reply leads, and where that sentence ends."""
    start = 0
    for sentence in SENTENCE_END.split(text):
        start = text.index(sentence, start)
        said = words(sentence)
        if any(_leads(said, e) for e in yes):
            return "yes", start + len(sentence)
        if any(_leads(said, e) for e in no):
            return "no", start + len(sentence)
        start += len(sentence)
    return None


def match(text: str, cfg: Config) -> str:
    """exact: the whole reply must be a listed reply. first_word: a listed reply may also lead
    any sentence, and the first such sentence decides. A yes is refused when a question mark
    comes before the end of its sentence, or a hedge word appears anywhere; entries in
    whole_reply_only never lead; and a reply holding both a yes and a no is refused."""
    settings = cfg["plan_confirmation"]
    accept = settings["accept"]
    reply = normalise(text)
    if reply in {normalise(r) for r in accept["yes"]}:
        return "yes"
    if reply in {normalise(r) for r in accept["no"]}:
        return "no"
    if rule(cfg) != "first_word":
        return "unrecognised"

    said = words(text)
    yes = [words(r) for r in accept["yes"]]
    no = [words(r) for r in accept["no"]]
    if any(_appears(said, e) for e in yes) and any(_appears(said, e) for e in no):
        return "unrecognised"
    whole_only = {normalise(r) for r in settings["whole_reply_only"]}
    leading_yes = [words(r) for r in accept["yes"] if normalise(r) not in whole_only]
    led = _first_led(text, leading_yes, no)
    if led is None:
        return "unrecognised"
    answer, end = led
    if answer == "yes":
        hedges = {h.strip().lower() for h in settings["hedges"]}
        return "unrecognised" if "?" in text[:end] or hedges & set(said) else "yes"
    return "no"


def render(cfg: Config, template: str, pending: dict) -> str:
    values = {"plan_name": pending["plan_name"], "monthly_price": pending["monthly_price"]}
    return prompts.render(cfg.prompt(template).strip(), values)


def prepare(backend: Backend, token: str | None, plan_id: str, cfg: Config, now: datetime,
            previous: dict | None = None) -> Outcome:
    """Issue a confirmation token and build the question. `previous` is the pending change
    being re-minted after its token expired; its replies and steps carry over."""
    status, body, latency = backend.call(
        "POST", "/v1/plan-changes/confirmations", token=token, json={"plan_id": plan_id})
    steps = list(previous["steps"]) if previous else []
    replies = list(previous["replies"]) if previous else []
    if status != 200:
        result = backend_error(body)
        if previous and status == 401:
            # The customer already said yes; report it the way a 401 on the change itself is.
            result = {"changed": False, "reason": "session_expired"}
        if previous:
            result["customer_replies"] = replies
        steps = add_step(steps, now, "confirmation_refused", plan_id=plan_id, status=status)
        return Outcome(SETTLED, None, steps, result, ok=False, clear_session=status == 401, latency_ms=latency)

    plan = body["plan"]
    pending = {
        "plan_id": plan["id"],
        "plan_name": plan["name"],
        "monthly_price": plan["monthly_price"],
        "confirmation_token": body["confirmation_token"],
        "expires_at": body["expires_at"],
        "unrecognised": 0,
        "replies": replies,
    }
    template = "plan_confirmation_expired" if previous and previous.get("reprepare_reason") == "expired" \
        else "plan_confirmation"
    pending["question"] = render(cfg, template, pending)
    steps = add_step(steps, now, "confirmation_issued", plan_id=plan["id"], expires_at=body["expires_at"])
    steps = add_step(steps, now, "asked", text=pending["question"], template=template)
    pending["steps"] = steps
    return Outcome(ASK, pending, steps, latency_ms=latency)


def settled(steps: list[dict], result: dict, *, ok: bool = True, clear_session: bool = False,
            latency_ms: int = 0) -> Outcome:
    return Outcome(SETTLED, None, steps, result, ok=ok, clear_session=clear_session, latency_ms=latency_ms)


def on_reply(backend: Backend, token: str | None, pending: dict, text: str, cfg: Config,
             now: datetime) -> Outcome:
    p = copy.deepcopy(pending)
    p["replies"].append(text)
    replies = p["replies"]
    verdict = match(text, cfg)
    steps = add_step(p["steps"], now, "reply", text=text, match=verdict, rule=rule(cfg))

    if verdict == "no":
        return settled(steps, {"changed": False, "reason": "customer_declined", "customer_replies": replies})

    if verdict == "unrecognised":
        p["unrecognised"] += 1
        if p["unrecognised"] >= cfg["plan_confirmation"]["max_unrecognised"]:
            return settled(steps, {"changed": False, "reason": "no_clear_answer", "customer_replies": replies})
        p["question"] = render(cfg, "plan_confirmation_retry", p)
        p["steps"] = add_step(steps, now, "asked", text=p["question"], template="plan_confirmation_retry")
        return Outcome(ASK, p, p["steps"])

    if now >= parse_time(p["expires_at"]):
        p["steps"] = add_step(steps, now, "token_expired", expires_at=p["expires_at"])
        p["reprepare_reason"] = "expired"
        return Outcome(REPREPARE, p, p["steps"])

    status, body, latency = backend.call(
        "POST", "/v1/plan-changes", token=token,
        json={"plan_id": p["plan_id"], "confirmation_token": p["confirmation_token"]})
    steps = add_step(steps, now, "plan_change", status=status)
    if status == 200:
        return settled(steps, {"changed": True, "plan": body["to_plan"], "effective": body["effective"],
                               "customer_replies": replies}, latency_ms=latency)
    if status == 401:
        return settled(steps, {"changed": False, "reason": "session_expired", "customer_replies": replies},
                       clear_session=True, latency_ms=latency)
    if status == 403:
        # The backend gives one 403 for a used, expired or mismatched token. If the plan is
        # already the target, an earlier attempt went through before a crash.
        a_status, account, a_latency = backend.call("GET", "/v1/account", token=token)
        latency += a_latency
        if a_status == 401:
            return settled(steps, {"changed": False, "reason": "session_expired", "customer_replies": replies},
                           clear_session=True, latency_ms=latency)
        current = account.get("plan", {}).get("id") if a_status == 200 else None
        steps = add_step(steps, now, "account_check", plan_id=current)
        if current == p["plan_id"]:
            return settled(steps, {"changed": True, "plan": account["plan"], "customer_replies": replies},
                           latency_ms=latency)
        p["steps"] = steps
        p["reprepare_reason"] = "token_refused"
        return Outcome(REPREPARE, p, steps, latency_ms=latency)
    return settled(steps, {**backend_error(body), "customer_replies": replies}, ok=False, latency_ms=latency)
