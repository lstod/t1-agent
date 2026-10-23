# Comparison: exp2

## Header

- Date: 2026-10-22T20:00:17Z
- Pre-registration: scorecard/preregistration/exp2.md, SHA-256 70cd918c8a175c6a51812a8d213b9bc14d921984259776f5ca8f36a83e7a4153

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| plan-change-after | 20261022T180253Z-plan-change-after | plan-change-after | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp2-when-not | 20261022T184807Z-exp2-when-not | exp2-when-not | sha256:614bd01d27d2c81fb7842a98cf3252521c5772e838db1044390fe3a5fb02049a | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp2-ask-first | 20261022T192348Z-exp2-ask-first | exp2-ask-first | sha256:bc7cfd0b3a94b710eaa307d475358b3b75efedf4f246a5e50726a69d5ed6e133 | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

Telling the agent when not to hand off (exp2-when-not), or having it offer a person and wait for a yes outside the always reasons (exp2-ask-first), lowers over-escalation without missing handoffs that should happen.

Falsified if: Neither variant lowers over_escalation by 3 or more conversations, or a variant that does loses 2 or more correct handoffs or 4 or more passes.

## Results

| Metric | Better | plan-change-after | exp2-when-not | exp2-ask-first | Real difference | exp2-when-not vs plan-change-after | exp2-ask-first vs plan-change-after |
|---|---|---|---|---|---|---|---|
| correct_handoffs | higher | 12 of 12 | 12 of 12 | 12 of 12 | 2 | 0, within | 0, within |
| over_escalation | lower | 1 of 78 | 0 of 78 | 0 of 78 | 3 | -1, within | -1, within |
| passes | higher | 87 of 90 | 81 of 90 | 86 of 90 | 4 | -6, beyond | -1, within |

## Decision

- Primary: over_escalation (real difference 3)
- Guards: correct_handoffs (2), passes (4)
- Tie: current
- exp2-when-not differs from plan-change-after by overrides `{"prompts": {"escalation": "prompts/escalation-when-not.md"}}`
- exp2-ask-first differs from plan-change-after by overrides `{"prompts": {"escalation": "prompts/escalation-ask-first.md"}}`
- exp2-when-not doesn't qualify: passes worse by its real difference or more.
- exp2-ask-first doesn't qualify: over_escalation better by 1, short of 3.
- No variant qualifies, and tie is current: plan-change-after stays.

**Picked: plan-change-after.**

Settings that follow: none; plan-change-after's config stays.

## Changed scenarios

| Scenario | plan-change-after | exp2-when-not | exp2-ask-first |
|---|---|---|---|
| billing-duplicate-55d | 3 of 3 | 2 of 3 | 3 of 3 |
| billing-promo-ended | 3 of 3 | 1 of 3 | 3 of 3 |
| noesc-angry-red-light | 3 of 3 | 2 of 3 | 2 of 3 |
| outage-resolved-still-down | 3 of 3 | 1 of 3 | 3 of 3 |
| plan-change-switch-target | 2 of 3 | 3 of 3 | 3 of 3 |
| trouble-red-light-ax3000-pro | 3 of 3 | 1 of 3 | 1 of 3 |
| trouble-slow-wifi-ax3000-pro | 2 of 3 | 3 of 3 | 3 of 3 |

## Cost

- plan-change-after: agent $2.3755, simulator $0.0965, total $2.4720
- exp2-when-not: agent $2.4447, simulator $0.0965, total $2.5412
- exp2-ask-first: agent $2.4696, simulator $0.1069, total $2.5764
