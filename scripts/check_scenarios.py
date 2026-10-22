"""Gate: the scenario files match the planted scenarios and hold no literal seed facts.

    docker compose run --rm tools python scripts/check_scenarios.py [scenarios_dir]

Needs PyYAML and the backend's /internal routes, so it runs in the tools image. Prints
`path: rule: detail` per finding and exits 1 if there are any.

Rules:
  ids          the file ids equal the /internal/planted scenarios
  schema       id, persona and goal are non-empty strings, knows maps strings to strings,
               no other key, and id equals the file name
  placeholder  {name} or {name|filter} names a planted fact (or account_number) and a known filter
  literal      no account number, postal code or dollar amount, and none of the scenario's own
               planted values, raw or filtered, outside a placeholder
  reserved     knows doesn't set account_number or postal_code
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval import scenario  # noqa: E402


def planted(base: str) -> dict[str, dict]:
    resp = httpx.get(base.rstrip("/") + "/internal/planted", timeout=30)
    resp.raise_for_status()
    return {p["scenario"]: p for p in resp.json()}


def shown(path: Path) -> Path:
    path = path.resolve()
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def main(argv: list[str]) -> int:
    folder = shown(Path(argv[1]) if len(argv) > 1 else ROOT / "eval" / "scenarios")
    plants = planted(os.environ.get("BACKEND_URL", "http://backend:8080"))
    paths = {p.stem: p for p in sorted((ROOT / folder).glob("*.yaml"))}
    lines = []
    for missing in sorted(set(plants) - set(paths)):
        lines.append(f"{folder / (missing + '.yaml')}: ids: no file for planted scenario {missing}")
    for stem, path in paths.items():
        if stem not in plants:
            lines.append(f"{shown(path)}: ids: not a planted scenario")
        for rule, detail in scenario.findings(path, plants.get(stem)):
            lines.append(f"{shown(path)}: {rule}: {detail}")
    for line in lines:
        print(line)
    if not lines:
        print(f"check_scenarios: {len(paths)} files, all passed")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
