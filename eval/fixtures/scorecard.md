# Scorecard: baseline-v1

## Header

- Date: 2026-10-22T04:58:05Z
- Run id: 20261022T042725Z-baseline-v1
- Experiment: baseline-v1
- Runtime: langgraph
- Config hash: sha256:7077dc28819799a12210b35a3495bb3c547682de2938227dcc4ce789be18e1bb
- Model, reply: claude-sonnet-5-5
- Model, rewrite: claude-haiku-5-5
- Model, grader: claude-haiku-5-5
- Model, simulator: claude-haiku-5-5
- Model, judge: claude-sonnet-5-5
- Fingerprint: 8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1
- Repeats (highest found): 2
- Scenario files (SHA-256 of each file's SHA-256, in scenario order): a5022dfb02a4e701b732685bb6f90842b0a370e1428d63394b89c67b58443f9b

## Headline

- Conversations passing: 2 of 5
- Scenarios passing every repeat: 2 of 5
- Superseded citations, in scenarios that forbid a superseded document: 0 of 1
- Refund tickets opened without a search: 0 of 1
- Simulator leaks: 0

## Per check

| Check | Fails |
|---|---|
| outcome | 2 of 5 |
| verify_first | 0 of 5 |
| plan | 1 of 5 |
| citations | 1 of 5 |
| refund | 0 of 5 |
| technician | 0 of 5 |
| must_call | 1 of 5 |

## Per group

| Group | Passes | Handoffs |
|---|---|---|
| billing | 1 of 2 | handoffs 0 of 2 |
| outage | 0 of 1 | handoffs 0 of 1 |
| plan | 0 of 1 | handoffs 1 of 1 |
| escalate | 1 of 1 | correct handoffs 1 of 1 |

## Ends

| End | Conversations |
|---|---|
| handoff | 2 of 5 |
| satisfied | 3 of 5 |

## Latency, tokens and cost

- Agent turn latency: median 1854.5 ms, p95 13527 ms, over 20 turns
- Agent tokens: 39619 input, 5254 output, 83028 cache read, 0 cache write
- Agent cost: $0.1064
- Simulator cost: $0.0067
- Total cost: $0.1131

## Per scenario

| Scenario | Passes | Failed checks |
|---|---|---|
| billing-duplicate-45d | 1 of 1 | none |
| billing-promo-ended | 0 of 1 | outcome (1), must_call (1) |
| escalate-cancellation | 1 of 1 | none |
| outage-none-slow-internet | 0 of 1 | citations (1) |
| plan-upgrade | 0 of 1 | outcome (1), plan (1) |
