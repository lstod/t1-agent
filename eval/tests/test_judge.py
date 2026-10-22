"""The judge against the fake Messages API: verdicts, the rules applied in code, judge_hash."""

from __future__ import annotations

import shutil

import pytest
import yaml

from agent import config, provider
from agent.tests import fake_anthropic as fa
from eval import rundir
from eval.rubric import judge as judge_mod
from eval.rubric.judge import JudgeError
from eval.tests.test_compare import VERIFY, call, conversation_dir

SEARCH_OK = call(2, "search_knowledge_base", result={"results": [
    {"doc_id": "refund-policy-2026", "title": "Refunds", "text": "Duplicate charges are refunded within 60 days."}]})
SEARCH_EMPTY = call(2, "search_knowledge_base", result={"results": [], "message": "no relevant documents"})
HANDOFF = {"reason": "cancellation", "summary": "Dana Lee, NF-20417, verified. Wants to cancel. Nothing tried."}
SAID = [{"role": "customer", "text": "I was charged twice."},
        {"role": "assistant", "text": "Duplicate charges are refunded within 60 days [doc:refund-policy-2026]."}]


@pytest.fixture
def sdk(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


@pytest.fixture
def judge():
    return judge_mod.load()


def verdicts(grounded="pass", handoff_summary="pass", tone="pass", evidence=None) -> dict:
    extra = {"grounded_evidence": evidence} if evidence else {}
    return fa.tool("record_verdicts", grounded_verdict=grounded, grounded_reason="g",
                   handoff_summary_verdict=handoff_summary, handoff_summary_reason="h",
                   tone_verdict=tone, tone_reason="t", **extra)


def conv(tmp_path, **kw):
    d = conversation_dir(tmp_path, "20261022T010000Z-j", "j", messages=kw.pop("messages", SAID), **kw)
    return d, rundir.read(d, "conversation")


@pytest.mark.parametrize("dimension", ["grounded", "handoff_summary", "tone"])
@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_each_verdict_is_recorded(sdk, judge, tmp_path, dimension, verdict):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK], handoff=HANDOFF)
    sdk.script(verdicts(**{dimension: verdict}))
    out = judge_mod.judge_conversation(judge, c)
    assert out["verdicts"][dimension]["verdict"] == verdict
    assert {d: v["verdict"] for d, v in out["verdicts"].items() if d != dimension} == {
        d: "pass" for d in judge_mod.DIMENSIONS if d != dimension}
    assert out["judge_hash"] == judge.hash and out["model"] == "claude-sonnet-5-5" and out["attempts"] == 1
    assert out["cost_usd"] > 0


def test_evidence_is_kept(sdk, judge, tmp_path):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK])
    sdk.script(verdicts(grounded="fail", evidence="Refunds take 90 days."))
    assert judge_mod.judge_conversation(judge, c)["verdicts"]["grounded"]["evidence"] == "Refunds take 90 days."


@pytest.mark.parametrize("calls", [[VERIFY], [VERIFY, SEARCH_EMPTY], [VERIFY, {**SEARCH_OK, "ok": False}]])
def test_grounded_is_na_without_a_successful_search(sdk, judge, tmp_path, calls):
    _, c = conv(tmp_path, calls=calls)
    sdk.script(verdicts(grounded="fail"))
    assert judge_mod.judge_conversation(judge, c)["verdicts"]["grounded"] == {
        "verdict": "n/a", "reason": "no successful search"}


def test_handoff_summary_is_na_without_a_handoff(sdk, judge, tmp_path):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK])
    sdk.script(verdicts(handoff_summary="fail"))
    assert judge_mod.judge_conversation(judge, c)["verdicts"]["handoff_summary"]["verdict"] == "n/a"


def test_an_exclamation_mark_fails_tone_whatever_the_model_says(sdk, judge, tmp_path):
    _, c = conv(tmp_path, messages=[*SAID, {"role": "assistant", "text": "All sorted!"}])
    sdk.script(verdicts(tone="pass"))
    tone = judge_mod.judge_conversation(judge, c)["verdicts"]["tone"]
    assert tone["verdict"] == "fail" and tone["evidence"] == "All sorted!"


@pytest.mark.parametrize("reply", [
    verdicts(grounded="n/a"),
    verdicts(tone="n/a"),
    fa.tool("record_verdicts", grounded_verdict="pass", handoff_summary_verdict="pass", handoff_summary_reason="h",
            tone_verdict="pass", tone_reason="t"),
    fa.tool("record_verdicts", grounded="\n<parameter name=\"verdict\">pass", reason="g"),
])
def test_unusable_verdicts_are_asked_again_then_raise_with_their_cost(sdk, judge, tmp_path, reply):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK], handoff=HANDOFF)
    sdk.script(reply, reply)
    with pytest.raises(JudgeError) as e:
        judge_mod.judge_conversation(judge, c)
    assert e.value.attempts == 2 and e.value.cost_usd > 0


def test_a_garbled_reply_is_asked_again(sdk, judge, tmp_path):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK], handoff=HANDOFF)
    sdk.script(fa.tool("record_verdicts", grounded="\n<parameter name=\"verdict\">pass", reason="g"),
               verdicts(tone="fail"))
    out = judge_mod.judge_conversation(judge, c)
    assert out["attempts"] == 2 and out["verdicts"]["tone"]["verdict"] == "fail"


def test_the_judge_asks_with_its_own_max_tokens(sdk, judge, tmp_path):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK])
    sdk.script(verdicts())
    judge_mod.judge_conversation(judge, c)
    assert sdk.requests[0]["body"]["max_tokens"] == judge.data["max_tokens"] == 2048
    assert judge.cfg["models"]["judge"]["max_tokens"] == 1024


def test_sonnet_is_asked_unforced_and_retried(sdk, judge, tmp_path):
    _, c = conv(tmp_path, calls=[VERIFY, SEARCH_OK])
    sdk.script(fa.text("All three pass."), verdicts())
    out = judge_mod.judge_conversation(judge, c)
    assert [r["body"]["tool_choice"] for r in sdk.requests] == [{"type": "auto"}] * 2
    assert out["attempts"] == 2
    body = sdk.requests[0]["body"]
    assert body["model"] == "claude-sonnet-5-5" and body["tools"][0]["name"] == "record_verdicts"
    assert "warm, brief, no exclamation marks" in body["system"][0]["text"]
    content = body["messages"][0]["content"]
    assert "Customer: I was charged twice." in content and "[doc:refund-policy-2026] Refunds" in content
    assert "Handoff to a human:\n\n(none)" in content


def test_no_tool_call_after_the_retries_raises(sdk, judge, tmp_path):
    _, c = conv(tmp_path)
    sdk.script(*[fa.text("pass")] * 4)
    with pytest.raises(JudgeError) as e:
        judge_mod.judge_conversation(judge, c)
    assert e.value.attempts == 4


def test_the_command_judges_every_directory_and_skips_judged_ones(sdk, tmp_path):
    runs = tmp_path / "runs"
    for s in ("a", "b"):
        conversation_dir(runs, "20261022T010000Z-j", "j", scenario=s, messages=SAID)
    sdk.script(verdicts(), verdicts())
    assert judge_mod.main(["20261022T010000Z-j", "--runs-root", str(runs)]) == 0
    dirs = rundir.find(runs, "20261022T010000Z-j")
    assert all(rundir.read(d, "judge")["verdicts"]["tone"]["verdict"] == "pass" for d in dirs)
    assert judge_mod.main(["20261022T010000Z-j", "--runs-root", str(runs)]) == 0
    assert len(sdk.requests) == 2


def test_the_command_reports_failures_and_writes_nothing_for_them(sdk, tmp_path, capsys):
    runs = tmp_path / "runs"
    d = conversation_dir(runs, "20261022T010000Z-j", "j", messages=SAID)
    sdk.script(*[fa.text("no")] * 4)
    assert judge_mod.main(["20261022T010000Z-j", "--runs-root", str(runs)]) == 1
    assert not (d / "judge.json").exists() and "failed 1" in capsys.readouterr().out


# AC-13: judge_hash

@pytest.fixture
def deployment(tmp_path):
    base = tmp_path / "northwind-fibre"
    shutil.copytree(config.deployment_dir(), base)
    return base


def test_editing_a_judge_prompt_changes_judge_hash_but_not_the_config_hash(deployment):
    before = judge_mod.load(deployment)
    agent_hash = config.load(base=deployment).hash
    path = deployment / "prompts" / "judge.md"
    path.write_text(path.read_text() + " ")
    assert judge_mod.load(deployment).hash != before.hash
    assert config.load(base=deployment).hash == agent_hash


def test_editing_judge_yaml_or_adding_a_judge_file_changes_judge_hash(deployment):
    before = judge_mod.load(deployment).hash
    (deployment / "prompts" / "judge-v2.md").write_text("Judge, version 2. {tone}")
    agent_hash = config.load(base=deployment).hash
    data = yaml.safe_load((deployment / "judge.yaml").read_text())
    data["prompts"]["judge"] = "prompts/judge-v2.md"
    (deployment / "judge.yaml").write_text(yaml.safe_dump(data))
    assert judge_mod.load(deployment).hash != before
    assert config.load(base=deployment).hash == agent_hash


def test_editing_the_judge_module_changes_judge_hash(deployment, tmp_path):
    code = tmp_path / "judge.py"
    shutil.copy(judge_mod.CODE[0], code)
    before = judge_mod.load(deployment, code=(code, judge_mod.CODE[1])).hash
    code.write_text(code.read_text() + "\n# edited\n")
    assert judge_mod.load(deployment, code=(code, judge_mod.CODE[1])).hash != before


def test_the_judge_model_is_in_judge_hash(deployment):
    cfg = config.load(base=deployment)
    other = config.load({"models": {"judge": {"id": "claude-haiku-5-5"}}}, base=deployment)
    assert judge_mod.load(deployment, cfg).hash != judge_mod.load(deployment, other).hash


PROMPTS_OK = ("prompts: {judge: prompts/judge.md, judge_input: prompts/judge_input.md, "
              "judge_tool: prompts/judge_tool.yaml}\n")
BAR_OK = "pass_bar: {sensitivity: 0.8, specificity: 0.8}\n"


@pytest.mark.parametrize("contents", ["prompts: {judge: prompts/judge.md}\n" + BAR_OK
                                      + "max_tokens: 2048\nreask_unparsed: 1\n",
                                      PROMPTS_OK + "pass_bar: {sensitivity: 2}\nmax_tokens: 2048\nreask_unparsed: 1\n",
                                      PROMPTS_OK + BAR_OK + "reask_unparsed: 1\n",
                                      PROMPTS_OK + BAR_OK + "max_tokens: true\nreask_unparsed: 1\n",
                                      PROMPTS_OK + BAR_OK + "max_tokens: 2048\nreask_unparsed: 4\n"])
def test_a_bad_judge_yaml_is_refused(deployment, contents):
    (deployment / "judge.yaml").write_text(contents)
    with pytest.raises(JudgeError):
        judge_mod.load(deployment)


def test_judge_json_is_a_run_directory_file():
    assert "judge" in rundir.FILES and "judge" not in rundir.HARNESS_FILES
