"""The running agent service: health, database role, schema and migrations."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from agent import db
from agent.tests.conftest import query

AGENT_SERVICE_URL = os.environ.get("AGENT_SERVICE_URL", "http://agent:8000")
AGENT_TABLES = {"conversations", "messages", "tool_calls", "model_calls", "handoffs", "schema_migrations",
                "checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations",
                "kb_documents", "kb_chunks", "kb_index"}


def test_agent_service_is_healthy():
    assert httpx.get(f"{AGENT_SERVICE_URL}/healthz", timeout=5).json() == {"status": "ok"}


def test_agent_connections_use_the_agent_role(agent_process):
    # Look from a connection with a different name, so the agent's own connections are all that match.
    with psycopg.connect(db.database_url(), application_name="t1-agent-test", row_factory=dict_row) as conn:
        rows = conn.execute("SELECT usename FROM pg_stat_activity WHERE application_name = %s",
                            (db.APPLICATION_NAME,)).fetchall()
    assert rows, "the agent process holds pooled connections"
    assert {r["usename"] for r in rows} == {"agent"}


def test_agent_role_cannot_read_northwind():
    with db.connect() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT 1 FROM northwind.accounts")


def test_schema_has_every_table():
    rows = query("SELECT table_name FROM information_schema.tables WHERE table_schema = 'agent'")
    assert AGENT_TABLES <= {r["table_name"] for r in rows}


def test_restart_applies_no_migration_twice(agent_process):
    agent_process.kill()
    agent_process.start()
    files = sorted(p.name for p in (Path(db.__file__).parent / "migrations").glob("*.sql"))
    versions = [r["version"] for r in query("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == files
