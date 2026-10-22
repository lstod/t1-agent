"""Shared tools against a mocked backend: routes, token handling, handoffs."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from agent import config
from agent.tools import backend as tools
from agent.tools import handoff, schemas
from agent.tools.backend import Backend, ToolContext

TOKEN = "s" * 48


class FakeStore:
    def __init__(self, token: str | None = None):
        self.token = token
        self.handoffs: list[tuple] = []
        self.status = "active"

    def backend_session(self, cid):
        return self.token

    def set_backend_session(self, cid, token):
        self.token = token

    def clear_backend_session(self, cid):
        self.token = None

    def add_handoff(self, cid, reason, summary):
        self.handoffs.append((reason, summary))

    def set_status(self, cid, status):
        self.status = status


def mock(handler):
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return Backend("http://backend", transport=httpx.MockTransport(wrapped)), seen


def test_tool_names_come_from_tools_yaml():
    assert schemas.names(config.load()) == ["verify_customer", "get_account", "get_bill", "check_outage",
                                            "create_ticket", "search_knowledge_base", "change_plan",
                                            "transfer_to_human"]
    tools_ = schemas.anthropic_tools(config.load())
    assert tools_[-1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in t for t in tools_[:-1])


# tools.yaml on main before Phase 4, keyed by tool name, as canonical JSON.
PHASE_3_TOOLS_SHA256 = "9c72fdb375006565d0e7aebccb30689804f18c13d73be93afb561732f05f6f30"
PHASE_3_TRANSFER = {
    "reason": {"type": "string", "description": "Why a human is needed"},
    "summary": {"type": "string",
                "description": "What a human agent needs to know, including whether the customer is verified"},
}


def test_only_the_handoff_descriptions_changed_in_phase_4():
    tools_ = {t["name"]: t for t in schemas.load(config.load())}
    props = tools_["transfer_to_human"]["input_schema"]["properties"]
    assert props["reason"]["description"] == \
        "Why a human is needed. When an escalation rule applies, its reason word exactly as written."
    assert props["summary"]["description"] == "The handoff summary described in your instructions."
    restored = json.loads(json.dumps(tools_))
    restored["transfer_to_human"]["input_schema"]["properties"] = PHASE_3_TRANSFER
    assert set(props) == set(PHASE_3_TRANSFER)
    assert restored["transfer_to_human"]["input_schema"]["required"] == ["reason", "summary"]
    assert hashlib.sha256(json.dumps(restored, sort_keys=True).encode()).hexdigest() == PHASE_3_TOOLS_SHA256


def test_verify_stores_the_token_and_returns_none_of_it():
    backend, seen = mock(lambda r: httpx.Response(200, json={"session_token": TOKEN, "account_number": "NF-20417"}))
    store = FakeStore()
    res = tools.run(ToolContext("c1", store, backend), "verify_customer",
                    {"account_number": "nf20417", "postal_code": "v5k0a1"})
    assert res.ok and res.result == {"verified": True, "account_number": "NF-20417"}
    assert TOKEN not in json.dumps(res.result)
    assert store.token == TOKEN
    assert (seen[0].method, seen[0].url.path) == ("POST", "/v1/sessions")
    assert "authorization" not in seen[0].headers


def test_failed_verification_stores_nothing():
    backend, _ = mock(lambda r: httpx.Response(401, json={"error": "verification_failed", "message": "no"}))
    store = FakeStore()
    res = tools.run(ToolContext("c1", store, backend), "verify_customer", {"account_number": "x", "postal_code": "y"})
    assert not res.ok and res.result["error"] == "verification_failed"
    assert store.token is None


@pytest.mark.parametrize("name,args,method,path,query,body", [
    ("get_account", {}, "GET", "/v1/account", {}, None),
    ("get_bill", {"month": "2026-09"}, "GET", "/v1/bills/2026-09", {}, None),
    ("check_outage", {}, "GET", "/v1/outages", {}, None),
    ("check_outage", {"area": "NORTH-VAN"}, "GET", "/v1/outages", {"area": "NORTH-VAN"}, None),
    ("create_ticket", {"type": "refund", "summary": "dup", "amount": 89.0, "bill_period": "2026-09"},
     "POST", "/v1/tickets", {}, {"type": "refund", "summary": "dup", "amount": 89.0, "bill_period": "2026-09"}),
])
def test_account_tools_call_their_routes_with_the_session(name, args, method, path, query, body):
    backend, seen = mock(lambda r: httpx.Response(200, json={"ok": True}))
    res = tools.run(ToolContext("c1", FakeStore(TOKEN), backend), name, args)
    assert res.ok
    req = seen[0]
    assert (req.method, req.url.path, dict(req.url.params)) == (method, path, query)
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    if body is not None:
        assert json.loads(req.content) == body


@pytest.mark.parametrize("month", ["../../internal/planted", "2026-09/../../internal/expected", "2026-13",
                                   "2026-9", "2026-09\n", "", None])
def test_get_bill_refuses_anything_but_a_month(month):
    backend, seen = mock(lambda r: httpx.Response(200, json={}))
    res = tools.run(ToolContext("c1", FakeStore(TOKEN), backend), "get_bill", {"month": month})
    assert not res.ok and res.result["error"] == "bad_month"
    assert seen == []


def test_backend_unreachable_is_a_tool_error_not_a_crash():
    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    backend = Backend("http://backend", transport=httpx.MockTransport(refuse))
    store = FakeStore(TOKEN)
    res = tools.run(ToolContext("c1", store, backend), "get_account", {})
    assert not res.ok and res.result == {"error": "backend_unavailable", "message": "ConnectError"}
    assert store.token == TOKEN


def test_unverified_clears_the_session():
    backend, _ = mock(lambda r: httpx.Response(401, json={"error": "unverified", "message": "verify first"}))
    store = FakeStore(TOKEN)
    res = tools.run(ToolContext("c1", store, backend), "get_account", {})
    assert not res.ok and res.result == {"error": "unverified", "message": "verify first"}
    assert store.token is None


def test_unknown_tool_and_bad_arguments():
    backend, seen = mock(lambda r: httpx.Response(200, json={}))
    ctx = ToolContext("c1", FakeStore(TOKEN), backend)
    assert tools.run(ctx, "drop_tables", {}).result["error"] == "unknown_tool"
    assert tools.run(ctx, "get_bill", {"month": "2026-09", "bogus": 1}).result["error"] == "bad_arguments"
    assert seen == []


def test_transfer_to_human_records_and_closes():
    store = FakeStore()
    res = handoff.transfer_to_human(store, "c1", reason="angry", summary="Verified, wants a manager.")
    assert res.ok and store.handoffs == [("angry", "Verified, wants a manager.")]
    assert store.status == "handed_off"
    assert not handoff.transfer_to_human(FakeStore(), "c1", reason="", summary="x").ok
    assert not handoff.transfer_to_human(FakeStore(), "c1", reason=None, summary="x").ok
    odd = FakeStore()
    assert handoff.transfer_to_human(odd, "c1", reason=42, summary=["x"]).ok
    assert odd.handoffs == [("42", "['x']")]
