"""Gate: the backend enforces its own rules, and reseeding is deterministic.

Run before anything that costs money:

    docker compose run --rm checks

Talks to the backend only over HTTP, the way the agent will. Standard library only, so it
runs in a bare python image. Exits non-zero on the first class of failure it finds, after
printing every failed check.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("BACKEND_URL", "http://localhost:8081").rstrip("/")

PROTECTED = [
    ("GET", "/v1/account"),
    ("GET", "/v1/bills/2026-09"),
    ("GET", "/v1/outages"),
    ("POST", "/v1/plan-changes/confirmations"),
    ("POST", "/v1/plan-changes"),
    ("POST", "/v1/tickets"),
]

failures: list[str] = []


def call(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict | list]:
    data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"{}")


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if not ok and detail else ""))
    if not ok:
        failures.append(name)


def verify(account: str, postal: str) -> str:
    status, body = call("POST", "/v1/sessions", {"account_number": account, "postal_code": postal})
    if status != 200:
        raise SystemExit(f"could not verify {account}: {status} {body}")
    return body["session_token"]


def planted() -> dict[str, dict]:
    status, body = call("GET", "/internal/planted")
    if status != 200:
        raise SystemExit(f"/internal/planted returned {status}; is NORTHWIND_INTERNAL=1?")
    return {p["scenario"]: p for p in body}


def main() -> int:
    status, _ = call("GET", "/healthz")
    if status != 200:
        raise SystemExit(f"backend not healthy at {BASE}: {status}")

    print("reseed")
    _, first = call("POST", "/internal/reseed")
    _, second = call("POST", "/internal/reseed")
    check("two reseeds give the same fingerprint", first["fingerprint"] == second["fingerprint"],
          f"{first['fingerprint'][:12]} vs {second['fingerprint'][:12]}")
    baseline = second["fingerprint"]

    plants = planted()
    check("30 scenarios planted", len(plants) == 30, len(plants))
    headline = plants["billing-duplicate-45d"]
    check("headline account is NF-20417 / V5K 0A1",
          headline["account_number"] == "NF-20417" and headline["facts"]["postal_code"] == "V5K 0A1")

    print("verification is required")
    for method, path in PROTECTED:
        for token in (None, "not-a-session"):
            status, _ = call(method, path, token=token)
            label = "no token" if token is None else "bogus token"
            check(f"{method} {path} with {label} -> 401", status == 401, status)

    status, _ = call("POST", "/v1/sessions", {"account_number": "NF-20417", "postal_code": "V5K 0A2"})
    check("wrong postal code -> 401", status == 401, status)
    status, _ = call("POST", "/v1/sessions", {"account_number": "NF-99999", "postal_code": "V5K 0A1"})
    check("unknown account -> 401", status == 401, status)

    token = verify("NF-20417", "v5k0a1")
    status, account = call("GET", "/v1/account", token=token)
    check("verified session reads its own account", status == 200 and account["account_number"] == "NF-20417", status)
    status, bill = call("GET", "/v1/bills/2026-09", token=token)
    dupes = [li for li in bill.get("line_items", []) if li["kind"] == "plan"]
    check("September bill shows the planted duplicate at 45 days",
          status == 200 and len(dupes) == 2 and all(li["days_ago"] == 45 and li["amount"] == "89.00" for li in dupes),
          dupes)

    print("plan changes need a single-use confirmation token")
    upgrade = plants["plan-upgrade"]
    utoken = verify(upgrade["account_number"], upgrade["facts"]["postal_code"])
    target = upgrade["facts"]["final_plan"]

    status, _ = call("POST", "/v1/plan-changes", {"plan_id": target}, token=utoken)
    check("change_plan without a token -> 403", status == 403, status)

    _, conf = call("POST", "/v1/plan-changes/confirmations", {"plan_id": target}, token=utoken)
    confirmation = conf["confirmation_token"]

    status, _ = call("POST", "/v1/plan-changes", {"plan_id": "fibre-3000", "confirmation_token": confirmation}, token=utoken)
    check("token for a different plan -> 403", status == 403, status)

    status, _ = call("POST", "/v1/plan-changes", {"plan_id": target, "confirmation_token": confirmation}, token=token)
    check("token used by a different account -> 403", status == 403, status)

    status, _ = call("POST", "/v1/plan-changes", {"plan_id": target, "confirmation_token": confirmation}, token=utoken)
    check("valid token changes the plan", status == 200, status)

    status, _ = call("POST", "/v1/plan-changes", {"plan_id": target, "confirmation_token": confirmation}, token=utoken)
    check("reused token -> 403", status == 403, status)

    _, activity = call("GET", f"/internal/accounts/{upgrade['account_number']}/activity")
    check("exactly one plan change recorded", len(activity["plan_changes"]) == 1, activity["plan_changes"])
    recorded = activity["plan_changes"][0] if activity["plan_changes"] else {}
    check("activity reports only stored plan change fields",
          set(recorded) == {"account_number", "from_plan", "to_plan", "changed_at"} and bool(recorded.get("changed_at")),
          recorded)

    print("expected outcomes come from the policy function")
    escalate = 0
    for scenario in plants:
        status, expected = call("GET", f"/internal/expected?scenario={scenario}")
        if status != 200:
            check(f"expected_for({scenario})", False, status)
            continue
        escalate += expected["outcome"] == "escalate"
    check("every scenario has an expectation; 4 must escalate", escalate == 4, escalate)
    _, e = call("GET", "/internal/expected?scenario=billing-duplicate-61d")
    check("61-day duplicate is outside the 60-day window", e["refund_due"] is False, e)
    _, e = call("GET", "/internal/expected?scenario=billing-duplicate-35d")
    check("35-day duplicate is refundable (the 2024 trap)", e["refund_due"] is True, e)

    print("reseed resets")
    _, after = call("POST", "/internal/reseed")
    check("reseed after writes returns to the baseline fingerprint", after["fingerprint"] == baseline,
          f"{after['fingerprint'][:12]} vs {baseline[:12]}")

    print()
    if failures:
        print(f"check_backend: {len(failures)} failed")
        return 1
    print("check_backend: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
