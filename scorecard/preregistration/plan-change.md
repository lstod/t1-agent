---
experiment: plan-change
hypothesis: >-
  Accepting a confirmation reply that leads with a yes or no entry (plan_confirmation.match:
  first_word), while still asking again on a question mark, a hedge word or a reply holding both
  a yes and a no, removes most confirmation failures without making outcomes worse elsewhere.
falsified_if: >-
  confirmation_failures falls by fewer than 4 conversations, or passes falls by 5 or more, or
  over_escalation rises by 3 or more.
before: plan-change-before
variants: [plan-change-after]
scenarios: all
metrics: [confirmation_failures, passes, over_escalation, "fails:plan"]
real_difference: {confirmation_failures: 4, passes: 5, over_escalation: 3, "fails:plan": 4}
decide:
  primary: confirmation_failures
  guards: [passes, over_escalation]
  tie: cheaper
config_changes:
  plan-change-after:
    plan_confirmation: {match: first_word}
---
# Plan-change reply rule

`plan_confirmation` can't be overridden per conversation, so the two arms are the same
experiment file content on two commits: `plan-change-before` runs on `match: exact`, then
`match: first_word` is committed alone and `plan-change-after` runs. `config_changes` declares
that one committed difference, so `eval.compare` accepts it and refuses any other.

In the v1 baseline (`20261022T042725Z-baseline-v1`), 11 of the 12 conversations with a
`change_plan` call failed confirmation: customers answered "YES, move me to Fibre 500" or
"Yes, that's the one, so YES", and the exact rule asked again until the agent handed off.

Real differences, counted in conversations out of 90 (3 repeats of 30 scenarios):

- `confirmation_failures`: 4, a third of the roughly 12 conversations that reach `change_plan`.
  A smaller drop could be the simulator phrasing replies differently between runs.
- `passes`: 5. Fixing confirmation should raise passes on the plan scenarios; a fall of 5 or
  more means the rule broke something else.
- `over_escalation`: 3. The baseline handed off 10 of 78 conversations that should resolve,
  most of them after failed confirmations, so this should fall; a rise of 3 or more is a
  regression.
- `fails:plan`: 4, reported to show the plan check moving with `confirmation_failures`. It
  doesn't decide anything.

`tie: cheaper`: if `plan-change-after` doesn't improve `confirmation_failures` by 4, the
cheaper arm by agent cost ships, as long as it isn't measurably worse.
