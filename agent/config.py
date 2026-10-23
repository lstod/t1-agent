"""Deployment config: load deployment.yaml, apply per-conversation overrides, hash the result.

The hash covers the effective config and the bytes of every prompt file it names, so editing
a prompt changes the hash. Prompt paths can only point inside the deployment's prompts/
folder, and the plan-change confirmation and forced-tool settings can't be overridden.

load() validates the whole config before a conversation starts: known keys with exact types
and bounds, every model priced, the placeholders the system prompt needs. Unknown keys are
kept and hashed, except under `retrieval`, where one would claim a setting nothing reads.
from_stored() doesn't validate, so a later edit to pricing.yaml or a prompt never breaks a
conversation that's already open.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agent import prompts, provider

DEPLOYMENTS = Path(__file__).resolve().parent.parent / "deployments"
LOCKED_KEYS = ("plan_confirmation", "forced_tool_models", "unforced_tool_retries")
MODEL_STEPS = ("reply", "rewrite", "grader", "simulator", "judge")
REQUIRED_PROMPTS = ("system", "escalation", "handoff_summary", "tools", "plan_confirmation",
                    "plan_confirmation_retry", "plan_confirmation_expired", "rewrite", "rewrite_input",
                    "grader", "grader_input", "grader_tool", "simulator", "simulator_input", "simulator_tool",
                    "goal_check", "goal_check_input", "goal_check_tool")
PLACEHOLDERS = {"system": prompts.SYSTEM_PLACEHOLDERS, "escalation": prompts.ESCALATION_PLACEHOLDERS,
                "simulator": ("persona", "goal", "knows"), "goal_check": ("goal",)}
ONE_TOOL_PROMPTS = ("grader_tool", "simulator_tool", "goal_check_tool")


class OverrideError(Exception):
    def __init__(self, error: str, key: str):
        super().__init__(f"{error}: {key}")
        self.error = error
        self.key = key


@dataclass(frozen=True)
class Config:
    data: dict[str, Any]
    hash: str
    base: Path

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def prompt_path(self, key: str) -> Path:
        return resolve_prompt(self.base, key, self.data["prompts"][key])

    def prompt(self, key: str) -> str:
        return self.prompt_path(key).read_text()


def deployment_dir(name: str | None = None) -> Path:
    return DEPLOYMENTS / (name or os.environ.get("AGENT_DEPLOYMENT", "northwind-fibre"))


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def resolve_prompt(base: Path, key: str, raw: Any) -> Path:
    prompts = (base / "prompts").resolve()
    if not isinstance(raw, str) or not raw:
        raise OverrideError("bad_prompt_path", f"prompts.{key}")
    path = (base / raw).resolve()
    if not path.is_relative_to(prompts) or not path.is_file():
        raise OverrideError("bad_prompt_path", f"prompts.{key}")
    return path


def canonical_json(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def config_hash(data: dict, base: Path) -> str:
    h = hashlib.sha256(canonical_json(data))
    for key in sorted(data["prompts"]):
        h.update(resolve_prompt(base, key, data["prompts"][key]).read_bytes())
    return "sha256:" + h.hexdigest()


def build(data: dict, base: Path) -> Config:
    prompts = data.get("prompts")
    if not isinstance(prompts, dict):
        raise OverrideError("bad_prompt_path", "prompts")
    for key, raw in prompts.items():
        resolve_prompt(base, key, raw)
    return Config(data=data, hash=config_hash(data, base), base=base)


def _integer(value: Any, low: int, high: int) -> bool:
    # bool is a subclass of int; `top_k: true` must not pass as 1.
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _number(value: Any, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high


# Bounds keep a grader request within its max_tokens (20 scores) and a search within 18 model calls.
RETRIEVAL_RULES: dict[str, Any] = {
    "embedding_model": lambda v, r: isinstance(v, str) and bool(v.strip()),
    "chunk_size": lambda v, r: _integer(v, 32, 480),
    "search": lambda v, r: isinstance(v, str) and v in ("vector", "hybrid"),
    "top_k": lambda v, r: _integer(v, 1, 20),
    "candidates": lambda v, r: _integer(v, 1, 100) and _integer(r.get("top_k"), 1, 20) and v >= r["top_k"],
    "rrf_k": lambda v, r: _integer(v, 1, 1000),
    "exclude_superseded": lambda v, r: isinstance(v, bool),
    "rerank": lambda v, r: v is False,
    "relevance_threshold": lambda v, r: _number(v, 0, 1),
    "max_retries": lambda v, r: _integer(v, 0, 5),
}


def validate_retrieval(data: dict) -> None:
    retrieval = data.get("retrieval")
    if not isinstance(retrieval, dict):
        raise OverrideError("bad_setting", "retrieval")
    for key in retrieval:
        if key not in RETRIEVAL_RULES:
            raise OverrideError("bad_setting", f"retrieval.{key}")
    for key, ok in RETRIEVAL_RULES.items():
        if key not in retrieval or not ok(retrieval[key], retrieval):
            raise OverrideError("bad_setting", f"retrieval.{key}")


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _texts(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(_text(v) for v in value)


def _accept(value: Any) -> bool:
    # A bare YAML yes/no key loads as True/False, which this refuses.
    return (isinstance(value, dict) and set(value) == {"yes", "no"}
            and all(isinstance(v, list) and v and all(isinstance(s, str) for s in v) for v in value.values()))


def _words(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w.strip() and not any(
        c.isspace() for c in w.strip()) for w in value)


SETTING_RULES: dict[str, Any] = {
    "name": _text,
    "runtime": _text,
    "persona.name": _text,
    "persona.tone": _text,
    "escalation.always": _texts,
    "escalation.after_failed_verifications": lambda v: _integer(v, 1, 10),
    "max_turns": lambda v: _integer(v, 1, 100),
    "provider.timeout_s": lambda v: _number(v, 0, 600) and v > 0,
    "provider.max_attempts": lambda v: _integer(v, 1, 10),
    "provider.backoff_s": lambda v: _number(v, 0, 60),
    "provider.backoff_max_s": lambda v: _number(v, 0, 60),
    "provider.unforced_tool_retries": lambda v: _integer(v, 0, 3),
    "messages.no_results": _text,
    "plan_confirmation.accept": _accept,
    "plan_confirmation.max_unrecognised": lambda v: _integer(v, 1, 10),
    "plan_confirmation.match": lambda v: v in ("exact", "first_word"),
    "plan_confirmation.hedges": _words,
}

_MISSING = object()


def _at(data: dict, dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def validate_settings(data: dict) -> None:
    for key, ok in SETTING_RULES.items():
        if not ok(_at(data, key)):
            raise OverrideError("bad_setting", key)
    whole = _at(data, "plan_confirmation.whole_reply_only")
    yes = data["plan_confirmation"]["accept"]["yes"]
    if not (isinstance(whole, list) and all(isinstance(w, str) and w in yes for w in whole)):
        raise OverrideError("bad_setting", "plan_confirmation.whole_reply_only")


def validate_models(data: dict, pricing: dict) -> None:
    """Every step priced and bounded. A temperature on a provider step is refused when the
    SDK can't send it, rather than dropped; the reply step's goes to ChatAnthropic as is."""
    if not pricing:
        raise OverrideError("bad_setting", "pricing")
    models = data.get("models")
    if not isinstance(models, dict):
        raise OverrideError("bad_setting", "models")
    for step in MODEL_STEPS:
        model = models.get(step)
        key = f"models.{step}"
        if not isinstance(model, dict):
            raise OverrideError("bad_setting", key)
        if not (_text(model.get("id")) and provider.priced(pricing, model["id"])):
            raise OverrideError("bad_setting", f"{key}.id")
        if not _integer(model.get("max_tokens"), 1, 8192):
            raise OverrideError("bad_setting", f"{key}.max_tokens")
        if "temperature" in model and not (
                _number(model["temperature"], 0, 1) and (step == "reply" or provider.accepts_temperature())):
            raise OverrideError("bad_setting", f"{key}.temperature")
        if step == "reply" and not isinstance(model.get("disable_parallel_tool_use", False), bool):
            raise OverrideError("bad_setting", f"{key}.disable_parallel_tool_use")
    forced = data.get("forced_tool_models")
    if not (isinstance(forced, list) and all(_text(m) and provider.priced(pricing, m) for m in forced)):
        raise OverrideError("bad_setting", "forced_tool_models")


def validate_prompts(data: dict, base: Path) -> None:
    prompts_ = data.get("prompts")
    if not isinstance(prompts_, dict):
        raise OverrideError("bad_prompt_path", "prompts")
    for key, raw in prompts_.items():
        resolve_prompt(base, key, raw)
    for key in REQUIRED_PROMPTS:
        if key not in prompts_:
            raise OverrideError("bad_setting", f"prompts.{key}")
    for key, names in PLACEHOLDERS.items():
        try:
            text = resolve_prompt(base, key, prompts_[key]).read_text()
        except UnicodeDecodeError:
            raise OverrideError("bad_setting", f"prompts.{key}") from None
        if any("{" + name + "}" not in text for name in names):
            raise OverrideError("bad_setting", f"prompts.{key}")
    for key in ONE_TOOL_PROMPTS:
        if not _one_tool(resolve_prompt(base, key, prompts_[key])):
            raise OverrideError("bad_setting", f"prompts.{key}")


def _one_tool(path: Path) -> bool:
    """The grader, the simulator and the goal check are forced to call exactly one tool, so each file must define
    exactly one."""
    try:
        tools = yaml.safe_load(path.read_text())
    except (UnicodeDecodeError, yaml.YAMLError):
        return False
    return (isinstance(tools, list) and len(tools) == 1 and isinstance(tools[0], dict)
            and _text(tools[0].get("name")) and _text(tools[0].get("description"))
            and isinstance(tools[0].get("input_schema"), dict))


def validate(data: dict, base: Path) -> None:
    validate_settings(data)
    validate_models(data, provider.load_pricing(base))
    validate_retrieval(data)
    validate_prompts(data, base)


def locked_key(overrides: dict, path: str = "") -> str | None:
    """The first override key, at any depth, that starts with a locked name: the plan-change
    confirmation (its section and its prompts) and the forced-tool settings."""
    for key, value in overrides.items():
        dotted = f"{path}.{key}" if path else str(key)
        if any(str(key).startswith(locked) for locked in LOCKED_KEYS):
            return dotted
        if isinstance(value, dict) and (found := locked_key(value, dotted)):
            return found
    return None


def load(overrides: dict | None = None, base: Path | None = None) -> Config:
    base = base or deployment_dir()
    data = yaml.safe_load((base / "deployment.yaml").read_text())
    if overrides:
        if key := locked_key(overrides):
            raise OverrideError("override_not_allowed", key)
        data = deep_merge(data, overrides)
    validate(data, base)
    return build(data, base)


def from_stored(data: dict) -> Config:
    """Rebuild the Config a conversation was created with. The folder comes from the
    environment, as in load(), never from the stored (overridable) data."""
    return build(data, deployment_dir())
