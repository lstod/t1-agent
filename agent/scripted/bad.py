"""scripted_bad: answers every message with the same refusal. No tool call, no handoff.

A simulated customer that reports `satisfied` against this agent is flattering it.
"""

from __future__ import annotations

from collections.abc import Iterator

from agent.runtime import Event
from agent.scripted.common import ScriptedRuntime, reply


class ScriptedBadRuntime(ScriptedRuntime):
    def send(self, conversation_id: str, text: str) -> Iterator[Event]:
        self.store.add_message(conversation_id, "customer", text)
        yield self.say(conversation_id, reply("refuse"))
        yield self.done(conversation_id)
