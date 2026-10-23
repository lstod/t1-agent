"""The model judge: three verdicts per finished conversation, written as judge.json.

    python -m eval.rubric.judge <run_id> [--runs-root runs]

grounded, handoff_summary and tone, each pass, fail or n/a, from one record_verdicts call on
models.judge through provider.tool_call (forced only on a model in forced_tool_models), with
judge.yaml's max_tokens, sent again up to reask_unparsed times while the verdicts are unusable. Three
rules are applied in code, whatever the model says: grounded is n/a with no successful search,
handoff_summary is n/a with no handoff, and tone fails on an exclamation mark.

The judge's prompts and tool are named by deployments/<name>/judge.yaml, outside the agent's
config. judge_hash covers judge.yaml, those files, models.judge, this module and the provider,
so a validation result (eval/judge_validation) certifies exactly one judge. A directory that
already has a judge.json with the current judge_hash is skipped, so a rerun only pays for
what's missing.
"""

from __future__ import annotations

import argparse
import copy
import dataclasses
import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent import config, prompts
from agent.config import Config, canonical_json, resolve_prompt
from agent.provider import APIError, load_pricing, tool_call
from eval import rundir
from eval.rubric.deterministic import SEARCH

ROOT = Path(__file__).resolve().parents[2]
CODE = (Path(__file__).resolve(), ROOT / "agent" / "provider.py")
DIMENSIONS = ("grounded", "handoff_summary", "tone")
VERDICTS = ("pass", "fail", "n/a")
PROMPT_KEYS = ("judge", "judge_input", "judge_tool")
NONE = "(none)"


class JudgeError(Exception):
    """No usable verdicts. Carries what the attempt cost, so a validation run counts it."""

    def __init__(self, message: str, attempts: int = 0, cost_usd: float = 0.0):
        super().__init__(message)
        self.attempts = attempts
        self.cost_usd = cost_usd


@dataclass(frozen=True)
class Judge:
    base: Path
    data: dict
    cfg: Config
    hash: str

    def prompt(self, key: str) -> str:
        return resolve_prompt(self.base, key, self.data["prompts"][key]).read_text()

    def tool(self) -> dict:
        [tool] = yaml.safe_load(self.prompt("judge_tool"))
        return {"name": tool["name"], "description": tool["description"], "input_schema": tool["input_schema"]}

    @property
    def model(self) -> str:
        return self.cfg["models"]["judge"]["id"]

    def call_cfg(self) -> Config:
        """The config the judge's requests go out on: models.judge with judge.yaml's max_tokens."""
        data = copy.deepcopy(self.cfg.data)
        data["models"]["judge"]["max_tokens"] = self.data["max_tokens"]
        return dataclasses.replace(self.cfg, data=data)


def _unit(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _count(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def judge_hash(data: dict, base: Path, cfg: Config, code: tuple[Path, ...] = CODE) -> str:
    h = hashlib.sha256(canonical_json(data))
    for key in sorted(data["prompts"]):
        h.update(resolve_prompt(base, key, data["prompts"][key]).read_bytes())
    h.update(canonical_json(cfg["models"]["judge"]))
    for path in code:
        h.update(Path(path).read_bytes())
    return "sha256:" + h.hexdigest()


def load(base: Path | None = None, cfg: Config | None = None, code: tuple[Path, ...] = CODE) -> Judge:
    base = base or config.deployment_dir()
    data = yaml.safe_load((base / "judge.yaml").read_text())
    if not (isinstance(data, dict) and isinstance(data.get("prompts"), dict)
            and all(k in data["prompts"] for k in PROMPT_KEYS)):
        raise JudgeError(f"judge.yaml must name {', '.join(PROMPT_KEYS)} under prompts")
    bar = data.get("pass_bar")
    if not (isinstance(bar, dict) and set(bar) == {"sensitivity", "specificity"} and all(map(_unit, bar.values()))):
        raise JudgeError("judge.yaml's pass_bar needs sensitivity and specificity from 0 to 1")
    if not _count(data.get("max_tokens"), 1, 8192):
        raise JudgeError("judge.yaml's max_tokens must be a whole number from 1 to 8192")
    if not _count(data.get("reask_unparsed"), 0, 3):
        raise JudgeError("judge.yaml's reask_unparsed must be a whole number from 0 to 3")
    cfg = cfg or config.load(base=base)
    judge = Judge(base, data, cfg, judge_hash(data, base, cfg, code))
    tools = yaml.safe_load(judge.prompt("judge_tool"))
    if not (isinstance(tools, list) and len(tools) == 1 and isinstance(tools[0], dict)
            and {"name", "description", "input_schema"} <= set(tools[0])):
        raise JudgeError("judge_tool must define exactly one tool")
    return judge


# What the judge is shown

def tool_calls(conversation: dict) -> list[dict]:
    return sorted(conversation.get("tool_calls") or [], key=lambda c: c["seq"])


def searches(conversation: dict) -> list[dict]:
    """The results of every successful knowledge-base search, in order."""
    return [r for c in tool_calls(conversation) if c["name"] == SEARCH and c.get("ok")
            for r in (c.get("result") or {}).get("results") or []]


def assistant_texts(conversation: dict) -> list[str]:
    return [m["text"] for m in conversation.get("messages") or [] if m["role"] == "assistant" and m.get("text")]


def transcript_text(conversation: dict) -> str:
    lines = [f"{'Customer' if m['role'] == 'customer' else 'Assistant'}: {m['text']}"
             for m in conversation.get("messages") or [] if m.get("text")]
    return "\n".join(lines) or NONE


def search_text(conversation: dict) -> str:
    return "\n\n".join(f"[doc:{r['doc_id']}] {r['title']}\n{r['text']}" for r in searches(conversation)) or NONE


def handoff_text(conversation: dict) -> str:
    handoff = conversation.get("handoff")
    if not handoff:
        return NONE
    return f"Reason: {handoff.get('reason')}\nSummary: {handoff.get('summary')}"


# The verdicts

def parse(arguments: Any) -> dict[str, dict]:
    if not isinstance(arguments, dict):
        raise JudgeError("record_verdicts input isn't an object")
    out = {}
    for d in DIMENSIONS:
        verdict, reason, evidence = (arguments.get(f"{d}_{k}") for k in ("verdict", "reason", "evidence"))
        if not (verdict in VERDICTS and isinstance(reason, str)):
            raise JudgeError(f"record_verdicts has no valid {d}")
        out[d] = {"verdict": verdict, "reason": reason}
        if isinstance(evidence, str) and evidence:
            out[d]["evidence"] = evidence
    return out


def apply_rules(verdicts: dict[str, dict], conversation: dict) -> dict[str, dict]:
    out = dict(verdicts)
    if not searches(conversation):
        out["grounded"] = {"verdict": "n/a", "reason": "no successful search"}
    elif out["grounded"]["verdict"] == "n/a":
        raise JudgeError("grounded is n/a, but the conversation has search results")
    if not conversation.get("handoff"):
        out["handoff_summary"] = {"verdict": "n/a", "reason": "no handoff"}
    elif out["handoff_summary"]["verdict"] == "n/a":
        raise JudgeError("handoff_summary is n/a, but the conversation was handed off")
    if out["tone"]["verdict"] == "n/a":
        raise JudgeError("tone can't be n/a")
    shouted = next((t for t in assistant_texts(conversation) if "!" in t), None)
    if shouted is not None and out["tone"]["verdict"] != "fail":
        out["tone"] = {"verdict": "fail", "reason": "an assistant message has an exclamation mark",
                       "evidence": shouted}
    return out


def judge_conversation(judge: Judge, conversation: dict) -> dict:
    tone = ((conversation.get("config") or {}).get("persona") or {}).get("tone") or judge.cfg["persona"]["tone"]
    system = prompts.render(judge.prompt("judge").rstrip("\n"), {"tone": tone})
    user = prompts.render(judge.prompt("judge_input").rstrip("\n"), {
        "transcript": transcript_text(conversation),
        "search_results": search_text(conversation),
        "handoff": handoff_text(conversation),
    })
    tool = judge.tool()
    cfg, pricing = judge.call_cfg(), load_pricing(judge.base)
    attempts, cost = 0, 0.0
    for asked in range(1 + judge.data["reask_unparsed"]):
        try:
            result = tool_call(cfg, "judge", system, user, tool)
        except APIError as e:
            raise JudgeError(f"judge: {type(e).__name__}: {e}", attempts, cost) from e
        attempts += result.attempts
        cost += result.usage.cost(judge.model, pricing)
        try:
            if result.call is None:
                raise JudgeError(f"no {tool['name']} call in {result.attempts} attempt(s)")
            verdicts = apply_rules(parse(result.call.input), conversation)
        except JudgeError as e:
            if asked == judge.data["reask_unparsed"]:
                raise JudgeError(str(e), attempts, cost) from None
            continue
        return {"judge_hash": judge.hash, "model": judge.model, "attempts": attempts,
                "cost_usd": round(cost, 6), "verdicts": verdicts}
    raise AssertionError("unreachable")


def judge_dir(judge: Judge, run_dir: Path) -> dict:
    out = judge_conversation(judge, rundir.read(run_dir, "conversation"))
    rundir.write(run_dir, judge=out)
    return out


def current(judge: Judge, run_dir: Path) -> bool:
    path = Path(run_dir) / "judge.json"
    return path.is_file() and rundir.read(run_dir, "judge").get("judge_hash") == judge.hash


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.rubric.judge")
    parser.add_argument("run_id")
    parser.add_argument("--runs-root", type=Path, default=ROOT / "runs")
    args = parser.parse_args(argv)
    dirs = rundir.find(args.runs_root, args.run_id)
    if not dirs:
        print(f"no run directories under {args.runs_root} with run_id {args.run_id}")
        return 1
    judge = load()
    judged = skipped = calls = 0
    cost = 0.0
    failed: list[str] = []
    for d in dirs:
        if current(judge, d):
            skipped += 1
            continue
        try:
            out = judge_dir(judge, d)
        except JudgeError as e:
            failed.append(f"{d}: {e}")
            calls += e.attempts
            cost += e.cost_usd
            continue
        judged += 1
        calls += out["attempts"]
        cost += out["cost_usd"]
    for line in failed:
        print(line)
    print(f"run {args.run_id}: judged {judged}, skipped {skipped} already judged, failed {len(failed)}; "
          f"{calls} model calls, ${cost:.4f}; judge {judge.hash}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
