---
experiment: exp4
hypothesis: >-
  Running the query rewrite and the relevance grader on claude-sonnet-5-5 (exp4-large) instead
  of claude-haiku-5-5 resolves more conversations, enough to justify its cost.
falsified_if: >-
  passes rises by fewer than 4 conversations, or malformed_grades rises by 3 or more grade
  steps, or over_escalation rises by 3 or more.
before: plan-change-after
variants: [exp4-large]
scenarios: all
metrics: [passes, malformed_grades, over_escalation, cost, latency]
real_difference: {passes: 4, malformed_grades: 3, over_escalation: 3, cost: 0.5, latency: 500}
decide:
  primary: passes
  guards: [malformed_grades, over_escalation]
  tie: current
---
# Experiment 4: model size for rewrite and grader

The variant sets `models.rewrite` and `models.grader` to `claude-sonnet-5-5` and nothing else.
Sonnet isn't in `forced_tool_models`, so the grader asks with `tool_choice: auto` and sends
again up to `provider.unforced_tool_retries` times when no `record_grades` call comes back.

The before arm passes 87 of 90, so `passes` can rise by at most 3, short of the real
difference of 4. This experiment is expected to pick no winner. It runs for the cost and
latency of the larger model, and to check that the Sonnet grader never sends a forced tool
choice (AC-22). Decided by Liam in chat on 2026-10-22, after the plan-change scorecard.

Real differences:

- `passes`: 4 of 90.
- `malformed_grades`: 3 grade steps (the before arm has 0 of 118). More than that means the
  unforced grader is skipping or garbling its tool.
- `over_escalation`: 3 of 78. Failed grades end in "no relevant documents", which can end in a
  handoff.
- `cost`: $0.50 total for 90 conversations, and `latency`: 500 ms median agent turn. Reported,
  not decided on.

`tie: current`: Haiku stays unless Sonnet measurably resolves more.
