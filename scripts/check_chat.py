"""Gate: the chat page's proxy (chat/nginx.conf) forwards exactly the routes the page calls.

    docker compose --profile chat up -d --wait chat
    docker compose run --rm checks python scripts/check_chat.py

Checks that the page is served, that the allowlisted backend and agent routes pass through
untouched, and that every other path or method is refused by the proxy itself, marked with
X-Chat-Proxy: deny, so an upstream's own 404 or 405 can't pass for a refusal. It reseeds and
creates one conversation but sends no message, so it makes no model call. Standard library
only, so it runs in a bare python image. Exits non-zero after printing every failed check.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
import uuid

BASE = os.environ.get("CHAT_URL", "http://chat").rstrip("/")
BACKEND = os.environ.get("BACKEND_URL", "http://backend:8080").rstrip("/")
DENY = "X-Chat-Proxy"

NOT_PROXIED = [
    ("GET", "/internal/expected?scenario=plan-upgrade"),
    ("GET", "/internal/accounts/NF-30113/activity"),
    ("GET", "/internal/fingerprint"),
    ("GET", "/internal/planted/plan-upgrade"),
    ("GET", "/v1/account"),
    ("GET", "/healthz"),
    ("GET", "/nginx.conf"),
    ("GET", "/index.html"),
]
WRONG_METHOD = [
    ("GET", "/internal/reseed"),
    ("GET", "/conversations"),
    ("POST", "/internal/planted"),
]

failures: list[str] = []


def call(base: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers), err.read()
    except (urllib.error.URLError, TimeoutError) as err:
        print(f"  could not reach {base}{path}: {err}")
        return 0, {}, b""


def as_json(raw: bytes) -> object:
    try:
        return json.loads(raw or b"{}")
    except json.JSONDecodeError:
        return None


def denied(headers: dict[str, str]) -> bool:
    return any(k.lower() == DENY.lower() and v == "deny" for k, v in headers.items())


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f"  ({detail})" if not ok and detail else ""))
    if not ok:
        failures.append(name)


def forwarded(name: str, method: str, path: str, want: int, body: dict | None = None) -> object:
    status, headers, raw = call(BASE, method, path, body)
    check(f"{name}: {method} {path} -> {want}", status == want, status)
    check(f"{name}: not marked {DENY}", not denied(headers))
    return as_json(raw)


def main() -> int:
    print(f"chat proxy at {BASE}")

    status, headers, raw = call(BASE, "GET", "/")
    check("page: GET / -> 200", status == 200, status)
    check("page: is chat/index.html", b"const HANDLED_EVENTS" in raw)
    check(f"page: not marked {DENY}", not denied(headers))

    planted = forwarded("backend", "GET", "/internal/planted", 200)
    _, _, direct = call(BACKEND, "GET", "/internal/planted")
    check("backend: planted matches the backend's own answer", planted == as_json(direct))
    reseed = forwarded("backend", "POST", "/internal/reseed", 200)
    check("backend: reseed returns a fingerprint", isinstance(reseed, dict) and bool(reseed.get("fingerprint")), reseed)

    conv = forwarded("agent", "POST", "/conversations", 201, {"scenario": "plan-upgrade"})
    cid = conv.get("id") if isinstance(conv, dict) else None
    check("agent: new conversation has an id", bool(cid), conv)
    if cid:
        record = forwarded("agent", "GET", f"/conversations/{cid}", 200)
        check("agent: record is that conversation", isinstance(record, dict) and record.get("id") == cid)
    unknown = forwarded("agent", "POST", f"/conversations/{uuid.uuid4()}/messages", 404, {"text": "hi"})
    check("agent: unknown conversation is the agent's own 404",
          isinstance(unknown, dict) and unknown.get("error") == "unknown_conversation", unknown)

    for want, routes in ((404, NOT_PROXIED), (405, WRONG_METHOD)):
        for method, path in routes:
            status, headers, _ = call(BASE, method, path)
            check(f"refused: {method} {path} -> {want}", status == want, status)
            check(f"refused: {method} {path} marked {DENY}", denied(headers))

    if failures:
        print(f"\n{len(failures)} check(s) failed")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
