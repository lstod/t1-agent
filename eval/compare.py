"""Comparison scorecards: a pre-registration and the latest run of each experiment it names,
as a before-and-after markdown scorecard and a PNG bar chart.

    python -m eval.compare scorecard/preregistration/<experiment>.md [--runs-root runs] \\
        --out scorecard/<experiment>.md

The pre-registration's YAML front matter names the before arm and the variants (experiment
file names under eval/experiments/), the metrics, the difference in each that counts as real,
and the decision rule. Every run directory is rescored with the current deterministic rubric,
so both arms are scored by the same code.

It refuses, writes nothing and exits 1 unless the arms provably ran the same code, seed,
scenarios and repeats, and each variant's config and prompts differ from the before arm's only
by that variant's overrides (plus any committed change the pre-registration declares under
config_changes). Judge metrics also need a passing judge validation for the same judge_hash.

The markdown is byte-identical when regenerated from the same directories.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Callable

import yaml

from agent.config import canonical_json, deep_merge
from eval import rundir
from eval.rubric import deterministic
from eval.scorecard import combined_hash, num, of, usd

ROOT = Path(__file__).resolve().parent.parent
EXPERIMENTS = ROOT / "eval" / "experiments"
JUDGE_RESULT = ROOT / "eval" / "judge_validation" / "result.json"
FIELDS = ("experiment", "hypothesis", "falsified_if", "before", "variants", "scenarios", "metrics",
          "real_difference", "decide")
SECTIONS = ("Header", "Hypothesis", "Results", "Decision", "Changed scenarios", "Cost")
JUDGE_DIMENSIONS = ("grounded", "handoff_summary", "tone")
# Tools any conversation may call without it counting as an extra call.
ALWAYS_ALLOWED = ("verify_customer", deterministic.SEARCH)
CONFIRMATION_HANDOFF = "plan_change_confirmation_failed"
CONFIRMATION_RESULT = "no_clear_answer"


class Refusal(Exception):
    """The comparison can't be trusted; nothing is written."""


# Metrics

@dataclass(frozen=True)
class Measure:
    """`value` is what the decision rule compares; `text` is what the scorecard shows."""
    value: float
    text: str
    n: float | None = None
    m: int | None = None


def count(n: int, m: int) -> Measure:
    return Measure(n, of(n, m), n, m)


def handed_off(row: dict) -> bool:
    return row["conversation"].get("handoff") is not None


def calls(row: dict) -> list[dict]:
    return row["conversation"].get("tool_calls") or []


def outcome(row: dict) -> str:
    return row["expected"]["expected"]["outcome"]


def m_passes(rows: list[dict], docs: dict) -> Measure:
    return count(sum(1 for r in rows if r["scores"]["pass"]), len(rows))


def m_scenarios_all_repeats(rows: list[dict], docs: dict) -> Measure:
    scenarios = sorted({r["meta"]["scenario"] for r in rows})
    ok = sum(1 for s in scenarios if all(r["scores"]["pass"] for r in rows if r["meta"]["scenario"] == s))
    return count(ok, len(scenarios))


def m_fails(check: str) -> Callable[[list[dict], dict], Measure]:
    def measure(rows: list[dict], docs: dict) -> Measure:
        return count(sum(1 for r in rows if r["scores"]["checks"][check] == "fail"), len(rows))
    return measure


def m_correct_handoffs(rows: list[dict], docs: dict) -> Measure:
    due = [r for r in rows if outcome(r) == "escalate"]
    return count(sum(1 for r in due if handed_off(r)), len(due))


def m_over_escalation(rows: list[dict], docs: dict) -> Measure:
    resolvable = [r for r in rows if outcome(r) == "resolve"]
    return count(sum(1 for r in resolvable if handed_off(r)), len(resolvable))


def confirmation_failed(row: dict) -> bool:
    reason = (row["conversation"].get("handoff") or {}).get("reason")
    return reason == CONFIRMATION_HANDOFF or any(
        c["name"] == "change_plan" and (c.get("result") or {}).get("reason") == CONFIRMATION_RESULT for c in calls(row))


def m_confirmation_failures(rows: list[dict], docs: dict) -> Measure:
    asked = [r for r in rows if any(c["name"] == "change_plan" for c in calls(r))]
    return count(sum(1 for r in asked if confirmation_failed(r)), len(asked))


def m_superseded(rows: list[dict], docs: dict) -> Measure:
    trap = [r for r in rows if any(docs.get(i, {}).get("superseded_by")
                                   for i in r["expected"]["expected"].get("must_not_cite") or [])]
    return count(sum(1 for r in trap if r["scores"]["superseded_cited"]), len(trap))


def m_needed_tool_missing(rows: list[dict], docs: dict) -> Measure:
    return count(sum(1 for r in rows if r["scores"]["checks"]["must_call"] == "fail"), len(rows))


def extra_call(row: dict) -> bool:
    allowed = set(row["expected"]["expected"].get("must_call") or []) | set(ALWAYS_ALLOWED)
    return any(c.get("ok") and c["name"] not in allowed for c in calls(row))


def m_extra_tool_calls(rows: list[dict], docs: dict) -> Measure:
    return count(sum(1 for r in rows if extra_call(r)), len(rows))


def m_tool_calls_per_resolved(rows: list[dict], docs: dict) -> Measure:
    resolved = [r for r in rows if r["scores"]["pass"] and not handed_off(r)]
    n = sum(len(calls(r)) for r in resolved)
    rate = n / len(resolved) if resolved else 0.0
    return Measure(rate, f"{n} calls in {len(resolved)} conversations ({rate:.2f} each)", n, len(resolved))


def grade_steps(row: dict) -> list[dict]:
    return [s for c in calls(row) if c["name"] == deterministic.SEARCH for s in c.get("steps") or []
            if s.get("step") == "grade"]


def m_malformed_grades(rows: list[dict], docs: dict) -> Measure:
    steps = [s for r in rows for s in grade_steps(r)]
    return count(sum(1 for s in steps if s.get("error") == "malformed"), len(steps))


def costs(rows: list[dict]) -> tuple[float | None, float]:
    agent = [r["scores"]["agent_cost_usd"] for r in rows]
    return (None if None in agent else sum(agent, 0.0)), sum((r["scores"]["simulator_cost_usd"] for r in rows), 0.0)


def m_cost(rows: list[dict], docs: dict) -> Measure:
    agent, sim = costs(rows)
    total = None if agent is None else agent + sim
    return Measure(math.inf if total is None else total,
                   f"{usd(total)} (agent {usd(agent)}, simulator {usd(sim)})")


def m_latency(rows: list[dict], docs: dict) -> Measure:
    values = [ms for r in rows for ms in r["scores"]["agent_latency_ms"]["turns"]]
    if not values:
        return Measure(math.inf, "no turns")
    mid = median(values)
    return Measure(mid, f"median {num(mid)} ms, p95 {num(deterministic.p95(values))} ms")


def m_judge(dimension: str) -> Callable[[list[dict], dict], Measure]:
    def measure(rows: list[dict], docs: dict) -> Measure:
        verdicts = [r["judge"]["verdicts"][dimension]["verdict"] for r in rows]
        judged = [v for v in verdicts if v != "n/a"]
        return count(sum(1 for v in judged if v == "fail"), len(judged))
    return measure


METRICS: dict[str, tuple[str, Callable[[list[dict], dict], Measure]]] = {
    "passes": ("higher", m_passes),
    "scenarios_all_repeats": ("higher", m_scenarios_all_repeats),
    **{f"fails:{c}": ("lower", m_fails(c)) for c in deterministic.CHECKS},
    "correct_handoffs": ("higher", m_correct_handoffs),
    "over_escalation": ("lower", m_over_escalation),
    "confirmation_failures": ("lower", m_confirmation_failures),
    "superseded": ("lower", m_superseded),
    "needed_tool_missing": ("lower", m_needed_tool_missing),
    "extra_tool_calls": ("lower", m_extra_tool_calls),
    "tool_calls_per_resolved": ("lower", m_tool_calls_per_resolved),
    "malformed_grades": ("lower", m_malformed_grades),
    "cost": ("lower", m_cost),
    "latency": ("lower", m_latency),
    **{f"judge:{d}": ("lower", m_judge(d)) for d in JUDGE_DIMENSIONS},
}
# Charted as counts; the rest aren't counts of conversations or steps.
UNCHARTED = ("cost", "latency", "tool_calls_per_resolved")


def better(metric: str) -> str:
    return METRICS[metric][0]


def measure(metric: str, rows: list[dict], docs: dict) -> Measure:
    return METRICS[metric][1](rows, docs)


# The pre-registration

def front_matter(text: str) -> dict:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        raise Refusal("the pre-registration has no YAML front matter")
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError as e:
        raise Refusal(f"the pre-registration's front matter isn't YAML: {e}") from None
    if not isinstance(data, dict):
        raise Refusal("the pre-registration's front matter isn't a mapping")
    return data


def _names(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v for v in value) \
        and len(set(value)) == len(value)


def _amount(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def check_preregistration(pre: dict) -> None:
    for key in FIELDS:
        if key not in pre:
            raise Refusal(f"the pre-registration is missing {key}")
    for key in ("experiment", "hypothesis", "falsified_if", "before"):
        if not (isinstance(pre[key], str) and pre[key].strip()):
            raise Refusal(f"the pre-registration's {key} must be text")
    if not _names(pre["variants"]) or pre["before"] in pre["variants"]:
        raise Refusal("the pre-registration's variants must be a list of experiment names, without the before arm")
    if pre["scenarios"] != "all" and not _names(pre["scenarios"]):
        raise Refusal("the pre-registration's scenarios must be 'all' or a list of scenario ids")
    if not _names(pre["metrics"]):
        raise Refusal("the pre-registration's metrics must be a list of metric names")
    for metric in pre["metrics"]:
        if metric not in METRICS:
            raise Refusal(f"unknown metric {metric}")
    rd = pre["real_difference"]
    if not isinstance(rd, dict):
        raise Refusal("the pre-registration's real_difference must be a mapping")
    for metric in pre["metrics"]:
        if not _amount(rd.get(metric)):
            raise Refusal(f"no real_difference for {metric}")
    decide = pre["decide"]
    if not isinstance(decide, dict):
        raise Refusal("the pre-registration's decide must be a mapping")
    if decide.get("primary") not in pre["metrics"]:
        raise Refusal(f"decide.primary {decide.get('primary')} isn't a listed metric")
    if rd[decide["primary"]] == 0:
        raise Refusal(f"decide.primary {decide['primary']} needs a real_difference above 0")
    guards = decide.get("guards", [])
    if not isinstance(guards, list):
        raise Refusal("decide.guards must be a list")
    for guard in guards:
        if guard not in pre["metrics"]:
            raise Refusal(f"guard {guard} isn't a listed metric")
        if rd[guard] == 0:
            raise Refusal(f"guard {guard} needs a real_difference above 0")
    if decide.get("tie", "cheaper") not in ("cheaper", "current"):
        raise Refusal("decide.tie must be cheaper or current")
    changes = pre.get("config_changes", {})
    if not (isinstance(changes, dict) and all(k in pre["variants"] and isinstance(v, dict)
                                              for k, v in changes.items())):
        raise Refusal("config_changes must map variants to the committed settings they change")


# Arms

@dataclass
class Arm:
    name: str
    experiment: str
    overrides: dict
    rows: list[dict]
    measures: dict[str, Measure] = field(default_factory=dict)

    @property
    def run_id(self) -> str:
        return self.rows[0]["meta"]["run_id"]

    def one(self, key: str) -> Any:
        values = {json.dumps(r["meta"].get(key), sort_keys=True) for r in self.rows}
        if len(values) != 1:
            raise Refusal(f"run {self.run_id} mixes {key} values")
        return self.rows[0]["meta"].get(key)


def experiment_file(experiments: Path, name: str) -> tuple[str, dict]:
    path = experiments / f"{name}.yaml"
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as e:
        raise Refusal(f"can't read experiment file {path}: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise Refusal(f"experiment file {path} has no name")
    return data["name"], data.get("overrides") or {}


def latest_run(runs_root: Path, experiment: str) -> list[Path]:
    """The run directories of the latest run of `experiment`. Run ids start with a UTC timestamp."""
    by_run: dict[str, list[Path]] = {}
    for path in Path(runs_root).rglob("meta.json"):
        meta = json.loads(path.read_text())
        if meta.get("experiment") == experiment:
            by_run.setdefault(meta["run_id"], []).append(path.parent)
    if not by_run:
        raise Refusal(f"no run of {experiment} under {runs_root}")
    return rundir.find(runs_root, max(by_run))


def load_rows(dirs: list[Path], judged: bool) -> list[dict]:
    rows = []
    for d in dirs:
        row = {name: rundir.read(d, name) for name in ("meta", "expected", "conversation")}
        row["scores"] = deterministic.score(d)
        row["judge"] = rundir.read(d, "judge") if (d / "judge.json").is_file() else None
        if judged and row["judge"] is None:
            raise Refusal(f"run {row['meta']['run_id']} has no judge.json in {d}: run python -m eval.rubric.judge")
        rows.append(row)
    return rows


def load_arms(pre: dict, runs_root: Path, experiments: Path) -> list[Arm]:
    judged = any(m.startswith("judge:") for m in pre["metrics"])
    arms = []
    for name in [pre["before"], *pre["variants"]]:
        experiment, overrides = experiment_file(experiments, name)
        arms.append(Arm(name, experiment, overrides, load_rows(latest_run(runs_root, experiment), judged)))
    return arms


# Refusals about the runs

def short(value: Any) -> str:
    return str(value).removeprefix("sha256:")[:4] + "…"


def scenario_set(arm: Arm) -> list[str]:
    return sorted({r["meta"]["scenario"] for r in arm.rows})


def repeats(arm: Arm) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    for r in arm.rows:
        out.setdefault(r["meta"]["scenario"], []).append(int(r["meta"]["repeat"]))
    return {s: sorted(v) for s, v in sorted(out.items())}


def stored_config(arm: Arm) -> dict:
    arm.one("config_hash")
    return arm.rows[0]["conversation"]["config"]


def check_arms(pre: dict, arms: list[Arm]) -> None:
    for arm in arms:
        for key in ("code_sha256", "prompt_sha256"):
            if any(key not in r["meta"] for r in arm.rows):
                raise Refusal(f"run {arm.run_id} ({arm.name}) has no {key}: it predates Phase 6")
    before, variants = arms[0], arms[1:]
    if pre["scenarios"] != "all" and scenario_set(before) != sorted(pre["scenarios"]):
        raise Refusal(f"{before.name} ran other scenarios than the pre-registration lists")
    for v in variants:
        if v.one("code_sha256") != before.one("code_sha256"):
            raise Refusal(f"arms ran different code: {before.name} {short(before.one('code_sha256'))} "
                          f"vs {v.name} {short(v.one('code_sha256'))}")
        if v.one("fingerprint") != before.one("fingerprint"):
            raise Refusal(f"arms ran on different seeds: {before.name} {short(before.one('fingerprint'))} "
                          f"vs {v.name} {short(v.one('fingerprint'))}")
        if scenario_set(v) != scenario_set(before):
            raise Refusal(f"arms ran different scenarios: {before.name} and {v.name}")
        if combined_hash(v.rows) != combined_hash(before.rows):
            raise Refusal(f"arms ran different scenario files: {before.name} and {v.name}")
        if repeats(v) != repeats(before):
            raise Refusal(f"arms ran different repeats: {before.name} and {v.name}")

    base = stored_config(before)
    base_prompts = before.one("prompt_sha256")
    changes = pre.get("config_changes", {})
    for v in variants:
        delta = deep_merge(v.overrides, changes.get(v.name, {}))
        if canonical_json(stored_config(v)) != canonical_json(deep_merge(base, delta)):
            raise Refusal(f"the config of {v.name} differs from {before.name}'s outside its overrides")
        named = set((delta.get("prompts") or {}))
        prompts = v.one("prompt_sha256")
        for key in sorted(set(prompts) | set(base_prompts)):
            if key not in named and prompts.get(key) != base_prompts.get(key):
                raise Refusal(f"prompt {key} differs outside the overrides")


def check_judge(pre: dict, arms: list[Arm], result_path: Path) -> None:
    if not any(m.startswith("judge:") for m in pre["metrics"]):
        return
    if not result_path.is_file():
        raise Refusal(f"no judge validation at {result_path}: judge metrics need a passing validation")
    result = json.loads(result_path.read_text())
    if result.get("passed") is not True:
        raise Refusal("the judge hasn't passed validation")
    hashes = {r["judge"].get("judge_hash") for arm in arms for r in arm.rows}
    if hashes != {result.get("judge_hash")}:
        raise Refusal(f"the judge.json files' judge_hash differs from the validated one {short(result.get('judge_hash'))}")


# The decision rule

def gain(metric: str, before: float, variant: float) -> float:
    """How much better the variant is, in the metric's direction; negative is worse."""
    return variant - before if better(metric) == "higher" else before - variant


@dataclass
class Decision:
    pick: str
    lines: list[str]


def decide(pre: dict, values: dict[str, dict[str, float]], agent_costs: dict[str, float | None]) -> Decision:
    """values: arm -> metric -> value. Arms are the before arm and the variants, in order."""
    rule = pre["decide"]
    rd = pre["real_difference"]
    primary, guards, tie = rule["primary"], rule.get("guards", []), rule.get("tie", "cheaper")
    before = pre["before"]
    lines: list[str] = []
    for arm, metrics in values.items():
        for m in [primary, *guards]:
            if math.isnan(metrics[m]):
                raise Refusal(f"{m} has no value for {arm} (unpriced?), so the decision rule can't use it")

    def broken(arm: str) -> list[str]:
        return [g for g in guards if -gain(g, values[before][g], values[arm][g]) >= rd[g]]

    qualifying: list[tuple[float, str]] = []
    for v in pre["variants"]:
        up = gain(primary, values[before][primary], values[v][primary])
        bad = broken(v)
        if up >= rd[primary] and not bad:
            qualifying.append((up, v))
            lines.append(f"{v} qualifies: {primary} better by {num(up)}, no guard worse by its real difference.")
        elif bad:
            lines.append(f"{v} doesn't qualify: {', '.join(bad)} worse by its real difference or more.")
        else:
            lines.append(f"{v} doesn't qualify: {primary} better by {num(up)}, short of {num(rd[primary])}.")
    if qualifying:
        best = max(up for up, _ in qualifying)
        pick = next(v for up, v in qualifying if up == best)
        lines.append(f"Picked {pick}: the largest improvement on {primary} among the qualifying variants.")
        return Decision(pick, lines)
    if tie == "current":
        lines.append(f"No variant qualifies, and tie is current: {before} stays.")
        return Decision(before, lines)
    eligible = [before] + [v for v in pre["variants"]
                           if -gain(primary, values[before][primary], values[v][primary]) < rd[primary]
                           and not broken(v)]
    pick = min(eligible, key=lambda a: (math.inf if agent_costs[a] is None else agent_costs[a], eligible.index(a)))
    lines.append(f"No variant qualifies, and tie is cheaper. Eligible (not worse on {primary} or a guard by its real "
                 f"difference): {', '.join(eligible)}.")
    lines.append(f"Picked {pick}: the lowest agent cost among them, {usd(agent_costs[pick])}.")
    return Decision(pick, lines)


# Rendering

def display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.name


def render(pre: dict, pre_path: Path, arms: list[Arm], decision: Decision) -> str:
    before, variants = arms[0], arms[1:]
    rd = pre["real_difference"]
    out: list[str] = []
    line = out.append

    line(f"# Comparison: {pre['experiment']}")
    line("")
    line("## Header")
    line("")
    line(f"- Date: {max(r['meta']['ended_at'] for a in arms for r in a.rows)}")
    line(f"- Pre-registration: {display_path(pre_path)}, SHA-256 {hashlib.sha256(pre_path.read_bytes()).hexdigest()}")
    line("")
    line("| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |")
    line("|---|---|---|---|---|---|---|")
    for a in arms:
        models = ", ".join(f"{step} {model}" for step, model in a.one("models").items())
        line(f"| {a.name} | {a.run_id} | {a.experiment} | {a.one('config_hash')} | {a.one('code_sha256')} | "
             f"{len(a.rows)} | {models} |")
    line("")

    line("## Hypothesis")
    line("")
    line(pre["hypothesis"].strip())
    line("")
    line(f"Falsified if: {pre['falsified_if'].strip()}")
    line("")

    line("## Results")
    line("")
    line("| Metric | Better | " + " | ".join(a.name for a in arms) + " | Real difference | "
         + " | ".join(f"{v.name} vs {before.name}" for v in variants) + " |")
    line("|---" * (3 + len(arms) + len(variants)) + "|")
    for metric in pre["metrics"]:
        cells = [a.measures[metric].text for a in arms]
        verdicts = []
        for v in variants:
            diff = v.measures[metric].value - before.measures[metric].value
            verdicts.append(f"{signed(diff)}, {'beyond' if abs(diff) >= rd[metric] else 'within'}")
        line(f"| {metric} | {better(metric)} | " + " | ".join(cells) + f" | {num(rd[metric])} | "
             + " | ".join(verdicts) + " |")
    line("")

    rule = pre["decide"]
    line("## Decision")
    line("")
    line(f"- Primary: {rule['primary']} (real difference {num(rd[rule['primary']])})")
    line(f"- Guards: {', '.join(f'{g} ({num(rd[g])})' for g in rule.get('guards', [])) or 'none'}")
    line(f"- Tie: {rule.get('tie', 'cheaper')}")
    for v in variants:
        change = pre.get("config_changes", {}).get(v.name)
        line(f"- {v.name} differs from {before.name} by overrides {compact(v.overrides)}"
             + (f" and the committed change {compact(change)}" if change else ""))
    for text in decision.lines:
        line(f"- {text}")
    line("")
    line(f"**Picked: {decision.pick}.**")
    line("")
    if decision.pick == before.name:
        line(f"Settings that follow: none; {before.name}'s config stays.")
    else:
        picked = next(a for a in variants if a.name == decision.pick)
        settings = deep_merge(picked.overrides, pre.get("config_changes", {}).get(picked.name, {}))
        line("Settings that follow:")
        line("")
        line("```yaml")
        line(yaml.safe_dump(settings, sort_keys=True, default_flow_style=False).rstrip("\n"))
        line("```")
    line("")

    line("## Changed scenarios")
    line("")
    rows = []
    for s in scenario_set(before):
        passes = [sum(1 for r in a.rows if r["meta"]["scenario"] == s and r["scores"]["pass"]) for a in arms]
        total = sum(1 for r in before.rows if r["meta"]["scenario"] == s)
        if len(set(passes)) > 1:
            rows.append(f"| {s} | " + " | ".join(of(p, total) for p in passes) + " |")
    if rows:
        line("| Scenario | " + " | ".join(a.name for a in arms) + " |")
        line("|---" * (1 + len(arms)) + "|")
        out.extend(rows)
    else:
        line("No scenario's pass count differs between the arms.")
    line("")

    line("## Cost")
    line("")
    for a in arms:
        agent, sim = costs(a.rows)
        total = None if agent is None else agent + sim
        judged = [r["judge"].get("cost_usd") or 0.0 for r in a.rows if r["judge"]]
        judge = f", judge {usd(sum(judged, 0.0))}" if judged else ""
        line(f"- {a.name}: agent {usd(agent)}, simulator {usd(sim)}, total {usd(total)}{judge}")
    return "\n".join(out) + "\n"


def compact(data: dict) -> str:
    return "`" + json.dumps(data, sort_keys=True, ensure_ascii=False) + "`" if data else "none"


def signed(value: float) -> str:
    if math.isinf(value) or math.isnan(value):
        return "n/a"
    rounded = round(value, 4)
    return ("+" if rounded > 0 else "") + num(float(rounded))


def render_png(pre: dict, arms: list[Arm], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    metrics = [m for m in pre["metrics"] if m not in UNCHARTED]
    fig, ax = plt.subplots(figsize=(max(6, 1.6 * len(metrics) * len(arms) / 2), 4.5))
    width = 0.8 / len(arms)
    for i, arm in enumerate(arms):
        heights = [arm.measures[m].n or 0 for m in metrics]
        ax.bar([x + i * width for x in range(len(metrics))], heights, width, label=arm.name)
    ax.set_xticks([x + width * (len(arms) - 1) / 2 for x in range(len(metrics))], metrics, rotation=20, ha="right")
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_ylabel("count")
    ax.set_title(f"{pre['experiment']}: counts per arm")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path, format="png", metadata={"Software": None})
    plt.close(fig)


# Command line

def build(pre_path: Path, runs_root: Path, experiments: Path = EXPERIMENTS,
          judge_result: Path = JUDGE_RESULT) -> tuple[dict, list[Arm], Decision, str]:
    pre = front_matter(pre_path.read_text())
    check_preregistration(pre)
    arms = load_arms(pre, runs_root, experiments)
    check_arms(pre, arms)
    check_judge(pre, arms, judge_result)
    docs = deterministic.front_matter(deterministic.KB_DIR)
    for a in arms:
        a.measures = {m: measure(m, a.rows, docs) for m in pre["metrics"]}
    values = {a.name: {m: a.measures[m].value for m in pre["metrics"]} for a in arms}
    agent_costs = {a.name: costs(a.rows)[0] for a in arms}
    decision = decide(pre, values, agent_costs)
    return pre, arms, decision, render(pre, pre_path, arms, decision)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.compare")
    parser.add_argument("preregistration", type=Path)
    parser.add_argument("--runs-root", type=Path, default=ROOT / "runs")
    parser.add_argument("--experiments", type=Path, default=EXPERIMENTS)
    parser.add_argument("--judge-result", type=Path, default=JUDGE_RESULT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        pre, arms, decision, text = build(args.preregistration, args.runs_root, args.experiments, args.judge_result)
    except Refusal as e:
        print(e)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    render_png(pre, arms, args.out.with_suffix(".png"))
    args.out.write_text(text)
    print(f"wrote {args.out} and {args.out.with_suffix('.png').name}: picked {decision.pick}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
