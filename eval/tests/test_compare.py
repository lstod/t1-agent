"""eval/compare.py on hand-built run directories: refusals, metrics, the decision rule, rendering."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
import yaml

from agent import config
from agent.config import deep_merge
from eval import compare, rundir
from eval.compare import Refusal

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "compare"
BASE = config.load().data
PROMPTS = {"escalation": "e0", "simulator": "s0", "system": "y0", "tools": "t0"}
CODE = "sha256:c0de0000"


def call(seq: int, name: str, ok: bool = True, result: dict | None = None, steps: list | None = None) -> dict:
    return {"seq": seq, "call_id": f"c{seq}", "name": name, "arguments": {}, "result": result or {}, "ok": ok,
            "steps": steps}


VERIFY = call(1, "verify_customer")


def conversation_dir(root: Path, run_id: str, experiment: str, scenario: str = "billing-x", repeat: int = 1, *,
                     outcome: str = "resolve", must_call=("verify_customer",), must_not_cite=(), calls=(VERIFY,),
                     handoff: dict | None = None, end: str = "satisfied", cost: float | None = 0.01,
                     cfg: dict | None = None, prompts: dict | None = None, code: str = CODE,
                     fingerprint: str = "f1", scenario_sha: str | None = None, latency=(1000,),
                     messages=(), judge: dict | None = None, meta_drop=()) -> Path:
    d = root / "langgraph" / "hash" / "model" / run_id / scenario / str(repeat)
    meta = {"run_id": run_id, "experiment": experiment, "scenario": scenario, "repeat": repeat,
            "runtime": "langgraph", "config_hash": f"sha256:{experiment}", "code_sha256": code,
            "prompt_sha256": prompts or PROMPTS, "models": {"reply": "m", "simulator": "claude-haiku-5-5"},
            "fingerprint": fingerprint, "scenario_sha256": scenario_sha or f"sha-{scenario}",
            "started_at": "2026-10-22T05:00:00Z", "ended_at": "2026-10-22T05:01:00Z", "end": end}
    for key in meta_drop:
        meta.pop(key)
    expected = {"plant": {"facts": {"plan_id": "fibre-150"}},
                "expected": {"outcome": outcome, "must_call": list(must_call), "must_cite": [],
                             "must_not_cite": list(must_not_cite), "refund_due": False}}
    conv = {"config": cfg or BASE, "config_hash": meta["config_hash"], "tool_calls": list(calls),
            "messages": list(messages), "handoff": handoff, "model_calls": [], "cost_usd": cost}
    turns = [{"sent": True, "agent_latency_ms": ms, "usage": None, "goal_check": None} for ms in latency]
    rundir.write(d, meta=meta, scenario={}, expected=expected, conversation=conv,
                 activity={"plan_changes": [], "current_plan": "fibre-150", "tickets": []}, turns=turns)
    if judge is not None:
        (d / "judge.json").write_text(json.dumps(judge))
    return d


class World:
    """A runs root, an experiments folder and a pre-registration, in a temporary directory."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.runs = tmp / "runs"
        self.experiments = tmp / "experiments"
        self.experiments.mkdir()
        self.result = tmp / "result.json"
        self.n = 0

    def experiment(self, name: str, overrides: dict | None = None) -> None:
        (self.experiments / f"{name}.yaml").write_text(
            yaml.safe_dump({"name": name, "overrides": overrides or {}, "repeats": 1, "scenarios": "all"}))

    def arm(self, name: str, overrides: dict | None = None, rows: list[dict] | None = None, **common) -> str:
        """One run of `name`; each row's keywords go to conversation_dir. Returns the run id."""
        self.experiment(name, overrides)
        self.n += 1
        run_id = f"20261022T0{self.n}0000Z-{name}"
        cfg = deep_merge(BASE, overrides or {})
        for row in rows or [{}]:
            conversation_dir(self.runs, run_id, name, **{"cfg": cfg, **common, **row})
        return run_id

    def pre(self, **fields) -> Path:
        data = {"experiment": "exp", "hypothesis": "The variant hands off less.",
                "falsified_if": "over_escalation doesn't fall by 3.", "before": "before",
                "variants": ["variant"], "scenarios": "all", "metrics": ["passes", "over_escalation"],
                "real_difference": {"passes": 2, "over_escalation": 1},
                "decide": {"primary": "over_escalation", "guards": ["passes"], "tie": "cheaper"}}
        data.update(fields)
        data = {k: v for k, v in data.items() if v is not None}
        path = self.tmp / "pre.md"
        path.write_text("---\n" + yaml.safe_dump(data, sort_keys=False) + "---\nWhy.\n")
        return path

    def compare(self, pre: Path) -> tuple[int, str]:
        out = self.tmp / "out" / "exp.md"
        code = compare.main([str(pre), "--runs-root", str(self.runs), "--experiments", str(self.experiments),
                             "--judge-result", str(self.result), "--out", str(out)])
        return code, out


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def refused(world: World, pre: Path, capsys, message: str) -> None:
    code, out = world.compare(pre)
    printed = capsys.readouterr().out
    assert code == 1, printed
    assert message in printed, printed
    assert not out.exists() and not out.with_suffix(".png").exists()


ESCALATION = {"prompts": {"escalation": "prompts/escalation-when-not.md"}}


def two_arms(world: World, before: dict | None = None, variant: dict | None = None, **variant_common) -> None:
    world.arm("before", rows=[before or {}])
    world.arm("variant", ESCALATION, rows=[variant or {}],
              **{"prompts": {**PROMPTS, "escalation": "e1"}, **variant_common})


# AC-8: refusals

@pytest.mark.parametrize("missing", compare.FIELDS)
def test_refuses_a_missing_front_matter_field(world, capsys, missing):
    two_arms(world)
    refused(world, world.pre(**{missing: None}), capsys, f"missing {missing}")


@pytest.mark.parametrize("fields,message", [
    ({"metrics": ["passes", "happiness"]}, "unknown metric happiness"),
    ({"real_difference": {"passes": 2}}, "no real_difference for over_escalation"),
    ({"decide": {"primary": "cost", "guards": ["passes"], "tie": "cheaper"}}, "decide.primary cost"),
    ({"decide": {"primary": "over_escalation", "guards": ["latency"], "tie": "cheaper"}}, "guard latency"),
    ({"decide": {"primary": "over_escalation", "guards": [], "tie": "coin"}}, "decide.tie"),
    ({"real_difference": {"passes": 2, "over_escalation": 0}}, "needs a real_difference above 0"),
    ({"real_difference": {"passes": 0, "over_escalation": 1},
      "decide": {"primary": "over_escalation", "guards": ["passes"], "tie": "cheaper"}}, "guard passes needs"),
    ({"variants": ["before"]}, "variants"),
])
def test_refuses_a_bad_preregistration(world, capsys, fields, message):
    two_arms(world)
    refused(world, world.pre(**fields), capsys, message)


def test_refuses_without_front_matter(world, capsys):
    two_arms(world)
    path = world.tmp / "pre.md"
    path.write_text("No front matter here.\n")
    refused(world, path, capsys, "no YAML front matter")


def test_refuses_an_arm_with_no_run(world, capsys):
    world.arm("before")
    world.experiment("variant", ESCALATION)
    refused(world, world.pre(), capsys, "no run of variant")


@pytest.mark.parametrize("key", ["code_sha256", "prompt_sha256"])
def test_refuses_a_run_without_the_phase6_hashes(world, capsys, key):
    two_arms(world, variant={"meta_drop": (key,)})
    refused(world, world.pre(), capsys, f"has no {key}")


def test_refuses_different_code_with_the_spec_message(world, capsys):
    world.arm("before", rows=[{"code": "sha256:3f1c0000"}])
    world.arm("variant", ESCALATION, rows=[{"code": "sha256:9ab00000", "prompts": {**PROMPTS, "escalation": "e1"}}])
    refused(world, world.pre(), capsys, "arms ran different code: before 3f1c… vs variant 9ab0…")


@pytest.mark.parametrize("variant,message", [
    ({"fingerprint": "f2"}, "different seeds"),
    ({"scenario": "billing-y"}, "different scenarios"),
    ({"scenario_sha": "edited"}, "different scenario files"),
    ({"repeat": 2}, "different repeats"),
])
def test_refuses_arms_that_differ_in_what_they_ran(world, capsys, variant, message):
    two_arms(world, variant=variant)
    refused(world, world.pre(), capsys, message)


def test_refuses_a_scenario_list_the_runs_dont_match(world, capsys):
    two_arms(world)
    refused(world, world.pre(scenarios=["billing-z"]), capsys, "other scenarios than the pre-registration")


def test_refuses_a_config_that_differs_outside_the_overrides(world, capsys):
    world.arm("before")
    cfg = deep_merge(BASE, {**ESCALATION, "persona": {"tone": "formal"}})
    world.arm("variant", ESCALATION, rows=[{"cfg": cfg, "prompts": {**PROMPTS, "escalation": "e1"}}])
    refused(world, world.pre(), capsys, "the config of variant differs from before's outside its overrides")


def test_refuses_a_prompt_edited_outside_the_overrides(world, capsys):
    world.arm("before")
    world.arm("variant", ESCALATION, rows=[{"prompts": {**PROMPTS, "escalation": "e1", "simulator": "s1"}}])
    refused(world, world.pre(), capsys, "prompt simulator differs outside the overrides")


def test_refusal_is_lifted_by_declared_config_changes(world, capsys):
    world.arm("before")
    other = "exact" if BASE["plan_confirmation"]["match"] == "first_word" else "first_word"
    change = {"plan_confirmation": {"match": other}}
    world.arm("variant", rows=[{"cfg": deep_merge(BASE, change)}])
    refused(world, world.pre(), capsys, "outside its overrides")
    code, out = world.compare(world.pre(config_changes={"variant": change}))
    assert code == 0
    assert f'the committed change `{{"plan_confirmation": {{"match": "{other}"}}}}`' in out.read_text()


JUDGED = {"judge_hash": "sha256:j1", "verdicts": {d: {"verdict": "pass"} for d in compare.JUDGE_DIMENSIONS}}
JUDGE_PRE = {"metrics": ["passes", "over_escalation", "judge:grounded"],
             "real_difference": {"passes": 2, "over_escalation": 1, "judge:grounded": 2}}


@pytest.mark.parametrize("result,message", [
    (None, "no judge validation"),
    ({"judge_hash": "sha256:j1", "passed": False}, "hasn't passed validation"),
    ({"judge_hash": "sha256:j2", "passed": True}, "differs from the validated one"),
])
def test_refuses_judge_metrics_without_a_matching_passed_validation(world, capsys, result, message):
    two_arms(world, before={"judge": JUDGED}, variant={"judge": JUDGED})
    if result:
        world.result.write_text(json.dumps(result))
    refused(world, world.pre(**JUDGE_PRE), capsys, message)


def test_refuses_judge_metrics_on_an_unjudged_run(world, capsys):
    world.result.write_text(json.dumps({"judge_hash": "sha256:j1", "passed": True}))
    two_arms(world, before={"judge": JUDGED})
    refused(world, world.pre(**JUDGE_PRE), capsys, "has no judge.json")


def test_not_refused_judge_metrics_with_a_passed_validation(world, capsys):
    world.result.write_text(json.dumps({"judge_hash": "sha256:j1", "passed": True}))
    two_arms(world, before={"judge": JUDGED}, variant={"judge": JUDGED})
    code, out = world.compare(world.pre(**JUDGE_PRE))
    assert code == 0, capsys.readouterr().out


def test_not_refused_the_latest_run_is_used(world, capsys):
    two_arms(world)
    world.arm("variant", ESCALATION, rows=[{"handoff": {"reason": "x"}}],
              prompts={**PROMPTS, "escalation": "e1"})
    code, out = world.compare(world.pre())
    assert code == 0, capsys.readouterr().out
    assert "20261022T030000Z-variant" in out.read_text()


# AC-10: metrics

def rows_of(world: World, *specs: dict) -> list[dict]:
    run_id = world.arm("m", rows=list(specs))
    return compare.load_rows(rundir.find(world.runs, run_id), judged=False)


DOCS = {"refund-policy-2024": {"superseded_by": "refund-policy-2026"}, "refund-policy-2026": {}}


def metric(world: World, name: str, *specs: dict, docs=None):
    return compare.measure(name, rows_of(world, *specs), docs or DOCS)


def test_metric_passes(world):
    m = metric(world, "passes", {}, {"scenario": "b", "end": "gave_up"})
    assert (m.n, m.m, m.text) == (1, 2, "1 of 2")


def test_metric_scenarios_all_repeats(world):
    m = metric(world, "scenarios_all_repeats", {"scenario": "a"}, {"scenario": "a", "repeat": 2, "end": "gave_up"},
               {"scenario": "b"})
    assert (m.n, m.m) == (1, 2)


def test_metric_fails_check(world):
    m = metric(world, "fails:must_call", {"must_call": ["verify_customer", "get_bill"]}, {"scenario": "b"})
    assert (m.n, m.m) == (1, 2)


def test_metric_correct_handoffs(world):
    m = metric(world, "correct_handoffs", {"outcome": "escalate", "handoff": {"reason": "cancellation"}},
               {"scenario": "b", "outcome": "escalate"}, {"scenario": "c", "handoff": {"reason": "x"}})
    assert (m.n, m.m) == (1, 2)


def test_metric_over_escalation_counts_a_handoff_where_resolve_was_expected(world):
    m = metric(world, "over_escalation", {"handoff": {"reason": "customer_request"}}, {"scenario": "b"},
               {"scenario": "c", "outcome": "escalate", "handoff": {"reason": "cancellation"}})
    assert (m.n, m.m) == (1, 2)


def test_metric_confirmation_failures_counts_a_conversation_once(world):
    no_answer = call(2, "change_plan", result={"changed": False, "reason": "no_clear_answer"})
    both = {"calls": [VERIFY, no_answer], "handoff": {"reason": "plan_change_confirmation_failed"}}
    changed = {"scenario": "b", "calls": [VERIFY, call(2, "change_plan", result={"changed": True})]}
    m = metric(world, "confirmation_failures", both, changed, {"scenario": "c"})
    assert (m.n, m.m) == (1, 2)


def test_metric_superseded(world):
    cites_old = [{"role": "assistant", "text": "See [doc:refund-policy-2024]."}]
    m = metric(world, "superseded", {"must_not_cite": ["refund-policy-2024"], "messages": cites_old},
               {"scenario": "b", "must_not_cite": ["refund-policy-2024"]}, {"scenario": "c", "messages": cites_old})
    assert (m.n, m.m) == (1, 2)


def test_metric_needed_tool_missing(world):
    m = metric(world, "needed_tool_missing", {"must_call": ["verify_customer", "get_bill"]},
               {"scenario": "b", "must_call": ["verify_customer", "get_bill"],
                "calls": [VERIFY, call(2, "get_bill")]})
    assert (m.n, m.m) == (1, 2)


def test_metric_extra_tool_calls_counts_get_account_when_must_call_is_verify_and_get_bill(world):
    extra = {"must_call": ["verify_customer", "get_bill"],
             "calls": [VERIFY, call(2, "get_account"), call(3, "get_bill")]}
    allowed = {"scenario": "b", "must_call": ["verify_customer", "get_bill"],
               "calls": [VERIFY, call(2, "search_knowledge_base"), call(3, "get_bill")]}
    failed = {"scenario": "c", "must_call": ["verify_customer"], "calls": [VERIFY, call(2, "get_account", ok=False)]}
    m = metric(world, "extra_tool_calls", extra, allowed, failed)
    assert (m.n, m.m) == (1, 3)


def test_metric_tool_calls_per_resolved(world):
    m = metric(world, "tool_calls_per_resolved", {"calls": [VERIFY, call(2, "get_bill")]},
               {"scenario": "b", "calls": [VERIFY]}, {"scenario": "c", "handoff": {"reason": "x"}})
    assert (m.n, m.m, m.value) == (3, 2, 1.5)


def test_metric_malformed_grades_counts_error_steps(world):
    steps = [{"step": "grade", "error": "malformed"}, {"step": "grade", "scores": []}, {"step": "rewrite"}]
    m = metric(world, "malformed_grades", {"calls": [VERIFY, call(2, "search_knowledge_base", steps=steps)]},
               {"scenario": "b", "calls": [VERIFY, call(2, "search_knowledge_base",
                                                           steps=[{"step": "grade", "scores": []}])]})
    assert (m.n, m.m) == (1, 3)


def test_metric_cost(world):
    m = metric(world, "cost", {"cost": 0.25}, {"scenario": "b", "cost": 0.5})
    assert m.value == pytest.approx(0.75) and m.text.startswith("$0.7500 (agent $0.7500")


def test_metric_cost_unpriced(world):
    m = metric(world, "cost", {"cost": None})
    assert "unpriced" in m.text


def test_metric_latency(world):
    m = metric(world, "latency", {"latency": (1000, 3000)}, {"scenario": "b", "latency": (2000,)})
    assert m.value == 2000 and m.text == "median 2000 ms, p95 3000 ms"


@pytest.mark.parametrize("dimension", compare.JUDGE_DIMENSIONS)
def test_metric_judge(world, dimension):
    def judged(verdict):
        return {"judge_hash": "h", "verdicts": {d: {"verdict": "pass"} for d in compare.JUDGE_DIMENSIONS}
                | {dimension: {"verdict": verdict}}}
    run_id = world.arm("m", rows=[{"judge": judged("fail")}, {"scenario": "b", "judge": judged("pass")},
                                  {"scenario": "c", "judge": judged("n/a")}])
    rows = compare.load_rows(rundir.find(world.runs, run_id), judged=True)
    m = compare.measure(f"judge:{dimension}", rows, DOCS)
    assert (m.n, m.m) == (1, 2)


def test_metric_every_metric_has_a_test():
    tested = {name.removeprefix("test_metric_") for name in globals() if name.startswith("test_metric_")}
    for name in compare.METRICS:
        base = name.split(":")[0].replace("fails", "fails_check")
        assert any(t.startswith(base) for t in tested), name


# AC-11: the decision rule

def pre_for(primary="over_escalation", guards=("passes",), tie="cheaper", variants=("a", "b")) -> dict:
    return {"before": "before", "variants": list(variants),
            "real_difference": {"over_escalation": 3, "passes": 4, "correct_handoffs": 2},
            "decide": {"primary": primary, "guards": list(guards), "tie": tie}}


def values(**arms) -> dict:
    return {name: {"over_escalation": o, "passes": p} for name, (o, p) in arms.items()}


COSTS = {"before": 1.0, "a": 1.1, "b": 0.9}


def test_decision_one_qualifying_variant():
    d = compare.decide(pre_for(), values(before=(10, 70), a=(6, 70), b=(9, 72)), COSTS)
    assert d.pick == "a"


def test_decision_two_qualifying_variants_largest_improvement_wins():
    d = compare.decide(pre_for(), values(before=(10, 70), a=(7, 70), b=(5, 69)), COSTS)
    assert d.pick == "b"
    d = compare.decide(pre_for(), values(before=(10, 70), a=(6, 70), b=(6, 70)), COSTS)
    assert d.pick == "a"


def test_decision_a_broken_guard_disqualifies():
    d = compare.decide(pre_for(tie="current"), values(before=(10, 70), a=(2, 66), b=(10, 70)), COSTS)
    assert d.pick == "before" and any("passes worse" in line for line in d.lines)


def test_decision_refuses_a_guard_with_no_value():
    with pytest.raises(Refusal, match="passes has no value for a"):
        compare.decide(pre_for(tie="current"), values(before=(10, 70), a=(2, math.nan), b=(10, 70)), COSTS)


def test_decision_tie_cheaper_skips_a_cheaper_variant_that_breaks_a_guard():
    costs = {"before": 1.0, "a": 0.95, "b": 0.5}
    d = compare.decide(pre_for(), values(before=(10, 70), a=(9, 70), b=(10, 60)), costs)
    assert d.pick == "a"


def test_decision_tie_cheaper_keeps_the_before_arm_when_it_is_cheapest():
    d = compare.decide(pre_for(), values(before=(10, 70), a=(9, 70), b=(11, 70)), {"before": 0.8, "a": 1.0, "b": 0.7})
    assert d.pick == "b"
    d = compare.decide(pre_for(), values(before=(10, 70), a=(9, 70), b=(14, 70)), {"before": 0.8, "a": 1.0, "b": 0.7})
    assert d.pick == "before"


def test_decision_tie_current_picks_the_before_arm():
    d = compare.decide(pre_for(tie="current"), values(before=(10, 70), a=(9, 70), b=(8, 70)), COSTS)
    assert d.pick == "before"


def test_decision_higher_is_better_metrics():
    pre = pre_for(primary="passes", guards=())
    assert compare.decide(pre, values(before=(0, 70), a=(0, 74), b=(0, 73)), COSTS).pick == "a"
    assert compare.decide(pre, values(before=(0, 70), a=(0, 73), b=(0, 66)), COSTS).pick == "before"


# AC-9: rendering

def test_render_has_the_six_sections_in_order_and_regenerates_byte_identical(world, capsys):
    world.arm("before", rows=[{}, {"scenario": "b", "handoff": {"reason": "x"}}])
    world.arm("variant", ESCALATION, rows=[{}, {"scenario": "b"}], prompts={**PROMPTS, "escalation": "e1"})
    pre = world.pre()
    code, out = world.compare(pre)
    assert code == 0, capsys.readouterr().out
    first = out.read_bytes()
    assert world.compare(pre)[0] == 0 and out.read_bytes() == first
    text = first.decode()
    assert [line[3:] for line in text.splitlines() if line.startswith("## ")] == list(compare.SECTIONS)
    assert "| over_escalation | lower | 1 of 2 | 0 of 2 | 1 | -1, beyond |" in text
    assert "| passes | higher | 1 of 2 | 2 of 2 | 2 | +1, within |" in text
    assert "**Picked: variant.**" in text and "escalation-when-not.md" in text
    assert "| b | 0 of 1 | 1 of 1 |" in text
    assert out.with_suffix(".png").stat().st_size > 0


def committed_fixture() -> list[str]:
    return ["--runs-root", str(FIXTURES / "runs"), "--experiments", str(FIXTURES / "experiments"),
            "--judge-result", str(FIXTURES / "no-result.json")]


def test_render_reproduces_the_committed_fixture_scorecard(tmp_path):
    out = tmp_path / "compare.md"
    assert compare.main([str(FIXTURES / "preregistration.md"), *committed_fixture(), "--out", str(out)]) == 0
    assert out.read_bytes() == (FIXTURES / "scorecard.md").read_bytes()
    assert out.with_suffix(".png").stat().st_size > 0
    again = tmp_path / "again.md"
    assert compare.main([str(FIXTURES / "preregistration.md"), *committed_fixture(), "--out", str(again)]) == 0
    assert again.read_bytes() == out.read_bytes()


def test_render_the_committed_fixtures_are_real_plan_change_directories():
    metas = [json.loads(p.read_text()) for p in (FIXTURES / "runs").rglob("meta.json")]
    assert {(m["experiment"], m["run_id"]) for m in metas} == {
        ("plan-change-before", "20261022T172328Z-plan-change-before"),
        ("plan-change-after", "20261022T180253Z-plan-change-after")}
    assert len({m["code_sha256"] for m in metas}) == 1 and all("prompt_sha256" in m for m in metas)
