"""The eval harness: runs an experiment file, one conversation at a time.

    python -m eval.harness eval/experiments/<name>.yaml [--replace] [--runs-root runs]

For each scenario in id order, then each repeat: reseed the backend, render the scenario from
its plant, start a conversation, and alternate the simulated customer and the agent until the
goal check finds the customer's goal met, the customer gives up, the agent hands off or fails,
the simulator fails, or max_turns customer messages have been answered. Then score it and write
its run directory.

The harness loads the config itself and requires the agent's config hash to match, so the
simulator's model and prompts are the ones the run is filed under. It also requires the agent's
code hash to match its own, so an agent started before a code edit can't mix code into a run,
and records both, with each prompt file's SHA-256, in meta.json. It talks to the agent and the
backend over HTTP only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml

from agent import codehash
from agent import config as agent_config
from eval import rundir, scenario, simulator
from eval.rubric import deterministic

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "eval" / "scenarios"
HTTP_WAIT_SECONDS = 120


class Stop(Exception):
    """Ends the run with exit 1 before anything else is scored."""


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run_id_for(name: str) -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + name


def prompt_sha256(cfg: agent_config.Config) -> dict[str, str]:
    """{prompt key: SHA-256 of its file} for every prompt the effective config names."""
    return {key: hashlib.sha256(cfg.prompt_path(key).read_bytes()).hexdigest() for key in sorted(cfg["prompts"])}


def load_experiment(path: Path) -> dict:
    data = yaml.safe_load(Path(path).read_text())
    if not isinstance(data, dict) or not isinstance(data.get("name"), str) or not data["name"]:
        raise Stop(f"{path}: an experiment needs a name")
    overrides = data.get("overrides") or {}
    repeats = data.get("repeats")
    scenarios = data.get("scenarios", "all")
    if not isinstance(overrides, dict):
        raise Stop(f"{path}: overrides must be a mapping")
    if not isinstance(repeats, int) or isinstance(repeats, bool) or repeats < 1:
        raise Stop(f"{path}: repeats must be a positive integer")
    if scenarios != "all" and not (isinstance(scenarios, list) and all(isinstance(s, str) for s in scenarios)):
        raise Stop(f"{path}: scenarios must be 'all' or a list of ids")
    if scenarios != "all" and len(set(scenarios)) != len(scenarios):
        raise Stop(f"{path}: scenarios lists an id more than once")
    return {"name": data["name"], "overrides": overrides, "repeats": repeats, "scenarios": scenarios}


class Backend:
    def __init__(self, url: str):
        self.http = httpx.Client(base_url=url, timeout=HTTP_WAIT_SECONDS)

    def get(self, path: str, **params: Any) -> Any:
        resp = self.http.get(path, params=params or None)
        resp.raise_for_status()
        return resp.json()

    def reseed(self) -> str:
        resp = self.http.post("/internal/reseed")
        resp.raise_for_status()
        return resp.json()["fingerprint"]

    def planted(self) -> dict[str, dict]:
        return {p["scenario"]: p for p in self.get("/internal/planted")}

    def plant(self, sid: str) -> dict:
        return self.get(f"/internal/planted/{sid}")

    def expected(self, sid: str) -> dict:
        return self.get("/internal/expected", scenario=sid)

    def activity(self, account: str) -> dict:
        return self.get(f"/internal/accounts/{account}/activity")


def parse_sse(raw: str) -> list[tuple[str, dict]]:
    events = []
    for frame in raw.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if ": " in line)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields.get("data") or "{}")))
    return events


class Agent:
    def __init__(self, url: str):
        self.http = httpx.Client(base_url=url, timeout=HTTP_WAIT_SECONDS)

    def create(self, sid: str, run_id: str, overrides: dict) -> dict:
        body: dict[str, Any] = {"scenario": sid, "run_id": run_id}
        if overrides:
            body["overrides"] = overrides
        resp = self.http.post("/conversations", json=body)
        if resp.status_code == 403:
            raise Stop(f"POST /conversations returned 403 {resp.json().get('error')}: "
                       "start the agent with AGENT_ALLOW_OVERRIDES=1")
        if resp.status_code != 201:
            raise Stop(f"POST /conversations returned {resp.status_code}: {resp.text}")
        return resp.json()

    def send(self, cid: str, text: str) -> tuple[int, list[tuple[str, dict]], int]:
        """(HTTP status, events, latency in ms until the stream ended)."""
        start = time.monotonic()
        resp = self.http.post(f"/conversations/{cid}/messages", json={"text": text})
        latency = int((time.monotonic() - start) * 1000)
        return resp.status_code, parse_sse(resp.text) if resp.status_code == 200 else [], latency

    def record(self, cid: str) -> dict:
        resp = self.http.get(f"/conversations/{cid}")
        resp.raise_for_status()
        return resp.json()


def converse(agent: Agent, cfg: agent_config.Config, cid: str, rendered: scenario.RenderedScenario) -> tuple[str, list[dict], str | None]:
    """The turn loop. Returns (end, turns, error detail)."""
    transcript: list[dict] = []
    turns: list[dict] = []
    sent = 0
    while True:
        check = None
        if sent:
            try:
                g = simulator.goal_check(cfg, rendered, transcript)
            except simulator.SimulatorError as e:
                return "simulator_error", turns, str(e)
            check = {"met": g.met, "reason": g.reason, "usage": g.usage.as_dict(),
                     "cost_usd": simulator.cost(cfg, g.usage), "latency_ms": g.latency_ms, "attempts": g.attempts}
            if g.met:
                turns.append({"message": None, "status": "satisfied", "sent": False, "leaks": [], "usage": None,
                              "cost_usd": 0.0, "latency_ms": None, "agent_latency_ms": None, "goal_check": check})
                return "satisfied", turns, None
        if sent >= cfg["max_turns"]:
            return "max_turns", turns, None
        try:
            t = simulator.next_turn(cfg, rendered, transcript)
        except simulator.SimulatorError as e:
            return "simulator_error", turns, str(e)
        entry = {"message": t.message, "status": t.status, "sent": False, "leaks": t.leaks,
                 "usage": t.usage.as_dict(), "cost_usd": simulator.cost(cfg, t.usage), "latency_ms": t.latency_ms,
                 "attempts": t.attempts, "agent_latency_ms": None, "goal_check": check}
        turns.append(entry)
        if t.status != "continue":
            return t.status, turns, None
        try:
            status, events, latency = agent.send(cid, t.message)
        except httpx.HTTPError as e:
            return "agent_error", turns, f"POST messages failed: {type(e).__name__}: {e}"
        entry.update(sent=True, agent_latency_ms=latency)
        sent += 1
        if status != 200:
            return "agent_error", turns, f"POST messages returned {status}"
        transcript.append({"role": "customer", "text": t.message})
        transcript += [{"role": "assistant", "text": d["text"]} for kind, d in events if kind == "message"]
        done = next((d for kind, d in events if kind == "done"), {"status": "error", "error": "no done event"})
        if done.get("status") == "handed_off":
            return "handoff", turns, None
        if done.get("status") == "error":
            return "agent_error", turns, str(done.get("error"))


def run(experiment_path: Path, *, replace: bool = False, runs_root: Path = ROOT / "runs",
        agent_url: str | None = None, backend_url: str | None = None, out=sys.stdout) -> int:
    def say(line: str) -> None:
        print(line, file=out, flush=True)

    try:
        exp = load_experiment(experiment_path)
        backend = Backend(backend_url or os.environ.get("BACKEND_URL", "http://backend:8080"))
        agent = Agent(agent_url or os.environ.get("AGENT_URL", "http://agent:8000"))
        plants = backend.planted()
        ids = sorted(plants) if exp["scenarios"] == "all" else sorted(exp["scenarios"])
        if unknown := [s for s in ids if s not in plants]:
            raise Stop(f"not planted scenarios: {', '.join(unknown)}")
        cfg = agent_config.load(exp["overrides"] or None)
        runtime, reply_model = cfg["runtime"], cfg["models"]["reply"]["id"]
        models = {step: m["id"] for step, m in cfg["models"].items()}
        code = codehash.code_sha256()
        prompt_hashes = prompt_sha256(cfg)
        run_id = run_id_for(exp["name"])
        dirs = {(s, r): rundir.path(runs_root, runtime, cfg.hash, reply_model, run_id, s, r)
                for s in ids for r in range(1, exp["repeats"] + 1)}
        existing = [d for d in dirs.values() if d.exists()]
        if existing and not replace:
            raise Stop(f"{len(existing)} run directories already exist, for example {existing[0]}; "
                       "pass --replace to rerun the whole experiment")
        say(f"run {run_id}: {exp['name']}, {runtime}, {cfg.hash}, simulator {models['simulator']}, "
            f"{len(ids)} scenarios x {exp['repeats']}")

        reference = None
        passes = 0
        agent_cost = sim_cost = 0.0
        for sid in ids:
            path = SCENARIOS / f"{sid}.yaml"
            data = scenario.load(path)
            scenario_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            for repeat in range(1, exp["repeats"] + 1):
                fingerprint = backend.reseed()
                reference = reference or fingerprint
                if fingerprint != reference:
                    raise Stop(f"reseed fingerprint changed from {reference} to {fingerprint}")
                plant, expected = backend.plant(sid), backend.expected(sid)
                rendered = scenario.render(data, plant)
                started = utc()
                conv = agent.create(sid, run_id, exp["overrides"])
                if conv["config_hash"] != cfg.hash:
                    raise Stop(f"the agent's config hash {conv['config_hash']} differs from the harness's {cfg.hash}")
                if conv.get("code_sha256") != code:
                    raise Stop(f"the agent's code hash {conv.get('code_sha256')} differs from the harness's {code}: "
                               "recreate the agent so it runs the code on disk")
                end, turns, error = converse(agent, cfg, conv["id"], rendered)
                record = agent.record(conv["id"])
                activity = backend.activity(plant["account_number"])
                meta = {"run_id": run_id, "experiment": exp["name"], "scenario": sid, "repeat": repeat,
                        "runtime": runtime, "config_hash": cfg.hash, "code_sha256": code,
                        "prompt_sha256": prompt_hashes, "models": models, "fingerprint": fingerprint,
                        "scenario_sha256": scenario_sha, "conversation_id": conv["id"], "started_at": started,
                        "ended_at": utc(), "end": end}
                if error:
                    meta["error"] = error
                d = dirs[(sid, repeat)]
                if d.exists():
                    shutil.rmtree(d)
                rundir.write(d, meta=meta, scenario=rendered.as_dict(), expected={"plant": plant, "expected": expected},
                             conversation=record, activity=activity, turns=turns)
                scores = deterministic.score(d)
                rundir.write(d, scores=scores)
                passes += scores["pass"]
                agent_cost += scores["agent_cost_usd"] or 0.0
                sim_cost += scores["simulator_cost_usd"]
                failed = [k for k, v in scores["checks"].items() if v == "fail"]
                say(f"{sid} {repeat} {end} {'pass' if scores['pass'] else 'fail ' + ','.join(failed)}"
                    + (f" leaks={scores['leaks']}" if scores["leaks"] else "") + (f" ({error})" if error else ""))
        total = len(dirs)
        say(f"run {run_id}: {passes} of {total} passed; agent ${agent_cost:.4f}, simulator ${sim_cost:.4f}, "
            f"total ${agent_cost + sim_cost:.4f}")
        return 0
    except Stop as e:
        say(str(e))
        return 1
    except (httpx.HTTPError, scenario.ScenarioError, agent_config.OverrideError) as e:
        say(f"run stopped: {type(e).__name__}: {e}")
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.harness")
    parser.add_argument("experiment", type=Path)
    parser.add_argument("--replace", action="store_true", help="rerun the whole experiment over existing directories")
    parser.add_argument("--runs-root", type=Path, default=ROOT / "runs")
    args = parser.parse_args(argv)
    return run(args.experiment, replace=args.replace, runs_root=args.runs_root)


if __name__ == "__main__":
    sys.exit(main())
