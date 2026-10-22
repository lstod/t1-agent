"""The simulated customer: one forced `customer_turn` call per message, through the shared provider.

Its model and prompts come from the deployment (models.simulator and prompts.simulator*), so they
are part of the config hash a run is filed under. A rule check flags any account number, postal
code, phone number or email in its message that it wasn't given.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from agent import prompts
from agent.config import Config
from agent.provider import APIError, Usage, load_pricing, provider_for
from agent.tools import schemas
from eval.scenario import RenderedScenario

STATUSES = ("continue", "satisfied", "gave_up")
NO_MESSAGES = "(no messages yet)"


class SimulatorError(Exception):
    pass


@dataclass
class CustomerTurn:
    message: str
    status: str
    usage: Usage
    raw_usage: dict
    latency_ms: int
    leaks: list[str] = field(default_factory=list)


# The leak rule

def _account(s: str) -> str:
    return "NF-" + re.sub(r"\D", "", s)


LEAK_PATTERNS = (
    ("account_number", re.compile(r"NF-?\d{5}", re.I), _account),
    ("postal_code", re.compile(r"[A-Z]\d[A-Z] ?\d[A-Z]\d", re.I), lambda s: s.upper().replace(" ", "")),
    ("phone", re.compile(r"(\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}"), lambda s: re.sub(r"\D", "", s)),
    ("email", re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", re.I), str.lower),
)


def candidates(text: str) -> list[tuple[str, str]]:
    """(kind, normalised value) for every match of the four patterns."""
    return [(kind, norm(m.group(0))) for kind, pattern, norm in LEAK_PATTERNS for m in pattern.finditer(text)]


def leaks(message: str, knows: dict[str, str]) -> list[str]:
    given = {c for value in knows.values() for c in candidates(value)}
    out = []
    for kind, value in candidates(message):
        flag = f"{kind}:{value}"
        if (kind, value) not in given and flag not in out:
            out.append(flag)
    return out


# The request

def transcript_text(transcript: list[dict]) -> str:
    if not transcript:
        return NO_MESSAGES
    return "\n".join(f"{'You' if m['role'] == 'customer' else 'Assistant'}: {m['text']}" for m in transcript)


def system_text(cfg: Config, scenario: RenderedScenario) -> str:
    return prompts.render(cfg.prompt("simulator").rstrip("\n"),
                          {"persona": scenario.persona, "goal": scenario.goal, "knows": scenario.knows_text()})


def input_text(cfg: Config, transcript: list[dict]) -> str:
    return prompts.render(cfg.prompt("simulator_input").rstrip("\n"), {"transcript": transcript_text(transcript)})


def next_turn(cfg: Config, scenario: RenderedScenario, transcript: list[dict]) -> CustomerTurn:
    model = cfg["models"]["simulator"]
    [tool] = schemas.load(cfg, "simulator_tool")
    start = time.monotonic()
    try:
        reply = provider_for(cfg).converse(
            model=model["id"], max_tokens=model["max_tokens"],
            system=[{"type": "text", "text": system_text(cfg, scenario)}],
            messages=[{"role": "user", "content": input_text(cfg, transcript)}],
            tools=[tool], force_tool=tool["name"])
    except APIError as e:
        raise SimulatorError(f"simulator: {type(e).__name__}: {e}") from e
    latency = int((time.monotonic() - start) * 1000)
    call = next((u for u in reply.tool_uses if u.name == tool["name"]), None)
    if call is None:
        raise SimulatorError(f"simulator: no {tool['name']} call in the reply")
    message, status = call.input.get("message"), call.input.get("status")
    if not isinstance(message, str) or not message.strip():
        raise SimulatorError("simulator: empty message")
    if status not in STATUSES:
        raise SimulatorError(f"simulator: status {status!r} is not one of {', '.join(STATUSES)}")
    return CustomerTurn(message=message.strip(), status=status, usage=reply.usage, raw_usage=reply.raw_usage,
                        latency_ms=latency, leaks=leaks(message, scenario.knows))


def cost(cfg: Config, usage: Usage) -> float:
    return usage.cost(cfg["models"]["simulator"]["id"], load_pricing(cfg.base))
