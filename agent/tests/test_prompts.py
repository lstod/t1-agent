"""System-prompt rendering. No database or network."""

from __future__ import annotations

from agent import config, prompts

PLACEHOLDERS = ("{persona_name}", "{tone}", "{escalation_rules}", "{handoff_summary}")


def reference_system_prompt(cfg: config.Config) -> str:
    """Built from the files' bytes with str.replace and this test's own copy of the line rule."""
    read = lambda key: (cfg.base / cfg["prompts"][key]).read_bytes().decode().rstrip("\n")  # noqa: E731
    always = "\n".join(f"- {e.replace('_', ' ')} (reason: {e})" for e in cfg["escalation"]["always"])
    rules = read("escalation").replace("{always}", always).replace(
        "{after_failed_verifications}", str(cfg["escalation"]["after_failed_verifications"]))
    return (read("system").replace("{persona_name}", cfg["persona"]["name"]).replace("{tone}", cfg["persona"]["tone"])
            .replace("{escalation_rules}", rules).replace("{handoff_summary}", read("handoff_summary")))


def test_render_replaces_only_the_names_given():
    assert prompts.render("{a} {b} {c d} {{a}} {}", {"a": "x", "b": 2}) == "x 2 {c d} {x} {}"


def test_render_does_not_render_substituted_values_again():
    assert prompts.render("{a} {b}", {"a": "{b}", "b": "y"}) == "{b} y"


def test_shipped_system_prompt():
    cfg = config.load()
    text = prompts.system_prompt(cfg)
    assert text == reference_system_prompt(cfg)
    assert text.startswith("You are Nora,")
    assert "Write in a warm, brief, no exclamation marks tone." in text
    for line in ("- cancellation (reason: cancellation)", "- legal threat (reason: legal_threat)",
                 "- bereavement (reason: bereavement)"):
        assert line in text.splitlines()
    assert "failed 2 times" in text and "(reason: failed_verification)" in text
    assert "whether they are verified" in text
    assert not any(p in text for p in PLACEHOLDERS)
    assert text.endswith("Keep replies short and plain.")


def test_system_prompt_is_byte_identical_across_calls():
    cfg = config.load()
    assert prompts.system_prompt(cfg).encode() == prompts.system_prompt(config.load()).encode()


def test_overrides_reach_the_system_prompt():
    cfg = config.load({"persona": {"name": "Ava"}, "escalation": {"after_failed_verifications": 3}})
    text = prompts.system_prompt(cfg)
    assert text == reference_system_prompt(cfg)
    assert text.startswith("You are Ava,") and "Nora" not in text and "failed 3 times" in text
