"""Fixtures for the eval tests, shared with the agent tests so there's one agent subprocess setup.

    docker compose run --rm tools pytest eval/tests
"""

from agent.tests.conftest import (  # noqa: F401
    agent_overrides,
    agent_overrides_process,
    fake,
    fake_server,
)
