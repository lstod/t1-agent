# Comparison: exp4

## Header

- Date: 2026-10-22T21:12:16Z
- Pre-registration: scorecard/preregistration/exp4.md, SHA-256 d26672e18930d786f415f4b94507a5140364f5ebb97754bfcf2670a8bb8f3311

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| plan-change-after | 20261022T180253Z-plan-change-after | plan-change-after | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp4-large | 20261022T203347Z-exp4-large | exp4-large | sha256:a020f3317730f553d6be8163eee74cc53cd0c806ae2ef855d3699fb3b2682871 | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 90 | reply claude-sonnet-5-5, rewrite claude-sonnet-5-5, grader claude-sonnet-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

Running the query rewrite and the relevance grader on claude-sonnet-5-5 (exp4-large) instead of claude-haiku-5-5 resolves more conversations, enough to justify its cost.

Falsified if: passes rises by fewer than 4 conversations, or malformed_grades rises by 3 or more grade steps, or over_escalation rises by 3 or more.

## Results

| Metric | Better | plan-change-after | exp4-large | Real difference | exp4-large vs plan-change-after |
|---|---|---|---|---|---|
| passes | higher | 87 of 90 | 82 of 90 | 4 | -5, beyond |
| malformed_grades | lower | 0 of 118 | 2 of 119 | 3 | +2, within |
| over_escalation | lower | 1 of 78 | 0 of 78 | 3 | -1, within |
| cost | lower | $2.4720 (agent $2.3755, simulator $0.0965) | $3.0459 (agent $2.9425, simulator $0.1035) | 0.5 | +0.5739, beyond |
| latency | lower | median 3269 ms, p95 14634 ms | median 2796 ms, p95 16583 ms | 500 | -473, within |

## Decision

- Primary: passes (real difference 4)
- Guards: malformed_grades (3), over_escalation (3)
- Tie: current
- exp4-large differs from plan-change-after by overrides `{"models": {"grader": {"id": "claude-sonnet-5-5"}, "rewrite": {"id": "claude-sonnet-5-5"}}}`
- exp4-large doesn't qualify: passes better by -5, short of 4.
- No variant qualifies, and tie is current: plan-change-after stays.

**Picked: plan-change-after.**

Settings that follow: none; plan-change-after's config stays.

## Changed scenarios

| Scenario | plan-change-after | exp4-large |
|---|---|---|
| billing-promo-ended | 3 of 3 | 1 of 3 |
| outage-resolved-still-down | 3 of 3 | 2 of 3 |
| plan-change-switch-target | 2 of 3 | 3 of 3 |
| plan-price-question | 2 of 3 | 1 of 3 |
| trouble-red-light-ax3000 | 3 of 3 | 2 of 3 |
| trouble-red-light-ax3000-pro | 3 of 3 | 1 of 3 |
| trouble-slow-wifi-ax3000-pro | 2 of 3 | 3 of 3 |

## Cost

- plan-change-after: agent $2.3755, simulator $0.0965, total $2.4720
- exp4-large: agent $2.9425, simulator $0.1035, total $3.0459
