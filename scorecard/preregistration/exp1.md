---
experiment: exp1
hypothesis: >-
  A retrieval setting (leaving out superseded documents, top_k 3 or 8, relevance threshold 0.6,
  or hybrid search) gives the agent passages that keep its billing and troubleshooting answers
  grounded more often, without bringing superseded citations back or losing passes.
falsified_if: >-
  No variant lowers judge:grounded fails by 4 or more conversations, or a variant that does
  cites a superseded document in 2 or more conversations more, or loses 4 or more passes.
before: exp1-before
variants: [exp1-exclude-superseded, exp1-top-k-3, exp1-top-k-8, exp1-threshold-0-6, exp1-hybrid]
scenarios:
  - billing-already-credited
  - billing-duplicate-29d
  - billing-duplicate-35d
  - billing-duplicate-45d
  - billing-duplicate-55d
  - billing-duplicate-61d
  - billing-late-fee
  - billing-promo-ended
  - trouble-red-light-ax3000
  - trouble-red-light-ax3000-pro
  - trouble-slow-wifi-ax3000
  - trouble-slow-wifi-ax3000-pro
  - trouble-technician-needed
metrics: ["judge:grounded", superseded, passes, "fails:citations"]
real_difference: {"judge:grounded": 4, superseded: 2, passes: 4, "fails:citations": 3}
decide:
  primary: "judge:grounded"
  guards: [superseded, passes]
  tie: current
---
# Experiment 1: retrieval settings

Each variant overrides one `retrieval` setting and nothing else, on the 8 billing and 5
troubleshooting scenarios (39 conversations per arm). `exp1-before` has no overrides: it runs
on the config `plan-change-after` ran on, since experiments 2 to 4 adopted nothing.

The build plan named `superseded` as the primary. On these 13 scenarios `plan-change-after`
already cites a superseded document in 0 of 18 trap conversations (`plan-change-before`: 2), so
no variant could improve it. Liam made `judge:grounded` the primary in chat on 2026-10-22,
after the experiments 2 to 4 scorecards. The judge passed validation at
`sha256:cfb1b636…` (grounded sensitivity 17 of 20, specificity 15 of 15). `superseded` becomes
a guard.

Real differences, counted in conversations:

- `judge:grounded`: 4 fails, of the conversations where grounded isn't `n/a` (up to 39). The
  judge misses about 1 grounded fail in 7, so a change smaller than 4 could be the judge.
- `superseded`: 2 of 18. Bringing back one superseded citation could be noise; two is the
  retrieval change.
- `passes`: 4 of 39.
- `fails:citations`: 3 of 39, reported to show whether a retrieval change moves the
  deterministic citation check with the judge. It doesn't decide anything.

`tie: current`: with no qualifying variant, the current retrieval settings stay.
