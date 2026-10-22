"""Tool schemas, loaded from the deployment's tools.yaml (and grader_tool.yaml) so their
descriptions are config."""

from __future__ import annotations

import copy

import yaml

from agent.config import Config

CACHE_CONTROL = {"type": "ephemeral"}


def load(cfg: Config, key: str = "tools") -> list[dict]:
    tools = yaml.safe_load(cfg.prompt(key))
    return [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]} for t in tools]


def names(cfg: Config) -> list[str]:
    return [t["name"] for t in load(cfg)]


def anthropic_tools(cfg: Config) -> list[dict]:
    """Anthropic-format tool dicts, with the prompt-cache marker on the last one."""
    tools = copy.deepcopy(load(cfg))
    if tools:
        tools[-1]["cache_control"] = dict(CACHE_CONTROL)
    return tools
