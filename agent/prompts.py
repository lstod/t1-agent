"""Prompt rendering, shared by every runtime.

The system prompt is a pure function of the config and the prompt files, so it's identical on
every turn of a conversation and the cache marker on it keeps paying off.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.config import Config

SYSTEM_PLACEHOLDERS = ("persona_name", "tone", "escalation_rules", "handoff_summary")
ESCALATION_PLACEHOLDERS = ("always", "after_failed_verifications")

_NAME = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def render(template: str, values: dict[str, object]) -> str:
    """Replace {name} for each name in `values`, in one pass, so a substituted value is never
    rendered again. Other braces are left as they are."""
    return _NAME.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), template)


def escalation_line(entry: str) -> str:
    return f"- {entry.replace('_', ' ')} (reason: {entry})"


def _file(cfg: "Config", key: str) -> str:
    return cfg.prompt(key).rstrip("\n")


def system_prompt(cfg: "Config") -> str:
    escalation = cfg["escalation"]
    rules = render(_file(cfg, "escalation"), {
        "always": "\n".join(escalation_line(e) for e in escalation["always"]),
        "after_failed_verifications": escalation["after_failed_verifications"],
    })
    return render(_file(cfg, "system"), {
        "persona_name": cfg["persona"]["name"],
        "tone": cfg["persona"]["tone"],
        "escalation_rules": rules,
        "handoff_summary": _file(cfg, "handoff_summary"),
    })
