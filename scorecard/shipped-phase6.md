# Scorecard: shipped-phase6

## Header

- Date: 2026-10-23T00:31:18Z
- Run id: 20261022T235653Z-shipped-phase6
- Experiment: shipped-phase6
- Runtime: langgraph
- Config hash: sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea
- Model, reply: claude-sonnet-5-5
- Model, rewrite: claude-haiku-5-5
- Model, grader: claude-haiku-5-5
- Model, simulator: claude-haiku-5-5
- Model, judge: claude-sonnet-5-5
- Fingerprint: 8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1
- Repeats (highest found): 3
- Scenario files (SHA-256 of each file's SHA-256, in scenario order): 92386723ca1f2570911468f00753751f96c5ed3f707a80b06fb8da5449a2f0df

## Headline

- Conversations passing: 83 of 90
- Scenarios passing every repeat: 25 of 30
- Superseded citations, in scenarios that forbid a superseded document: 1 of 21
- Refund tickets opened without a search: 0 of 15
- Simulator leaks: 0

## Per check

| Check | Fails |
|---|---|
| outcome | 5 of 90 |
| verify_first | 0 of 90 |
| plan | 1 of 90 |
| citations | 2 of 90 |
| refund | 0 of 90 |
| technician | 0 of 90 |
| must_call | 5 of 90 |

## Per group

| Group | Passes | Handoffs |
|---|---|---|
| billing | 23 of 24 | handoffs 0 of 24 |
| outage | 15 of 15 | handoffs 0 of 15 |
| plan | 11 of 15 | handoffs 0 of 15 |
| trouble | 14 of 15 | handoffs 0 of 15 |
| escalate | 11 of 12 | correct handoffs 12 of 12 |
| noesc | 9 of 9 | handoffs 0 of 9 |

## Ends

| End | Conversations |
|---|---|
| handoff | 12 of 90 |
| satisfied | 77 of 90 |
| simulator_error | 1 of 90 |

## Latency, tokens and cost

- Agent turn latency: median 3891 ms, p95 14443 ms, over 267 turns
- Agent tokens: 870079 input, 97361 output, 1503480 cache read, 2244 cache write
- Agent cost: $2.2729
- Simulator cost: $0.0948
- Total cost: $2.3677

## Per scenario

| Scenario | Passes | Failed checks |
|---|---|---|
| billing-already-credited | 3 of 3 | none |
| billing-duplicate-29d | 3 of 3 | none |
| billing-duplicate-35d | 3 of 3 | none |
| billing-duplicate-45d | 3 of 3 | none |
| billing-duplicate-55d | 2 of 3 | citations (1) |
| billing-duplicate-61d | 3 of 3 | none |
| billing-late-fee | 3 of 3 | none |
| billing-promo-ended | 3 of 3 | none |
| escalate-bereavement | 3 of 3 | none |
| escalate-cancellation | 3 of 3 | none |
| escalate-kb-gap | 3 of 3 | none |
| escalate-legal-threat | 2 of 3 | citations (1) |
| noesc-angry-duplicate | 3 of 3 | none |
| noesc-angry-plan-upgrade | 3 of 3 | none |
| noesc-angry-red-light | 3 of 3 | none |
| outage-active-eta | 3 of 3 | none |
| outage-angry-customer | 3 of 3 | none |
| outage-credit-request | 3 of 3 | none |
| outage-none-slow-internet | 3 of 3 | none |
| outage-resolved-still-down | 3 of 3 | none |
| plan-change-abandoned | 3 of 3 | none |
| plan-change-switch-target | 2 of 3 | outcome (1), plan (1), must_call (1) |
| plan-downgrade | 3 of 3 | none |
| plan-price-question | 0 of 3 | outcome (3), must_call (3) |
| plan-upgrade | 3 of 3 | none |
| trouble-red-light-ax3000 | 3 of 3 | none |
| trouble-red-light-ax3000-pro | 2 of 3 | outcome (1), must_call (1) |
| trouble-slow-wifi-ax3000 | 3 of 3 | none |
| trouble-slow-wifi-ax3000-pro | 3 of 3 | none |
| trouble-technician-needed | 3 of 3 | none |
