# Comparison: exp1

## Header

- Date: 2026-10-22T23:50:18Z
- Pre-registration: scorecard/preregistration/exp1.md, SHA-256 35c985206079f97d74ee9d7d145fbea5568081d166b7b3faed9093db07a1f871

| Arm | Run id | Experiment | Config hash | Code hash | Conversations | Models |
|---|---|---|---|---|---|---|
| exp1-before | 20261022T221603Z-exp1-before | exp1-before | sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp1-exclude-superseded | 20261022T223209Z-exp1-exclude-superseded | exp1-exclude-superseded | sha256:12fec70433a1cdc1b2214885a39084dbb8c859838b8b88d63e8af274ef6e3bcd | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp1-top-k-3 | 20261022T224843Z-exp1-top-k-3 | exp1-top-k-3 | sha256:d100b8f5a7d42326a328afbe49ad1a71aa2f6aeab063789459c6e8ea2784847d | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp1-top-k-8 | 20261022T230406Z-exp1-top-k-8 | exp1-top-k-8 | sha256:9cd1541840d1ad85b575578253fe492912959cfe347c5c0839f6ea9406776841 | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp1-threshold-0-6 | 20261022T232018Z-exp1-threshold-0-6 | exp1-threshold-0-6 | sha256:c5cb6c51f9ccc40c101ef38d7ff016e908eb11ea1db21c719942486575f3d550 | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |
| exp1-hybrid | 20261022T233712Z-exp1-hybrid | exp1-hybrid | sha256:9f5ca1a27e30166f1c986e0d1e31b88daf889de53e257cc0ebc6daa11f7864ae | sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7 | 39 | reply claude-sonnet-5-5, rewrite claude-haiku-5-5, grader claude-haiku-5-5, simulator claude-haiku-5-5, judge claude-sonnet-5-5 |

## Hypothesis

A retrieval setting (leaving out superseded documents, top_k 3 or 8, relevance threshold 0.6, or hybrid search) gives the agent passages that keep its billing and troubleshooting answers grounded more often, without bringing superseded citations back or losing passes.

Falsified if: No variant lowers judge:grounded fails by 4 or more conversations, or a variant that does cites a superseded document in 2 or more conversations more, or loses 4 or more passes.

## Results

| Metric | Better | exp1-before | exp1-exclude-superseded | exp1-top-k-3 | exp1-top-k-8 | exp1-threshold-0-6 | exp1-hybrid | Real difference | exp1-exclude-superseded vs exp1-before | exp1-top-k-3 vs exp1-before | exp1-top-k-8 vs exp1-before | exp1-threshold-0-6 vs exp1-before | exp1-hybrid vs exp1-before |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| judge:grounded | lower | 5 of 39 | 5 of 39 | 4 of 39 | 2 of 39 | 3 of 39 | 6 of 39 | 4 | 0, within | -1, within | -3, within | -2, within | +1, within |
| superseded | lower | 0 of 18 | 0 of 18 | 1 of 18 | 0 of 18 | 1 of 18 | 0 of 18 | 2 | 0, within | +1, within | 0, within | +1, within | 0, within |
| passes | higher | 36 of 39 | 37 of 39 | 34 of 39 | 35 of 39 | 32 of 39 | 33 of 39 | 4 | +1, within | -2, within | -1, within | -4, beyond | -3, within |
| fails:citations | lower | 1 of 39 | 1 of 39 | 1 of 39 | 0 of 39 | 3 of 39 | 0 of 39 | 3 | 0, within | 0, within | -1, within | +2, within | -1, within |

## Decision

- Primary: judge:grounded (real difference 4)
- Guards: superseded (2), passes (4)
- Tie: current
- exp1-exclude-superseded differs from exp1-before by overrides `{"retrieval": {"exclude_superseded": true}}`
- exp1-top-k-3 differs from exp1-before by overrides `{"retrieval": {"top_k": 3}}`
- exp1-top-k-8 differs from exp1-before by overrides `{"retrieval": {"top_k": 8}}`
- exp1-threshold-0-6 differs from exp1-before by overrides `{"retrieval": {"relevance_threshold": 0.6}}`
- exp1-hybrid differs from exp1-before by overrides `{"retrieval": {"search": "hybrid"}}`
- exp1-exclude-superseded doesn't qualify: judge:grounded better by 0, short of 4.
- exp1-top-k-3 doesn't qualify: judge:grounded better by 1, short of 4.
- exp1-top-k-8 doesn't qualify: judge:grounded better by 3, short of 4.
- exp1-threshold-0-6 doesn't qualify: passes worse by its real difference or more.
- exp1-hybrid doesn't qualify: judge:grounded better by -1, short of 4.
- No variant qualifies, and tie is current: exp1-before stays.

**Picked: exp1-before.**

Settings that follow: none; exp1-before's config stays.

## Changed scenarios

| Scenario | exp1-before | exp1-exclude-superseded | exp1-top-k-3 | exp1-top-k-8 | exp1-threshold-0-6 | exp1-hybrid |
|---|---|---|---|---|---|---|
| billing-already-credited | 3 of 3 | 3 of 3 | 1 of 3 | 3 of 3 | 3 of 3 | 3 of 3 |
| billing-duplicate-55d | 3 of 3 | 3 of 3 | 2 of 3 | 3 of 3 | 2 of 3 | 2 of 3 |
| billing-duplicate-61d | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 2 of 3 |
| billing-promo-ended | 2 of 3 | 2 of 3 | 3 of 3 | 2 of 3 | 2 of 3 | 2 of 3 |
| trouble-red-light-ax3000 | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 2 of 3 | 3 of 3 |
| trouble-red-light-ax3000-pro | 2 of 3 | 2 of 3 | 1 of 3 | 0 of 3 | 1 of 3 | 1 of 3 |
| trouble-slow-wifi-ax3000-pro | 2 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 2 of 3 | 2 of 3 |
| trouble-technician-needed | 3 of 3 | 3 of 3 | 3 of 3 | 3 of 3 | 2 of 3 | 3 of 3 |

## Cost

- exp1-before: agent $0.8716, simulator $0.0323, total $0.9039, judge $0.3875
- exp1-exclude-superseded: agent $0.9086, simulator $0.0332, total $0.9418, judge $0.3723
- exp1-top-k-3: agent $0.8632, simulator $0.0325, total $0.8957, judge $0.3395
- exp1-top-k-8: agent $0.9378, simulator $0.0320, total $0.9698, judge $0.3871
- exp1-threshold-0-6: agent $0.8956, simulator $0.0340, total $0.9296, judge $0.3417
- exp1-hybrid: agent $0.8927, simulator $0.0327, total $0.9255, judge $0.3974
