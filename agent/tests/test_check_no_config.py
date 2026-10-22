"""scripts/check_no_config_in_code.py: clean on the repo, and catching what it should in a copy."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from agent.tests.conftest import ROOT

SCRIPT = ROOT / "scripts" / "check_no_config_in_code.py"
MOVED_STRINGS = ["no relevant documents", "Record one relevance score", "Queries already tried", "Passages:",
                 "Assistant's query", "claude" + "-", "MODEL_TIMEOUT_S"]


def run(root) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True, timeout=60)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "repo"
    shutil.copytree(ROOT / "agent", root / "agent", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "scripts", root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "eval", root / "eval", ignore=shutil.ignore_patterns("__pycache__", "fixtures", "scenarios"))
    (root / "kb").mkdir()
    shutil.copy(ROOT / "kb" / "indexer.py", root / "kb" / "indexer.py")
    return root


def test_the_repository_is_clean():
    result = run(ROOT)
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""


def test_the_copy_is_clean(tree):
    assert run(tree).returncode == 0


LONG = "x" * 100 + "\n" + "y" * 100


@pytest.mark.parametrize("source,rule", [
    ('MODEL = "' + "claude" + '-x-1"\n', "model_id"),
    ('name = f"' + "claude" + '-haiku-{version}"\n', "model_id"),
    ("top_k = 5\n", "retrieval_number"),
    ("client(timeout_s=30)\n", "retrieval_number"),
    ("def f(max_tokens=512):\n    return max_tokens\n", "retrieval_number"),
    ("RELEVANCE_THRESHOLD: float = 0.4\n", "retrieval_number"),
    ("top_k, rrf_k = 5, 60\n", "retrieval_number"),
    (f"PROMPT = {LONG!r}\n", "long_text"),
])
def test_planted_violations_are_reported(tree, source, rule):
    path = tree / "agent" / "tools" / "planted.py"
    path.write_text("x = 1\n" + source)
    result = run(tree)
    assert result.returncode == 1
    assert f"agent/tools/planted.py:2: {rule}:" in result.stdout


@pytest.mark.parametrize("relative", ["scripts/planted.py", "kb/indexer.py"])
def test_scripts_and_the_indexer_are_scanned(tree, relative):
    path = tree / relative
    path.write_text(path.read_text() + "\nchunk_size = 256\n" if path.exists() else "chunk_size = 256\n")
    assert run(tree).returncode == 1


@pytest.mark.parametrize("source", [
    f"SQL = {('SELECT ' + 'a' * 150 + chr(10) + 'b' * 150)!r}\n",
    f'def f():\n    """{"d" * 150}\n{"e" * 150}"""\n',
    f'"""{"m" * 150}\n{"n" * 150}"""\n',
    'NOTE = "' + "x" * 300 + '"\n',
    "timeout = 10\n",
])
def test_allowed_code_is_not_reported(tree, source):
    (tree / "agent" / "tools" / "allowed.py").write_text(source)
    result = run(tree)
    assert result.returncode == 0, result.stdout


def test_eval_code_is_scanned(tree):
    path = tree / "eval" / "harness.py"
    path.write_text(path.read_text() + '\nSIMULATOR = "' + "claude" + '-x-1"\n')
    result = run(tree)
    assert result.returncode == 1
    assert "eval/harness.py:" in result.stdout and "model_id" in result.stdout


def test_tests_are_not_scanned(tree):
    (tree / "agent" / "tests" / "test_planted.py").write_text('MODEL = "' + "claude" + '-x-1"\ntop_k = 5\n')
    (tree / "eval" / "tests" / "test_planted.py").write_text('MODEL = "' + "claude" + '-x-1"\ntop_k = 5\n')
    assert run(tree).returncode == 0


def test_only_the_top_level_tests_folder_is_skipped(tree):
    (tree / "agent" / "tools" / "tests").mkdir()
    (tree / "agent" / "tools" / "tests" / "helper.py").write_text("top_k = 5\n")
    assert run(tree).returncode == 1


def test_moved_strings_are_gone_from_the_code():
    paths = [p for p in (ROOT / "agent").rglob("*.py") if "tests" not in p.relative_to(ROOT / "agent").parts]
    paths += [*(ROOT / "kb").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]
    offenders = [(p.relative_to(ROOT).as_posix(), s) for p in paths for s in MOVED_STRINGS if s in p.read_text()]
    assert offenders == []
