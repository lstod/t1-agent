"""The Anthropic key reaches the API client and nowhere else: not the database, not the logs."""

from __future__ import annotations

import pytest

from agent.tests.conftest import CANARY_KEY, agent_schema_dump
from agent.tests.fake_anthropic import text, tool


@pytest.mark.plan_change
def test_canary_key_is_never_stored_or_logged(agent_process, agent, fake, upgrade):
    fake.script(tool("verify_customer", account_number=upgrade["account"], postal_code=upgrade["postal"]),
                tool("change_plan", plan_id="fibre-500"))
    cid = agent.create()["id"]
    agent.send(cid, "I'd like Fibre 500.")
    fake.script(text("Done."))
    agent.send(cid, "yes")

    # The key did reach the API client, so the check below is meaningful.
    assert all(r["headers"].get("x-api-key") == CANARY_KEY for r in fake.requests)
    log = agent_process.log()
    assert "DEBUG" in log and "httpx" in log, "debug logging must be on for this check"
    assert CANARY_KEY not in log
    assert CANARY_KEY not in agent_schema_dump()
