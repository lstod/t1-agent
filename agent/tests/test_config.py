"""Config loading, override rules and the config hash. No database or network."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest
import yaml

from agent import config, prompts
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


TERSE = "Be terse, {persona_name}, in a {tone} tone.\n{escalation_rules}\n{handoff_summary}"


def test_pointing_a_prompt_at_another_file_changes_the_hash(deployment):
    (deployment / "prompts" / "system-terse.md").write_text(TERSE)
    base = config.load(base=deployment)
    other = config.load({"prompts": {"system": "prompts/system-terse.md"}}, base=deployment)
    assert other.hash != base.hash
    assert other.data["prompts"]["system"] == "prompts/system-terse.md"
    assert other.prompt("system") == TERSE


def test_overrides_deep_merge(deployment):
    cfg = config.load({"models": {"reply": {"max_tokens": 10}}}, base=deployment)
    assert cfg.data["models"]["reply"]["max_tokens"] == 10
    assert cfg.data["models"]["reply"]["id"] == "claude-sonnet-5-5"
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
    ({"plan_confirmation": {"match": "first_word"}}, "plan_confirmation"),
    ({"plan_confirmation": {"hedges": ["but"]}}, "plan_confirmation"),
    ({"plan_confirmation": {"whole_reply_only": []}}, "plan_confirmation"),
    ({"prompts": {"plan_confirmation": "prompts/system.md"}}, "prompts.plan_confirmation"),
    ({"prompts": {"plan_confirmation_retry": "prompts/system.md"}}, "prompts.plan_confirmation_retry"),
    ({"prompts": {"plan_confirmation_expired": "prompts/system.md"}}, "prompts.plan_confirmation_expired"),
])
def test_confirmation_settings_cannot_be_overridden(deployment, override, key):
    with pytest.raises(OverrideError) as e:
        config.load(override, base=deployment)
    assert (e.value.error, e.value.key) == ("override_not_allowed", key)


def write_confirmation(deployment, **settings) -> None:
    path = deployment / "deployment.yaml"
    data = yaml.safe_load(path.read_text())
    for key, value in settings.items():
        if value is None:
            del data["plan_confirmation"][key]
        else:
            data["plan_confirmation"][key] = value
    path.write_text(yaml.safe_dump(data))


@pytest.mark.parametrize("settings,key", [
    ({"match": None}, "plan_confirmation.match"),
    ({"match": "fuzzy"}, "plan_confirmation.match"),
    ({"match": True}, "plan_confirmation.match"),
    ({"hedges": None}, "plan_confirmation.hedges"),
    ({"hedges": []}, "plan_confirmation.hedges"),
    ({"hedges": ["but", "not now"]}, "plan_confirmation.hedges"),
    ({"hedges": "but"}, "plan_confirmation.hedges"),
    ({"whole_reply_only": None}, "plan_confirmation.whole_reply_only"),
    ({"whole_reply_only": ["sure"]}, "plan_confirmation.whole_reply_only"),
    ({"whole_reply_only": "ok"}, "plan_confirmation.whole_reply_only"),
])
def test_bad_confirmation_settings_are_refused(deployment, settings, key):
    write_confirmation(deployment, **settings)
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", key)


def test_both_reply_rules_load_and_hash_differently(deployment):
    write_confirmation(deployment, match="exact")
    exact = config.load(base=deployment)
    assert exact.data["plan_confirmation"]["match"] == "exact"
    assert exact.data["plan_confirmation"]["whole_reply_only"] == ["ok", "confirm"]
    assert exact.data["plan_confirmation"]["hedges"] == ["but", "not", "instead", "wait", "actually"]
    write_confirmation(deployment, match="first_word")
    assert config.load(base=deployment).hash != exact.hash


def write_top(deployment, key: str, value, section: str | None = None) -> None:
    path = deployment / "deployment.yaml"
    data = yaml.safe_load(path.read_text())
    node = data[section] if section else data
    if value is None:
        del node[key]
    else:
        node[key] = value
    path.write_text(yaml.safe_dump(data))


@pytest.mark.parametrize("value", [None, "claude-haiku-5-5", ["claude-unknown-1"], [7], [""]])
def test_bad_forced_tool_models_are_refused(deployment, value):
    write_top(deployment, "forced_tool_models", value)
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "forced_tool_models")


@pytest.mark.parametrize("value", [None, -1, 4, True, "1", 1.0])
def test_bad_unforced_tool_retries_are_refused(deployment, value):
    write_top(deployment, "unforced_tool_retries", value, section="provider")
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "provider.unforced_tool_retries")


def test_an_empty_forced_list_and_zero_retries_load(deployment):
    write_top(deployment, "forced_tool_models", [])
    write_top(deployment, "unforced_tool_retries", 0, section="provider")
    cfg = config.load(base=deployment)
    assert cfg["forced_tool_models"] == [] and cfg["provider"]["unforced_tool_retries"] == 0


@pytest.mark.parametrize("override,key", [
    ({"forced_tool_models": ["claude-sonnet-5-5"]}, "forced_tool_models"),
    ({"forced_tool_models": []}, "forced_tool_models"),
    ({"provider": {"unforced_tool_retries": 0}}, "provider.unforced_tool_retries"),
])
def test_forced_tool_settings_cannot_be_overridden(deployment, override, key):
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


# Phase 4: the whole config.

SHIPPED_PROMPTS = {
    "system": "prompts/system.md",
    "escalation": "prompts/escalation.md",
    "handoff_summary": "prompts/handoff_summary.md",
    "tools": "prompts/tools.yaml",
    "plan_confirmation": "prompts/plan_confirmation.md",
    "plan_confirmation_retry": "prompts/plan_confirmation_retry.md",
    "plan_confirmation_expired": "prompts/plan_confirmation_expired.md",
    "rewrite": "prompts/rewrite.md",
    "rewrite_input": "prompts/rewrite_input.md",
    "grader": "prompts/grader.md",
    "grader_input": "prompts/grader_input.md",
    "grader_tool": "prompts/grader_tool.yaml",
    "simulator": "prompts/simulator.md",
    "simulator_input": "prompts/simulator_input.md",
    "simulator_tool": "prompts/simulator_tool.yaml",
    "goal_check": "prompts/goal_check.md",
    "goal_check_input": "prompts/goal_check_input.md",
    "goal_check_tool": "prompts/goal_check_tool.yaml",
}


def test_shipped_config(deployment):
    data = config.load(base=deployment).data
    assert data["name"] == "northwind-fibre" and data["runtime"] == "langgraph"
    assert data["persona"] == {"name": "Nora", "tone": "warm, brief, no exclamation marks"}
    assert data["escalation"] == {"always": ["cancellation", "legal_threat", "bereavement"],
                                  "after_failed_verifications": 2}
    assert data["max_turns"] == 14
    assert data["models"] == {
        "reply": {"id": "claude-sonnet-5-5", "max_tokens": 1024, "disable_parallel_tool_use": True},
        "rewrite": {"id": "claude-haiku-5-5", "max_tokens": 128},
        "grader": {"id": "claude-haiku-5-5", "max_tokens": 512},
        "simulator": {"id": "claude-haiku-5-5", "max_tokens": 512},
        "judge": {"id": "claude-sonnet-5-5", "max_tokens": 1024},
    }
    assert data["provider"] == {"timeout_s": 30, "max_attempts": 3, "backoff_s": 0.5, "backoff_max_s": 8,
                                "unforced_tool_retries": 1}
    assert data["forced_tool_models"] == ["claude-haiku-5-5"]
    assert data["messages"] == {"no_results": "no relevant documents"}
    assert data["prompts"] == SHIPPED_PROMPTS
    assert "tools" not in data and "confirm_classifier" not in data["models"]
    assert all((deployment / path).is_file() for path in data["prompts"].values())


BAD_SETTINGS = [
    ({"models": {"reply": {"id": "claude-unknown-1"}}}, "models.reply.id"),
    ({"models": {"judge": {"id": "claude-unknown-1"}}}, "models.judge.id"),
    ({"models": {"rewrite": {"temperature": 0.2}}}, "models.rewrite.temperature"),
    ({"models": {"reply": {"temperature": 2}}}, "models.reply.temperature"),
    ({"models": {"reply": {"max_tokens": True}}}, "models.reply.max_tokens"),
    ({"models": {"grader": {"max_tokens": 0}}}, "models.grader.max_tokens"),
    ({"models": {"reply": {"disable_parallel_tool_use": "yes"}}}, "models.reply.disable_parallel_tool_use"),
    ({"models": {"simulator": "claude-haiku-5-5"}}, "models.simulator"),
    ({"max_turns": 0}, "max_turns"),
    ({"max_turns": 101}, "max_turns"),
    ({"max_turns": True}, "max_turns"),
    ({"persona": {"tone": ""}}, "persona.tone"),
    ({"persona": {"name": 7}}, "persona.name"),
    ({"escalation": {"always": []}}, "escalation.always"),
    ({"escalation": {"always": "cancellation"}}, "escalation.always"),
    ({"escalation": {"after_failed_verifications": True}}, "escalation.after_failed_verifications"),
    ({"escalation": {"after_failed_verifications": 11}}, "escalation.after_failed_verifications"),
    ({"provider": {"max_attempts": 0}}, "provider.max_attempts"),
    ({"provider": {"timeout_s": 0}}, "provider.timeout_s"),
    ({"provider": {"backoff_s": "0.5"}}, "provider.backoff_s"),
    ({"messages": {"no_results": ""}}, "messages.no_results"),
    ({"name": ""}, "name"),
]


@pytest.mark.parametrize("override,key", BAD_SETTINGS)
def test_bad_settings_are_refused(deployment, override, key):
    with pytest.raises(OverrideError) as e:
        config.load(override, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", key)


def test_a_missing_prompt_file_is_still_a_bad_path(deployment):
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {"system": "prompts/missing.md"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_prompt_path", "prompts.system")


@pytest.mark.parametrize("key,placeholder", [("system", "{tone}"), ("system", "{handoff_summary}"),
                                             ("escalation", "{always}"),
                                             ("escalation", "{after_failed_verifications}")])
def test_a_prompt_missing_a_placeholder_is_refused(deployment, key, placeholder):
    source = deployment / "prompts" / f"{key}.md"
    (deployment / "prompts" / f"{key}-old.md").write_text(source.read_text().replace(placeholder, ""))
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {key: f"prompts/{key}-old.md"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", f"prompts.{key}")
    source.write_text(source.read_text().replace(placeholder, ""))
    with pytest.raises(OverrideError):
        config.load(base=deployment)


def test_a_system_prompt_that_is_not_utf8_is_refused(deployment):
    (deployment / "prompts" / "system-latin1.md").write_bytes("café {tone}".encode("latin-1"))
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {"system": "prompts/system-latin1.md"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "prompts.system")


@pytest.mark.parametrize("contents", ["[]\n", "- name: a\n- name: b\n", "- {name: record_grades}\n", "[: oops\n"])
def test_a_malformed_grader_tool_is_refused(deployment, contents):
    (deployment / "prompts" / "grader_tool-bad.yaml").write_text(contents)
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {"grader_tool": "prompts/grader_tool-bad.yaml"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "prompts.grader_tool")


def test_a_required_prompt_key_is_refused_when_missing(deployment):
    path = deployment / "deployment.yaml"
    data = yaml.safe_load(path.read_text())
    del data["prompts"]["grader_tool"]
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "prompts.grader_tool")


def test_a_bare_yaml_yes_key_is_refused(deployment):
    path = deployment / "deployment.yaml"
    path.write_text(path.read_text().replace('"yes":', "yes:"))
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "plan_confirmation.accept")


def test_unknown_keys_are_kept_and_hashed_outside_retrieval(deployment):
    base = config.load(base=deployment)
    cfg = config.load({"notes": "exp2 variant b", "models": {"reply": {"top_p_note": "x"}}}, base=deployment)
    assert cfg.data["notes"] == "exp2 variant b" and cfg.data["models"]["reply"]["top_p_note"] == "x"
    assert cfg.hash != base.hash
    with pytest.raises(OverrideError) as e:
        config.load({"retrieval": {"reranker_model": "x"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "retrieval.reranker_model")


@pytest.mark.parametrize("override", [{"persona": {"name": "Ava"}}, {"persona": {"tone": "formal"}},
                                      {"escalation": {"after_failed_verifications": 3}},
                                      {"escalation": {"always": ["cancellation"]}},
                                      {"messages": {"no_results": "nothing found"}},
                                      {"provider": {"timeout_s": 5}}])
def test_new_settings_change_the_hash(deployment, override):
    assert config.load(override, base=deployment).hash != config.load(base=deployment).hash


@pytest.mark.parametrize("name", ["escalation.md", "handoff_summary.md", "rewrite_input.md", "grader_input.md",
                                  "grader_tool.yaml"])
def test_editing_a_new_prompt_file_changes_the_hash(deployment, name):
    before = config.load(base=deployment).hash
    path = deployment / "prompts" / name
    path.write_text(path.read_text() + " ")
    assert config.load(base=deployment).hash != before


@pytest.mark.parametrize("contents", [None, "claude: {input: ["])
def test_a_missing_or_broken_pricing_file_is_refused_at_load(deployment, contents):
    path = deployment / "pricing.yaml"
    if contents is None:
        path.unlink()
    else:
        path.write_text(contents)
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "pricing")


# Phase 5: the simulated customer's prompts.

@pytest.mark.parametrize("key", ["simulator", "goal_check"])
def test_a_simulator_prompt_missing_goal_is_refused(deployment, key):
    source = deployment / "prompts" / f"{key}.md"
    (deployment / "prompts" / f"{key}-old.md").write_text(source.read_text().replace("{goal}", ""))
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {key: f"prompts/{key}-old.md"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", f"prompts.{key}")


@pytest.mark.parametrize("key", ["simulator_tool", "goal_check_tool"])
def test_a_simulator_tool_file_with_two_tools_is_refused(deployment, key):
    tool = yaml.safe_load((deployment / "prompts" / f"{key}.yaml").read_text())[0]
    (deployment / "prompts" / f"{key}-two.yaml").write_text(
        yaml.safe_dump([tool, {**tool, "name": "other_turn"}]))
    with pytest.raises(OverrideError) as e:
        config.load({"prompts": {key: f"prompts/{key}-two.yaml"}}, base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", f"prompts.{key}")


def test_a_deployment_without_simulator_input_is_refused(deployment):
    path = deployment / "deployment.yaml"
    data = yaml.safe_load(path.read_text())
    del data["prompts"]["simulator_input"]
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(OverrideError) as e:
        config.load(base=deployment)
    assert (e.value.error, e.value.key) == ("bad_setting", "prompts.simulator_input")


def test_a_stored_config_is_not_revalidated(deployment):
    data = {**config.load().data, "max_turns": 0}
    assert config.from_stored(data).data["max_turns"] == 0


# Phase 6 variants

@pytest.mark.parametrize("variant,says", [("escalation-when-not", "Anger or frustration"),
                                          ("escalation-ask-first", "offer a person first")])
def test_the_escalation_variants_load_as_overrides(deployment, variant, says):
    base = config.load(base=deployment)
    cfg = config.load({"prompts": {"escalation": f"prompts/{variant}.md"}}, base=deployment)
    assert cfg.hash != base.hash
    system = prompts.system_prompt(cfg)
    assert says in system and "- legal threat (reason: legal_threat)" in system
    assert "has failed 2 times" in system and "{" not in system


def test_the_tools_variant_changes_only_descriptions(deployment):
    def strip(tools: list[dict]) -> list[dict]:
        return [{"name": t["name"], "input_schema": t["input_schema"]} for t in tools]

    shipped = yaml.safe_load((deployment / "prompts" / "tools.yaml").read_text())
    variant = yaml.safe_load((deployment / "prompts" / "tools-when-not.yaml").read_text())
    assert strip(variant) == strip(shipped)
    assert all(v["description"] != s["description"] and v["description"].startswith(s["description"])
               for v, s in zip(variant, shipped))
    assert all(set(t) == {"name", "description", "input_schema"} for t in variant)
    cfg = config.load({"prompts": {"tools": "prompts/tools-when-not.yaml"}}, base=deployment)
    assert cfg.hash != config.load(base=deployment).hash


ROOT = config.DEPLOYMENTS.parent
EXPERIMENTS = sorted((ROOT / "eval" / "experiments").glob("*.yaml"))


@pytest.mark.parametrize("path", EXPERIMENTS, ids=[p.stem for p in EXPERIMENTS])
def test_every_experiment_file_loads(path):
    data = yaml.safe_load(path.read_text())
    assert data["name"] == path.stem and data["repeats"] == 3
    config.load(data["overrides"] or None)
    if path.stem.startswith("exp1-"):
        assert data["scenarios"] == sorted(p.stem for p in (ROOT / "eval" / "scenarios").glob("*.yaml")
                                           if p.stem.startswith(("billing-", "trouble-")))
    else:
        assert data["scenarios"] == "all"
