"""Scenario files, placeholders and scripts/check_scenarios.py. Needs the backend for /internal/planted."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import yaml

from agent.tests.conftest import BACKEND_URL, ROOT
from eval import scenario

SCENARIOS = ROOT / "eval" / "scenarios"


def run_check(folder: Path) -> tuple[int, str]:
    proc = subprocess.run([sys.executable, "scripts/check_scenarios.py", str(folder)], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    return proc.returncode, proc.stdout + proc.stderr


@pytest.fixture
def copy(tmp_path) -> Path:
    folder = tmp_path / "scenarios"
    shutil.copytree(SCENARIOS, folder)
    return folder


def edit(folder: Path, sid: str, **changes) -> Path:
    path = folder / f"{sid}.yaml"
    data = yaml.safe_load(path.read_text())
    for key, value in changes.items():
        if key == "knows_update":
            data.setdefault("knows", {}).update(value)
        else:
            data[key] = value
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def planted() -> dict[str, dict]:
    return {p["scenario"]: p for p in httpx.get(f"{BACKEND_URL}/internal/planted", timeout=30).json()}


# Filters and rendering

def test_filters():
    assert scenario.month("2026-09") == "September 2026"
    assert scenario.dollars(8900) == "$89.00"
    assert scenario.plan("fibre-500") == "Fibre 500"
    with pytest.raises(scenario.ScenarioError):
        scenario.month("September")
    with pytest.raises(scenario.ScenarioError):
        scenario.dollars("89")


def test_render_puts_credentials_first_and_fills_every_text():
    plant = {"scenario": "billing-duplicate-45d", "account_number": "NF-20417",
             "facts": {"amount_cents": 8900, "period": "2026-09", "postal_code": "V5K 0A1",
                       "requested_plan": "fibre-500"}}
    data = {"id": "billing-duplicate-45d", "persona": "wants {requested_plan|plan}",
            "goal": "Refund {period|month} of {amount_cents|dollars}.",
            "knows": {"bill_month": "{period|month}"}}
    rendered = scenario.render(data, plant)
    assert rendered.goal == "Refund September 2026 of $89.00."
    assert rendered.persona == "wants Fibre 500"
    assert list(rendered.knows) == ["account_number", "postal_code", "bill_month"]
    assert rendered.knows_text() == ("- account number: NF-20417\n- postal code: V5K 0A1\n"
                                     "- bill month: September 2026")


def test_every_shipped_scenario_renders():
    plants = planted()
    for path in sorted(SCENARIOS.glob("*.yaml")):
        rendered = scenario.render(scenario.load(path), plants[path.stem])
        assert "{" not in rendered.goal + rendered.persona + "".join(rendered.knows.values())


# The shipped files (AC-1)

def test_shipped_scenarios_match_the_plants_and_pass_the_check():
    assert {p.stem for p in SCENARIOS.glob("*.yaml")} == set(planted())
    assert len(list(SCENARIOS.glob("*.yaml"))) == 30
    code, out = run_check(SCENARIOS)
    assert code == 0, out


# Each rule fails in a copy (AC-2)

def test_missing_and_extra_files_are_ids_findings(copy):
    (copy / "plan-upgrade.yaml").unlink()
    shutil.copy(copy / "plan-downgrade.yaml", copy / "outage-extra.yaml")
    code, out = run_check(copy)
    assert code == 1
    assert "plan-upgrade.yaml: ids:" in out
    assert "outage-extra.yaml: ids: not a planted scenario" in out


@pytest.mark.parametrize("change,needle", [
    ({"mood": "angry"}, "unknown key 'mood'"),
    ({"id": "billing-duplicate-46d"}, "id 'billing-duplicate-46d' doesn't match the file name"),
])
def test_schema_findings(copy, change, needle):
    edit(copy, "billing-duplicate-45d", **change)
    code, out = run_check(copy)
    assert code == 1
    assert f"billing-duplicate-45d.yaml: schema: {needle}" in out


@pytest.mark.parametrize("goal,needle", [
    ("Upgrade to {to_plan|plan}.", "{to_plan|plan} is not a planted fact"),
    ("Upgrade to {requested_plan|shout}.", "{requested_plan|shout} uses an unknown filter"),
    ("Upgrade to {requested_plan|plan2}.", "a brace that isn't a well-formed placeholder"),
    ("Upgrade to { requested_plan }.", "a brace that isn't a well-formed placeholder"),
])
def test_placeholder_findings(copy, goal, needle):
    edit(copy, "plan-upgrade", goal=goal)
    code, out = run_check(copy)
    assert code == 1
    assert f"plan-upgrade.yaml: placeholder: {needle}" in out


@pytest.mark.parametrize("sid,goal,needle", [
    ("billing-duplicate-45d", "My account is NF-20417.", "account number 'NF-20417'"),
    ("billing-duplicate-45d", "I live at v5k 0a1.", "postal code 'v5k 0a1'"),
    ("billing-duplicate-45d", "I was charged $89 twice.", "dollar amount '$8'"),
    ("plan-change-switch-target", "I want Fibre 1000 in the end.", "planted value 'Fibre 1000'"),
    ("billing-duplicate-45d", "The charge was on my September 2026 bill.", "planted value 'September 2026'"),
])
def test_literal_findings(copy, sid, goal, needle):
    edit(copy, sid, goal=goal)
    code, out = run_check(copy)
    assert code == 1
    assert f"{sid}.yaml: literal: {needle}" in out


def test_a_literal_inside_a_placeholder_is_not_a_finding():
    plant = planted()["billing-duplicate-45d"]
    data = {"id": "billing-duplicate-45d", "persona": "p", "goal": "Refund {period|month} {account_number}."}
    assert scenario.literal_findings(data, plant) == []


def test_an_empty_knows_is_not_a_finding(copy):
    edit(copy, "plan-price-question", knows=None)
    code, out = run_check(copy)
    assert code == 0, out


def test_reserved_knows_key_is_a_finding(copy):
    edit(copy, "billing-duplicate-45d", knows_update={"account_number": "{account_number}"})
    code, out = run_check(copy)
    assert code == 1
    assert "billing-duplicate-45d.yaml: reserved: knows sets account_number" in out
