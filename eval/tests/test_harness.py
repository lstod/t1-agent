"""The harness in-process, against an agent subprocess and a scripted simulated customer.

The agent runs the scripted runtimes, so the only Messages API requests the fake sees are the
simulator's.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json

import httpx
import pytest
import yaml

from agent import codehash, config, provider
from agent.tests import fake_anthropic as fa
from agent.tests.conftest import BACKEND_URL, CANARY_KEY
from eval import harness, rundir


@pytest.fixture
def sim(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY_KEY)
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


def experiment(tmp_path, scenarios, repeats=1, **overrides) -> str:
    path = tmp_path / "exp.yaml"
    path.write_text(yaml.safe_dump({"name": "test-exp", "overrides": {"runtime": "scripted_correct", **overrides},
                                    "repeats": repeats, "scenarios": scenarios}))
    return path


def creds(sid: str) -> str:
    p = httpx.get(f"{BACKEND_URL}/internal/planted/{sid}", timeout=30).json()
    return f"{p['account_number']}, {p['facts']['postal_code']}"


def say(message, status="continue"):
    return fa.tool("customer_turn", message=message, status=status)


def check(met):
    return fa.tool("goal_check", reason="Met." if met else "Not yet.", met=met)


def run(path, process, runs_root, **kwargs) -> tuple[int, str]:
    out = io.StringIO()
    code = harness.run(path, runs_root=runs_root, agent_url=process.url, backend_url=BACKEND_URL, out=out, **kwargs)
    return code, out.getvalue()


def dirs(runs_root) -> list:
    return sorted(p.parent for p in runs_root.rglob("meta.json"))


@pytest.fixture
def runs_root(tmp_path):
    return tmp_path / "runs"


# AC-10

def test_two_repeats_reseed_between_them(agent_overrides, agent_overrides_process, sim, tmp_path, runs_root):
    sim.script(*[say(creds("plan-upgrade")), check(False), say("yes"), check(True)] * 2)
    code, out = run(experiment(tmp_path, ["plan-upgrade"], repeats=2), agent_overrides_process, runs_root)
    assert code == 0, out
    found = dirs(runs_root)
    cfg = config.load({"runtime": "scripted_correct"})
    metas = [rundir.read(d, "meta") for d in found]
    assert found == [rundir.path(runs_root, "scripted_correct", cfg.hash, cfg["models"]["reply"]["id"],
                                 metas[0]["run_id"], "plan-upgrade", r) for r in (1, 2)]
    assert all(set(f"{n}.json" for n in rundir.HARNESS_FILES) <= {p.name for p in d.iterdir()} for d in found)
    assert metas[0]["fingerprint"] == metas[1]["fingerprint"]
    assert [m["end"] for m in metas] == ["satisfied", "satisfied"]
    assert {m["run_id"] for m in metas} == {metas[0]["run_id"]} and metas[0]["run_id"].endswith("-test-exp")
    for d in found:
        scores = rundir.read(d, "scores")
        assert scores["checks"]["plan"] == "pass" and scores["pass"]
        assert len(rundir.read(d, "activity")["plan_changes"]) == 1
        turns = rundir.read(d, "turns")
        assert [t["sent"] for t in turns] == [True, True, False]
        assert turns[0]["goal_check"] is None and turns[1]["goal_check"]["met"] is False
        assert turns[2]["message"] is None and turns[2]["status"] == "satisfied" and turns[2]["goal_check"]["met"]
        assert rundir.read(d, "conversation")["run_id"] == metas[0]["run_id"]
        assert list(rundir.read(d, "scenario")["knows"])[:2] == ["account_number", "postal_code"]
    assert "2 of 2 passed" in out
    assert len(sim.requests) == 8 and sim.remaining == 0


def test_meta_records_the_code_hash_and_every_prompt_hash(agent_overrides, agent_overrides_process, sim, tmp_path,
                                                         runs_root):
    sim.script(say(f"I want to stop my service. {creds('escalate-cancellation')}"))
    code, out = run(experiment(tmp_path, ["escalate-cancellation"]), agent_overrides_process, runs_root)
    assert code == 0, out
    [d] = dirs(runs_root)
    meta = rundir.read(d, "meta")
    cfg = config.load({"runtime": "scripted_correct"})
    assert meta["code_sha256"] == codehash.code_sha256()
    assert set(meta["prompt_sha256"]) == set(cfg["prompts"])
    assert meta["prompt_sha256"]["system"] == hashlib.sha256(cfg.prompt_path("system").read_bytes()).hexdigest()


def test_a_different_agent_code_hash_stops_before_the_first_conversation(agent_overrides, agent_overrides_process,
                                                                        sim, tmp_path, runs_root, monkeypatch):
    monkeypatch.setattr(harness.codehash, "code_sha256", lambda root=None: "sha256:edited-after-the-agent-started")
    code, out = run(experiment(tmp_path, ["escalate-cancellation"]), agent_overrides_process, runs_root)
    assert code == 1 and "code hash" in out and "recreate the agent" in out
    assert dirs(runs_root) == [] and sim.requests == []


def test_a_handoff_ends_without_asking_the_simulator_again(agent_overrides, agent_overrides_process, sim, tmp_path,
                                                          runs_root):
    sim.script(say(f"I want to stop my service. {creds('escalate-cancellation')}"), say("never sent"))
    code, out = run(experiment(tmp_path, ["escalate-cancellation"]), agent_overrides_process, runs_root)
    assert code == 0, out
    [d] = dirs(runs_root)
    assert rundir.read(d, "meta")["end"] == "handoff"
    assert len(sim.requests) == 1 and sim.remaining == 1
    assert rundir.read(d, "scores")["pass"]


def test_max_turns(agent_overrides, agent_overrides_process, sim, tmp_path, runs_root):
    sim.script(*[say("Hello?"), check(False)] * 3)
    code, out = run(experiment(tmp_path, ["plan-upgrade"], max_turns=2), agent_overrides_process, runs_root)
    assert code == 0, out
    [d] = dirs(runs_root)
    assert rundir.read(d, "meta")["end"] == "max_turns"
    assert [t["sent"] for t in rundir.read(d, "turns")] == [True, True]
    assert len(sim.requests) == 4


def test_a_simulator_error_ends_the_conversation(agent_overrides, agent_overrides_process, sim, tmp_path, runs_root):
    sim.script(fa.text("Hi there"))
    code, out = run(experiment(tmp_path, ["plan-upgrade"]), agent_overrides_process, runs_root)
    assert code == 0, out
    [d] = dirs(runs_root)
    meta = rundir.read(d, "meta")
    assert meta["end"] == "simulator_error" and "customer_turn" in meta["error"]
    assert rundir.read(d, "turns") == []


def test_the_same_experiment_twice_keeps_both_runs(agent_overrides, agent_overrides_process, sim, tmp_path,
                                                  runs_root, monkeypatch):
    path = experiment(tmp_path, ["escalate-cancellation"], repeats=2)
    ids = iter(["20261022T000000Z-test-exp", "20261022T000001Z-test-exp"])
    monkeypatch.setattr(harness, "run_id_for", lambda name: next(ids))
    sim.script(*[say(creds("escalate-cancellation"))] * 4)
    assert run(path, agent_overrides_process, runs_root)[0] == 0
    assert run(path, agent_overrides_process, runs_root)[0] == 0
    found = dirs(runs_root)
    assert len(found) == 4 and len({d.parent.parent for d in found}) == 2
    assert [len(rundir.find(runs_root, rid)) for rid in ("20261022T000000Z-test-exp",
                                                         "20261022T000001Z-test-exp")] == [2, 2]


def test_an_existing_directory_stops_the_run_unless_replace(agent_overrides, agent_overrides_process, sim, tmp_path,
                                                           runs_root, monkeypatch):
    # Only a repeated run id can collide now; the guard stays for that.
    monkeypatch.setattr(harness, "run_id_for", lambda name: "20261022T000000Z-test-exp")
    path = experiment(tmp_path, ["escalate-cancellation"])
    sim.script(say(creds("escalate-cancellation")))
    assert run(path, agent_overrides_process, runs_root)[0] == 0
    [d] = dirs(runs_root)
    before = (d / "meta.json").read_text()
    code, out = run(path, agent_overrides_process, runs_root)
    assert code == 1 and "--replace" in out
    assert (d / "meta.json").read_text() == before and len(sim.requests) == 1
    sim.script(say(creds("escalate-cancellation")))
    code, out = run(path, agent_overrides_process, runs_root, replace=True)
    assert code == 0, out
    assert json.loads((d / "meta.json").read_text())["conversation_id"] != json.loads(before)["conversation_id"]


def test_a_duplicate_scenario_id_stops_the_run(sim, tmp_path, runs_root):
    path = experiment(tmp_path, ["plan-upgrade", "plan-upgrade"])
    out = io.StringIO()
    assert harness.run(path, runs_root=runs_root, backend_url=BACKEND_URL, out=out) == 1
    assert "more than once" in out.getvalue() and dirs(runs_root) == [] and sim.requests == []


# AC-11

@pytest.fixture
def agent_without_overrides(fake_server):
    from agent.tests.conftest import AGENT_PORT, AgentProcess
    proc = AgentProcess(fake_server, port=AGENT_PORT + 2)
    proc.start()
    yield proc
    proc.stop()


def test_overrides_refused_stops_the_run(agent_without_overrides, sim, tmp_path, runs_root):
    code, out = run(experiment(tmp_path, ["plan-upgrade"]), agent_without_overrides, runs_root)
    assert code == 1
    assert "403 overrides_disabled" in out and "AGENT_ALLOW_OVERRIDES=1" in out
    assert dirs(runs_root) == [] and sim.requests == []


def test_a_config_hash_mismatch_stops_the_run(agent_overrides, agent_overrides_process, sim, tmp_path, runs_root,
                                              monkeypatch):
    real = config.load
    monkeypatch.setattr(harness.agent_config, "load",
                        lambda overrides=None, base=None: dataclasses.replace(real(overrides, base), hash="sha256:other"))
    code, out = run(experiment(tmp_path, ["plan-upgrade"]), agent_overrides_process, runs_root)
    assert code == 1 and "config hash" in out
    assert dirs(runs_root) == [] and sim.requests == []


def test_a_changed_fingerprint_stops_the_run(agent_overrides, agent_overrides_process, sim, tmp_path, runs_root,
                                             monkeypatch):
    real = harness.Backend.reseed
    calls = iter(["", "different"])

    def reseed(self):
        fingerprint = real(self)
        return fingerprint + next(calls)

    monkeypatch.setattr(harness.Backend, "reseed", reseed)
    sim.script(say(creds("escalate-cancellation")))
    code, out = run(experiment(tmp_path, ["escalate-cancellation"], repeats=2), agent_overrides_process, runs_root)
    assert code == 1 and "fingerprint changed" in out
    assert [rundir.read(d, "meta")["repeat"] for d in dirs(runs_root)] == [1]
