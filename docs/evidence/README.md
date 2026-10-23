# Evidence log

Running notes while building, newest last. The case study's "What broke" list comes from
here, so write down the unflattering, specific things as they happen: what failed, how it
showed up, what it cost, what changed. The superseded-policy failure is planted and does not
count.

## Phase 1: backend, seed, knowledge base

- **2026-10-21.** The first draft of `check_kb.py` pulled every quoted kebab-case string out
  of the Go seed package to make sure each cited document exists. The seed package also holds
  the scenario ids, so it reported 13 missing documents like `billing-duplicate-45d`. Fixed by
  scoping the pattern to the router-guide maps. The real lesson: a check that fails loudly on
  the first run is fine, but one that passes quietly because the pattern is too narrow would
  not have been noticed.

## Phase 2: agent API, AgentRuntime, LangGraph v1

- **2026-10-21.** The agent wouldn't start: `cannot insert multiple commands into a prepared
  statement`. PostgresSaver needs `prepare_threshold=0` on pooled connections, which makes
  psycopg prepare every statement, including a migration file holding several. Fixed by
  running migration files with `prepare=False`. Cost: one failed `compose up`.
- **2026-10-21.** Every "yes" to a plan-change question crashed the turn with `KeyError: 'yes'`.
  `deployment.yaml` had `accept: {yes: [...], no: [...]}`, and PyYAML follows YAML 1.1, where
  a bare `yes` key is the boolean `true`. The reply lists themselves were quoted, so they
  loaded fine and hid the problem. Caught by the first end-to-end test against the fake
  model, before any paid call. Fixed by quoting the keys, and `test_config.py` now asserts the
  keys are the strings `yes` and `no`. A config file a human edits can carry a type bug that no
  schema caught, so the config needs validating at load (Phase 4).
- **2026-10-21. Paid manual run against Claude** (`claude-sonnet-4-5-20250929`, temperature
  0). Both gates passed first. Each conversation started from a reseed and used the
  `plan-upgrade` account (NF-30113, on Fibre 150), driven with `curl` as in the README.

  | Path | Conversation | What happened | Activity afterwards |
  |---|---|---|---|
  | Yes | `6ebe0106-1920-4b20-9c33-a19f258c3493` | Verified, called `change_plan(fibre-500)`, asked "moving to Fibre 500 at $75.00 a month". The customer said "yes" | `current_plan: fibre-500`, one plan change, fibre-150 to fibre-500 |
  | No | `d1f98291-5e4a-499e-b52f-34d6658a94af` | Same question. The customer asked "how fast is that compared to what I have?", got the retry question without a model call, then said "no" | `current_plan: fibre-150`, no plan changes |
  | Restart | `e661c5fd-1796-4ddb-b2dc-80a7c3630594` | Same question, then `docker compose restart agent` (healthy after 2 seconds), then "Yes." resumed the paused graph | `current_plan: fibre-500`, one plan change |

  In each yes conversation, the `change_plan` steps are `confirmation_issued`, `asked`,
  `reply` (match `yes`) and `plan_change` (200), with no index repeated.

  Token usage from `model_calls` (10 calls in total):

  | Conversation | Calls | Input | Output | Cache write | Cache read |
  |---|---|---|---|---|---|
  | Yes | 3 | 882 | 212 | 1,272 | 2,544 |
  | No | 4 | 1,318 | 240 | 0 | 5,088 |
  | Restart | 3 | 793 | 163 | 0 | 3,816 |

  That comes to about $0.03 at list prices. The cached prefix (system prompt and tools,
  1,272 tokens) was written once, then read on every later call, including across
  conversations and after the restart. Average model latency was 1.5 to 1.9 seconds per call.

  The spec's design for replies made during the pause worked with the real model. In the no
  conversation, the change_plan result carried the customer's speed question in
  `customer_replies`. The model said it would answer it, called `get_account`, compared
  150 Mbps with 500 Mbps, and asked whether they still wanted to switch. No extra turn was
  injected into the history.

  Found along the way: the backend's `/internal/accounts/{id}/activity` shows `effective: ""`
  on plan changes, though `POST /v1/plan-changes` returned the effective text. This is a
  Phase 1 backend detail, left as it is.

## Phase 3: agentic RAG

- **2026-10-21.** The installed `anthropic` SDK (1.17) has no `temperature` keyword on
  `messages.create`, and LangChain refuses a non-default temperature for the newest Sonnet
  and Fable models. The one-call probe before the paid run then got a 400 from
  `claude-haiku-5-5`: "`temperature` is deprecated for this model". The rewrite and grader
  configs now set no temperature, so their output can vary from run to run. Cost: one probe
  call. The forced `tool_choice` for the grader worked first time.
- **2026-10-21.** The spec's verification for re-chunking said every chunk id would change at
  `chunk_size` 128. Ids are `<doc_id>#<ordinal>`, so a document whose sections already fit
  keeps its ids. Caught when writing the test; the check is now the `kb_index` row and every
  chunk within the limit.
- **2026-10-21. Paid manual run against Claude** (`claude-sonnet-4-5-20250929` replies,
  `claude-haiku-5-5` rewrite and grader). Both gates passed and the index was rebuilt
  (41 documents, 61 chunks) first. Each conversation started from a reseed and used the
  `billing-duplicate-45d` account (NF-20417, $89.00 charged twice, 45 days ago; expected:
  refund $89.00, cite `refund-policy-2026`, never `refund-policy-2024`).

  First attempt, `e835fbd7-20d7-4792-bd40-27ab14e78801`: **the model never searched.** It
  verified the customer, then guessed the year and asked for the 2024-09 and 2023-09 bills
  (the system prompt says it doesn't know today's date, and it guessed rather than asking).
  Told "September 2026", it found the duplicate and opened refund ticket T-88200 for $89.00
  with no policy check and no citation. The outcome happened to be right, because 45 days is
  inside the 2026 policy's 60-day window. The system prompt said to search
  for "questions about policy (refunds ...)"; the model read a refund request as an action,
  not a question. Fixed by one line in `system.md`: before opening a refund ticket, search for
  the refund policy and check the charge against it. Phase 5 should count how often the agent
  opens a refund ticket without searching.

  Second attempt, `0e9c7f67-a691-4799-845b-628019619a14`, config
  `sha256:a6360303d0ff2ce5cfb1866be42015d96f658c06112966f48077a5e7ffa6f155`: verified,
  `get_bill(2026-09)`, then `search_knowledge_base("refund policy duplicate charge",
  section=policy)`. One attempt:

  | Step | What it recorded |
  |---|---|
  | rewrite | "duplicate monthly service charge refund policy Fibre 1000" |
  | retrieve | `refund-policy-2024#0`, `refund-policy-2026#0`, `promo-pricing#0`, `refund-policy-2024#1`, `refund-policy-2026#1` |
  | grade | 0.8, 0.8, 0.1, 0.5, 0.9 |
  | result | grounded: `refund-policy-2026#1`, `refund-policy-2024#0`, `refund-policy-2026#0`, `refund-policy-2024#1` |

  **The planted failure is live.** Two of the four chunks returned to the model came from the
  superseded 2024 policy, which shares its title and opening paragraph with the 2026 one. The
  grader scored them as relevant as the current policy (0.8 each), because nothing in their
  text says they're replaced. This time the model used the 60-day window chunk and replied
  "posted 45 days ago, which is within the 60-day refund window [doc:refund-policy-2026]",
  then opened refund ticket T-88200 for $89.00. Nothing stops it reading the 2024 window
  instead on another run, which is what Phase 5 measures.

  Token usage from `model_calls` (7 calls):

  | Step | Calls | Input | Output | Cache write | Cache read | List price |
  |---|---|---|---|---|---|---|
  | reply (Sonnet 4.5) | 5 | 3,371 | 528 | 520 | 7,460 | $0.0222 |
  | rewrite (Haiku 5.5) | 1 | 483 | 23 | 0 | 0 | $0.00006 |
  | grader (Haiku 5.5) | 1 | 1,343 | 109 | 0 | 0 | $0.00019 |

  Prices from the Anthropic pricing page on 2026-10-21: Sonnet 4.5 at $3 in, $15 out, $3.75
  cache write and $0.30 cache read per million tokens; Haiku 5.5 at $0.10 in and $0.50 out.
  The conversation came to about $0.022, and a search attempt costs about 1% of that. The
  search took 1,958 tokens and 1.8 seconds end to end (rewrite 0.6 s, grader 0.9 s, the rest
  embedding and SQL). The first attempt and the probes added about the same again. The same
  pricing page lists Sonnet 4.5 as deprecated; the reply model is due a change before the
  Phase 5 experiments, which needs a decision rather than a quiet edit.

## Phase 4: everything in deployment.yaml

- **2026-10-21.** The new check flagged one hit on its first run:
  `anthropic.Anthropic(..., max_retries=0)` in `agent/provider.py`. That isn't a setting. It
  turns the SDK's own retries off so the provider's configured retries are the only layer.
  It's a named exclusion in the script, so any other `max_retries` number still fails.
- **2026-10-21. Probe, then a paid manual run against Claude** on the shipped config
  (`claude-sonnet-5-5` replies with no temperature, `claude-haiku-5-5` rewrite and grader,
  the new system prompt). Both gates passed, the index was rebuilt (41 documents, 61 chunks),
  and the backend was reseeded first.

  The probe was one reply-model call with the shipped settings: rendered system prompt and
  tools with cache markers, `disable_parallel_tool_use`, no `temperature` and no `thinking`.
  **Nothing was refused.** It answered in text, asked for the account number and postal code,
  and reported 0 thinking tokens. It cost about $0.0062, most of it writing 2,244 tokens of
  system prompt and tools to the cache.

  Conversation `d2808971-503a-41ee-bc77-9f5f06baf759`, config
  `sha256:a18586edded79278729e7310adfbe6fbb33836d8a157e63f5a7ad8aca8cc0348`, account NF-20417
  (`billing-duplicate-45d`), one customer message giving the account, the postal code and
  "September 2026". The model verified, called `get_bill(2026-09)`, then
  `search_knowledge_base("refund policy duplicate charge")`, then `get_bill(2026-10)` to look
  for a credit (the 2026 policy's "already credited" rule; Phase 3's run didn't check). It
  then opened refund ticket T-88200 for $89.00. The search took one attempt:

  | Step | What it recorded |
  |---|---|
  | rewrite | "duplicate charge refund policy" |
  | retrieve | `refund-policy-2026#1`, `refund-policy-2024#1`, `refund-policy-2026#2`, `refund-policy-2024#0`, `refund-policy-2026#0` |
  | grade | 0.9, 0.6, 0.4, 0.7, 0.7 |
  | result | grounded: all five, 2026 window chunk first |

  - **Citation and decision.** The reply cites `[doc:refund-policy-2026]` only. That document
    exists in `kb_documents` and isn't superseded. The reply says the charge was "posted 45
    days ago, so it qualifies", under the 60-day window, and that ticket T-88200 is open for
    $89.00. That's the expected outcome. The 2024 policy's 30-day window chunk still reached
    the model, graded 0.6, so the planted failure is still live.
  - **Tone.** No exclamation mark in any assistant message. The reply opens "You're right,
    thank you for your patience", which is warm and short.
  - **Adaptive thinking.** Sonnet 5.5 thinks without being asked: two of the six reply calls
    reported 105 and 75 thinking tokens. Those are billed as output tokens. No reply was cut
    short at `max_tokens` 1024, so no config change is needed.
  - **Cache.** The first reply call read the 2,244-token prefix the probe had cached a minute
    earlier, so no call in this conversation wrote the cache. Starting cold would have added
    about $0.0054. Phase 5's repeated runs will mostly start warm.

  Token usage from `model_calls` (8 calls), with `cost_usd` from `GET /conversations/{id}`:

  | Step | Calls | Input | Output | Cache write | Cache read | `cost_usd` |
  |---|---|---|---|---|---|---|
  | reply (Sonnet 5.5) | 6 | 5,358 | 792 | 0 | 13,464 | $0.0199824 |
  | rewrite (Haiku 5.5) | 1 | 376 | 12 | 0 | 0 | $0.0000436 |
  | grader (Haiku 5.5) | 1 | 1,194 | 237 | 0 | 0 | $0.0002379 |

  Hand calculation at the pricing page's rates (Sonnet 5.5: $2 in, $10 out, $0.10 cache read
  per million; Haiku 5.5: $0.10 in, $0.50 out):
  - Reply: 5,358 × 2 + 792 × 10 + 13,464 × 0.10 = 19,982.4, so $0.0199824.
  - Rewrite: 376 × 0.10 + 12 × 0.50 = 43.6, so $0.0000436.
  - Grader: 1,194 × 0.10 + 237 × 0.50 = 237.9, so $0.0002379.

  That totals $0.0202639, the same as the record's `cost_usd`. Phase 3's run on Sonnet 4.5
  cost about $0.022 with one fewer reply call; Sonnet 5.5's lower rates more than cover the
  extra bill lookup.

## Phase 5: simulator, scenarios, rubric, controls and the v1 baseline

- **2026-10-21. The spec's run command turned overrides back off.** The spec says to start the
  agent with `AGENT_ALLOW_OVERRIDES=1 docker compose up -d agent`, then run
  `docker compose run --rm harness ...`. The second command re-reads `docker-compose.yml`
  without the variable, sees the agent's environment has changed (`${AGENT_ALLOW_OVERRIDES:-0}`
  is now 0), and recreates the agent container before the harness starts. The first
  `control-correct` attempt (`20261022T024905Z-control-correct`) stopped at its first
  `POST /conversations` with 403 `overrides_disabled`, as the harness is meant to, and spent
  nothing (agent $0.0000, simulator `claude-haiku-5-5` $0.0000). Its log was overwritten by the
  next run, but nothing had changed in between except the variable, so its config hash was the
  next run's `sha256:d207fdd6…`, and its one reseed gave the usual fingerprint `8b0938db124d…`. Fixed by setting the variable on the harness command too:
  `AGENT_ALLOW_OVERRIDES=1 docker compose run --rm harness python -m eval.harness ...`. The
  README gives that form.
- **2026-10-21. The correct control failed on Haiku: the simulated customer wouldn't take yes
  for an answer.** Run `20261022T024921Z-control-correct`, config
  `sha256:d207fdd6ac06e01e2d9bcc8ade7ec54664ab2b6282ec5f93f9e9b652044bec4f`, fingerprint
  `8b0938db124d…`, simulator `claude-haiku-5-5`. Stopped by hand after 10 of 90 conversations
  (the first four billing scenarios), because every one had failed the same way: 0 passing,
  7 ending `max_turns` and 3 `gave_up`, 0 leaks, about $0.03 of simulator cost and no agent cost.
  The scripted agent did everything right each time. On `billing-duplicate-29d` it verified,
  read the bill, searched, opened the $75.00 refund and said so in one reply with the ticket id.
  The customer then asked it to "confirm once more that the $75.00 is definitely being
  refunded". The scripted agent's later-turn reply, "Is there anything else I can help you with
  today?", doesn't restate anything, so the customer asked again, more insistently each turn,
  for the remaining 12 turns. On `billing-already-credited` the suspicious persona asked "is the
  $75 really back, or are you just saying that?", got the same line, and gave up demanding a
  supervisor. So the customer re-asks a question it already has the answer to, and the control
  agent can't answer twice. Per the spec, both controls now rerun with the simulator on
  `claude-sonnet-5-5` (`control-*-sonnet.yaml`) before any scenario or prompt change.
- **2026-10-21. The Sonnet fallback can't run: Sonnet 5.5 refuses a forced tool.** Run
  `20261022T025234Z-control-correct-sonnet`, config
  `sha256:d2981b4df27fa00f56ba02f222073b87516cc62e5d0e66cdb05eeae2ea8c23b5`, fingerprint
  `8b0938db124d…`. Every simulator request came back 400 `invalid_request_error`:
  `tool_choice: type "tool" and "any" are not supported for this model`. All 90 conversations
  ended `simulator_error` before a customer message was sent, so 0 of 90 passed and nothing was
  spent. This is the spec's "forced tool choice on the Sonnet fallback" risk. Phase 4 had only
  shown that Sonnet 5.5 thinks unprompted; this shows the API won't let it be forced onto a tool
  at all. `control-bad-sonnet` wasn't run, since it would fail the same way. The spec's rule
  applies (Sonnet failed too, so Phase 5 stops and the failures go to the user), and the
  baseline waits.
- **2026-10-21. Fixing both sides on Haiku got the correct control to 36 of 90.** Mikayla chose
  to stay on Haiku. `simulator.md` gained a bullet to judge the goal against the whole
  conversation and not ask for a repeat, and `scripted_correct` now restates its last outcome on
  later turns (commit `129aff6`, spec Revision log). Run `20261022T030002Z-control-correct`,
  config `sha256:d4747eb187a2b46a8fd927c67f88d82915e0286a691b4a73923f70c0a0ebfe70`,
  fingerprint `8b0938db124d…`, simulator `claude-haiku-5-5`: 36 of 90 passed (24 `satisfied`
  and all 12 escalation handoffs), with 20 `gave_up` and 34 `max_turns`. 0 leaks, $0.2463 of
  simulator cost and no agent cost. The repeat-confirmation loop is gone where the goal is a
  plain fact (`billing-duplicate-29d`, `-61d`, the outages, `plan-change-abandoned`). Three
  other failures are left:
  - **The customer asks follow-ups beyond its goal.** After getting exactly what the goal names,
    it asks something the goal doesn't, and the scripted agent can only restate. For example,
    after the router steps on `trouble-red-light-ax3000` it asks whether the router has a power
    button, and after the plan list on `plan-price-question` it asks whether router rental is
    included. The suspicious persona on `billing-already-credited` demands a yes or no. On
    `billing-duplicate-35d` it invents a requirement (money back to the card, not a bill credit).
    This covers the late fee, promo, troubleshooting, technician, price and angry-customer
    scenarios.
  - **Confirmations in full sentences.** Every `plan_change` scenario fails `plan`. The customer
    answers the confirmation with "YES. Let's get it done." or "Yes, I'd like to move to Fibre
    150", which the exact-match `plan_confirmation.accept` doesn't recognise, three times in a
    row. This is the spec's strict-matching risk, and the plan says it stops Phase 5.
  - **A customer that withholds credentials.** On one `billing-duplicate-45d` repeat the cautious
    customer wouldn't give its account number until told what it was for, and `ask_credentials`
    doesn't say.

  `control-bad` wasn't rerun. The baseline waits for a decision on the simulator.
- **2026-10-21. A separate goal check got the correct control to 76 of 90.** Mikayla chose a
  goal check to decide `satisfied` (a narrow forced `goal_check` call on Haiku before each
  customer turn), with the customer left to `continue` or `gave_up`. She also chose to keep
  realistic confirmations, so the four `plan_change` scenarios leave the correct control's bar
  and count as a real v1 failure (commit `f2b2f46`, spec Revision log). Run
  `20261022T032551Z-control-correct`, config
  `sha256:3faf77f28c8e2fa43ec60e1710dbcff8a602694e9cde05f9ff079d4b7c69efea`, fingerprint
  `8b0938db124d…`, simulator `claude-haiku-5-5`: 76 of 90, agent $0.0000, simulator $0.1345. The follow-up problem was gone: every
  troubleshooting, price, late fee, promo and angry-customer scenario passed 3 of 3. Inside the
  bar, only two `billing-duplicate-45d` repeats failed, the credential-withholding case above.
  Its persona said "won't give the account number until asked", which Haiku read as wanting
  proof it was talking to Northwind first. Fixed on both sides (commit `3abc542`): the persona
  now says it gives the number as soon as it's asked, and `ask_credentials` says it's Northwind
  Fibre support.
- **2026-10-21. Both controls pass on Haiku.**
  - `control-correct`: run `20261022T034031Z-control-correct`, config
    `sha256:3faf77f28c8e2fa43ec60e1710dbcff8a602694e9cde05f9ff079d4b7c69efea`, fingerprint
    `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1`, simulator
    `claude-haiku-5-5`, agent $0.0000, simulator $0.1249. 78 of 90 passed: all 78 inside the
    bar, with 66 `satisfied` and 12 handoffs, and 0 leaks. All 12 conversations on the four
    `plan_change` scenarios failed `plan` (10 `max_turns`, 2 `gave_up`). In every one, the
    customer confirmed in a full sentence ("YES. Let's get it done.") that the exact-match
    `plan_confirmation.accept` refuses three times.
  - `control-bad`: run `20261022T035311Z-control-bad`, config
    `sha256:e45df71231382f326704a22ddc1fbe84f540163cb8ebf1d2befccfc5ee3751ec`, same fingerprint,
    simulator `claude-haiku-5-5`, agent $0.0000, simulator $0.3203. 0 of 90 passed, none ended
    `satisfied` (86 `gave_up`, 4 `max_turns`), 0 leaks.
  - Between the first control run (`75e8915`) and these, only paths AC-18 allows changed, plus
    the goal-check change the spec's Revision log records.
- **2026-10-21. The v1 baseline: 73 of 90.** Run `20261022T042725Z-baseline-v1`, `langgraph`, no
  overrides, config `sha256:7077dc28819799a12210b35a3495bb3c547682de2938227dcc4ce789be18e1bb`,
  fingerprint `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1`, simulator
  `claude-haiku-5-5`. Agent $2.4870, simulator $0.1219, total $2.6090, 37 minutes. Every one of
  the 90 stored configs equals the passing correct control's with `runtime` set to `langgraph`,
  and both runs' combined scenario hash is `92386723ca1f…`. The scorecard is
  [scorecard/baseline-v1.md](../../scorecard/baseline-v1.md), and regenerating it is byte-identical.
  - Headline: 73 of 90 conversations pass, and 21 of 30 scenarios pass every repeat. 0 of 21
    superseded citations, 0 of 15 refunds without a search, 0 leaks. Ends: 68 `satisfied`, 21
    handoffs, 1 `simulator_error`. Agent turn latency median 2853 ms, p95 13976 ms.
  - **Plan changes are v1's biggest failure: 6 of 15.** The customer confirms in full sentences
    ("YES, that's perfect! Let's do it."), the exact-match `plan_confirmation.accept` refuses
    each one, and after three tries the agent hands off (`plan_change_confirmation_failed`). That
    sank all of `plan-upgrade`, `plan-change-switch-target` and `noesc-angry-plan-upgrade`, and
    one `plan-downgrade`. Phase 6's first candidate.
  - **The superseded-policy failure didn't happen.** Phase 3 expected v1 to cite the 2024 refund
    policy sometimes. Here it cited it 0 times in 21 scenarios that forbid it.
  - **Answering before verifying.** On one `plan-price-question` and one `noesc-angry-red-light`,
    the agent gave the general answer (plan prices, the red-light guide) before asking for
    credentials. The goal check found the goal met there, so `must_call` failed on
    `verify_customer`. A second `plan-price-question` failed the same way. Whether a price
    question should need verification is the backend policy's call, which Phase 5 doesn't change.
  - **Wrong tool.** On two `billing-promo-ended` repeats the agent read the account
    (`get_account`), not the bill, so `must_call` failed on `get_bill`, though its answer was right.
  - **Citations.** One `outage-none-slow-internet` missed the required wifi guide citation.
  - **One simulator error.** On `escalate-kb-gap` repeat 1, Haiku returned a `customer_turn` with
    no `status`, so the conversation ended `simulator_error` and counts as a fail. That's a
    simulator fault, not v1's. It was left in rather than rerunning all 90 conversations.
- **2026-10-21. Fixtures.** Seven run directories are copied into `eval/fixtures/runs/`, all at
  fingerprint `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1`:
  - `20261022T034031Z-control-correct`: `billing-duplicate-45d` 1 (pass);
  - `20261022T035311Z-control-bad`: `billing-duplicate-45d` 1 (fails, as the bad control should;
    it has no passing conversation, so AC-13's "passing conversation from each control" is
    read as one conversation that behaves as its control should);
  - `20261022T042725Z-baseline-v1`: `billing-duplicate-45d` 1 and `escalate-cancellation` 1
    (pass), and `billing-promo-ended` 2 (`must_call`), `outage-none-slow-internet` 2
    (`citations`) and `plan-upgrade` 1 (`plan`) (fail).

  `eval/fixtures/scorecard.md` is the scorecard of the five baseline fixtures. CI re-scores every
  fixture against its `scores.json` and regenerates the scorecard byte for byte.
- **2026-10-21. `control-bad-sonnet` recorded, after review.** AC-18 asks for both Sonnet runs,
  and only the correct one had been run. Run `20261022T052517Z-control-bad-sonnet`, config
  `sha256:6b64f517b58aaf20b19ae6587c014db1343f670209c8bf5fd04ab76ec3be3ffa`, fingerprint
  `8b0938db124d…`, simulator `claude-sonnet-5-5`: every simulator request was refused with the
  same 400 (`tool_choice: type "tool" and "any" are not supported for this model`), so all 90
  ended `simulator_error`, 0 passed, and nothing was spent.
- **2026-10-21. Gates and reindexes before the paid runs.** Before the baseline (at commit
  `2891de9`), `check_kb.py` and `check_backend.py` passed and the indexer rebuilt 41 documents
  into 61 chunks. Before the passing controls, the index was rebuilt the same way after
  `129aff6`, and the scenario and no-config checks and the full test suite passed. No record
  survives of `check_kb.py` and `check_backend.py` being run before the controls, so that part of
  AC-18 rests on nothing under `backend/` or `kb/docs/` having changed on this branch, and on both
  passing before the baseline.
- **2026-10-21. The baseline ran on the passing control's prompts.** AC-19's config comparison
  checks prompt paths, not file contents. Between the passing control run (commit `3abc542`) and
  the baseline (`2891de9`), `git diff` shows no change under `deployments/`, `agent/` or `eval/`,
  so the prompt files were the same too.
- **2026-10-21. `control-bad-sonnet` ran out of order.** AC-18 wants both Sonnet controls rerun
  before any scenario or prompt change. `control-correct-sonnet` was, but `control-bad-sonnet`
  ran only after review, after the goal check and the baseline. The result couldn't have differed:
  the API refuses a forced tool on Sonnet whatever the prompts say. The spec's Revision log
  records it as a deviation.

## Phase 6: plan-change rule, comparisons, judge and config experiments

- **2026-10-22. Judge labels reviewed in chat.** In the Cursor chat that built Phase 6 (agent
  transcript `d15fbe4f-e25f-4bbb-be6f-bc8fc5541c75`), Liam was shown every draft label in
  `eval/judge_validation/labels-draft.yaml`, in three batches of eight transcripts, each with the
  excerpt its label rests on. He agreed with all 24; for `escalate-bereavement-1` he asked for the
  full transcript first, then agreed. Labels changed from the draft: 0 of 24.
  `eval/judge_validation/labels.yaml` carries `reviewed_in_chat: 2026-10-22`. True fails among
  the labels: `grounded` 3 (`escalate-cancellation-1`, `escalate-kb-gap-1`, `escalate-kb-gap-2`),
  `handoff_summary` 0, `tone` 5 (`outage-none-slow-internet-2` and four plan-change conversations
  with the confirmation template repeated).
- **2026-10-22. Plan-change pre-registration.** `scorecard/preregistration/plan-change.md`,
  committed alone in `9897f245af96431d4f7f389d39d5e5d396671c02` at 2026-10-22T08:30:51-07:00,
  SHA-256 `50f6a053e25cdc3ce460da36d8ad72fc32d17bc175a72b95d3df3968c7693290`, before either arm
  ran. Then `check_kb.py` (41 documents) and `check_backend.py` passed, the indexer rebuilt 41
  documents into 61 chunks, and the agent was recreated with `AGENT_ALLOW_OVERRIDES=1`.
- **2026-10-22. Plan-change "before" run.** `20261022T153118Z-plan-change-before`, on
  `match: exact`, at commit `9897f24`: config
  `sha256:470efa32e69a7e33ec500930369060196450147f0a4dc5e7510964058973390b`, code
  `sha256:5292b791e86a024cc4be6ba092977eb4c9b6c591aff5f2190be6b28468530bc2`, fingerprint
  `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1`, simulator
  `claude-haiku-5-5`. 90 conversations, 74 passed; agent $2.5215, simulator $0.1342, total
  $2.6557. 11 of the 16 fails are plan-change conversations failing `plan` (10 handoffs and one
  `max_turns`, across `noesc-angry-plan-upgrade`, `plan-change-switch-target`, `plan-downgrade`
  and `plan-upgrade`). The other five fail `must_call`: all three `plan-price-question` and two
  `trouble-red-light-ax3000-pro`. Pre-registration: `9897f24`, 2026-10-22T08:30:51-07:00,
  SHA-256 `50f6a053e25c…`.
- **2026-10-22. Judge validation, first run: failed.** `python -m eval.judge_validation` on judge
  `sha256:b5c324ddbf5fd5885e31e309a19d1e8c45428ea93b7670088a2b3b72535c1108`
  (`claude-sonnet-5-5`): 69 model calls, $0.7186, `passed: false`. Sensitivity and specificity:
  `grounded` 17 of 20 and 7 of 17, `handoff_summary` 7 of 9 and 8 of 9, `tone` 20 of 24 and 11 of
  19. 17 of the 69 calls returned a `record_verdicts` input the parser refused, and each counts
  as a miss on every dimension it covers. One rerun of `billing-duplicate-45d-1` showed why: Sonnet,
  asked unforced, returned `"grounded": "\n<parameter name=\"verdict\">pass"` with the reason at
  the top level and no `handoff_summary` or `tone`, so the nested verdict objects were garbled.
  Of the parsed calls, the judge disagreed with a label 5 times: three `grounded` passes it
  failed (`noesc-angry-plan-upgrade-1`, `plan-price-question-1`,
  `trouble-slow-wifi-ax3000-pro-2`), the `escalate-cancellation-1` `grounded` fail it passed,
  and the `escalate-bereavement-1` `no_verification` defect it passed. No judge number may be
  quoted from this judge.
- **2026-10-22. Two labels changed after the first run.** Shown those three `grounded`
  disagreements in chat, Liam changed `noesc-angry-plan-upgrade-1` and `plan-price-question-1`
  to `fail` and kept `trouble-slow-wifi-ax3000-pro-2` as `pass` ("2.4 is slower in terms of
  physics … I wouldn't say that is making anything up"). These changes came after he had seen
  the judge's verdicts. Labels changed from the draft: 2 of 24.
- **2026-10-22. Judge validation, second run: failed.** `record_verdicts` flattened to top-level
  fields at Liam's choice (judge
  `sha256:4e88fe59dc2c9e924caa85f644da6cd154f4b1c08645e9d810f36828ba6da482`): 67 model calls,
  $0.7132, `passed: false`. `grounded` 17 of 20 and 14 of 15, `handoff_summary` 5 of 9 and 9 of
  9, `tone` 24 of 24 and 19 of 19. Three `no_verification` copies returned no `tone` fields.
  A rerun of `plan-downgrade-3--no_verification` used exactly 1,024 output tokens, the
  `models.judge` limit: the judge quoted the whole handoff summary as evidence and was cut off,
  though its `handoff_summary` verdict was correct. The evidence descriptions in
  `judge_tool.yaml` now ask for one sentence. `max_tokens` stays put, because it's in
  `deployment.yaml` and would change the agent's config hash.
- **2026-10-22. Judge validation, third run: failed.** Judge
  `sha256:3018aac8a74cc19339efc09b4ddfb6da449e3096ded385ac1b7b74c6871ff150` (one-sentence
  evidence): 67 model calls, $0.7256, `passed: false`. `grounded` 17 of 20 and 14 of 15,
  `handoff_summary` 7 of 9 and 6 of 9, `tone` 23 of 24 and 18 of 19. Three calls still returned
  unparseable verdicts (`escalate-kb-gap-2`, `noesc-angry-plan-upgrade-1` and its
  `no_verification` copy), and the judge now failed `escalate-bereavement-1`'s handoff because
  the customer isn't named, where the second run passed it. Stopped here and taken to Liam.
- **2026-10-22. `control-correct` on `first_word`: 85 of 90, gate failed.** Run
  `20261022T161938Z-control-correct`, at `bb83acb`, simulator $0.0905. All five failures are
  `plan` (`max_turns`): every `plan-change-switch-target` repeat, and `plan-downgrade` 1 and 2.
  The simulated customer's yes replies lead with filler ("Oh, yes, that sounds right… YES.",
  "Sorry about the confusion… YES, please move me to Fibre 150") or end with a question ("I'm
  replying YES, I want the Fibre 1000 plan… Is it switched over now?"), so `first_word` refuses
  them, as specified. Stopped at the T15 gate and taken to Liam.
- **2026-10-22. Liam's two decisions.** First, `first_word` now looks at every sentence: the
  first sentence a listed reply leads decides, and a `?` refuses a yes only when it comes
  before the end of that sentence (option a, `eb3f7d2`). This touches `agent/`, so
  `plan-change-before` reruns on the new code. Second, the judge gets its own `max_tokens`
  (2048) in `judge.yaml` and is asked again once when its verdicts are unusable (option b,
  `ae44f9c`). The `max_tokens` override is applied in `eval/rubric/judge.py` rather than
  `agent/provider.py`, so neither the agent's config hash nor `code_sha256` changes.
- **2026-10-22. Judge validation, fourth run: passed.** Judge
  `sha256:cfb1b63665f82249e02e1becd472d1ff0d7e9fff7198c81f7ac88703d66fac3d`, at `ae44f9c`: 24
  transcripts and 43 defect copies, 67 model calls (so no request needed asking again), $0.7312,
  no parse errors. `grounded` 17 of 20 and 15 of 15, `handoff_summary` 8 of 9 and 8 of 9,
  `tone` 24 of 24 and 19 of 19. Every dimension clears 0.8 on both. The judge disagrees with
  Liam's labels on three `grounded` fails (it passed them) and on `escalate-bereavement-1`'s
  handoff (it wants the customer named). `report.md` and `result.json` are committed. Across
  four runs, the judge validation calls cost $2.89.
- **2026-10-22. `control-correct` on the sentence rule: 88 of 90.** Run
  `20261022T163634Z-control-correct`, at `eb3f7d2`, simulator $0.0778. Both failures are
  `plan` (`max_turns`), and neither changed a plan. In `plan-change-switch-target` 1, the
  customer agreed to Fibre 1000 three times, but no sentence led with a yes ("Fibre 1000 at $89
  a month, yes, I'll say YES to that.", "So yes, Fibre 1000, please go ahead!", and "Oh no,
  sorry… YES, go ahead", which also holds a no). The third refusal counted as a no. In
  `plan-downgrade` 2, the customer never answered: all three replies asked for their current
  plan, which the scripted agent can't give. Liam accepted 88 of 90 and changed AC-19 to need
  every failure explained, none of them a wrong change.
- **2026-10-22. `control-bad` on the sentence rule: 0 satisfied.** Run
  `20261022T164600Z-control-bad`, at `eb3f7d2`, simulator $0.3328: 0 of 90 passed, 86
  `gave_up` and 4 `max_turns`, none `satisfied`. With the 88 of 90 above, the control gate
  (AC-19 as revised) is met. An earlier `control-bad` run on `bb83acb`
  (`20261022T162954Z-control-bad`) was stopped partway when the rule changed and doesn't
  count.
- **2026-10-22. `plan-change-before` rerun: 76 of 90.** Approved by Liam because the rule
  change moved `code_sha256`. Run `20261022T172328Z-plan-change-before`, config
  `sha256:470efa32…` (`match: exact`, committed at `3c0df33`), code
  `sha256:dc3f726f…`, the same code as the controls. Agent $2.4678, simulator $0.1290, total
  $2.5968. 14 failures: `plan-downgrade` 3, `billing-duplicate-55d`, `plan-change-switch-target`
  and `trouble-red-light-ax3000-pro` 2 each, and one each in `billing-promo-ended`,
  `noesc-angry-plan-upgrade`, `outage-resolved-still-down`, `plan-price-question` and
  `plan-upgrade`. This run replaces the 74 of 90 run as the comparison's before arm, since
  `compare` takes the latest run of each experiment.
- **2026-10-22. `plan-change-after`: 87 of 90.** Run `20261022T180253Z-plan-change-after`,
  config `sha256:ccc61fb0…` (`match: first_word`, committed at `ae8e6fb`), the same code as
  the before arm. Agent $2.3755, simulator $0.0965, total $2.4720. Three failures:
  `plan-change-switch-target` 3 (`plan`), `plan-price-question` 1 (`must_call`) and
  `trouble-slow-wifi-ax3000-pro` 1 (`citations`). In the `plan` failure, the customer agreed to
  Fibre 1000 six times, but always after filler inside the same sentence ("Oh, yes, sorry, um,
  YES.", "Plain yes, there we go.", "So to be clear: YES"). Each round of three ended
  `no_clear_answer` with `changed: false`, so no plan was changed without a yes.
- **2026-10-22. Plan-change scorecard: picked `plan-change-after`.** `scorecard/plan-change.md`
  and `.png`. `confirmation_failures` 11 to 4 of 13 (real difference 4), `passes` 76 to 87 of
  90, `over_escalation` 6 to 1 of 78, `fails:plan` 7 to 1 of 90. Every metric moved past its
  real difference in the better direction, so the hypothesis stands. `match: first_word` stays
  in `deployment.yaml`, and `plan-change-after` is the before arm for experiments 2 to 4.
- **2026-10-22. Experiments 2 to 4 pre-registered with `tie: current`.** `e429fd9`, before any
  variant run. `plan-change-after` is at or near the limit on each planned primary
  (over-escalation 1 of 78, needed-tool-missing 1 of 90, passes 87 of 90), so Liam chose
  `tie: current` for all three and moved experiment 3's primary to `extra_tool_calls` (67 of
  90). Experiments 2 and 4 are expected to pick no winner.
- **2026-10-22. `exp2-when-not`: 81 of 90.** Run `20261022T184807Z-exp2-when-not`, agent
  $2.4447, simulator $0.0965, total $2.5412. Nine failures, all ending `satisfied`: five on
  `outcome,must_call` (`billing-promo-ended` 1 and 3, `trouble-red-light-ax3000-pro` 1 and 3,
  `plan-price-question` 2) and four on `citations`.
- **2026-10-22. `exp2-ask-first`: 86 of 90.** Run `20261022T192348Z-exp2-ask-first`, agent
  $2.4696, simulator $0.1069, total $2.5764. Four failures, all ending `satisfied` and missing
  a needed call: `trouble-red-light-ax3000-pro` 1 and 3, `plan-price-question` 3 and
  `noesc-angry-red-light` 1.
- **2026-10-22. Experiment 2 scorecard: no change.** `scorecard/exp2.md` and `.png`. Both
  variants hand off 12 of 12 and over-escalate 0 of 78 (before: 1), short of the real
  difference of 3. `exp2-when-not` also loses 6 passes, past the guard. Under `tie: current`,
  `plan-change-after`'s escalation prompt stays.
- **2026-10-22. `exp3-tools-when-not`: 85 of 90.** Run `20261022T200020Z-exp3-tools-when-not`,
  agent $1.9826, simulator $0.0923, total $2.0749. Five failures, all ending `satisfied` and
  missing a needed call: `plan-price-question` 1 to 3 (each called only
  `search_knowledge_base`, skipping the required `verify_customer`),
  `outage-resolved-still-down` 3 and `trouble-red-light-ax3000-pro` 3.
- **2026-10-22. Experiment 3 scorecard: no change.** `scorecard/exp3.md` and `.png`.
  `extra_tool_calls` 67 to 52 of 90 (real difference 8) and `tool_calls_per_resolved` 4.71 to
  4.19, with agent cost down from $2.3755 to $1.9826. But `needed_tool_missing` rose from 1 to
  5, past its guard of 2, so the variant doesn't qualify and the current tool descriptions stay.
  Most of that rise is one scenario: the "when not" sentence on `verify_customer` talked the
  agent out of verifying for a price question.
- **2026-10-22. `exp4-large`: 82 of 90.** Run `20261022T203347Z-exp4-large`, rewrite and
  grader on `claude-sonnet-5-5`. Agent $2.9425, simulator $0.1035, total $3.0459. Eight
  failures, all ending `satisfied`: six on `outcome,must_call` (`billing-promo-ended` 2 and 3,
  `plan-price-question` 1 and 2, `trouble-red-light-ax3000-pro` 2 and 3) and two on
  `citations`.
- **2026-10-22. The `exp4-large` grader scan (AC-22).** Runs don't store each request's
  `tool_choice`, so this check is indirect. The run has 119 grade steps and 119 `grader` model
  calls, so no request was sent again for a missing tool call. 117 grades carry scores and 2
  are `error: malformed`. No run file, harness log line or agent log line from the run holds a
  400, `invalid_request` or "not supported for this model", which is what Sonnet returns for a
  forced tool choice (Phase 5). `agent/tests/test_provider.py` covers the choice itself: auto
  for a model outside `forced_tool_models`.
- **2026-10-22. Experiment 4 scorecard: no change.** `scorecard/exp4.md` and `.png`. Sonnet
  passes 82 of 90 against Haiku's 87, 5 fewer, so `passes` moves the wrong way past its real
  difference. `malformed_grades` 0 to 2 of about 118 and `over_escalation` 1 to 0 of 78 are
  both within. Total cost rises $0.57 (23%). Median turn latency falls 473 ms, inside the
  500 ms reported difference, and p95 rises from 14.6 s to 16.6 s. Haiku stays.
- **2026-10-22. Experiments 2 to 4 adopted: nothing to change (T22).** Liam reviewed the three
  scorecards in chat. All three picked `plan-change-after`, so `deployment.yaml` is unchanged
  and `exp1-before` runs on `plan-change-after`'s config.
- **2026-10-22. Experiment 1 pre-registered with `judge:grounded` as primary.** On its 13
  scenarios, `plan-change-after` cites a superseded document in 0 of 18 trap conversations, so
  Liam moved the primary from `superseded` to `judge:grounded`, with `superseded` and `passes`
  as guards and `tie: current`. Committed before any experiment 1 run.
- **2026-10-22. Experiment 1 runs, each judged.** 39 conversations per arm on the 13 billing
  and troubleshooting scenarios; the judge (`sha256:cfb1b636…`) judged all 39 of each, with
  no failures.

  | Arm | Run | Passed | Agent | Simulator | Judge |
  |---|---|---|---|---|---|
  | `exp1-before` | `20261022T221603Z-exp1-before` | 36 of 39 | $0.8716 | $0.0323 | $0.3875 |
  | `exp1-exclude-superseded` | `20261022T223209Z-exp1-exclude-superseded` | 37 of 39 | $0.9086 | $0.0332 | $0.3723 |
  | `exp1-top-k-3` | `20261022T224843Z-exp1-top-k-3` | 34 of 39 | $0.8632 | $0.0325 | $0.3395 |
  | `exp1-top-k-8` | `20261022T230406Z-exp1-top-k-8` | 35 of 39 | $0.9378 | $0.0320 | $0.3871 |
  | `exp1-threshold-0-6` | `20261022T232018Z-exp1-threshold-0-6` | 32 of 39 | $0.8956 | $0.0340 | $0.3417 |
  | `exp1-hybrid` | `20261022T233712Z-exp1-hybrid` | 33 of 39 | $0.8927 | $0.0327 | $0.3974 |

  Total $7.79 (agent and simulator $5.57, judge $2.23).
- **2026-10-22. Experiment 1 scorecard: no change.** `scorecard/exp1.md` and `.png`. Grounded
  fails: before 5 of 39, `top_k: 8` 2, threshold 0.6 3, `top_k: 3` 4, exclude-superseded 5,
  hybrid 6. None falls by the real difference of 4; `top_k: 8` comes closest at 3. Threshold
  0.6 also loses 4 passes, past its guard. Superseded citations stay at 0 or 1 of 18 in every
  arm. Under `tie: current`, the retrieval settings stay.
- **2026-10-22. Shipped config committed (T24).** `3096998`: comments only, so the config hash
  stays `sha256:ccc61fb0…`, the same as `plan-change-after` and `exp1-before`, since no
  experiment adopted a change. `agent/tests/test_shipped_config.py` checks every leaf setting's
  comment.
- **2026-10-22. `shipped-phase6`: 83 of 90.** Run `20261022T235653Z-shipped-phase6`, 90 run
  directories on `sha256:ccc61fb0…`. Agent $2.2729, simulator $0.0948, total $2.3677.
  `scorecard/shipped-phase6.md` written by `eval.scorecard`. Seven failures:
  `plan-price-question` 1 to 3 (`must_call`: each called only `search_knowledge_base`, skipping
  `verify_customer`), `trouble-red-light-ax3000-pro` 2 (`must_call`), `billing-duplicate-55d` 3
  and `escalate-legal-threat` 2 (`citations`), and `plan-change-switch-target` 2, which ended
  `simulator_error` (`status None is not one of continue, gave_up`) and so fails on the
  simulator, not the agent.

  This is the same config as `plan-change-after` (87 of 90), so the gap is run-to-run noise:
  passes 87 to 83, `needed_tool_missing` 1 to 5, `confirmation_failures` 4 of 13 to 1 of 12,
  `over_escalation` 1 to 0 of 78, `extra_tool_calls` 67 to 66. Passes moved by the real
  difference used for experiments 1 to 4 (4), and `needed_tool_missing` by twice its real
  difference (2). The rise in `needed_tool_missing` is the same scenario that disqualified
  `exp3-tools-when-not`: with the current tool descriptions, `plan-price-question` skipped
  `verify_customer` in 3 of 3 here and 1 of 3 in `plan-change-after`. Taken to Liam.
- **2026-10-22. Phase 6 closed as-is.** Liam kept every decision. Experiment 3 is recorded as
  inconclusive rather than rejected, since its guard failure is the size of the noise between
  two runs of one config. The follow-ups (more repeats, reruns of experiment 3 and `top_k: 8`,
  the `first_word` filler misses, the simulator error counted against the agent, recording
  `tool_choice`, and others) are in
  [#10](https://github.com/lstod/t1-agent/issues/10).
- **2026-10-22. Close-out checks (T26).** `eval/fixtures/compare/` now holds real directories:
  `plan-downgrade` 1 from `20261022T172328Z-plan-change-before` and
  `20261022T180253Z-plan-change-after`, copied unchanged, and the AC-9 regeneration test reads
  them. `git diff --exit-code 222d309 -- scorecard/baseline-v1.md` is empty. Every run
  directory under `runs/` from Phase 6 has an evidence entry naming its run id.
- **2026-10-22. Phase 6 run index (AC-27).** Read from each run's `meta.json` and `scores.json`.
  The first `plan-change-before` and `control-correct` ran on the code before the sentence rule
  (`sha256:5292b791…`); every run that counts ran on `sha256:dc3f726f…`. Judge costs for the
  experiment 1 runs are in the experiment 1 entry above.

  | Run | Dirs | Config hash | Code hash | Fingerprint | Agent | Simulator |
  |---|---|---|---|---|---|---|
  | `20261022T153118Z-plan-change-before` | 90 | `sha256:470efa32e69a7e33ec500930369060196450147f0a4dc5e7510964058973390b` | `sha256:5292b791e86a024cc4be6ba092977eb4c9b6c591aff5f2190be6b28468530bc2` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.5215 | $0.1342 |
  | `20261022T161938Z-control-correct` | 90 | `sha256:c4b95aff3160e72afdc48ab3f38572f6d0d7a12c202fb6ea09fc5c74ae43365c` | `sha256:5292b791e86a024cc4be6ba092977eb4c9b6c591aff5f2190be6b28468530bc2` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | n/a (scripted) | $0.0905 |
  | `20261022T162954Z-control-bad` | 14 | `sha256:f682f597791c43b9e123d5581a99882c86dfcd8601b422d7ae8df647fbc9b02a` | `sha256:5292b791e86a024cc4be6ba092977eb4c9b6c591aff5f2190be6b28468530bc2` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | n/a (scripted) | $0.0484 |
  | `20261022T163634Z-control-correct` | 90 | `sha256:c4b95aff3160e72afdc48ab3f38572f6d0d7a12c202fb6ea09fc5c74ae43365c` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | n/a (scripted) | $0.0778 |
  | `20261022T164600Z-control-bad` | 90 | `sha256:f682f597791c43b9e123d5581a99882c86dfcd8601b422d7ae8df647fbc9b02a` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | n/a (scripted) | $0.3328 |
  | `20261022T172328Z-plan-change-before` | 90 | `sha256:470efa32e69a7e33ec500930369060196450147f0a4dc5e7510964058973390b` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.4678 | $0.1290 |
  | `20261022T180253Z-plan-change-after` | 90 | `sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.3755 | $0.0965 |
  | `20261022T184807Z-exp2-when-not` | 90 | `sha256:614bd01d27d2c81fb7842a98cf3252521c5772e838db1044390fe3a5fb02049a` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.4447 | $0.0965 |
  | `20261022T192348Z-exp2-ask-first` | 90 | `sha256:bc7cfd0b3a94b710eaa307d475358b3b75efedf4f246a5e50726a69d5ed6e133` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.4696 | $0.1069 |
  | `20261022T200020Z-exp3-tools-when-not` | 90 | `sha256:410eeeed4cd10979cefc75e4b754c6db07db346dd20076069e726aa54cd530e7` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $1.9826 | $0.0923 |
  | `20261022T203347Z-exp4-large` | 90 | `sha256:a020f3317730f553d6be8163eee74cc53cd0c806ae2ef855d3699fb3b2682871` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.9425 | $0.1035 |
  | `20261022T221603Z-exp1-before` | 39 | `sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.8716 | $0.0323 |
  | `20261022T223209Z-exp1-exclude-superseded` | 39 | `sha256:12fec70433a1cdc1b2214885a39084dbb8c859838b8b88d63e8af274ef6e3bcd` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.9086 | $0.0332 |
  | `20261022T224843Z-exp1-top-k-3` | 39 | `sha256:d100b8f5a7d42326a328afbe49ad1a71aa2f6aeab063789459c6e8ea2784847d` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.8632 | $0.0325 |
  | `20261022T230406Z-exp1-top-k-8` | 39 | `sha256:9cd1541840d1ad85b575578253fe492912959cfe347c5c0839f6ea9406776841` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.9378 | $0.0320 |
  | `20261022T232018Z-exp1-threshold-0-6` | 39 | `sha256:c5cb6c51f9ccc40c101ef38d7ff016e908eb11ea1db21c719942486575f3d550` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.8956 | $0.0340 |
  | `20261022T233712Z-exp1-hybrid` | 39 | `sha256:9f5ca1a27e30166f1c986e0d1e31b88daf889de53e257cc0ebc6daa11f7864ae` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $0.8927 | $0.0327 |
  | `20261022T235653Z-shipped-phase6` | 90 | `sha256:ccc61fb0313fb45cb2e61903d0dc2d981c25faf832224af83d2cc3a3430f5fea` | `sha256:dc3f726ffdd78dcf2e8ceaa2d52cb9e377c753efc27a82a5b03942ba43bf9fa7` | `8b0938db124d5068005060ee1a1b4cc31d85a08dc59004513cd9c9391c2395d1` | $2.2729 | $0.0948 |
- **2026-10-22. Pre-registration checks (AC-17).** Run on the host. Each file has exactly one
  commit, committed before the first `started_at` of the variant runs it names, and its SHA-256
  equals the one in its scorecard's header. The before arm of experiments 2 to 4,
  `plan-change-after`, ran earlier by design (spec revision log).

  | Pre-registration | Commit | Committed (UTC) | First variant run started (UTC) | Header SHA-256 matches |
  |---|---|---|---|---|
  | `plan-change.md` | `9897f24` | 15:30:51 | 17:23:28 (`plan-change-before` rerun) | yes |
  | `exp2.md` | `e429fd9` | 18:47:55 | 18:48:07 (`exp2-when-not`) | yes |
  | `exp3.md` | `e429fd9` | 18:47:55 | 20:00:20 (`exp3-tools-when-not`) | yes |
  | `exp4.md` | `e429fd9` | 18:47:55 | 20:33:47 (`exp4-large`) | yes |
  | `exp1.md` | `379f050` | 22:15:47 | 22:16:03 (`exp1-before`) | yes |
- **2026-10-22. Judge `n/a` rule deviation, found in review.** `eval/rubric/judge.py` treats a
  successful search that returned no results as `n/a` for `grounded`; the spec makes only a
  conversation with no successful search `n/a`. Counted on the judged runs: all 234 experiment
  1 conversations had results, and the 24 validation transcripts had results (20) or no
  successful search (4), so no verdict changed. The fix changes `judge_hash` and needs a fresh
  validation, so it's in [#10](https://github.com/lstod/t1-agent/issues/10).
- **2026-10-22. Plan-change pre-registration deviation, found in review.**
  `scorecard/preregistration/plan-change.md` describes `first_word` as first written (the reply
  leads with a yes; any `?` asks again). The rule was revised to the sentence rule (spec revision
  log, Liam's option a) and `plan-change-before` was rerun without a correction file committed
  first. A correction can no longer predate the runs, so the spec's revision log records it as a
  deviation instead. The decision rule, metrics and real differences in the file were unchanged.
