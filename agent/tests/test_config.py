"""Config loading, override rules and the config hash. No database or network."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest
import yaml

from agent import config
from agent.config import OverrideError


@pytest.fixture
def deployment(tmp_path):
    base = tmp_path / "northwind-fibre"
    shutil.copytree(config.deployment_dir(), base)
    return base


def reference_hash(data: dict, base) -> str:
    h = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    for key in sorted(data["prompts"]):
        h.update((base / data["prompts"][key]).read_bytes())
    return "sha256:" + h.hexdigest()


def test_hash_matches_the_formula(deployment):
    cfg = config.load(base=deployment)
    assert cfg.data == yaml.safe_load((deployment / "deployment.yaml").read_text())
    assert cfg.hash == reference_hash(cfg.data, deployment)


def test_editing_a_prompt_changes_the_hash(deployment):
    before = config.load(base=deployment).hash
    path = deployment / "prompts" / "plan_confirmation.md"
    path.write_text(path.read_text() + " ")
    assert config.load(base=deployment).hash != before


def test_pointing_a_prompt_at_another_file_changes_the_hash(deployment):
    (deployment / "prompts" / "system-terse.md").write_text("Be terse.")
    base = config.load(base=deployment)
    other = config.load({"prompts": {"system": "prompts/system-terse.md"}}, base=deployment)
    assert other.hash != base.hash
    assert other.data["prompts"]["system"] == "prompts/system-terse.md"
    assert other.prompt("system") == "Be terse."


def test_overrides_deep_merge(deployment):
    cfg = config.load({"models": {"reply": {"max_tokens": 10}}}, base=deployment)
    assert cfg.data["models"]["reply"]["max_tokens"] == 10
    assert cfg.data["models"]["reply"]["id"] == "claude-sonnet-4-5-20250929"
    assert cfg.hash != config.load(base=deployment).hash


@pytest.mark.parametrize("path", ["../../../.env", "/etc/passwd", "prompts/../deployment.yaml",
                                  "prompts/missing.md", "", 7])
def test_prompt_paths_outside_prompts_are_refused(deployment, path):
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {"system": path}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_prompt_path", "prompts.system")


def test_symlink_out_of_prompts_is_refused(deployment, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("ANTHROPIC_API_KEY=sk-ant-nope")
    (deployment / "prompts" / "sneaky.md").symlink_to(secret)
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {"system": "prompts/sneaky.md"}}, base=deployment)
    assert e.value.error == "bad_prompt_path"


@pytest.mark.parametrize("override,key", [
    ({"plan_confirmation": {"accept": {"yes": ["maybe"]}}}, "plan_confirmation"),
    ({"plan_confirmation": {"max_unrecognised": 0}}, "plan_confirmation"),
    ({"prompts": {"plan_confirmation": "prompts/system.md"}}, "prompts.plan_confirmation"),
    ({"prompts": {"plan_confirmation_retry": "prompts/system.md"}}, "prompts.plan_confirmation_retry"),
    ({"prompts": {"plan_confirmation_expired": "prompts/system.md"}}, "prompts.plan_confirmation_expired"),
])
def test_confirmation_settings_cannot_be_overridden(deployment, override, key):
    with pytest.raises(OverrideError) as e:
        config.load(override, base=deployment)
    assert (e.value.error, e.value.key) == ("override_not_allowed", key)


def test_overriding_name_cannot_move_the_prompt_folder():
    cfg = config.load({"name": "/etc"})
    rebuilt = config.from_stored(cfg.data)
    assert rebuilt.base == config.deployment_dir()
    assert rebuilt.hash == cfg.hash


def test_accepted_replies_are_strings(deployment):
    accept = config.load(base=deployment).data["plan_confirmation"]["accept"]
    assert set(accept) == {"yes", "no"}
    assert accept["yes"] == ["yes", "y", "yes please", "confirm", "ok"]
    assert accept["no"] == ["no", "n", "no thanks"]
