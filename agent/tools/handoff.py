"""transfer_to_human: records the handoff and closes the conversation."""

from __future__ import annotations

from agent.tools import SessionStore, ToolResult


def transfer_to_human(store: SessionStore, cid: str, reason: str = "", summary: str = "") -> ToolResult:
    if not reason.strip() or not summary.strip():
        return ToolResult(False, {"error": "bad_arguments", "message": "a handoff needs a reason and a summary"})
    store.add_handoff(cid, reason, summary)
    store.set_status(cid, "handed_off")
    return ToolResult(True, {"transferred": True})
