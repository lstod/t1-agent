"""The provider seam: usage and cost, the retry layer, the temperature probe. No network."""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx
import pytest
import yaml

from agent import config, provider
from agent.provider import AnthropicProvider, Usage
from agent.tests import fake_anthropic as fa

REQUEST = httpx.Request("POST", "http://fake/v1/messages")


def status_error(cls, status: int) -> anthropic.APIStatusError:
    return cls("fake", response=httpx.Response(status, request=REQUEST), body=None)


@pytest.fixture(scope="module")
def pricing() -> dict:
    return provider.load_pricing(config.deployment_dir())


def test_pricing_holds_the_spec_rates(pricing):
    assert pricing == {
        "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01},
        "claude-sonnet-4-5-20250929": {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30},
    }
    first = (config.deployment_dir() / "pricing.yaml").read_text().splitlines()[0]
    assert "docs.anthropic.com/en/docs/about-claude/pricing" in first and "2026-10-21" in first


def test_every_deployment_model_is_priced(pricing):
    data = yaml.safe_load((config.deployment_dir() / "deployment.yaml").read_text())
    assert all(provider.priced(pricing, m["id"]) for m in data["models"].values())


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-sonnet-4-5-20250929"])
def test_a_million_of_each_costs_the_sum_of_the_rates(pricing, model):
    assert Usage(1_000_000, 1_000_000, 1_000_000, 1_000_000).cost(model, pricing) == pytest.approx(
        sum(pricing[model].values()))


def test_no_tokens_cost_nothing_and_unpriced_tokens_raise(pricing):
    assert Usage().cost("claude-unknown-1", pricing) == 0.0
    with pytest.raises(KeyError):
        Usage(input_tokens=1).cost("claude-unknown-1", pricing)


def test_both_usage_shapes_count_cached_tokens_once():
    # The Phase 3 paid run's reply calls, summed.
    anthropic_shape = {"input_tokens": 3371, "output_tokens": 528,
                       "cache_creation_input_tokens": 520, "cache_read_input_tokens": 7460}
    langchain_shape = {"input_tokens": 3371 + 520 + 7460, "output_tokens": 528, "total_tokens": 11879,
                       "input_token_details": {"cache_read": 7460, "cache_creation": 520}}
    expected = Usage(input_tokens=3371, output_tokens=528, cache_read_tokens=7460, cache_write_tokens=520)
    assert Usage.from_stored(anthropic_shape) == expected
    assert Usage.from_stored(langchain_shape) == expected
    split = {**langchain_shape, "input_token_details": {"cache_read": 7460, "cache_creation": 0,
                                                        "ephemeral_5m_input_tokens": 520, "ephemeral_1h_input_tokens": 0}}
    assert Usage.from_stored(split) == expected
    assert Usage.from_stored({}) == Usage()
    assert Usage.from_stored({"input_tokens": 5, "input_token_details": {"cache_read": 10}}).input_tokens == 0


def test_a_missing_or_broken_pricing_file_is_empty(tmp_path):
    assert provider.load_pricing(tmp_path) == {}
    (tmp_path / "pricing.yaml").write_text("claude: {input: [")
    assert provider.load_pricing(tmp_path) == {}


def calls(*outcomes):
    """A callable that raises or returns each outcome in turn, counting calls."""
    seq = list(outcomes)
    count = {"n": 0}

    def fn():
        count["n"] += 1
        out = seq.pop(0)
        if isinstance(out, Exception):
            raise out
        return out
    return fn, count


def test_retry_then_success():
    fn, count = calls(status_error(anthropic.InternalServerError, 500),
                      status_error(anthropic.RateLimitError, 429), "ok")
    assert provider._retry(fn, attempts=3, backoff_s=0, backoff_max_s=0) == "ok"
    assert count["n"] == 3


@pytest.mark.parametrize("error", [
    status_error(anthropic.InternalServerError, 503),
    status_error(anthropic.APIStatusError, 529),
    anthropic.APIConnectionError(request=REQUEST),
    anthropic.APITimeoutError(request=REQUEST),
])
def test_retryable_errors_are_reraised_unchanged_when_attempts_run_out(error):
    fn, count = calls(error, error, error)
    with pytest.raises(type(error)) as raised:
        provider._retry(fn, attempts=3, backoff_s=0, backoff_max_s=0)
    assert raised.value is error and count["n"] == 3


@pytest.mark.parametrize("error", [status_error(anthropic.BadRequestError, 400),
                                   status_error(anthropic.AuthenticationError, 401), ValueError("bug")])
def test_other_errors_are_raised_at_once(error):
    fn, count = calls(error, "never")
    with pytest.raises(type(error)) as raised:
        provider._retry(fn, attempts=3, backoff_s=0, backoff_max_s=0)
    assert raised.value is error and count["n"] == 1


class StubMessages:
    def __init__(self, with_temperature: bool):
        self.sent: list[dict] = []
        self.create = self._with if with_temperature else self._without

    def _reply(self, kwargs):
        self.sent.append(kwargs)
        usage = SimpleNamespace(model_dump=lambda: {"input_tokens": 10, "output_tokens": 2,
                                                    "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="hi")], stop_reason="end_turn", usage=usage)

    def _with(self, *, model, system, messages, max_tokens, temperature=None, tools=None, tool_choice=None):
        return self._reply({k: v for k, v in locals().items() if k != "self" and v is not None})

    def _without(self, *, model, system, messages, max_tokens, tools=None, tool_choice=None):
        return self._reply({k: v for k, v in locals().items() if k != "self" and v is not None})


def stub_provider(with_temperature: bool) -> tuple[AnthropicProvider, StubMessages]:
    messages = StubMessages(with_temperature)
    return AnthropicProvider(30, 3, 0, 0, client=SimpleNamespace(messages=messages)), messages


def test_the_installed_sdk_takes_no_temperature():
    assert provider.accepts_temperature() is False


@pytest.mark.parametrize("with_temperature", [True, False])
def test_temperature_is_sent_only_when_the_client_takes_it(with_temperature):
    p, messages = stub_provider(with_temperature)
    assert p.accepts_temperature() is with_temperature
    reply = p.converse(model="m", system=[{"type": "text", "text": "s"}], messages=[], max_tokens=5,
                       temperature=0.2, force_tool="record_grades", tools=[{"name": "record_grades"}])
    assert ("temperature" in messages.sent[0]) is with_temperature
    assert messages.sent[0]["tool_choice"] == {"type": "tool", "name": "record_grades"}
    assert reply.text == "hi" and reply.usage == Usage(10, 2)


def cfg_with(**settings) -> config.Config:
    base = config.load()
    return config.Config({**base.data, "provider": {**base.data["provider"], **settings}}, base.hash, base.base)


@pytest.fixture
def sdk(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


TOOL = {"name": "record_grades", "description": "d", "input_schema": {"type": "object"}}


def grader_on(model: str, retries: int | None = None) -> config.Config:
    cfg = config.load({"models": {"grader": {"id": model}}, "provider": {"backoff_s": 0}})
    if retries is None:
        return cfg
    return config.Config({**cfg.data, "provider": {**cfg.data["provider"], "unforced_tool_retries": retries}},
                         cfg.hash, cfg.base)


def test_a_listed_model_is_forced_once(sdk):
    sdk.script(fa.text("no tool"))
    out = provider.tool_call(grader_on("claude-haiku-5-5"), "grader", "s", "u", TOOL)
    [request] = sdk.requests
    assert request["body"]["tool_choice"] == {"type": "tool", "name": "record_grades"}
    assert (out.forced, out.attempts, out.call) == (True, 1, None)


def test_an_unlisted_model_asks_with_auto(sdk):
    sdk.script(fa.tool("record_grades", scores=[]))
    out = provider.tool_call(grader_on("claude-sonnet-5-5"), "grader", "s", "u", TOOL)
    [request] = sdk.requests
    assert request["body"]["tool_choice"] == {"type": "auto"}
    assert request["body"]["model"] == "claude-sonnet-5-5" and request["body"]["tools"] == [TOOL]
    assert (out.forced, out.attempts, out.call.input) == (False, 1, {"scores": []})


def test_a_text_reply_is_asked_again_with_the_same_request(sdk):
    sdk.script(fa.text("Here are the grades: 0.9"), fa.tool("record_grades", scores=[]))
    out = provider.tool_call(grader_on("claude-sonnet-5-5"), "grader", "s", "u", TOOL)
    first, second = sdk.requests
    assert first["body"] == second["body"]
    assert out.attempts == 2 and out.call is not None and len(out.calls) == 2
    assert out.usage == Usage(200, 40) and out.calls[0].reply.usage == Usage(100, 20)


@pytest.mark.parametrize("retries", [0, 1, 3])
def test_all_text_ends_with_no_call_after_the_retries(sdk, retries):
    sdk.script(*[fa.text("no tool")] * (retries + 1))
    out = provider.tool_call(grader_on("claude-sonnet-5-5", retries), "grader", "s", "u", TOOL)
    assert len(sdk.requests) == retries + 1 == out.attempts
    assert out.call is None and out.usage == Usage(100 * (retries + 1), 20 * (retries + 1))


def test_another_tool_is_not_the_tool(sdk):
    sdk.script(fa.tool("something_else"), fa.tool("something_else"))
    out = provider.tool_call(grader_on("claude-sonnet-5-5"), "grader", "s", "u", TOOL)
    assert out.call is None and out.attempts == 2


def test_provider_for_is_one_client_per_setting_combination():
    provider.provider_for.cache_clear()
    shipped = provider.provider_for(cfg_with())
    assert provider.provider_for(cfg_with()) is shipped
    other = provider.provider_for(cfg_with(timeout_s=5))
    assert other is not shipped and other.timeout_s == 5 and shipped.timeout_s == 30
    assert other._client.timeout == 5 and other._client.max_retries == 0
