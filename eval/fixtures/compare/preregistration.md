---
experiment: compare-fixture
hypothesis: "A fixture for eval/tests/test_compare.py: plan-downgrade repeat 1 from each arm of the real plan-change experiment."
falsified_if: "Not a real experiment; nothing is decided from it."
before: plan-change-before
variants: [plan-change-after]
scenarios: all
metrics: [confirmation_failures, passes, over_escalation, "fails:plan", cost, latency]
real_difference: {confirmation_failures: 1, passes: 1, over_escalation: 1, "fails:plan": 1, cost: 0.01, latency: 500}
decide:
  primary: confirmation_failures
  guards: [passes, over_escalation]
  tie: cheaper
config_changes:
  plan-change-after:
    plan_confirmation: {match: first_word}
---
The run directories are copied unchanged from `20261022T172328Z-plan-change-before` (`match:
exact`) and `20261022T180253Z-plan-change-after` (`match: first_word`). The customer's
confirmation failed under `exact` and went through under `first_word`.
