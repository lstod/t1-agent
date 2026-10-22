# Comparison: compare-fixture

## Header

- Date: 2026-10-22T04:58:05Z
- Pre-registration: eval/fixtures/compare/preregistration.md, SHA-256 fd938a3cab207c29d105703e6dc35f7954edc7c59a11585fafad841dc4c4a574

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| compare-before | 20261022T100000Z-compare-before | compare-before | sha256:1a1fe5c364f7e91f1483a5949f22b3c958207a74ad5134d0b8a84e9db83d10b9 | sha256:c10bca982c3e97269e254d7dabffc5e5f41fd2dd9f548fd45df2a52deb12af84 | 5 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| compare-variant | 20261022T110000Z-compare-variant | compare-variant | sha256:9a683da704eeb4e1b2cc3f8c06c63556fa80dce3eb348d1e08a4c2b795557eb1 | sha256:c10bca982c3e97269e254d7dabffc5e5f41fd2dd9f548fd45df2a52deb12af84 | 5 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

A derived fixture for eval/tests/test_compare.py: five baseline-v1 directories as the before arm, and the same five with an escalation override as the variant, which lost its one correct handoff.

Falsified if: Not a real experiment; nothing is decided from it.

## Results

| Metric | Better | compare-before | compare-variant | Real difference | compare-variant vs compare-before |
|---|---|---|---|---|---|
| correct_handoffs | higher | 1 of 1 | 0 of 1 | 1 | -1, beyond |
| over_escalation | lower | 1 of 4 | 1 of 4 | 1 | 0, within |
| passes | higher | 2 of 5 | 1 of 5 | 1 | -1, beyond |
| extra_tool_calls | lower | 4 of 5 | 4 of 5 | 1 | 0, within |
| cost | lower | $0.1131 (agent $0.1064, simulator $0.0067) | $0.1131 (agent $0.1064, simulator $0.0067) | 0.01 | 0, within |
| latency | lower | median 1854.5 ms, p95 13527 ms | median 1854.5 ms, p95 13527 ms | 500 | 0, within |

## Decision

- Primary: over_escalation (real difference 1)
- Guards: correct_handoffs (1), passes (1)
- Tie: cheaper
- compare-variant differs from compare-before by overrides `{"prompts": {"escalation": "prompts/escalation-when-not.md"}}`
- compare-variant doesn't qualify: correct_handoffs, passes worse by its real difference or more.
- No variant qualifies, and tie is cheaper. Eligible (not worse on over_escalation or a guard by its real difference): compare-before.
- Picked compare-before: the lowest agent cost among them, $0.1064.

**Picked: compare-before.**

Settings that follow: none; compare-before's config stays.

## Changed scenarios

| Scenario | compare-before | compare-variant |
|---|---|---|
| escalate-cancellation | 1 of 1 | 0 of 1 |

## Cost

- compare-before: agent $0.1064, simulator $0.0067, total $0.1131
- compare-variant: agent $0.1064, simulator $0.0067, total $0.1131
