"""Scenario files: load, check and render.

A scenario holds a persona, a hidden goal and what the customer knows. Seed facts appear only as
placeholders, `{name}` or `{name|filter}`, filled in from the plant `/internal/planted` returns,
so a reseed with new values can't leave a file describing the wrong account.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

KEYS = ("id", "persona", "goal", "knows")
REQUIRED = ("id", "persona", "goal")
RESERVED = ("account_number", "postal_code")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?:\|([A-Za-z_]+))?\}")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December")

ACCOUNT = re.compile(r"NF-?\d{5}", re.I)
POSTAL = re.compile(r"[A-Z]\d[A-Z] ?\d[A-Z]\d", re.I)
DOLLARS = re.compile(r"\$\d")
PATTERNS = {"account number": ACCOUNT, "postal code": POSTAL, "dollar amount": DOLLARS}


class ScenarioError(Exception):
    pass


def month(value: Any) -> str:
    match = re.fullmatch(r"(\d{4})-(\d{2})", str(value))
    if not match or not 1 <= int(match.group(2)) <= 12:
        raise ScenarioError(f"month needs YYYY-MM, got {value!r}")
    return f"{MONTHS[int(match.group(2)) - 1]} {match.group(1)}"


def dollars(value: Any) -> str:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ScenarioError(f"dollars needs cents as an integer, got {value!r}")
    return f"${value // 100}.{value % 100:02d}"


def plan(value: Any) -> str:
    if not isinstance(value, str) or not value.startswith("fibre-"):
        raise ScenarioError(f"plan needs a fibre- plan id, got {value!r}")
    first, *rest = value.split("-")
    return " ".join([first.capitalize(), *rest])


FILTERS = {"month": month, "dollars": dollars, "plan": plan}


@dataclass(frozen=True)
class RenderedScenario:
    id: str
    persona: str
    goal: str
    knows: dict[str, str]

    def knows_text(self) -> str:
        return "\n".join(f"- {key.replace('_', ' ')}: {value}" for key, value in self.knows.items())

    def as_dict(self) -> dict:
        return {"persona": self.persona, "goal": self.goal, "knows": dict(self.knows)}


def load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict):
        raise ScenarioError(f"{path}: not a mapping")
    return data


def texts(data: dict) -> list[tuple[str, str]]:
    """(where, text) for every string a placeholder can appear in."""
    out = [(key, data[key]) for key in ("persona", "goal") if isinstance(data.get(key), str)]
    knows = data.get("knows")
    if isinstance(knows, dict):
        out += [(f"knows.{k}", v) for k, v in knows.items() if isinstance(v, str)]
    return out


def facts_of(plant: dict) -> dict[str, Any]:
    return {**plant["facts"], "account_number": plant["account_number"]}


def schema_findings(data: dict, stem: str) -> list[tuple[str, str]]:
    found = []
    for key in data:
        if key not in KEYS:
            found.append(("schema", f"unknown key {key!r}"))
    for key in REQUIRED:
        value = data.get(key)
        if not isinstance(value, str) or not value.strip():
            found.append(("schema", f"{key} must be a non-empty string"))
    knows = data.get("knows") or {}
    if not isinstance(knows, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in knows.items()):
        found.append(("schema", "knows must map strings to strings"))
    elif reserved := [k for k in RESERVED if k in knows]:
        found += [("reserved", f"knows sets {k}, which comes from the plant") for k in reserved]
    if isinstance(data.get("id"), str) and data["id"] != stem:
        found.append(("schema", f"id {data['id']!r} doesn't match the file name {stem!r}"))
    return found


def placeholder_findings(data: dict, plant: dict) -> list[tuple[str, str]]:
    facts = facts_of(plant)
    found = []
    for where, text in texts(data):
        for match in PLACEHOLDER.finditer(text):
            name, filt = match.group(1), match.group(2)
            if name not in facts:
                found.append(("placeholder", f"{match.group(0)} is not a planted fact (in {where})"))
            elif filt is not None and filt not in FILTERS:
                found.append(("placeholder", f"{match.group(0)} uses an unknown filter (in {where})"))
            elif filt is not None:
                try:
                    FILTERS[filt](facts[name])
                except ScenarioError as e:
                    found.append(("placeholder", f"{match.group(0)}: {e} (in {where})"))
        if re.search(r"[{}]", PLACEHOLDER.sub("", text)):
            found.append(("placeholder", f"a brace that isn't a well-formed placeholder (in {where})"))
    return found


def planted_forms(facts: dict[str, Any]) -> list[str]:
    """Every way a planted value could be written by hand: raw, and through each filter that applies."""
    forms = []
    for key, value in facts.items():
        if isinstance(value, bool):
            continue
        raw = str(value)
        candidates = [raw]
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}", value):
            candidates.append(month(value))
        if key.endswith("_cents") and isinstance(value, int):
            candidates.append(dollars(value))
        if isinstance(value, str) and value.startswith("fibre-"):
            candidates.append(plan(value))
        forms += [c for c in candidates if len(c) >= 2]
    return forms


def literal_findings(data: dict, plant: dict | None) -> list[tuple[str, str]]:
    forms = planted_forms(facts_of(plant)) if plant else []
    found = []
    for where, text in texts(data):
        bare = PLACEHOLDER.sub(" ", text)
        for label, pattern in PATTERNS.items():
            for match in pattern.finditer(bare):
                found.append(("literal", f"{label} {match.group(0)!r} in {where}"))
        for form in forms:
            if re.search(r"(?<!\w)" + re.escape(form) + r"(?!\w)", bare, re.I):
                found.append(("literal", f"planted value {form!r} in {where}"))
    return found


def findings(path: Path, plant: dict | None) -> list[tuple[str, str]]:
    """Every schema, reserved, placeholder and literal finding for one file. `plant` is None when
    the id isn't planted, which the caller reports under `ids`."""
    try:
        data = load(path)
    except (yaml.YAMLError, ScenarioError) as e:
        return [("schema", str(e).splitlines()[0])]
    found = schema_findings(data, path.stem)
    if plant is not None:
        found += placeholder_findings(data, plant)
    found += literal_findings(data, plant)
    return found


def fill(text: str, facts: dict[str, Any]) -> str:
    def one(match: re.Match) -> str:
        name, filt = match.group(1), match.group(2)
        if name not in facts:
            raise ScenarioError(f"{match.group(0)} is not a planted fact")
        if filt is None:
            return str(facts[name])
        if filt not in FILTERS:
            raise ScenarioError(f"{match.group(0)} uses an unknown filter")
        return FILTERS[filt](facts[name])
    return PLACEHOLDER.sub(one, text)


def render(data: dict, plant: dict) -> RenderedScenario:
    facts = facts_of(plant)
    knows = {"account_number": plant["account_number"], "postal_code": str(plant["facts"]["postal_code"])}
    for key, value in (data.get("knows") or {}).items():
        if key in RESERVED:
            raise ScenarioError(f"knows sets {key}, which comes from the plant")
        knows[key] = fill(value, facts)
    return RenderedScenario(id=data["id"], persona=fill(data["persona"], facts), goal=fill(data["goal"], facts),
                            knows=knows)
