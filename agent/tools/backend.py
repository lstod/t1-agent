"""Thin client for the Northwind backend, and the account tools built on it.

The session token from verify_customer is stored on the conversation row and sent as a
bearer token on every other call. It never appears in a tool result.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from agent.tools import SessionStore, ToolResult


class Backend:
    def __init__(self, base_url: str | None = None, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            base_url=base_url or os.environ.get("BACKEND_URL", "http://backend:8080"),
            transport=transport,
            timeout=30,
        )

    def call(self, method: str, path: str, *, token: str | None = None, json: dict | None = None,
             params: dict | None = None) -> tuple[int, Any, int]:
        """Returns (status, body, latency_ms)."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        start = time.monotonic()
        try:
            resp = self.client.request(method, path, headers=headers, json=json, params=params)
        except httpx.HTTPError as e:
            latency = int((time.monotonic() - start) * 1000)
            return 503, {"error": "backend_unavailable", "message": type(e).__name__}, latency
        latency = int((time.monotonic() - start) * 1000)
        try:
            body = resp.json()
        except ValueError:
            body = {"error": "bad_response", "message": resp.text[:200]}
        return resp.status_code, body, latency


@dataclass
class ToolContext:
    conversation_id: str
    store: SessionStore
    backend: Backend

    def token(self) -> str | None:
        return self.store.backend_session(self.conversation_id)


def backend_error(body: Any) -> dict:
    if isinstance(body, dict):
        return {"error": body.get("error", "error"), "message": body.get("message", "")}
    return {"error": "error", "message": str(body)[:200]}


def account_call(ctx: ToolContext, method: str, path: str, *, json: dict | None = None,
                 params: dict | None = None) -> ToolResult:
    status, body, latency = ctx.backend.call(method, path, token=ctx.token(), json=json, params=params)
    if status == 401:
        ctx.store.clear_backend_session(ctx.conversation_id)
    if status >= 300:
        return ToolResult(False, backend_error(body), latency)
    return ToolResult(True, body, latency)


def verify_customer(ctx: ToolContext, account_number: str = "", postal_code: str = "") -> ToolResult:
    status, body, latency = ctx.backend.call(
        "POST", "/v1/sessions", json={"account_number": account_number, "postal_code": postal_code})
    if status != 200:
        return ToolResult(False, backend_error(body), latency)
    ctx.store.set_backend_session(ctx.conversation_id, body["session_token"])
    return ToolResult(True, {"verified": True, "account_number": body["account_number"]}, latency)


def get_account(ctx: ToolContext) -> ToolResult:
    return account_call(ctx, "GET", "/v1/account")


MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def get_bill(ctx: ToolContext, month: str = "") -> ToolResult:
    # The month goes into the URL path, so anything else (a "../internal/..." included) stops here.
    if not isinstance(month, str) or not MONTH.fullmatch(month):
        return ToolResult(False, {"error": "bad_month", "message": "month must be YYYY-MM"})
    return account_call(ctx, "GET", f"/v1/bills/{month}")


def check_outage(ctx: ToolContext, area: str | None = None) -> ToolResult:
    return account_call(ctx, "GET", "/v1/outages", params={"area": area} if area else None)


def create_ticket(ctx: ToolContext, type: str = "", summary: str = "", amount: float | None = None,
                  bill_period: str | None = None) -> ToolResult:
    payload: dict[str, Any] = {"type": type, "summary": summary}
    if amount is not None:
        payload["amount"] = amount
    if bill_period:
        payload["bill_period"] = bill_period
    return account_call(ctx, "POST", "/v1/tickets", json=payload)


BACKEND_TOOLS = {
    "verify_customer": verify_customer,
    "get_account": get_account,
    "get_bill": get_bill,
    "check_outage": check_outage,
    "create_ticket": create_ticket,
}


def run(ctx: ToolContext, name: str, arguments: dict) -> ToolResult:
    fn = BACKEND_TOOLS.get(name)
    if fn is None:
        return ToolResult(False, {"error": "unknown_tool", "message": name})
    try:
        return fn(ctx, **arguments)
    except TypeError as e:
        return ToolResult(False, {"error": "bad_arguments", "message": str(e)})
