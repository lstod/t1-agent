"""A conversation paused at the confirmation question survives the agent being killed."""

from __future__ import annotations

import pytest

from agent.tests.conftest import AgentClient, activity, query
from agent.tests.fake_anthropic import text, tool


@pytest.mark.plan_change
def test_sigkill_between_question_and_yes(agent_process, agent, fake, upgrade):
    fake.script(tool("verify_customer", account_number=upgrade["account"], postal_code=upgrade["postal"]),
                tool("change_plan", plan_id="fibre-500"))
    cid = agent.create(scenario="plan-upgrade")["id"]
    turn = agent.send(cid, "I'd like Fibre 500.")
    assert turn.done == {"status": "awaiting_confirmation"}

    agent_process.kill()
    agent_process.start()

    fake.script(text("Done. You're on Fibre 500 now."))
    client = AgentClient(agent_process.url)
    turn = client.send(cid, "yes")
    assert turn.of("tool_result")[0]["result"]["changed"] is True
    assert turn.done == {"status": "active"} and client.get(cid)["status"] == "active"
    changes = activity(upgrade["account"])["plan_changes"]
    assert len(changes) == 1 and changes[0]["to_plan"]["id"] == "fibre-500"

    steps = query("SELECT steps FROM tool_calls WHERE conversation_id = %s AND name = 'change_plan'", (cid,))[0]["steps"]
    assert [s["i"] for s in steps] == list(range(len(steps)))
    assert [s["step"] for s in steps] == ["confirmation_issued", "asked", "reply", "plan_change"]
