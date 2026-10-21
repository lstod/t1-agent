"""The fake Messages API answers a real ChatAnthropic call, so later tests can rely on it."""

import anthropic
import pytest
from langchain_anthropic import ChatAnthropic

from agent.tests.fake_anthropic import error, text, tool


def test_scripted_errors_reach_the_sdk_then_the_script_moves_on(fake):
    fake.script(error(500, times=2), text("recovered"))
    sdk = anthropic.Anthropic(base_url=fake.url, api_key="test-key", max_retries=0)
    for _ in range(2):
        with pytest.raises(anthropic.APIStatusError) as e:
            sdk.messages.create(model="claude-test", max_tokens=10, messages=[{"role": "user", "content": "hi"}])
        assert e.value.status_code == 500
    reply = sdk.messages.create(model="claude-test", max_tokens=10, messages=[{"role": "user", "content": "hi"}])
    assert reply.content[0].text == "recovered"
    assert len(fake.requests) == 3 and fake.remaining == 0


def test_chat_anthropic_round_trip(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    fake.script(text("hello back"), tool("get_account"))
    llm = ChatAnthropic(model="claude-test", max_tokens=50)

    reply = llm.invoke("hello")
    assert reply.content == "hello back"
    assert reply.response_metadata["usage"]["input_tokens"] == 100

    bound = llm.bind_tools([{"name": "get_account", "description": "d", "input_schema": {"type": "object"}}])
    call = bound.invoke("what plan am I on?")
    assert call.tool_calls[0]["name"] == "get_account"

    first = fake.requests[0]["body"]
    assert first["model"] == "claude-test"
    assert first["messages"] == [{"role": "user", "content": "hello"}]
    assert fake.requests[0]["headers"]["x-api-key"] == "test-key"
