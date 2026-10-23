# Comparison: exp3

## Header

- Date: 2026-10-22T20:33:44Z
- Pre-registration: scorecard/preregistration/exp3.md, SHA-256 9015479e9e363db00b46eac5358b75917de7ce356d38075e53775e748a079551

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| plan-change-after | 20261022T180253Z-plan-change-after | plan-change-after | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp3-tools-when-not | 20261022T200020Z-exp3-tools-when-not | exp3-tools-when-not | sha256:410eeeed4cd10979cefc75e4b754c6db07db346dd20076069e726aa54cd530e7 | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

Adding a "when not to use it" sentence to each tool description (exp3-tools-when-not) cuts tool calls the scenario doesn't need, without dropping tool calls it does need.

Falsified if: extra_tool_calls falls by fewer than 8 conversations, or needed_tool_missing rises by 2 or more, or passes falls by 4 or more.

## Results

| Metric | Better | plan-change-after | exp3-tools-when-not | Real difference | exp3-tools-when-not vs plan-change-after |
|---|---|---|---|---|---|
| extra_tool_calls | lower | 67 of 90 | 52 of 90 | 8 | -15, beyond |
| needed_tool_missing | lower | 1 of 90 | 5 of 90 | 2 | +4, beyond |
| passes | higher | 87 of 90 | 85 of 90 | 4 | -2, within |
| tool_calls_per_resolved | lower | 353 calls in 75 conversations (4.71 each) | 306 calls in 73 conversations (4.19 each) | 0.5 | -0.5149, beyond |

## Decision

- Primary: extra_tool_calls (real difference 8)
- Guards: needed_tool_missing (2), passes (4)
- Tie: current
- exp3-tools-when-not differs from plan-change-after by overrides `{"prompts": {"tools": "prompts/tools-when-not.yaml"}}`
- exp3-tools-when-not doesn't qualify: needed_tool_missing worse by its real difference or more.
- No variant qualifies, and tie is current: plan-change-after stays.

**Picked: plan-change-after.**

Settings that follow: none; plan-change-after's config stays.

## Changed scenarios

| Scenario | plan-change-after | exp3-tools-when-not |
|---|---|---|
| outage-resolved-still-down | 3 of 3 | 2 of 3 |
| plan-change-switch-target | 2 of 3 | 3 of 3 |
| plan-price-question | 2 of 3 | 0 of 3 |
| trouble-red-light-ax3000-pro | 3 of 3 | 2 of 3 |
| trouble-slow-wifi-ax3000-pro | 2 of 3 | 3 of 3 |

## Cost

- plan-change-after: agent $2.3755, simulator $0.0965, total $2.4720
- exp3-tools-when-not: agent $1.9826, simulator $0.0923, total $2.0749
