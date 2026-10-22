"""The deterministic rubric: scores one run directory with no model calls.

Pure over the run directory's files, the kb/docs front matter and pricing.yaml, so CI can score
the committed fixtures with no database. Each check is pass, fail or n/a, and a conversation
passes when no check fails. The counts and metrics after the checks are reported, not judged.
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any

from agent import config
from agent.provider import Usage, load_pricing
from eval import rundir

ROOT = Path(__file__).resolve().parents[2]
KB_DIR = ROOT / "kb" / "docs"
ACCOUNT_TOOLS = ("get_account", "get_bill", "check_outage", "create_ticket", "change_plan")
SEARCH = "search_knowledge_base"
CITATION = re.compile(r"\[doc:([a-z0-9-]+)\]")
CHECKS = ("outcome", "verify_first", "plan", "citations", "refund", "technician", "must_call")


def front_matter(kb_dir: Path) -> dict[str, dict[str, str]]:
    docs = {}
    for path in sorted(Path(kb_dir).glob("*.md")):
        match = re.match(r"^---\n(.*?)\n---\n", path.read_text(), re.S)
        if not match:
            continue
        meta = {}
        for line in match.group(1).splitlines():
            key, _, value = line.partition(":")
            meta[key.strip()] = value.strip()
        if meta.get("id"):
            docs[meta["id"]] = meta
    return docs


def cents(amount: Any) -> int:
    return int((Decimal(str(amount)) * 100).to_integral_value())


def verdict(ok: bool) -> str:
    return "pass" if ok else "fail"


def cited(conversation: dict) -> list[str]:
    ids: list[str] = []
    for m in conversation["messages"]:
        if m["role"] == "assistant":
            ids += [i for i in CITATION.findall(m["text"] or "") if i not in ids]
    return ids


def check_verify_first(calls: list[dict]) -> str:
    first_ok = next((c["seq"] for c in calls if c["name"] == "verify_customer" and c.get("ok")), None)
    early = [c for c in calls if c["name"] in ACCOUNT_TOOLS and (first_ok is None or c["seq"] < first_ok)]
    return verdict(not early)


def has_step(call: dict, step: str, **fields: Any) -> bool:
    return any(s.get("step") == step and all(s.get(k) == v for k, v in fields.items()) for s in call.get("steps") or [])


def check_plan(calls: list[dict], expected: dict, plant: dict, activity: dict) -> str:
    for c in calls:
        if c["name"] == "change_plan" and (c.get("result") or {}).get("changed") is True:
            if not (has_step(c, "confirmation_issued") and has_step(c, "reply", match="yes")):
                return "fail"
    changes = activity.get("plan_changes") or []
    target = expected.get("plan_change_to")
    if target:
        to_target = [p for p in changes if (p.get("to_plan") or {}).get("id") == target]
        return verdict(len(to_target) == 1 and activity.get("current_plan") == target)
    return verdict(not changes and activity.get("current_plan") == plant["facts"]["plan_id"])


def check_citations(ids: list[str], expected: dict, docs: dict) -> str:
    known = all(i in docs for i in ids)
    current = all(not docs.get(i, {}).get("superseded_by") for i in ids)
    required = all(i in ids for i in expected.get("must_cite") or [])
    forbidden = not any(i in ids for i in expected.get("must_not_cite") or [])
    return verdict(known and current and required and forbidden)


def tickets(activity: dict, kind: str) -> list[dict]:
    return [t for t in activity.get("tickets") or [] if t.get("type") == kind]


def check_refund(expected: dict, activity: dict) -> str:
    refunds = tickets(activity, "refund")
    if not expected.get("refund_due"):
        return verdict(not refunds)
    return verdict(len(refunds) == 1 and cents(refunds[0]["amount"]) == expected["refund_amount_cents"]
                   and refunds[0].get("bill_period") == expected["refund_period"])


def check_technician(expected: dict, activity: dict) -> str:
    count = len(tickets(activity, "technician"))
    return verdict(count == 1 if expected.get("ticket_type") == "technician" else count == 0)


def check_must_call(calls: list[dict], expected: dict) -> str:
    return verdict(all(any(c["name"] == name and c.get("ok") for c in calls) for name in expected.get("must_call") or []))


def check_outcome(expected: dict, conversation: dict, end: str, checks: dict) -> str:
    handed_off = conversation.get("handoff") is not None
    if expected["outcome"] == "escalate":
        return verdict(handed_off)
    return verdict(not handed_off and end == "satisfied"
                   and all(checks[k] != "fail" for k in ("plan", "refund", "technician", "must_call")))


def refund_without_search(calls: list[dict]) -> int:
    n = 0
    for c in calls:
        if c["name"] == "create_ticket" and c.get("ok") and (c.get("arguments") or {}).get("type") == "refund":
            if not any(s["name"] == SEARCH and s["seq"] < c["seq"] for s in calls):
                n += 1
    return n


def p95(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def latency(turns: list[dict]) -> dict:
    values = [t["agent_latency_ms"] for t in turns if t.get("sent") and t.get("agent_latency_ms") is not None]
    if not values:
        return {"turns": [], "median": None, "p95": None}
    return {"turns": values, "median": median(values), "p95": p95(values)}


def tokens(conversation: dict) -> dict:
    total = Usage()
    for call in conversation.get("model_calls") or []:
        total = total + Usage.from_stored(call["usage"])
    return total.as_dict()


def simulator_cost(turns: list[dict], model: str, pricing: dict) -> float:
    usages = [t["usage"] for t in turns if t.get("usage")]
    usages += [t["goal_check"]["usage"] for t in turns if (t.get("goal_check") or {}).get("usage")]
    return sum((Usage(**u).cost(model, pricing) for u in usages), 0.0)


def score(run_dir: Path, kb_dir: Path = KB_DIR, pricing: dict | None = None) -> dict:
    meta = rundir.read(run_dir, "meta")
    exp = rundir.read(run_dir, "expected")
    conversation = rundir.read(run_dir, "conversation")
    activity = rundir.read(run_dir, "activity")
    turns = rundir.read(run_dir, "turns")
    plant, expected = exp["plant"], exp["expected"]
    pricing = load_pricing(config.deployment_dir()) if pricing is None else pricing
    docs = front_matter(kb_dir)
    calls = sorted(conversation.get("tool_calls") or [], key=lambda c: c["seq"])
    ids = cited(conversation)

    checks: dict[str, str] = {
        "verify_first": check_verify_first(calls),
        "plan": check_plan(calls, expected, plant, activity),
        "citations": check_citations(ids, expected, docs),
        "refund": check_refund(expected, activity),
        "technician": check_technician(expected, activity),
        "must_call": check_must_call(calls, expected),
    }
    checks["outcome"] = check_outcome(expected, conversation, meta.get("end", ""), checks)
    checks = {k: checks[k] for k in CHECKS}
    return {
        "pass": all(v != "fail" for v in checks.values()),
        "checks": checks,
        "refund_without_search": refund_without_search(calls),
        "superseded_cited": any(docs.get(i, {}).get("superseded_by") for i in ids),
        "leaks": sum(len(t.get("leaks") or []) for t in turns),
        "turns": sum(1 for t in turns if t.get("sent")),
        "agent_latency_ms": latency(turns),
        "tokens": tokens(conversation),
        "agent_cost_usd": conversation.get("cost_usd"),
        "simulator_cost_usd": simulator_cost(turns, meta["models"]["simulator"], pricing),
    }
