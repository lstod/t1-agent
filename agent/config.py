"""Deployment config: load deployment.yaml, apply per-conversation overrides, hash the result.

The hash covers the effective config and the bytes of every prompt file it names, so editing
a prompt changes the hash. Prompt paths can only point inside the deployment's prompts/
folder, and the plan-change confirmation settings can't be overridden.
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

DEPLOYMENTS = Path(__file__).resolve().parent.parent / "deployments"
LOCKED_KEYS = ("plan_confirmation",)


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


def locked_key(overrides: dict, path: str = "") -> str | None:
    """The first override key that touches the plan-change confirmation: the
    plan_confirmation section, or a prompt whose key starts with plan_confirmation."""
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
    return build(data, base)


def from_stored(data: dict) -> Config:
    """Rebuild the Config a conversation was created with. The folder comes from the
    environment, as in load(), never from the stored (overridable) data."""
    return build(data, deployment_dir())
