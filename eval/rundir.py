"""Run directories: one per conversation, at
runs/<runtime>/<config hash hex>/<reply model id>/<run id>/<scenario>/<repeat>/.

The hash goes in without its `sha256:` prefix, so no directory name has a colon in it. The run
id keeps two runs on the same config apart. Directories written before Phase 6 have no run id
level; find() reads meta.json, so it finds both layouts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILES = ("meta", "scenario", "expected", "conversation", "activity", "turns", "scores", "judge")
# judge.json comes later, from eval.rubric.judge, and only for the runs that are judged.
HARNESS_FILES = FILES[:-1]


def path(root: Path, runtime: str, config_hash: str, reply_model: str, run_id: str, scenario: str,
         repeat: int) -> Path:
    return (Path(root) / runtime / config_hash.removeprefix("sha256:") / reply_model / run_id / scenario
            / str(repeat))


def dump(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n"


def write(run_dir: Path, **files: Any) -> None:
    unknown = set(files) - set(FILES)
    if unknown:
        raise ValueError(f"not run directory files: {sorted(unknown)}")
    run_dir.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (run_dir / f"{name}.json").write_text(dump(data))


def read(run_dir: Path, name: str) -> Any:
    return json.loads((Path(run_dir) / f"{name}.json").read_text())


def find(root: Path, run_id: str) -> list[Path]:
    """Every run directory under `root` whose meta.json has this run_id, in scenario then repeat order."""
    found = []
    for meta in Path(root).rglob("meta.json"):
        data = json.loads(meta.read_text())
        if data.get("run_id") == run_id:
            found.append((data["scenario"], int(data["repeat"]), meta.parent))
    return [d for _, _, d in sorted(found)]
