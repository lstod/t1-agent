"""What both scripted runtimes share: per-conversation state in memory, tool-call logging with
`scripted-<n>` ids, message writes, and reply texts from replies.yaml.

Events match the LangGraph runtime's, so the routes and the harness can't tell them apart.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from agent import db, prompts
from agent.config import Config
from agent.runtime import Event
from agent.tools import ToolResult

REPLIES = Path(__file__).parent / "replies.yaml"


@lru_cache(maxsize=1)
def replies() -> dict[str, Any]:
    return yaml.safe_load(REPLIES.read_text())


def reply(key: str, **values: Any) -> str:
    return prompts.render(replies()[key].strip(), values)


class ScriptedRuntime:
    def __init__(self) -> None:
        self.store = db.store()
        self.state: dict[str, dict[str, Any]] = {}

    def start(self, conversation_id: str, config: Config) -> None:
        self.state[conversation_id] = {"tools": 0}

    def _state(self, cid: str) -> dict[str, Any]:
        return self.state.setdefault(cid, {"tools": 0})

    def say(self, cid: str, text: str, kind: str = "reply") -> Event:
        self.store.add_message(cid, "assistant", text, kind)
        return Event("message", {"role": "assistant", "kind": kind, "text": text})

    def begin_tool(self, cid: str, name: str, arguments: dict) -> tuple[str, Event]:
        state = self._state(cid)
        state["tools"] += 1
        call_id = f"scripted-{state['tools']}"
        self.store.upsert_tool_call(cid, call_id, name, arguments)
        return call_id, Event("tool_call", {"id": call_id, "name": name, "arguments": arguments})

    def end_tool(self, cid: str, call_id: str, name: str, res: ToolResult,
                 steps: list[dict] | None = None) -> Event:
        self.store.finish_tool_call(cid, call_id, result=res.result, ok=res.ok, latency_ms=res.latency_ms,
                                    steps=steps)
        return Event("tool_result", {"id": call_id, "name": name, "ok": res.ok, "result": res.result})

    def tool(self, cid: str, name: str, arguments: dict, run: Callable[[], ToolResult],
             out: list[Event]) -> ToolResult:
        """Log a call, run it and log the result. The two events are appended to `out`."""
        call_id, started = self.begin_tool(cid, name, arguments)
        out.append(started)
        res = run()
        out.append(self.end_tool(cid, call_id, name, res))
        return res

    def done(self, cid: str, status: str | None = None) -> Event:
        if status is not None:
            self.store.set_status(cid, status)
        return Event("done", {"status": status or self.store.conversation(cid)["status"]})

    def send(self, conversation_id: str, text: str) -> Iterator[Event]:
        raise NotImplementedError
