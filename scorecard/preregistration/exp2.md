---
experiment: exp2
hypothesis: >-
  Telling the agent when not to hand off (exp2-when-not), or having it offer a person and wait
  for a yes outside the always reasons (exp2-ask-first), lowers over-escalation without missing
  handoffs that should happen.
falsified_if: >-
  Neither variant lowers over_escalation by 3 or more conversations, or a variant that does
  loses 2 or more correct handoffs or 4 or more passes.
before: plan-change-after
variants: [exp2-when-not, exp2-ask-first]
scenarios: all
metrics: [correct_handoffs, over_escalation, passes]
real_difference: {correct_handoffs: 2, over_escalation: 3, passes: 4}
decide:
  primary: over_escalation
  guards: [correct_handoffs, passes]
  tie: current
---
# Experiment 2: escalation prompt

Both variants replace `prompts.escalation` and nothing else, as experiment-file overrides on
the config `plan-change-after` ran on.

The before arm already over-escalates only 1 of 78 conversations that should resolve, and hands
off 12 of 12 that should escalate. A variant can lower over-escalation by at most 1, short of
the real difference of 3, so this experiment is expected to pick no winner. It still runs to
show whether either prompt makes handoffs worse. Decided by Liam in chat on 2026-10-22, after
the plan-change scorecard.

Real differences, counted in conversations:

- `over_escalation`: 3 of 78. The v1 baseline handed off 10; with the plan fix the count fell
  to 1, so a change of 3 is past run-to-run noise.
- `correct_handoffs`: 2 of 12. Missing two required handoffs (legal threat, bereavement,
  cancellation, knowledge-base gap) is a regression even if it's noise at this size.
- `passes`: 4 of 90.

`tie: current`: with no qualifying variant, the before arm's escalation prompt stays. The
`cheaper` rule would pick whichever arm cost a few cents less, which is noise here.
