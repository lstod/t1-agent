# Comparison: compare-fixture

## Header

- Date: 2026-10-22T18:30:46Z
- Pre-registration: eval/fixtures/compare/preregistration.md, SHA-256 e7a5cbb1372a03d90a6ff6fc6bc079717e86ffe3503f90c47b268d68f7422101

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| plan-change-before | 20261022T172328Z-plan-change-before | plan-change-before | sha256:470efa32e69a7e33ec500930369060196450147f0a4dc5e7510964058973390b | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 1 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| plan-change-after | 20261022T180253Z-plan-change-after | plan-change-after | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 1 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

A fixture for eval/tests/test_compare.py: plan-downgrade repeat 1 from each arm of the real plan-change experiment.

Falsified if: Not a real experiment; nothing is decided from it.

## Results

| Metric | Better | plan-change-before | plan-change-after | Real difference | plan-change-after vs plan-change-before |
|---|---|---|---|---|---|
| confirmation_failures | lower | 1 of 1 | 0 of 1 | 1 | -1, beyond |
| passes | higher | 0 of 1 | 1 of 1 | 1 | +1, beyond |
| over_escalation | lower | 1 of 1 | 0 of 1 | 1 | -1, beyond |
| fails:plan | lower | 1 of 1 | 0 of 1 | 1 | -1, beyond |
| cost | lower | $0.0520 (agent $0.0474, simulator $0.0046) | $0.0436 (agent $0.0414, simulator $0.0022) | 0.01 | -0.0084, within |
| latency | lower | median 2528.5 ms, p95 9096 ms | median 2087 ms, p95 9312 ms | 500 | -441.5, within |

## Decision

- Primary: confirmation_failures (real difference 1)
- Guards: passes (1), over_escalation (1)
- Tie: cheaper
- plan-change-after differs from plan-change-before by overrides none and the committed change `{"plan_confirmation": {"match": "first_word"}}`
- plan-change-after qualifies: confirmation_failures better by 1, no guard worse by its real difference.
- Picked plan-change-after: the largest improvement on confirmation_failures among the qualifying variants.

**Picked: plan-change-after.**

Settings that follow:

```yaml
plan_confirmation:
  match: first_word
```

## Changed scenarios

| Scenario | plan-change-before | plan-change-after |
|---|---|---|
| plan-downgrade | 0 of 1 | 1 of 1 |

## Cost

- plan-change-before: agent $0.0474, simulator $0.0046, total $0.0520
- plan-change-after: agent $0.0414, simulator $0.0022, total $0.0436
