"""Fixtures for the agent tests. Run in the `tools` container with `db` and `backend` up:

    docker compose run --rm tools pytest agent/tests

Integration tests drive a real agent process (uvicorn, the production entrypoint) whose
ANTHROPIC_BASE_URL points at a scripted fake, so no test calls the Anthropic API.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from agent import db
from agent.tests.fake_anthropic import FakeAnthropic

ROOT = Path(__file__).resolve().parents[2]
BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:8080")
AGENT_PORT = int(os.environ.get("TEST_AGENT_PORT", "18000"))
CANARY_KEY = "canary-" + secrets.token_hex(16)


class AgentProcess:
    """The agent app in a subprocess, with its output captured to a file."""

    def __init__(self, fake: FakeAnthropic, port: int = AGENT_PORT, allow_overrides: bool = False):
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.log_path = Path(tempfile.mkstemp(prefix="agent-", suffix=".log")[1])
        self.env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_URL",)}
        self.env.update({
            "ANTHROPIC_BASE_URL": fake.url,
            "ANTHROPIC_API_KEY": CANARY_KEY,
            "ANTHROPIC_LOG": "debug",
            "LOG_LEVEL": "DEBUG",
            "AGENT_ALLOW_OVERRIDES": "1" if allow_overrides else "0",
            # Any attempt to reach Hugging Face fails: the embedding model must come from the image.
            "HF_HUB_OFFLINE": "1",
            "HF_ENDPOINT": "http://127.0.0.1:9",
        })
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        log = self.log_path.open("ab")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "agent.app:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=ROOT, env=self.env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"agent exited with {self.proc.returncode}:\n{self.log()}")
            try:
                if httpx.get(self.url + "/healthz", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError(f"agent did not become healthy:\n{self.log()}")

    def kill(self) -> None:
        """SIGKILL: no shutdown hooks, no flushing, like a crashed container."""
        assert self.proc is not None
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")


def parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for frame in raw.strip().split("\n\n"):
        if not frame.strip():
            continue
        fields = dict(line.split(": ", 1) for line in frame.splitlines())
        events.append((fields["event"], json.loads(fields["data"])))
    return events


@dataclass
class Turn:
    raw: str
    events: list[tuple[str, dict]]
    content_type: str

    def of(self, kind: str) -> list[dict]:
        return [d for t, d in self.events if t == kind]

    @property
    def done(self) -> dict:
        return self.events[-1][1]


class AgentClient:
    def __init__(self, url: str):
        self.http = httpx.Client(base_url=url, timeout=60)

    def create(self, **body) -> dict:
        resp = self.http.post("/conversations", json=body or None)
        assert resp.status_code == 201, resp.text
        return resp.json()

    def send(self, cid: str, text: str) -> Turn:
        resp = self.http.post(f"/conversations/{cid}/messages", json={"text": text})
        assert resp.status_code == 200, resp.text
        return Turn(resp.text, parse_sse(resp.text), resp.headers["content-type"])

    def get(self, cid: str) -> dict:
        resp = self.http.get(f"/conversations/{cid}")
        assert resp.status_code == 200, resp.text
        return resp.json()


# Backend helpers

def reseed() -> None:
    httpx.post(f"{BACKEND_URL}/internal/reseed", timeout=60).raise_for_status()


def planted(scenario: str) -> dict:
    resp = httpx.get(f"{BACKEND_URL}/internal/planted/{scenario}", timeout=30)
    resp.raise_for_status()
    p = resp.json()
    return {"account": p["account_number"], "postal": p["facts"]["postal_code"], "facts": p["facts"]}


def activity(account: str) -> dict:
    resp = httpx.get(f"{BACKEND_URL}/internal/accounts/{account}/activity", timeout=30)
    resp.raise_for_status()
    return resp.json()


# Database helpers (as the agent role)

def query(sql: str, params: tuple = ()) -> list[dict]:
    with db.connect() as conn:
        return conn.execute(sql, params).fetchall()


def as_text(value) -> str:
    # Checkpoint blobs are bytea (msgpack); strings inside them are stored as plain UTF-8.
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return json.dumps(value, default=str)


def table_dump(table: str, where: str = "", params: tuple = ()) -> str:
    rows = query(f'SELECT * FROM agent."{table}" {where}', params)
    return "\n".join(as_text(v) for row in rows for v in row.values())


def agent_schema_dump() -> str:
    tables = [r["table_name"] for r in query(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'agent'")]
    return "\n".join(table_dump(t) for t in tables)


# Fixtures

@pytest.fixture(scope="session")
def fake_server():
    server = FakeAnthropic()
    yield server
    server.close()


@pytest.fixture
def fake(fake_server):
    fake_server.reset()
    yield fake_server
    fake_server.reset()


@pytest.fixture(scope="session")
def agent_process(fake_server):
    proc = AgentProcess(fake_server)
    proc.start()
    yield proc
    proc.stop()


@pytest.fixture
def agent(agent_process, fake) -> AgentClient:
    return AgentClient(agent_process.url)


@pytest.fixture(scope="module")
def agent_overrides_process(fake_server):
    """A second agent, on its own port, that accepts per-conversation overrides."""
    proc = AgentProcess(fake_server, port=AGENT_PORT + 1, allow_overrides=True)
    proc.start()
    yield proc
    proc.stop()


@pytest.fixture
def agent_overrides(agent_overrides_process, fake) -> AgentClient:
    return AgentClient(agent_overrides_process.url)


@pytest.fixture
def upgrade() -> dict:
    """The plan-upgrade account, freshly reseeded onto fibre-150."""
    reseed()
    return planted("plan-upgrade")


@pytest.fixture
def kb_index_row():
    """The kb_index row, put back after a test that breaks it."""
    [saved] = query("SELECT * FROM kb_index")
    yield saved
    with db.connect() as conn, conn.transaction():
        conn.execute("DELETE FROM kb_index")
        cols = list(saved)
        conn.execute(f"INSERT INTO kb_index ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
                     tuple(saved.values()))
