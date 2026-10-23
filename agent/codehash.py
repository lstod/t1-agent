"""code_sha256: a hash of the code that shapes a conversation.

The config hash covers config and prompts only, so two runs on the same config could still run
different code. This covers every .py under agent/ and kb/ (the agent imports the indexer to
embed queries) and the harness-side modules that drive a conversation, without any tests/
folder. The rubric, the judge and eval/compare.py are left out: they score finished runs.

The agent computes it at startup and returns it with each new conversation; the harness
computes its own from the same files and stops if they differ.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("agent", "kb")
HARNESS_FILES = ("eval/harness.py", "eval/simulator.py", "eval/scenario.py", "eval/rundir.py")


def files(root: Path = ROOT) -> list[str]:
    """Repo-relative paths of the hashed files, sorted."""
    found = {p.relative_to(root).as_posix() for package in PACKAGES for p in (root / package).rglob("*.py")}
    found = {f for f in found if "tests" not in f.split("/")[:-1]}
    return sorted(found | set(HARNESS_FILES))


def code_sha256(root: Path = ROOT) -> str:
    h = hashlib.sha256()
    for rel in files(root):
        h.update(rel.encode() + b"\0")
        h.update((root / rel).read_bytes() + b"\0")
    return "sha256:" + h.hexdigest()
