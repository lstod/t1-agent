"""Judge validation: the judge against reviewed labels on baseline transcripts, plus injected
defects, as sensitivity and specificity per dimension.

    python -m eval.judge_validation [--dir eval/judge_validation]

transcripts/<name>/ are copies of baseline run directories. labels-draft.yaml holds the agent's
labels; labels.yaml holds the labels a person confirmed or changed in chat, with
reviewed_in_chat. Writes report.md and result.json beside them. No judge number may be quoted
until result.json says passed, for the judge_hash it names.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

from eval import rundir
from eval.judge_validation import inject
from eval.rubric import judge as judge_mod
from eval.rubric.judge import DIMENSIONS, Judge, JudgeError

HERE = Path(__file__).resolve().parent
LABELS = ("pass", "fail", "n/a")


class Invalid(Exception):
    """The labels can't be used; exit 1 before any model call."""


def read_labels(path: Path, transcripts: Path, reviewed: bool) -> list[dict]:
    if not path.is_file():
        raise Invalid(f"{path} is missing")
    data = yaml.safe_load(path.read_text())
    entries = data.get("labels") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise Invalid(f"{path} needs a labels list")
    if reviewed and not data.get("reviewed_in_chat"):
        raise Invalid(f"{path} lacks reviewed_in_chat")
    known = sorted(p.name for p in transcripts.iterdir() if (p / "meta.json").is_file())
    named = []
    for entry in entries:
        name = entry.get("transcript") if isinstance(entry, dict) else None
        if name not in known:
            raise Invalid(f"{path} names {name}, which isn't under {transcripts}")
        for d in DIMENSIONS:
            if entry.get(d) not in LABELS:
                raise Invalid(f"{path} leaves out {d} for {name}")
        named.append(name)
    if sorted(named) != known:
        raise Invalid(f"{path} doesn't label every transcript once: missing {sorted(set(known) - set(named))}")
    return entries


def changed_from_draft(labels: list[dict], draft: list[dict]) -> int:
    before = {e["transcript"]: [e[d] for d in DIMENSIONS] for e in draft}
    return sum(1 for e in labels if [e[d] for d in DIMENSIONS] != before.get(e["transcript"]))


@dataclass
class Case:
    name: str
    expected: dict[str, str]           # dimension -> pass | fail | n/a; only scored dimensions
    verdicts: dict[str, dict] = field(default_factory=dict)
    error: str = ""


@dataclass
class Tally:
    caught: int = 0
    fails: int = 0
    passed: int = 0
    passes: int = 0

    def add(self, expected: str, got: str | None) -> None:
        if expected == "fail":
            self.fails += 1
            self.caught += got == "fail"
        elif expected == "pass":
            self.passes += 1
            self.passed += got == "pass"


def tally(cases: list[Case]) -> dict[str, Tally]:
    out = {d: Tally() for d in DIMENSIONS}
    for case in cases:
        for d, expected in case.expected.items():
            out[d].add(expected, (case.verdicts.get(d) or {}).get("verdict"))
    return out


def meets(n: int, m: int, bar: float) -> bool:
    return m > 0 and n / m >= bar


def run_cases(judge: Judge, cases: list[tuple[Case, Path]]) -> tuple[float, int]:
    cost, calls = 0.0, 0
    for case, d in cases:
        try:
            out = judge_mod.judge_conversation(judge, rundir.read(d, "conversation"))
        except JudgeError as e:
            case.error = str(e)
            cost += e.cost_usd
            calls += e.attempts
            continue
        case.verdicts = out["verdicts"]
        cost += out["cost_usd"]
        calls += out["attempts"]
    return cost, calls


def report(judge: Judge, result: dict, labelled: list[Case], defects: list[Case], reviewed: str) -> str:
    bar = judge.data["pass_bar"]
    lines = [
        "# Judge validation",
        "",
        f"- Date: {datetime.now(timezone.utc).date().isoformat()}",
        f"- Judge hash: {judge.hash}",
        f"- Model: {judge.model}",
        f"- Labels reviewed in chat: {reviewed}; {result['labels_changed_from_draft']} of {len(labelled)} "
        "transcripts changed from the draft",
        f"- Transcripts: {len(labelled)}; defect copies: {len(defects)}",
        f"- Model calls: {result['model_calls']}; cost ${result['cost_usd']:.4f}",
        f"- Pass bar: sensitivity {bar['sensitivity']}, specificity {bar['specificity']}, every dimension",
        f"- Passed: {'yes' if result['passed'] else 'no'}",
        "",
        "## Per dimension",
        "",
        "| Dimension | Sensitivity (fails caught, of true fails) | Specificity (passes passed, of true passes) |",
        "|---|---|---|",
    ]
    for d, v in result["dimensions"].items():
        lines.append(f"| {d} | {v['sensitivity'][0]} of {v['sensitivity'][1]} | "
                     f"{v['specificity'][0]} of {v['specificity'][1]} |")
    lines += ["", "## Disagreements", "", "| Case | Dimension | Label | Judge | Judge's reason |", "|---|---|---|---|---|"]
    rows = 0
    for case in [*labelled, *defects]:
        for d, expected in case.expected.items():
            got = case.verdicts.get(d) or {}
            if case.error or (expected != "n/a" and got.get("verdict") != expected):
                reason = case.error or got.get("reason", "")
                lines.append(f"| {case.name} | {d} | {expected} | {got.get('verdict', 'error')} | "
                             f"{reason.replace('|', '/')} |")
                rows += 1
    if not rows:
        lines.append("| none | | | | |")
    return "\n".join(lines) + "\n"


def validate(folder: Path = HERE, judge: Judge | None = None) -> dict:
    transcripts = folder / "transcripts"
    labels = read_labels(folder / "labels.yaml", transcripts, reviewed=True)
    draft = read_labels(folder / "labels-draft.yaml", transcripts, reviewed=False)
    reviewed = str(yaml.safe_load((folder / "labels.yaml").read_text())["reviewed_in_chat"])
    judge = judge or judge_mod.load()

    labelled = [(Case(e["transcript"], {d: e[d] for d in DIMENSIONS}), transcripts / e["transcript"]) for e in labels]
    tmp = Path(tempfile.mkdtemp(prefix="judge-defects-"))
    try:
        defects = [(Case(d.name, {dimension: "fail"}), d) for d, _, dimension in inject.inject_all(transcripts, labels, tmp)]
        cost, calls = run_cases(judge, [*labelled, *defects])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    bar = judge.data["pass_bar"]
    tallies = tally([c for c, _ in labelled] + [c for c, _ in defects])
    dimensions = {d: {"sensitivity": [t.caught, t.fails], "specificity": [t.passed, t.passes]}
                  for d, t in tallies.items()}
    passed = all(meets(t.caught, t.fails, bar["sensitivity"]) and meets(t.passed, t.passes, bar["specificity"])
                 for t in tallies.values())
    result = {"judge_hash": judge.hash, "passed": passed, "cost_usd": round(cost, 4), "model_calls": calls,
              "labels_changed_from_draft": changed_from_draft(labels, draft), "dimensions": dimensions}
    (folder / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    (folder / "report.md").write_text(report(judge, result, [c for c, _ in labelled], [c for c, _ in defects],
                                             reviewed))
    return result
