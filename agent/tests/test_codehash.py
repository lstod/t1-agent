"""code_sha256 over a temporary tree: which edits change it and which don't."""

from __future__ import annotations

import pytest

from agent import codehash

TREE = {
    "agent/app.py": "app",
    "agent/tools/plan_change.py": "rule",
    "agent/tests/test_app.py": "a test",
    "agent/prompts.md": "not python",
    "kb/indexer.py": "indexer",
    "eval/harness.py": "harness",
    "eval/simulator.py": "simulator",
    "eval/scenario.py": "scenario",
    "eval/rundir.py": "rundir",
    "eval/compare.py": "compare",
    "eval/rubric/deterministic.py": "rubric",
    "eval/tests/test_harness.py": "a test",
}


@pytest.fixture
def tree(tmp_path):
    for rel, text in TREE.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    return tmp_path


def test_the_hashed_files(tree):
    assert codehash.files(tree) == ["agent/app.py", "agent/tools/plan_change.py", "eval/harness.py",
                                    "eval/rundir.py", "eval/scenario.py", "eval/simulator.py", "kb/indexer.py"]


@pytest.mark.parametrize("rel", ["agent/tools/plan_change.py", "kb/indexer.py", "eval/harness.py",
                                 "eval/simulator.py", "eval/scenario.py", "eval/rundir.py"])
def test_editing_a_hashed_file_changes_it(tree, rel):
    before = codehash.code_sha256(tree)
    (tree / rel).write_text("edited")
    assert codehash.code_sha256(tree) != before


@pytest.mark.parametrize("rel", ["agent/tests/test_app.py", "eval/compare.py", "eval/rubric/deterministic.py",
                                 "eval/tests/test_harness.py", "agent/prompts.md"])
def test_editing_an_unhashed_file_does_not(tree, rel):
    before = codehash.code_sha256(tree)
    (tree / rel).write_text("edited")
    assert codehash.code_sha256(tree) == before


def test_adding_or_renaming_a_module_changes_it(tree):
    before = codehash.code_sha256(tree)
    (tree / "agent" / "new.py").write_text("")
    added = codehash.code_sha256(tree)
    assert added != before
    (tree / "agent" / "new.py").rename(tree / "agent" / "other.py")
    assert codehash.code_sha256(tree) not in (before, added)


def test_the_repo_hash_is_stable_and_prefixed():
    assert codehash.code_sha256() == codehash.code_sha256()
    assert codehash.code_sha256().startswith("sha256:")
    assert "kb/indexer.py" in codehash.files() and "eval/compare.py" not in codehash.files()
