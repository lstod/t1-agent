# Comparison: plan-change

## Header

- Date: 2026-10-22T18:38:08Z
- Pre-registration: scorecard/preregistration/plan-change.md, SHA-256 50f6a053e25cdc3ce460da36d8ad72fc32d17bc175a72b95d3df3968c7693290

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| plan-change-before | 20261022T172328Z-plan-change-before | plan-change-before | sha256:470efa32e69a7e33ec500930369060196450147f0a4dc5e7510964058973390b | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| plan-change-after | 20261022T180253Z-plan-change-after | plan-change-after | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

Accepting a confirmation reply that leads with a yes or no entry (plan_confirmation.match: first_word), while still asking again on a question mark, a hedge word or a reply holding both a yes and a no, removes most confirmation failures without making outcomes worse elsewhere.

Falsified if: confirmation_failures falls by fewer than 4 conversations, or passes falls by 5 or more, or over_escalation rises by 3 or more.

## Results

| Metric | Better | plan-change-before | plan-change-after | Real difference | plan-change-after vs plan-change-before |
|---|---|---|---|---|---|
| confirmation_failures | lower | 11 of 13 | 4 of 13 | 4 | -7, beyond |
| passes | higher | 76 of 90 | 87 of 90 | 5 | +11, beyond |
| over_escalation | lower | 6 of 78 | 1 of 78 | 3 | -5, beyond |
| fails:plan | lower | 7 of 90 | 1 of 90 | 4 | -6, beyond |

## Decision

- Primary: confirmation_failures (real difference 4)
- Guards: passes (5), over_escalation (3)
- Tie: cheaper
- plan-change-after differs from plan-change-before by overrides none and the committed change `{"plan_confirmation": {"match": "first_word"}}`
- plan-change-after qualifies: confirmation_failures better by 7, no guard worse by its real difference.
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
| billing-duplicate-55d | 1 of 3 | 3 of 3 |
| billing-promo-ended | 2 of 3 | 3 of 3 |
| noesc-angry-plan-upgrade | 2 of 3 | 3 of 3 |
| outage-resolved-still-down | 2 of 3 | 3 of 3 |
| plan-change-switch-target | 1 of 3 | 2 of 3 |
| plan-downgrade | 0 of 3 | 3 of 3 |
| plan-upgrade | 2 of 3 | 3 of 3 |
| trouble-red-light-ax3000-pro | 1 of 3 | 3 of 3 |
| trouble-slow-wifi-ax3000-pro | 3 of 3 | 2 of 3 |

## Cost

- plan-change-before: agent $2.4678, simulator $0.1290, total $2.5968
- plan-change-after: agent $2.3755, simulator $0.0965, total $2.4720
