"""Tools shared by every runtime. Nothing in here imports an agent framework."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    result: dict[str, Any]
    latency_ms: int = 0


class SessionStore(Protocol):
    """The slice of agent.db.Store the tools use, so tests can pass a fake."""

    def backend_session(self, cid: str) -> str | None: ...
    def set_backend_session(self, cid: str, token: str) -> None: ...
    def clear_backend_session(self, cid: str) -> None: ...
    def add_handoff(self, cid: str, reason: str, summary: str) -> None: ...
    def set_status(self, cid: str, status: str) -> None: ...
