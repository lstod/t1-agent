---
experiment: exp3
hypothesis: >-
  Adding a "when not to use it" sentence to each tool description (exp3-tools-when-not) cuts
  tool calls the scenario doesn't need, without dropping tool calls it does need.
falsified_if: >-
  extra_tool_calls falls by fewer than 8 conversations, or needed_tool_missing rises by 2 or
  more, or passes falls by 4 or more.
before: plan-change-after
variants: [exp3-tools-when-not]
scenarios: all
metrics: [extra_tool_calls, needed_tool_missing, passes, tool_calls_per_resolved]
real_difference: {extra_tool_calls: 8, needed_tool_missing: 2, passes: 4, tool_calls_per_resolved: 0.5}
decide:
  primary: extra_tool_calls
  guards: [needed_tool_missing, passes]
  tie: current
---
# Experiment 3: tool descriptions

The variant replaces `prompts.tools` with `prompts/tools-when-not.yaml` and nothing else.

The build plan named `needed_tool_missing` as the primary metric. The before arm misses a
needed tool in only 1 of 90 conversations, so it can't fall by a real difference. Liam moved
the primary to `extra_tool_calls` in chat on 2026-10-22, after the plan-change scorecard:
67 of 90 conversations make a successful call the scenario doesn't need, mostly `get_account`
(65 conversations) and `check_outage` (45). Those are what the "when not" sentences target.
`needed_tool_missing` becomes a guard.

Real differences, counted in conversations of 90 unless noted:

- `extra_tool_calls`: 8. The two plan-change arms, under configs that don't touch tool use,
  read 63 and 67, so a drift of 4 is ordinary; 8 is twice that.
- `needed_tool_missing`: 2. The before arm has 1; reaching 3 means the descriptions talked
  the agent out of calls it needed.
- `passes`: 4.
- `tool_calls_per_resolved`: 0.5 calls per passing, non-handoff conversation (the before arm
  makes 4.71). Reported, not decided on.

`tie: current`: if the variant doesn't cut extra calls by 8, the current descriptions stay.
