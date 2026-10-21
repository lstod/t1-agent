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
