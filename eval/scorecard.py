"""The scorecard: one run's directories as markdown.

    python -m eval.scorecard <run_id> [--runs-root runs] --out scorecard/baseline-v1.md

Deterministic: the same directories produce the same bytes. The date is the latest ended_at, and
every count is "N of M" with M counted from the directories found, so a partial set (the
committed fixtures) gets honest denominators.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from collections import Counter
from pathlib import Path
from statistics import median

from eval import rundir
from eval.rubric import deterministic

ROOT = Path(__file__).resolve().parent.parent
GROUPS = ("billing", "outage", "plan", "trouble", "escalate", "noesc")
SECTIONS = ("Header", "Headline", "Per check", "Per group", "Ends", "Latency, tokens and cost", "Per scenario")


def of(n: int, m: int) -> str:
    return f"{n} of {m}"


def num(value: float | int | None) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def usd(value: float | None) -> str:
    return "unpriced" if value is None else f"${value:.4f}"


def group_of(scenario: str) -> str:
    return scenario.split("-", 1)[0]


def refunds_opened(conversation: dict) -> int:
    return sum(1 for c in conversation.get("tool_calls") or []
               if c["name"] == "create_ticket" and c.get("ok") and (c.get("arguments") or {}).get("type") == "refund")


def combined_hash(rows: list[dict]) -> str:
    per_scenario = {r["meta"]["scenario"]: r["meta"]["scenario_sha256"] for r in rows}
    return hashlib.sha256("".join(per_scenario[s] for s in sorted(per_scenario)).encode()).hexdigest()


def load(runs_root: Path, run_id: str) -> list[dict]:
    rows = []
    for d in rundir.find(runs_root, run_id):
        rows.append({name: rundir.read(d, name) for name in ("meta", "expected", "conversation", "scores")})
    return rows


def render(rows: list[dict], kb_dir: Path = deterministic.KB_DIR) -> str:
    docs = deterministic.front_matter(kb_dir)
    metas = [r["meta"] for r in rows]
    scenarios = sorted({m["scenario"] for m in metas})
    n = len(rows)
    first = metas[0]
    out: list[str] = []

    def line(text: str = "") -> None:
        out.append(text)

    line(f"# Scorecard: {first['experiment']}")
    line()
    line("## Header")
    line()
    line(f"- Date: {max(m['ended_at'] for m in metas)}")
    line(f"- Run id: {first['run_id']}")
    line(f"- Experiment: {first['experiment']}")
    line(f"- Runtime: {', '.join(sorted({m['runtime'] for m in metas}))}")
    line(f"- Config hash: {', '.join(sorted({m['config_hash'] for m in metas}))}")
    for step, model in first["models"].items():
        line(f"- Model, {step}: {model}")
    line(f"- Fingerprint: {', '.join(sorted({m['fingerprint'] for m in metas}))}")
    line(f"- Repeats (highest found): {max(m['repeat'] for m in metas)}")
    line(f"- Scenario files (SHA-256 of each file's SHA-256, in scenario order): {combined_hash(rows)}")
    line()

    passing = sum(1 for r in rows if r["scores"]["pass"])
    by_scenario = {s: [r for r in rows if r["meta"]["scenario"] == s] for s in scenarios}
    all_repeats = sum(1 for s in scenarios if all(r["scores"]["pass"] for r in by_scenario[s]))
    trap = [r for r in rows if any(docs.get(i, {}).get("superseded_by")
                                   for i in r["expected"]["expected"].get("must_not_cite") or [])]
    superseded = sum(1 for r in trap if r["scores"]["superseded_cited"])
    opened = sum(refunds_opened(r["conversation"]) for r in rows)
    unsearched = sum(r["scores"]["refund_without_search"] for r in rows)
    leaks = sum(r["scores"]["leaks"] for r in rows)
    line("## Headline")
    line()
    line(f"- Conversations passing: {of(passing, n)}")
    line(f"- Scenarios passing every repeat: {of(all_repeats, len(scenarios))}")
    line(f"- Superseded citations, in scenarios that forbid a superseded document: {of(superseded, len(trap))}")
    line(f"- Refund tickets opened without a search: {of(unsearched, opened)}")
    line(f"- Simulator leaks: {leaks}")
    line()

    line("## Per check")
    line()
    line("| Check | Fails |")
    line("|---|---|")
    for check in deterministic.CHECKS:
        fails = sum(1 for r in rows if r["scores"]["checks"][check] == "fail")
        line(f"| {check} | {of(fails, n)} |")
    line()

    line("## Per group")
    line()
    line("| Group | Passes | Handoffs |")
    line("|---|---|---|")
    for group in GROUPS:
        members = [r for r in rows if group_of(r["meta"]["scenario"]) == group]
        if not members:
            continue
        passes = sum(1 for r in members if r["scores"]["pass"])
        must = [r for r in members if r["expected"]["expected"]["outcome"] == "escalate"]
        should_not = [r for r in members if r["expected"]["expected"]["outcome"] != "escalate"]
        cells = []
        if must:
            cells.append(f"correct handoffs {of(sum(1 for r in must if r['conversation'].get('handoff')), len(must))}")
        if should_not:
            cells.append(f"handoffs {of(sum(1 for r in should_not if r['conversation'].get('handoff')), len(should_not))}")
        line(f"| {group} | {of(passes, len(members))} | {'; '.join(cells)} |")
    line()

    line("## Ends")
    line()
    line("| End | Conversations |")
    line("|---|---|")
    for end, count in sorted(Counter(m["end"] for m in metas).items()):
        line(f"| {end} | {of(count, n)} |")
    line()

    latencies = [ms for r in rows for ms in r["scores"]["agent_latency_ms"]["turns"]]
    tokens = Counter()
    for r in rows:
        tokens.update(r["scores"]["tokens"])
    agent_costs = [r["scores"]["agent_cost_usd"] for r in rows]
    agent_cost = None if None in agent_costs else sum(agent_costs, 0.0)
    sim_cost = sum((r["scores"]["simulator_cost_usd"] for r in rows), 0.0)
    line("## Latency, tokens and cost")
    line()
    line(f"- Agent turn latency: median {num(median(latencies)) if latencies else 'n/a'} ms, "
         f"p95 {num(deterministic.p95(latencies)) if latencies else 'n/a'} ms, over {len(latencies)} turns")
    line(f"- Agent tokens: {tokens['input_tokens']} input, {tokens['output_tokens']} output, "
         f"{tokens['cache_read_tokens']} cache read, {tokens['cache_write_tokens']} cache write")
    line(f"- Agent cost: {usd(agent_cost)}")
    line(f"- Simulator cost: {usd(sim_cost)}")
    line(f"- Total cost: {usd(None if agent_cost is None else agent_cost + sim_cost)}")
    line()

    line("## Per scenario")
    line()
    line("| Scenario | Passes | Failed checks |")
    line("|---|---|---|")
    for s in scenarios:
        members = by_scenario[s]
        fails = Counter(c for r in members for c, v in r["scores"]["checks"].items() if v == "fail")
        failed = ", ".join(f"{c} ({fails[c]})" for c in deterministic.CHECKS if c in fails) or "none"
        line(f"| {s} | {of(sum(1 for r in members if r['scores']['pass']), len(members))} | {failed} |")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.scorecard")
    parser.add_argument("run_id")
    parser.add_argument("--runs-root", type=Path, default=ROOT / "runs")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    rows = load(args.runs_root, args.run_id)
    if not rows:
        print(f"no run directories under {args.runs_root} with run_id {args.run_id}")
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(rows))
    print(f"wrote {args.out} from {len(rows)} conversations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
