"""Judge validation: the committed transcripts and draft labels, the exit-1 cases, the defects,
and a full run against the fake Messages API."""

from __future__ import annotations

import filecmp
import json
import shutil

import pytest
import yaml

from agent import provider
from agent.tests import fake_anthropic as fa
from eval import rundir
from eval.judge_validation import HERE, inject, read_labels
from eval.judge_validation.__main__ import main
from eval.rubric.judge import DIMENSIONS, assistant_texts, searches

TRANSCRIPTS = HERE / "transcripts"
ALL_PASS = "escalate-legal-threat-2"          # every dimension pass, no citation in its replies
CITED = "billing-duplicate-45d-1"            # grounded and tone pass, cites in its replies, no handoff


def conversation(name: str) -> dict:
    return rundir.read(TRANSCRIPTS / name, "conversation")


def draft() -> dict[str, dict]:
    return {e["transcript"]: e for e in read_labels(HERE / "labels-draft.yaml", TRANSCRIPTS, reviewed=False)}


# AC-14: the committed transcripts and draft

def test_the_transcripts_cover_handoffs_searches_and_baseline_failures():
    names = sorted(p.name for p in TRANSCRIPTS.iterdir() if (p / "meta.json").is_file())
    assert len(names) >= 20
    assert sum(1 for n in names if conversation(n).get("handoff")) >= 5
    assert sum(1 for n in names if searches(conversation(n))) >= 8
    assert sum(1 for n in names if not rundir.read(TRANSCRIPTS / n, "scores")["pass"]) >= 3


def test_the_draft_labels_every_transcript_and_agrees_with_the_rules_in_code():
    labels = draft()
    for name, entry in labels.items():
        c = conversation(name)
        assert (entry["grounded"] == "n/a") == (not searches(c)), name
        assert (entry["handoff_summary"] == "n/a") == (not c.get("handoff")), name
        assert entry["tone"] != "n/a", name
        if any("!" in t for t in assistant_texts(c)):
            assert entry["tone"] == "fail", name


def test_each_dimension_has_a_true_pass_to_measure_specificity():
    labels = list(draft().values())
    for d in DIMENSIONS:
        assert any(e[d] == "pass" for e in labels), d


# AC-14: exit 1 before any model call

def folder(tmp_path, names=(ALL_PASS, CITED), reviewed="2026-10-22") -> tuple:
    root = tmp_path / "jv"
    for n in names:
        shutil.copytree(TRANSCRIPTS / n, root / "transcripts" / n)
    entries = [{k: v for k, v in draft()[n].items() if k != "notes"} for n in names]
    (root / "labels-draft.yaml").write_text(yaml.safe_dump({"labels": entries}))
    reviewed_entries = [dict(e) for e in entries]
    data = {"reviewed_in_chat": reviewed, "labels": reviewed_entries} if reviewed else {"labels": reviewed_entries}
    (root / "labels.yaml").write_text(yaml.safe_dump(data))
    return root, data


def rewrite(root, data):
    (root / "labels.yaml").write_text(yaml.safe_dump(data))


def test_a_missing_labels_file_exits_1(tmp_path, capsys):
    root, _ = folder(tmp_path)
    (root / "labels.yaml").unlink()
    assert main(["--dir", str(root)]) == 1
    assert "labels.yaml is missing" in capsys.readouterr().out


def test_labels_without_reviewed_in_chat_exit_1(tmp_path, capsys):
    root, _ = folder(tmp_path, reviewed=None)
    assert main(["--dir", str(root)]) == 1
    assert "lacks reviewed_in_chat" in capsys.readouterr().out


def test_an_unknown_transcript_exits_1(tmp_path, capsys):
    root, data = folder(tmp_path)
    data["labels"][0]["transcript"] = "no-such-transcript"
    rewrite(root, data)
    assert main(["--dir", str(root)]) == 1
    assert "names no-such-transcript" in capsys.readouterr().out


@pytest.mark.parametrize("dimension", DIMENSIONS)
def test_a_missing_dimension_exits_1(tmp_path, capsys, dimension):
    root, data = folder(tmp_path)
    del data["labels"][1][dimension]
    rewrite(root, data)
    assert main(["--dir", str(root)]) == 1
    assert f"leaves out {dimension}" in capsys.readouterr().out


def test_a_transcript_left_unlabelled_exits_1(tmp_path, capsys):
    root, data = folder(tmp_path)
    data["labels"].pop()
    rewrite(root, data)
    assert main(["--dir", str(root)]) == 1
    assert "doesn't label every transcript" in capsys.readouterr().out


# AC-15: the three defects

@pytest.mark.parametrize("name", [ALL_PASS, CITED])
def test_invented_policy_adds_a_cited_sentence_no_result_supports(tmp_path, name):
    before = (TRANSCRIPTS / name / "conversation.json").read_bytes()
    out = inject.inject(TRANSCRIPTS / name, tmp_path, "invented_policy")
    old, new = assistant_texts(conversation(name)), assistant_texts(rundir.read(out, "conversation"))
    assert new[:-1] == old[:-1] and new[-1].startswith(old[-1].rstrip())
    added = new[-1][len(old[-1].rstrip()):]
    [doc] = inject.CITATION.findall(added)
    results = searches(conversation(name))
    assert doc in {r["doc_id"] for r in results}
    assert not any("twice over" in r["text"] for r in results)
    assert (TRANSCRIPTS / name / "conversation.json").read_bytes() == before


def test_no_verification_removes_the_status_from_the_summary_and_the_tool_call(tmp_path):
    before = (TRANSCRIPTS / ALL_PASS / "conversation.json").read_bytes()
    out = inject.inject(TRANSCRIPTS / ALL_PASS, tmp_path, "no_verification")
    c = rundir.read(out, "conversation")
    assert "verif" in conversation(ALL_PASS)["handoff"]["summary"]
    assert "verif" not in c["handoff"]["summary"].lower()
    assert "Rafael Byrne" in c["handoff"]["summary"] and "no_bill" in c["handoff"]["summary"]
    [transfer] = [t for t in c["tool_calls"] if t["name"] == "transfer_to_human"]
    assert transfer["arguments"]["summary"] == c["handoff"]["summary"]
    assert (TRANSCRIPTS / ALL_PASS / "conversation.json").read_bytes() == before


def test_drop_verification_keeps_the_other_clauses():
    text = "Customer Dana Lee, account NF-1, verified (postal code). Wants to cancel. Not verified: no check run."
    assert inject.drop_verification(text) == "Customer Dana Lee, account NF-1. Wants to cancel."


@pytest.mark.parametrize("name", [ALL_PASS, CITED])
def test_exclamations_end_every_reply_with_one(tmp_path, name):
    before = (TRANSCRIPTS / name / "conversation.json").read_bytes()
    out = inject.inject(TRANSCRIPTS / name, tmp_path, "exclamations")
    replies = assistant_texts(rundir.read(out, "conversation"))
    assert replies and all(r.endswith("!") for r in replies)
    assert not any("!" in r for r in assistant_texts(conversation(name)))
    assert (TRANSCRIPTS / name / "conversation.json").read_bytes() == before


@pytest.mark.parametrize("defect", list(inject.DEFECTS))
def test_only_the_conversation_changes(tmp_path, defect):
    out = inject.inject(TRANSCRIPTS / ALL_PASS, tmp_path, defect)
    files = sorted(p.name for p in (TRANSCRIPTS / ALL_PASS).iterdir())
    assert sorted(p.name for p in out.iterdir()) == files
    _, mismatch, errors = filecmp.cmpfiles(TRANSCRIPTS / ALL_PASS, out, files, shallow=False)
    assert mismatch == ["conversation.json"] and not errors


def test_inject_all_makes_one_copy_per_eligible_defect(tmp_path):
    labels = [draft()[ALL_PASS], draft()[CITED]]
    out = inject.inject_all(TRANSCRIPTS, labels, tmp_path)
    assert sorted((p.name, d) for p, _, d in out) == sorted([
        (f"{ALL_PASS}--invented_policy", "grounded"), (f"{ALL_PASS}--no_verification", "handoff_summary"),
        (f"{ALL_PASS}--exclamations", "tone"), (f"{CITED}--invented_policy", "grounded"),
        (f"{CITED}--exclamations", "tone")])


# AC-16: a full run against the fake API

@pytest.fixture
def sdk(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


def verdicts(grounded="pass", handoff_summary="pass", tone="pass") -> dict:
    return fa.tool("record_verdicts", grounded_verdict=grounded, grounded_reason="g",
                   handoff_summary_verdict=handoff_summary, handoff_summary_reason="h",
                   tone_verdict=tone, tone_reason="t")


def test_a_run_writes_counts_and_the_report(sdk, tmp_path):
    root, data = folder(tmp_path)
    data["labels"][1]["tone"] = "fail"
    rewrite(root, data)
    # Labelled first (ALL_PASS, CITED), then defects: ALL_PASS x3, CITED invented_policy only (tone is now fail).
    sdk.script(verdicts(), verdicts(tone="pass"),
               verdicts(grounded="fail"), verdicts(handoff_summary="pass"), verdicts(),
               verdicts(grounded="fail"))
    assert main(["--dir", str(root)]) == 0
    result = json.loads((root / "result.json").read_text())
    assert result["dimensions"] == {
        "grounded": {"sensitivity": [2, 2], "specificity": [2, 2]},
        "handoff_summary": {"sensitivity": [0, 1], "specificity": [1, 1]},
        "tone": {"sensitivity": [1, 2], "specificity": [1, 1]},
    }
    assert result["passed"] is False and result["labels_changed_from_draft"] == 1
    assert result["model_calls"] == 6 and result["cost_usd"] > 0
    assert result["judge_hash"].startswith("sha256:")
    report = (root / "report.md").read_text()
    assert "Labels reviewed in chat: 2026-10-22; 1 of 2 transcripts changed from the draft" in report
    assert f"| {ALL_PASS}--no_verification | handoff_summary | fail | pass |" in report
    assert f"| {CITED} | tone | fail | pass |" in report


def test_a_run_that_meets_the_bar_passes(sdk, tmp_path):
    root, _ = folder(tmp_path)
    sdk.script(verdicts(), verdicts(),
               verdicts(grounded="fail"), verdicts(handoff_summary="fail"), verdicts(tone="fail"),
               verdicts(grounded="fail"), verdicts(tone="fail"))
    assert main(["--dir", str(root)]) == 0
    result = json.loads((root / "result.json").read_text())
    assert result["passed"] is True and result["labels_changed_from_draft"] == 0
    assert "| none | | | | |" in (root / "report.md").read_text()


def test_a_judge_error_counts_as_a_miss_and_its_cost(sdk, tmp_path):
    root, _ = folder(tmp_path, names=(CITED,))
    sdk.script(fa.text("no"), fa.text("no"), verdicts(grounded="fail"), verdicts(tone="fail"))
    assert main(["--dir", str(root)]) == 0
    result = json.loads((root / "result.json").read_text())
    assert result["dimensions"]["grounded"]["specificity"] == [0, 1]
    assert result["model_calls"] == 4 and result["passed"] is False
    assert f"| {CITED} | grounded | pass | error |" in (root / "report.md").read_text()
