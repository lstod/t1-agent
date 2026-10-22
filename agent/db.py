"""The agent schema: connections, migrations, and conversation reads and writes.

Connects as the `agent` role, which has no grant on the northwind schema. Every connection
carries application_name=t1-agent so the running service's role can be checked from
pg_stat_activity.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent import config, provider

APPLICATION_NAME = "t1-agent"
MIGRATIONS = Path(__file__).parent / "migrations"

# What PostgresSaver requires of its connections: autocommit, dict rows, prepare_threshold=0.
CONNECTION_KWARGS: dict[str, Any] = {
    "autocommit": True,
    "row_factory": dict_row,
    "prepare_threshold": 0,
    "application_name": APPLICATION_NAME,
}


def database_url() -> str:
    return os.environ["DATABASE_URL"]


def connect(url: str | None = None) -> psycopg.Connection:
    return psycopg.connect(url or database_url(), **CONNECTION_KWARGS)


def open_pool(url: str | None = None) -> ConnectionPool:
    pool = ConnectionPool(url or database_url(), kwargs=CONNECTION_KWARGS, min_size=1, max_size=10, open=False)
    pool.open(wait=True, timeout=30)
    return pool


def migrate(pool: ConnectionPool) -> list[str]:
    """Apply agent/migrations/*.sql in name order, each once. Returns the versions applied now."""
    applied_now = []
    with pool.connection() as conn:
        # One migrator at a time, so two processes starting together can't both apply a file.
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('agent.schema_migrations'))")
            conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
            done = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations")}
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name in done:
                    continue
                conn.execute(path.read_text(), prepare=False)
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
                applied_now.append(path.name)
    return applied_now


class Store:
    """Conversation rows. Every method takes its own pooled connection."""

    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self.pool.connection() as conn:
            return conn.execute(sql, params).fetchall()

    def _exec(self, sql: str, params: tuple = ()) -> None:
        with self.pool.connection() as conn:
            conn.execute(sql, params)

    # Conversations

    def create_conversation(self, runtime: str, config: dict, config_hash: str, scenario: str | None,
                            run_id: str | None = None) -> str:
        cid = str(uuid.uuid4())
        self._exec(
            """INSERT INTO conversations (id, runtime, config_hash, config, scenario, run_id)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (cid, runtime, config_hash, Jsonb(config), scenario, run_id),
        )
        return cid

    def conversation(self, cid: str) -> dict | None:
        try:
            uuid.UUID(cid)
        except ValueError:
            return None
        return self._one("SELECT * FROM conversations WHERE id = %s", (cid,))

    def set_status(self, cid: str, status: str) -> None:
        self._exec("UPDATE conversations SET status = %s, updated_at = now() WHERE id = %s", (status, cid))

    def backend_session(self, cid: str) -> str | None:
        row = self._one("SELECT backend_session FROM conversations WHERE id = %s", (cid,))
        return row["backend_session"] if row else None

    def set_backend_session(self, cid: str, token: str) -> None:
        self._exec("UPDATE conversations SET backend_session = %s, updated_at = now() WHERE id = %s", (token, cid))

    def clear_backend_session(self, cid: str) -> None:
        self._exec("UPDATE conversations SET backend_session = NULL, updated_at = now() WHERE id = %s", (cid,))

    # Transcript

    def add_message(self, cid: str, role: str, text: str, kind: str | None = None) -> None:
        self._exec(
            """INSERT INTO messages (conversation_id, seq, role, kind, text)
               SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s FROM messages WHERE conversation_id = %s""",
            (cid, role, kind, text, cid),
        )

    def transcript(self, cid: str) -> list[dict]:
        return self._all("SELECT role, text FROM messages WHERE conversation_id = %s ORDER BY seq", (cid,))

    def upsert_tool_call(self, cid: str, call_id: str, name: str, arguments: dict) -> None:
        self._exec(
            """INSERT INTO tool_calls (conversation_id, seq, call_id, name, arguments)
               SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s FROM tool_calls WHERE conversation_id = %s
               ON CONFLICT (conversation_id, call_id) DO NOTHING""",
            (cid, call_id, name, Jsonb(arguments), cid),
        )

    def finish_tool_call(self, cid: str, call_id: str, *, result: dict | None = None, ok: bool | None = None,
                         latency_ms: int | None = None, tokens: int | None = None,
                         steps: list[dict] | None = None) -> None:
        """Write whichever fields are given. `steps` replaces the whole array, so writing the
        same steps twice (a replayed graph node) leaves no duplicates."""
        sets, params = [], []
        for column, value in (("result", result), ("ok", ok), ("latency_ms", latency_ms),
                              ("tokens", tokens), ("steps", steps)):
            if value is not None:
                sets.append(f"{column} = %s")
                params.append(Jsonb(value) if column in ("result", "steps") else value)
        if not sets:
            return
        self._exec(
            f"UPDATE tool_calls SET {', '.join(sets)} WHERE conversation_id = %s AND call_id = %s",
            (*params, cid, call_id),
        )

    def add_model_call(self, cid: str, step: str, model: str, usage: dict, latency_ms: int) -> None:
        self._exec(
            """INSERT INTO model_calls (conversation_id, seq, step, model, usage, latency_ms)
               SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s, %s FROM model_calls WHERE conversation_id = %s""",
            (cid, step, model, Jsonb(usage), latency_ms, cid),
        )

    def add_handoff(self, cid: str, reason: str, summary: str) -> None:
        self._exec(
            """INSERT INTO handoffs (conversation_id, reason, summary) VALUES (%s, %s, %s)
               ON CONFLICT (conversation_id) DO NOTHING""",
            (cid, reason, summary),
        )

    def record(self, cid: str) -> dict | None:
        """The full conversation as GET /conversations/{id} returns it. Cost is worked out
        here from the stored usage and today's pricing.yaml, so a corrected rate fixes old
        records too; a model with no price gets null, and so does the total."""
        conv = self.conversation(cid)
        if conv is None:
            return None
        messages = self._all(
            "SELECT seq, role, kind, text, created_at FROM messages WHERE conversation_id = %s ORDER BY seq", (cid,))
        tool_calls = self._all(
            """SELECT seq, call_id, name, arguments, result, ok, latency_ms, tokens, steps
               FROM tool_calls WHERE conversation_id = %s ORDER BY seq""", (cid,))
        model_calls = self._all(
            "SELECT seq, step, model, usage, latency_ms FROM model_calls WHERE conversation_id = %s ORDER BY seq",
            (cid,))
        handoff = self._one("SELECT reason, summary, created_at FROM handoffs WHERE conversation_id = %s", (cid,))
        pricing = provider.load_pricing(config.deployment_dir())
        for call in model_calls:
            usage = provider.Usage.from_stored(call["usage"])
            call["cost_usd"] = usage.cost(call["model"], pricing) if provider.priced(pricing, call["model"]) else None
        costs = [call["cost_usd"] for call in model_calls]
        return {
            "id": str(conv["id"]),
            "runtime": conv["runtime"],
            "status": conv["status"],
            "scenario": conv["scenario"],
            "run_id": conv["run_id"],
            "config_hash": conv["config_hash"],
            "config": conv["config"],
            "messages": [{**m, "created_at": m["created_at"].isoformat()} for m in messages],
            "tool_calls": tool_calls,
            "model_calls": model_calls,
            "cost_usd": None if None in costs else sum(costs, 0.0),
            "handoff": {**handoff, "created_at": handoff["created_at"].isoformat()} if handoff else None,
        }


_store: Store | None = None


def init_store(pool: ConnectionPool) -> Store:
    global _store
    _store = Store(pool)
    return _store


def store() -> Store:
    if _store is None:
        raise RuntimeError("agent.db.init_store() has not run")
    return _store
