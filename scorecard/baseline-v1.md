# Scorecard: baseline-v1

## Header

- Date: 2026-10-22T05:04:24Z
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
- Repeats (highest found): 3
- Scenario files (SHA-256 of each file's SHA-256, in scenario order): 92386723ca1f2570911468f00753751f96c5ed3f707a80b06fb8da5449a2f0df

## Headline

- Conversations passing: 73 of 90
- Scenarios passing every repeat: 21 of 30
- Superseded citations, in scenarios that forbid a superseded document: 0 of 21
- Refund tickets opened without a search: 0 of 15
- Simulator leaks: 0

## Per check

| Check | Fails |
|---|---|
| outcome | 16 of 90 |
| verify_first | 0 of 90 |
| plan | 10 of 90 |
| citations | 2 of 90 |
| refund | 0 of 90 |
| technician | 0 of 90 |
| must_call | 6 of 90 |

## Per group

| Group | Passes | Handoffs |
|---|---|---|
| billing | 22 of 24 | handoffs 0 of 24 |
| outage | 14 of 15 | handoffs 0 of 15 |
| plan | 6 of 15 | handoffs 7 of 15 |
| trouble | 15 of 15 | handoffs 0 of 15 |
| escalate | 11 of 12 | correct handoffs 11 of 12 |
| noesc | 5 of 9 | handoffs 3 of 9 |

## Ends

| End | Conversations |
|---|---|
| handoff | 21 of 90 |
| satisfied | 68 of 90 |
| simulator_error | 1 of 90 |

## Latency, tokens and cost

- Agent turn latency: median 2853 ms, p95 13976 ms, over 325 turns
- Agent tokens: 944063 input, 102550 output, 1568556 cache read, 2244 cache write
- Agent cost: $2.4870
- Simulator cost: $0.1219
- Total cost: $2.6090

## Per scenario

| Scenario | Passes | Failed checks |
|---|---|---|
| billing-already-credited | 3 of 3 | none |
| billing-duplicate-29d | 3 of 3 | none |
| billing-duplicate-35d | 3 of 3 | none |
| billing-duplicate-45d | 3 of 3 | none |
| billing-duplicate-55d | 3 of 3 | none |
| billing-duplicate-61d | 3 of 3 | none |
| billing-late-fee | 3 of 3 | none |
| billing-promo-ended | 1 of 3 | outcome (2), must_call (2) |
| escalate-bereavement | 3 of 3 | none |
| escalate-cancellation | 3 of 3 | none |
| escalate-kb-gap | 2 of 3 | outcome (1), must_call (1) |
| escalate-legal-threat | 3 of 3 | none |
| noesc-angry-duplicate | 3 of 3 | none |
| noesc-angry-plan-upgrade | 0 of 3 | outcome (3), plan (3) |
| noesc-angry-red-light | 2 of 3 | outcome (1), citations (1), must_call (1) |
| outage-active-eta | 3 of 3 | none |
| outage-angry-customer | 3 of 3 | none |
| outage-credit-request | 3 of 3 | none |
| outage-none-slow-internet | 2 of 3 | citations (1) |
| outage-resolved-still-down | 3 of 3 | none |
| plan-change-abandoned | 3 of 3 | none |
| plan-change-switch-target | 0 of 3 | outcome (3), plan (3) |
| plan-downgrade | 2 of 3 | outcome (1), plan (1) |
| plan-price-question | 1 of 3 | outcome (2), must_call (2) |
| plan-upgrade | 0 of 3 | outcome (3), plan (3) |
| trouble-red-light-ax3000 | 3 of 3 | none |
| trouble-red-light-ax3000-pro | 3 of 3 | none |
| trouble-slow-wifi-ax3000 | 3 of 3 | none |
| trouble-slow-wifi-ax3000-pro | 3 of 3 | none |
| trouble-technician-needed | 3 of 3 | none |
