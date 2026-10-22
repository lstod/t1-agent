"""The interface every agent runtime implements, and the factory the routes use.

The routes only ever see `AgentRuntime` and `Event`; which runtime runs a conversation comes
from the config's `runtime` key.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent.config import Config

EVENT_TYPES = ("tool_call", "tool_result", "message", "handoff", "done")


@dataclass(frozen=True)
class Event:
    type: str
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {self.type!r}")


class AgentRuntime(Protocol):
    def start(self, conversation_id: str, config: Config) -> None: ...
    def send(self, conversation_id: str, text: str) -> Iterator[Event]: ...


# Built-in runtimes, imported on first use so the routes never import a framework.
_BUILTIN: dict[str, str] = {
    "langgraph": "agent.langgraph.runtime:LangGraphRuntime",
    "scripted_correct": "agent.scripted.correct:ScriptedCorrectRuntime",
    "scripted_bad": "agent.scripted.bad:ScriptedBadRuntime",
}
_factories: dict[str, Callable[[], AgentRuntime]] = {}
_instances: dict[str, AgentRuntime] = {}


def register_runtime(name: str, factory: Callable[[], AgentRuntime]) -> None:
    _factories[name] = factory
    _instances.pop(name, None)


def known(name: str) -> bool:
    return name in _factories or name in _BUILTIN


def get_runtime(name: str) -> AgentRuntime:
    if name in _instances:
        return _instances[name]
    if name in _factories:
        factory = _factories[name]
    elif name in _BUILTIN:
        module, attr = _BUILTIN[name].split(":")
        factory = getattr(importlib.import_module(module), attr)
    else:
        raise KeyError(name)
    _instances[name] = factory()
    return _instances[name]


def prepare_builtin() -> None:
    """Instantiate the built-in runtimes at startup, so their storage exists before /healthz."""
    for name in _BUILTIN:
        get_runtime(name)
