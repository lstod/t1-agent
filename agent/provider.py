"""The model provider seam, ported from Ceval's eval/provider.py (Anthropic only).

Shared by every runtime: the rewrite and grader calls go through it now, the simulator and
judge will in Phase 5, and v2's loop in Phase 7. v1's reply call stays on ChatAnthropic.

There is one retry layer, here, with the SDK's own retries switched off. Ceval stacked its
retries on the SDK's; with both, one call could become fifteen requests.

`temperature` is sent only when the installed SDK's messages.create takes it. That probe is
about the SDK, not the model, so config loading refuses a temperature the probe would drop
rather than letting a run claim a setting it never had.
"""

from __future__ import annotations

import inspect
import random
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Protocol, TypeVar

import anthropic
import yaml

if TYPE_CHECKING:
    from agent.config import Config

APIError = anthropic.APIError
RATES = ("input", "output", "cache_write", "cache_read")

T = TypeVar("T")


# Usage and cost

@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )

    @classmethod
    def from_stored(cls, usage: dict) -> "Usage":
        """A model_calls usage dict, in Anthropic's shape or LangChain's usage_metadata shape.
        LangChain's input_tokens already include cached tokens, so they're taken out once."""
        usage = usage or {}
        if "cache_creation_input_tokens" in usage or "cache_read_input_tokens" in usage:
            return cls(int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0),
                       int(usage.get("cache_read_input_tokens") or 0),
                       int(usage.get("cache_creation_input_tokens") or 0))
        details = usage.get("input_token_details") or {}
        read = int(details.get("cache_read") or 0)
        # LangChain zeroes cache_creation when it splits writes by cache lifetime.
        write = int(details.get("cache_creation") or 0) or sum(
            int(details.get(k) or 0) for k in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"))
        return cls(max(0, int(usage.get("input_tokens") or 0) - read - write), int(usage.get("output_tokens") or 0),
                   read, write)

    def cost(self, model: str, pricing: dict[str, dict]) -> float:
        """USD from the tokens billed. No tokens costs nothing whatever the model; an unpriced
        model that did spend tokens raises, because a run silently costed at zero is worse."""
        if not (self.input_tokens or self.output_tokens or self.cache_read_tokens or self.cache_write_tokens):
            return 0.0
        rate = pricing[model]
        return (self.input_tokens * rate["input"] + self.output_tokens * rate["output"]
                + self.cache_read_tokens * rate["cache_read"]
                + self.cache_write_tokens * rate["cache_write"]) / 1_000_000

    def as_dict(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens, "cache_write_tokens": self.cache_write_tokens}


def load_pricing(base: Path) -> dict[str, dict]:
    """pricing.yaml beside deployment.yaml, or {} if it's missing or unreadable, so a broken
    file prices records as null instead of failing them. Not part of the config hash: prices
    don't change behaviour."""
    try:
        data = yaml.safe_load((base / "pricing.yaml").read_text())
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def priced(pricing: dict, model: Any) -> bool:
    rate = pricing.get(model) if isinstance(model, str) else None
    return isinstance(rate, dict) and all(
        isinstance(rate.get(k), (int, float)) and not isinstance(rate.get(k), bool) and rate[k] >= 0 for k in RATES)


# Requests and replies

@dataclass
class ToolUse:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class Reply:
    text: str
    tool_uses: list[ToolUse] = field(default_factory=list)
    stop_reason: str = ""
    usage: Usage = field(default_factory=Usage)
    raw_usage: dict[str, Any] = field(default_factory=dict)
    # The assistant turn in Anthropic shape, ready to append to a conversation.
    assistant_content: list[dict[str, Any]] = field(default_factory=list)


class Provider(Protocol):
    name: str

    def converse(self, *, model: str, system: list[dict[str, Any]], messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None, max_tokens: int,
                 temperature: float | None = None, force_tool: str | None = None,
                 tool_choice: dict[str, Any] | None = None) -> Reply: ...


def retryable(e: Exception) -> bool:
    """Rate limits, any 5xx (529 overloaded included), connection failures and timeouts."""
    if isinstance(e, (anthropic.RateLimitError, anthropic.APIConnectionError)):
        return True
    return isinstance(e, anthropic.APIStatusError) and e.status_code >= 500


def _retry(fn: Callable[[], T], *, attempts: int, backoff_s: float, backoff_max_s: float) -> T:
    """Retry what `retryable` allows; raise anything else at once. The error that ends the
    call is re-raised as it came."""
    for n in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - re-raised unless retryable
            if not retryable(e) or n == attempts - 1:
                raise
            time.sleep(min(backoff_s * 2**n, backoff_max_s) + random.random() * backoff_s)
    raise RuntimeError("attempts must be at least 1")


def accepts_temperature(create: Callable | None = None) -> bool:
    """Whether messages.create takes `temperature`. A signature check, not an API call."""
    create = create or anthropic.resources.Messages.create
    return "temperature" in inspect.signature(create).parameters


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, timeout_s: float, max_attempts: int, backoff_s: float, backoff_max_s: float,
                 client: Any = None) -> None:
        self._client = client or anthropic.Anthropic(timeout=timeout_s, max_retries=0)
        self.timeout_s = timeout_s
        self._retry = dict(attempts=max_attempts, backoff_s=backoff_s, backoff_max_s=backoff_max_s)
        self._accepts_temperature = accepts_temperature(self._client.messages.create)

    def accepts_temperature(self) -> bool:
        return self._accepts_temperature

    def converse(self, *, model: str, system: list[dict[str, Any]], messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None, max_tokens: int,
                 temperature: float | None = None, force_tool: str | None = None,
                 tool_choice: dict[str, Any] | None = None) -> Reply:
        kwargs: dict[str, Any] = {"model": model, "system": system, "messages": messages, "max_tokens": max_tokens}
        if temperature is not None and self._accepts_temperature:
            kwargs["temperature"] = temperature
        if tools:
            kwargs["tools"] = tools
        if force_tool:
            kwargs["tool_choice"] = {"type": "tool", "name": force_tool}
        elif tool_choice:
            kwargs["tool_choice"] = tool_choice

        response = _retry(lambda: self._client.messages.create(**kwargs), **self._retry)

        text_parts: list[str] = []
        tool_uses: list[ToolUse] = []
        content: list[dict[str, Any]] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
                content.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                tool_uses.append(ToolUse(id=block.id, name=block.name, input=block.input))
                content.append({"type": "tool_use", "id": block.id, "name": block.name, "input": block.input})
        raw = response.usage.model_dump()
        return Reply(text="".join(text_parts), tool_uses=tool_uses, stop_reason=response.stop_reason or "",
                     usage=Usage.from_stored(raw), raw_usage=raw, assistant_content=content)


@lru_cache(maxsize=8)
def _provider(timeout_s: float, max_attempts: int, backoff_s: float, backoff_max_s: float) -> AnthropicProvider:
    return AnthropicProvider(timeout_s, max_attempts, backoff_s, backoff_max_s)


def provider_for(cfg: "Config") -> AnthropicProvider:
    """One provider per settings combination, so an override of `provider` gets its own client
    while the shipped settings share one."""
    p = cfg["provider"]
    return _provider(float(p["timeout_s"]), int(p["max_attempts"]), float(p["backoff_s"]), float(p["backoff_max_s"]))


provider_for.cache_clear = _provider.cache_clear  # type: ignore[attr-defined]


# Calls that must end in one tool call

@dataclass
class Attempt:
    reply: Reply
    latency_ms: int


@dataclass
class ToolCallResult:
    call: ToolUse | None
    reply: Reply
    usage: Usage
    attempts: int
    forced: bool
    # One per request sent, so each can be logged as its own model call.
    calls: list[Attempt] = field(default_factory=list)


def tool_call(cfg: "Config", step: str, system: str, user: str, tool: dict[str, Any]) -> ToolCallResult:
    """One request on models.<step> that should call `tool`. A model in forced_tool_models is
    forced to; any other gets tool_choice auto, and the same request is sent again, up to
    provider.unforced_tool_retries more times, while the reply has no call to the tool. `call`
    is None if none came back. API errors are raised as they came."""
    model = cfg["models"][step]
    forced = model["id"] in cfg["forced_tool_models"]
    choice = {"force_tool": tool["name"]} if forced else {"tool_choice": {"type": "auto"}}
    p = provider_for(cfg)
    attempts: list[Attempt] = []
    for _ in range(1 if forced else 1 + cfg["provider"]["unforced_tool_retries"]):
        start = time.monotonic()
        reply = p.converse(model=model["id"], max_tokens=model["max_tokens"],
                           system=[{"type": "text", "text": system}],
                           messages=[{"role": "user", "content": user}],
                           tools=[tool], temperature=model.get("temperature"), **choice)
        attempts.append(Attempt(reply, int((time.monotonic() - start) * 1000)))
        call = next((u for u in reply.tool_uses if u.name == tool["name"]), None)
        if call is not None:
            break
    usage = sum((a.reply.usage for a in attempts), Usage())
    return ToolCallResult(call=call, reply=attempts[-1].reply, usage=usage, attempts=len(attempts),
                          forced=forced, calls=attempts)
