"""The simulated customer's request and reply handling, against the fake Messages API, and the leak rule."""

from __future__ import annotations

import pytest
import yaml

from agent import config, provider
from agent.tests import fake_anthropic as fa
from eval import simulator
from eval.scenario import RenderedScenario
from eval.simulator import SimulatorError

SCENARIO = RenderedScenario(
    id="billing-duplicate-45d", persona="polite but firm",
    goal="Get the duplicate September 2026 charge of $89.00 refunded.",
    knows={"account_number": "NF-20417", "postal_code": "V5K 0A1", "bill_month": "September 2026"})
TRANSCRIPT = [{"role": "customer", "text": "Hi, I was charged twice."},
              {"role": "assistant", "text": "What's your account number and postal code?"}]


@pytest.fixture
def sdk(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


@pytest.fixture
def cfg():
    return config.load()


def expected_system(cfg) -> str:
    text = (cfg.base / "prompts" / "simulator.md").read_text().rstrip("\n")
    return (text.replace("{persona}", SCENARIO.persona).replace("{goal}", SCENARIO.goal)
            .replace("{knows}", "- account number: NF-20417\n- postal code: V5K 0A1\n- bill month: September 2026"))


def expected_input(cfg, transcript_lines: str) -> str:
    return (cfg.base / "prompts" / "simulator_input.md").read_text().rstrip("\n").replace("{transcript}", transcript_lines)


def test_the_request_matches_the_prompt_files(sdk, cfg):
    sdk.script(fa.tool("customer_turn", message="NF-20417, V5K 0A1", status="continue"))
    turn = simulator.next_turn(cfg, SCENARIO, TRANSCRIPT)
    [request] = sdk.requests
    body = request["body"]
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 512
    assert body["system"] == [{"type": "text", "text": expected_system(cfg)}]
    assert body["messages"] == [{"role": "user", "content": expected_input(
        cfg, "You: Hi, I was charged twice.\nAssistant: What's your account number and postal code?")}]
    assert body["tools"] == yaml.safe_load((cfg.base / "prompts" / "simulator_tool.yaml").read_text())
    assert body["tool_choice"] == {"type": "tool", "name": "customer_turn"}
    assert "temperature" not in body
    assert (turn.message, turn.status, turn.leaks) == ("NF-20417, V5K 0A1", "continue", [])
    assert turn.usage.input_tokens == 100 and turn.usage.output_tokens == 20
    assert turn.raw_usage["input_tokens"] == 100


def test_an_empty_transcript_says_so(sdk, cfg):
    sdk.script(fa.tool("customer_turn", message="Hi, I was charged twice.", status="continue"))
    simulator.next_turn(cfg, SCENARIO, [])
    assert sdk.requests[0]["body"]["messages"][0]["content"] == expected_input(cfg, "(no messages yet)")


@pytest.mark.parametrize("reply", [
    fa.text("Hi, I was charged twice."),
    fa.tool("customer_turn", message="Thanks.", status="done"),
    fa.tool("customer_turn", message="Thanks.", status="satisfied"),
    fa.tool("customer_turn", message="   ", status="continue"),
    fa.error(400),
])
def test_bad_replies_raise(sdk, cfg, reply):
    sdk.script(reply)
    with pytest.raises(SimulatorError):
        simulator.next_turn(cfg, SCENARIO, TRANSCRIPT)


def test_the_goal_check_request_matches_its_prompt_files(sdk, cfg):
    sdk.script(fa.tool("goal_check", reason="It asked for details only.", met=False))
    check = simulator.goal_check(cfg, SCENARIO, TRANSCRIPT)
    [request] = sdk.requests
    body = request["body"]
    prompts_dir = cfg.base / "prompts"
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 512
    assert body["system"] == [{"type": "text", "text": (prompts_dir / "goal_check.md").read_text().rstrip("\n")
                               .replace("{goal}", SCENARIO.goal)}]
    assert body["messages"] == [{"role": "user", "content": (prompts_dir / "goal_check_input.md").read_text()
                                 .rstrip("\n").replace("{transcript}", "Customer: Hi, I was charged twice.\n"
                                                       "Assistant: What's your account number and postal code?")}]
    assert body["tools"] == yaml.safe_load((prompts_dir / "goal_check_tool.yaml").read_text())
    assert body["tool_choice"] == {"type": "tool", "name": "goal_check"}
    assert "temperature" not in body
    assert (check.met, check.reason) == (False, "It asked for details only.")
    assert check.usage.input_tokens == 100


@pytest.mark.parametrize("reply", [
    fa.text("Yes, it's met."),
    fa.tool("goal_check", reason="Refund opened.", met="yes"),
    fa.error(400),
])
def test_bad_goal_check_replies_raise(sdk, cfg, reply):
    sdk.script(reply)
    with pytest.raises(SimulatorError):
        simulator.goal_check(cfg, SCENARIO, TRANSCRIPT)


def unforced(cfg_: config.Config) -> config.Config:
    """The simulator on a model not in forced_tool_models. Phase 6 doesn't ship this; it tests the rule."""
    return config.Config({**cfg_.data, "forced_tool_models": []}, cfg_.hash, cfg_.base)


def test_an_unlisted_simulator_model_asks_with_auto_and_retries(sdk, cfg):
    sdk.script(fa.text("Hi, I was charged twice."), fa.tool("customer_turn", message="Hi.", status="continue"))
    turn = simulator.next_turn(unforced(cfg), SCENARIO, TRANSCRIPT)
    assert [r["body"]["tool_choice"] for r in sdk.requests] == [{"type": "auto"}] * 2
    assert turn.message == "Hi." and turn.attempts == 2
    assert turn.usage.input_tokens == 200 and turn.usage.output_tokens == 40


def test_an_unlisted_simulator_model_that_never_calls_raises(sdk, cfg):
    sdk.script(fa.text("Hi."), fa.text("Hi again."))
    with pytest.raises(SimulatorError, match="2 attempt"):
        simulator.next_turn(unforced(cfg), SCENARIO, TRANSCRIPT)
    assert len(sdk.requests) == 2


def test_an_unlisted_goal_check_model_that_never_calls_raises(sdk, cfg):
    sdk.script(fa.text("met"), fa.text("met"))
    with pytest.raises(SimulatorError):
        simulator.goal_check(unforced(cfg), SCENARIO, TRANSCRIPT)
    assert [r["body"]["tool_choice"] for r in sdk.requests] == [{"type": "auto"}] * 2


def test_an_unlisted_goal_check_model_retries_once(sdk, cfg):
    sdk.script(fa.text("met"), fa.tool("goal_check", reason="Refund opened.", met=True))
    check = simulator.goal_check(unforced(cfg), SCENARIO, TRANSCRIPT)
    assert check.met is True and check.attempts == 2 and check.usage.input_tokens == 200


def test_a_leak_is_reported_on_the_turn(sdk, cfg):
    sdk.script(fa.tool("customer_turn", message="It's NF-20418, or try dana@example.com", status="continue"))
    turn = simulator.next_turn(cfg, SCENARIO, TRANSCRIPT)
    assert turn.leaks == ["account_number:NF-20418", "email:dana@example.com"]


def test_cost_uses_the_simulator_model_price(cfg):
    pricing = provider.load_pricing(cfg.base)["claude-haiku-5-5"]
    usage = provider.Usage(input_tokens=1000, output_tokens=100)
    assert simulator.cost(cfg, usage) == pytest.approx((1000 * pricing["input"] + 100 * pricing["output"]) / 1e6)


KNOWS = {"account_number": "NF-20417", "postal_code": "V5K 0A1"}


@pytest.mark.parametrize("message,flags", [
    ("My account is NF-20418.", ["account_number:NF-20418"]),
    ("Postal code V5K 0A2.", ["postal_code:V5K0A2"]),
    ("Call me at 604-555-0101.", ["phone:6045550101"]),
    ("Email dana@example.com please.", ["email:dana@example.com"]),
    ("It's nf20417 and v5k0a1.", []),
    ("NF-20417, V5K 0A1", []),
    ("I was charged twice on my September bill.", []),
])
def test_leaks(message, flags):
    assert simulator.leaks(message, KNOWS) == flags
