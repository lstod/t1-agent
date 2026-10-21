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
- **Pending.** The paid manual run against Claude (yes path, no path, and a restart between
  question and yes) hasn't happened yet. It needs `ANTHROPIC_API_KEY` in `.env`.
