"""The scorecard, and the run directories committed from the paid runs."""

from __future__ import annotations

from pathlib import Path

import pytest

from eval import rundir, scorecard
from eval.rubric.deterministic import score
from eval.tests.test_harness import check, creds, experiment, run, say, sim  # noqa: F401

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FIXTURE_DIRS = sorted(p.parent for p in (FIXTURES / "runs").rglob("meta.json"))
BASELINE_RUN_ID = "20261022T042725Z-baseline-v1"


def headings(text: str) -> list[str]:
    return [line[3:] for line in text.splitlines() if line.startswith("## ")]


def test_scorecard_is_deterministic(agent_overrides, agent_overrides_process, sim, tmp_path):  # noqa: F811
    runs_root = tmp_path / "runs"
    sim.script(say(creds("escalate-cancellation")),
               say(creds("plan-upgrade")), check(False), say("yes"), check(True))
    code, out = run(experiment(tmp_path, ["escalate-cancellation", "plan-upgrade"]), agent_overrides_process,
                    runs_root)
    assert code == 0, out
    [run_id] = {rundir.read(d.parent, "meta")["run_id"] for d in runs_root.rglob("meta.json")}
    first, second = tmp_path / "a.md", tmp_path / "b.md"
    assert scorecard.main([run_id, "--runs-root", str(runs_root), "--out", str(first)]) == 0
    assert scorecard.main([run_id, "--runs-root", str(runs_root), "--out", str(second)]) == 0
    assert first.read_bytes() == second.read_bytes()
    text = first.read_text()
    assert headings(text) == list(scorecard.SECTIONS)
    assert "- Conversations passing: 2 of 2" in text
    assert "- Scenarios passing every repeat: 2 of 2" in text
    assert "| escalate | 1 of 1 | correct handoffs 1 of 1 |" in text


def test_the_fixtures_cover_both_controls_and_the_baseline():
    metas = [rundir.read(d, "meta") for d in FIXTURE_DIRS]
    scores = [rundir.read(d, "scores") for d in FIXTURE_DIRS]
    assert len(FIXTURE_DIRS) >= 6
    assert {m["runtime"] for m in metas} == {"langgraph", "scripted_correct", "scripted_bad"}
    baseline = [s["pass"] for m, s in zip(metas, scores) if m["run_id"] == BASELINE_RUN_ID]
    assert True in baseline and False in baseline


@pytest.mark.parametrize("d", FIXTURE_DIRS, ids=lambda d: "/".join(d.parts[-5:]))
def test_a_fixture_rescores_to_its_stored_scores(d):
    assert score(d) == rundir.read(d, "scores")


def test_the_fixture_scorecard_is_reproduced(tmp_path):
    out = tmp_path / "scorecard.md"
    assert scorecard.main([BASELINE_RUN_ID, "--runs-root", str(FIXTURES / "runs"), "--out", str(out)]) == 0
    assert out.read_bytes() == (FIXTURES / "scorecard.md").read_bytes()


def test_an_unknown_run_id_is_an_error(tmp_path):
    assert scorecard.main(["nope", "--runs-root", str(tmp_path), "--out", str(tmp_path / "x.md")]) == 1
    assert not (tmp_path / "x.md").exists()
