"""transfer_to_human: records the handoff and closes the conversation."""

from __future__ import annotations

from agent.tools import SessionStore, ToolResult


def transfer_to_human(store: SessionStore, cid: str, reason: object = "", summary: object = "") -> ToolResult:
    reason, summary = str(reason or "").strip(), str(summary or "").strip()
    if not reason or not summary:
        return ToolResult(False, {"error": "bad_arguments", "message": "a handoff needs a reason and a summary"})
    store.add_handoff(cid, reason, summary)
    store.set_status(cid, "handed_off")
    return ToolResult(True, {"transferred": True})
