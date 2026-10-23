"""Every leaf setting in the shipped deployment.yaml says which Phase 6 scorecard decided it,
or that it wasn't tested and where its value came from. No database or network."""

from __future__ import annotations

import re

import pytest

from agent import config

SECTIONS = {"persona", "escalation", "max_turns", "models", "forced_tool_models", "provider",
            "messages", "prompts", "plan_confirmation", "retrieval"}
PREFIXES = ("plan-change:", "exp1:", "exp2:", "exp3:", "exp4:", "not tested in Phase 6;")
KEY = re.compile(r"""^(\s*)("[^"]*"|[A-Za-z0-9_]+):(.*)$""")


def split_comment(line: str) -> tuple[str, str | None]:
    """The line without its trailing comment, and the comment's text."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip(), line[i + 1:].strip()
    return line.rstrip(), None


def uncommented(text: str) -> list[str]:
    """Leaf settings in SECTIONS with no provenance comment, trailing or on the line above."""
    missing, section, previous = [], None, None
    for line in text.splitlines():
        body, comment = split_comment(line)
        if not body.strip():
            previous = comment if body == "" and comment is not None and line.lstrip().startswith("#") else None
            continue
        m = KEY.match(body)
        if m:
            indent, key, value = len(m.group(1)), m.group(2).strip('"'), m.group(3).strip()
            if indent == 0:
                section = key
            leaf = bool(value)
            if section in SECTIONS and leaf:
                notes = [c for c in (comment, previous) if c]
                if not any(n.startswith(PREFIXES) for n in notes):
                    missing.append(f"{section}.{key}" if indent else key)
        previous = None
    return missing


def test_every_shipped_setting_says_where_it_came_from():
    text = (config.deployment_dir() / "deployment.yaml").read_text()
    assert uncommented(text) == []


def test_the_shipped_values_are_the_scorecard_decisions():
    cfg = config.load()
    assert cfg["plan_confirmation"]["match"] == "first_word"
    assert cfg["prompts"]["escalation"] == "prompts/escalation.md"
    assert cfg["prompts"]["tools"] == "prompts/tools.yaml"
    assert cfg["models"]["rewrite"]["id"] == cfg["models"]["grader"]["id"] == "claude-haiku-5-5"
    r = cfg["retrieval"]
    assert (r["search"], r["top_k"], r["exclude_superseded"], r["relevance_threshold"]) == ("vector", 5, False, 0.4)


@pytest.mark.parametrize("text,missing", [
    ("retrieval:\n  top_k: 5\n", ["retrieval.top_k"]),
    ("retrieval:\n  top_k: 5   # tokens\n", ["retrieval.top_k"]),
    ("retrieval:\n  top_k: 5   # exp1: kept\n", []),
    ("retrieval:\n  # exp1: kept\n  top_k: 5\n", []),
    ("retrieval:\n  # exp1: kept\n\n  top_k: 5\n", ["retrieval.top_k"]),
    ("max_turns: 14\n", ["max_turns"]),
    ("name: northwind-fibre\n", []),
    ("plan_confirmation:\n  accept:\n    \"yes\": [\"yes\"]  # plan-change: kept\n    \"no\": [\"no\"]\n",
     ["plan_confirmation.no"]),
    ("messages:\n  no_results: \"a # b\"  # not tested in Phase 6; Phase 4\n", []),
])
def test_a_setting_without_a_provenance_comment_is_caught(text, missing):
    assert uncommented(text) == missing
