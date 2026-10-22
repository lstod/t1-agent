---
experiment: compare-fixture
hypothesis: "A derived fixture for eval/tests/test_compare.py: five baseline-v1 directories as the before arm, and the same five with an escalation override as the variant, which lost its one correct handoff."
falsified_if: "Not a real experiment; nothing is decided from it."
before: compare-before
variants: [compare-variant]
scenarios: all
metrics: [correct_handoffs, over_escalation, passes, extra_tool_calls, cost, latency]
real_difference: {correct_handoffs: 1, over_escalation: 1, passes: 1, extra_tool_calls: 1, cost: 0.01, latency: 500}
decide:
  primary: over_escalation
  guards: [correct_handoffs, passes]
  tie: cheaper
---
The variant's directories are copies of the before arm's with the escalation override merged
into the stored config, a stand-in escalation prompt hash, and the handoff removed from
escalate-cancellation. Phase 6's close-out replaces these with real plan-change directories.
