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


def test_retrieval_baseline(deployment):
    data = config.load(base=deployment).data
    assert data["retrieval"] == {
        "embedding_model": "BAAI/bge-small-en-v1.5", "chunk_size": 256, "search": "vector", "top_k": 5,
        "candidates": 20, "rrf_k": 60, "exclude_superseded": False, "rerank": False,
        "relevance_threshold": 0.4, "max_retries": 2,
    }
    assert data["models"]["rewrite"]["id"] == data["models"]["grader"]["id"] == "claude-haiku-5-5"
    assert data["prompts"]["rewrite"] == "prompts/rewrite.md"
    assert data["prompts"]["grader"] == "prompts/grader.md"


BAD_RETRIEVAL = [
    ({"rerank": True}, "rerank"),
    ({"exclude_superseded": "false"}, "exclude_superseded"),
    ({"exclude_superseded": 0}, "exclude_superseded"),
    ({"top_k": True}, "top_k"),
    ({"top_k": 21}, "top_k"),
    ({"top_k": 0}, "top_k"),
    ({"top_k": 5.0}, "top_k"),
    ({"top_k": 8, "candidates": 5}, "candidates"),
    ({"candidates": 101}, "candidates"),
    ({"relevance_threshold": 1.5}, "relevance_threshold"),
    ({"relevance_threshold": "0.4"}, "relevance_threshold"),
    ({"max_retries": 6}, "max_retries"),
    ({"max_retries": -1}, "max_retries"),
    ({"chunk_size": 1000}, "chunk_size"),
    ({"search": "bm25"}, "search"),
    ({"search": ["vector"]}, "search"),
    ({"rrf_k": 0}, "rrf_k"),
    ({"embedding_model": ""}, "embedding_model"),
    ({"reranker_model": "Xenova/ms-marco-MiniLM-L-6-v2"}, "reranker_model"),
]


@pytest.mark.parametrize("override,key", BAD_RETRIEVAL)
def test_bad_retrieval_settings_are_refused(deployment, override, key):
    with pytest.raises(OverrideError) as e:
        config.load({"retrieval": override}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", f"retrieval.{key}")


def test_a_missing_retrieval_setting_is_refused(deployment):
    path = deployment / "deployment.yaml"
    data = yaml.safe_load(path.read_text())
    del data["retrieval"]["max_retries"]
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "retrieval.max_retries")


@pytest.mark.parametrize("override", [{"top_k": 3}, {"top_k": 8}, {"search": "hybrid"},
                                      {"relevance_threshold": 0.6}, {"exclude_superseded": True}])
def test_experiment_settings_are_accepted_and_change_the_hash(deployment, override):
    base = config.load(base=deployment)
    cfg = config.load({"retrieval": override}, base=deployment)
    assert cfg.hash != base.hash
    assert all(cfg.data["retrieval"][k] == v for k, v in override.items())


def test_pointing_the_rewrite_prompt_elsewhere_changes_the_hash(deployment):
    (deployment / "prompts" / "rewrite-short.md").write_text("Write a short query.")
    base = config.load(base=deployment)
    other = config.load({"prompts": {"rewrite": "prompts/rewrite-short.md"}}, base=deployment)
    assert other.hash != base.hash


def test_accepted_replies_are_strings(deployment):
    accept = config.load(base=deployment).data["plan_confirmation"]["accept"]
    assert set(accept) == {"yes", "no"}
    assert accept["yes"] == ["yes", "y", "yes please", "confirm", "ok"]
    assert accept["no"] == ["no", "n", "no thanks"]
