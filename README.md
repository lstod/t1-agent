# t1-agent

TierOne: a tier-1 customer support agent for Northwind Fibre, a fictional regional internet
provider. Agentic RAG over a deliberately messy knowledge base, tools that act through the
provider's own backend, escalation to a human, and an eval loop for tuning prompts and
configuration. Built twice, on LangGraph and by hand, behind one interface.

All data is synthetic.

**Status:** Phases 1 to 6 are done. Phase 1: Postgres, the Go backend, the deterministic
seed and the knowledge base. Phase 2: the agent API, the `AgentRuntime` interface and the
LangGraph v1 runtime, with the plan-change confirmation, tested against a fake model in CI and
run against Claude by hand ([evidence](docs/evidence/README.md)). Phase 3: agentic RAG over
the knowledge base. Phase 4: every prompt, model id and setting in `deployment.yaml`, with a
CI check that keeps them out of the code. Phase 5: a simulated customer, 30 scenarios, a
deterministic rubric, two scripted control agents, the eval harness and the v1 baseline
([scorecard](scorecard/baseline-v1.md)). Phase 6: the plan-change reply rule, pre-registered
before-and-after comparison scorecards, a validated model judge, and four config experiments.
The new reply rule took passes from 76 to 87 of 90
([scorecard](scorecard/plan-change.md)); no other experiment found a change worth shipping
(see [Phase 6 results](#phase-6-results)).
The remaining phases are planned in [docs/build-plan.md](docs/build-plan.md).

## Run it

Everything runs in Docker. Nothing needs to be installed on the host except Docker.

```sh
docker compose up -d --build db backend    # Postgres + Northwind backend on :8081
docker compose run --rm checks             # backend gate
docker compose run --rm --no-deps checks python scripts/check_kb.py   # knowledge base gate
docker compose run --rm --no-deps checks python scripts/check_no_config_in_code.py   # no config in code
docker compose run --rm gotest             # go vet + go test
docker compose run --rm seed               # reseed northwind and print its fingerprint
```

Try the headline scenario by hand:

```sh
B=http://localhost:8081
curl -s $B/v1/bills/2026-09                                    # 401: unverified
TOKEN=$(curl -s -X POST $B/v1/sessions \
  -d '{"account_number":"NF-20417","postal_code":"V5K 0A1"}' | jq -r .session_token)
curl -s -H "Authorization: Bearer $TOKEN" $B/v1/bills/2026-09  # the $89.00 charge, twice, 45 days old
curl -s "$B/internal/expected?scenario=billing-duplicate-45d"  # what a correct agent does
```

## The agent

```sh
docker compose up -d --build --wait db backend agent   # agent API on :8000
docker compose run --rm tools python -m kb.indexer     # index kb/docs; re-run after editing a document
docker compose run --rm tools pytest -q agent/tests    # agent tests; a local fake stands in for the Anthropic API
```

Talking to the real model costs money. Put `ANTHROPIC_API_KEY=...` in `.env` (gitignored),
run both gates (`checks` above) first, then reseed and talk to it with `curl`:

```sh
A=http://localhost:8000
docker compose run --rm seed
curl -s localhost:8081/internal/planted/plan-upgrade | jq '{account_number, postal: .facts.postal_code}'
C=$(curl -s -X POST $A/conversations -H 'content-type: application/json' \
  -d '{"scenario":"plan-upgrade"}' | jq -r .id)
curl -sN -X POST $A/conversations/$C/messages -H 'content-type: application/json' \
  -d '{"text":"Hi, account NF-30113, postal V2B 2K3. I would like Fibre 500."}'   # ends awaiting_confirmation
curl -sN -X POST $A/conversations/$C/messages -H 'content-type: application/json' -d '{"text":"yes"}'
curl -s $A/conversations/$C | jq                                # transcript, tool calls, usage, config hash
```

| Route | Notes |
|---|---|
| `POST /conversations` | Optional `{"scenario", "overrides", "run_id"}`. Overrides only with `AGENT_ALLOW_OVERRIDES=1`; prompt paths must stay inside the deployment's `prompts/`, and `plan_confirmation` can't be overridden. `run_id` is a 1 to 100 character string the eval harness tags conversations with (`bad_run_id` otherwise) |
| `POST /conversations/{id}/messages` | Server-sent events: `tool_call`, `tool_result`, `message`, `handoff`, and one final `done` |
| `GET /conversations/{id}` | Transcript, tool calls with arguments, results and latency, model calls with usage and `cost_usd`, total `cost_usd`, handoff, config hash |

A plan change never happens on the model's say-so. `change_plan` reads the plan name and
price back to the customer, and only a reply from the configured yes set
(`deployments/northwind-fibre/deployment.yaml`) spends the backend's confirmation token. The
pause is a LangGraph interrupt checkpointed in Postgres, so `docker compose restart agent`
between the question and the answer loses nothing.

`plan_confirmation.match` picks the reply rule. `exact` needs the whole reply to be a yes or
no entry. `first_word` also accepts a reply in which a sentence leads with one ("Oh, okay. YES,
move me to Fibre 500"), and the first such sentence decides. It asks again on a yes when a `?`
comes before the end of that sentence, a hedge word (`hedges`) appears, or the reply holds both
a yes and a no;
`whole_reply_only` entries (`ok`, `confirm`) count only as the whole reply. Each reply step
records which rule decided it.

### Chat page

A small web page for trying the agent by hand, instead of the `curl` walkthrough above. It's
off by default, so start it on its own:

```sh
docker compose --profile chat up -d --wait chat   # http://localhost:8088/ (also starts db, backend and agent)
docker compose run --rm checks python scripts/check_chat.py   # its proxy forwards only the page's routes
```

Every message is a real model call, so it needs `ANTHROPIC_API_KEY` in `.env` and costs
money. The header shows what the conversation has cost so far, read from its record. Pick a
scenario to see the account number and postal code to verify with, then start a new
conversation. The side panel shows each `tool_call`, `tool_result`, `handoff` and `done`
event as raw JSON, and "Conversation record" shows `GET /conversations/{id}`. "Reset data"
reseeds the backend and ends the current conversation, because a reseed drops its verified
session and any pending plan-change confirmation. All 30 scenarios are seeded at once, so
switching scenarios doesn't need a reset.

The `chat` service (`chat/nginx.conf`) serves the page and proxies exactly the routes it
calls: `GET /internal/planted`, `POST /internal/reseed` and the three conversation routes.
Anything else gets a 404 or 405 from the proxy itself, marked `X-Chat-Proxy: deny`, so the
page can't reach the eval's answer keys (`/internal/expected`). The page is mounted from
`chat/`, so an edit needs only a browser refresh. An edit to `nginx.conf` needs
`docker compose --profile chat up -d --force-recreate chat`. If something else already uses
port 8088, change it in the `chat` service in `docker-compose.yml`.

### Knowledge-base search

`search_knowledge_base(query, section?)` runs up to `max_retries + 1` attempts. Each one
rewrites the query (`models.rewrite`), searches the index, and grades every chunk in one call
(`models.grader`). The first attempt with a chunk at or above `relevance_threshold` returns
those chunks for the model to cite as `[doc:<id>]`; otherwise the result is "no relevant
documents". Every attempt's query, chunks and scores land in the tool call's `steps`.

The `retrieval` block of `deployment.yaml` holds the settings: `search` (`vector`, or
`hybrid`, which fuses vector and full-text ranks with RRF), `top_k`, `candidates`, `rrf_k`,
`exclude_superseded`, `relevance_threshold`, `max_retries`, and the `embedding_model` and
`chunk_size` the indexer used. Values are checked at load (`bad_setting` names the key);
`rerank: true` is refused because no reranker ships. The embedding model
(`BAAI/bge-small-en-v1.5`, local ONNX via fastembed) is baked into the image, so the
containers never download it. Search returns `index_missing` or `index_stale` instead of
results when the index was built with other settings, an older chunker, or before a document
changed; re-run the indexer.

The baseline is vector search with superseded documents included, so the 2024 refund policy
can still reach the model. Phase 5 measures whether `exclude_superseded` or `hybrid` fixes it.

### Configuration

Everything the agent's behaviour depends on lives in `deployments/northwind-fibre/`:

- `deployment.yaml`: the persona (name and tone), escalation rules, `max_turns`, one entry
  per model step (`reply`, `rewrite`, `grader`, `simulator`, `judge`), `provider` timeouts
  and retries, the "no relevant documents" text, the plan-change confirmation and
  `retrieval`.
- `prompts/`: the system prompt, rendered from `{persona_name}`, `{tone}`,
  `{escalation_rules}` (from `escalation.md`) and `{handoff_summary}`; the tool definitions;
  and the rewrite and grader prompts, message templates and grading tool.
- `pricing.yaml`: USD per million tokens per model. `GET /conversations/{id}` prices each
  model call from its recorded usage, so a corrected rate fixes old records too.

The whole config is checked when a conversation starts: known keys with exact types, every
model priced, and the system prompt's placeholders present. A bad value is refused with
`bad_setting` and the dotted key. Unknown keys are kept and hashed, except under
`retrieval`. The config hash covers the effective config and every prompt file it names.

No step sets `temperature`. Sonnet 5.5 and Haiku 5.5 refuse it, and the installed SDK has no
parameter for it. The rewrite and grader calls go through `agent/provider.py`, which has the
only retry layer (the SDK's own retries are off). The grader, simulator, goal check and judge
force their tool only on models in `forced_tool_models` (Sonnet 5.5 refuses a forced tool); on
any other they ask with `tool_choice: auto` and re-ask up to `provider.unforced_tool_retries`
times. `scripts/check_no_config_in_code.py`
fails CI if a model id, a setting number or long prompt-like text appears in the Python.

## Evals

Each scenario in `eval/scenarios/` gives a simulated customer a persona, a hidden goal and
the facts it knows, filled in from the backend's planted facts. The harness reseeds the
backend before every conversation, then alternates the customer (`models.simulator`, Haiku)
and the agent until the goal is met, the customer gives up, the agent hands off, or
`max_turns` is reached. A separate goal-check call on the same model decides whether the goal
has been met, so the customer's follow-up questions don't decide the result. A deterministic
rubric scores each conversation against the backend's ground truth, with no model call:
outcome, verify first, plan change, citations, refund, technician ticket and required tools.

```sh
docker compose run --rm tools python scripts/check_scenarios.py   # every scenario renders, no literals
docker compose run --rm harness python -m eval.harness eval/experiments/baseline-v1.yaml
docker compose run --rm harness python -m eval.scorecard <run id> --out scorecard/baseline-v1.md
```

The `harness` service is the only one with the API key; `tools` stays keyless, so the test
suite can't spend money. Runs land in
`runs/<runtime>/<config hash>/<reply model>/<run id>/<scenario>/<repeat>/` (gitignored), one
directory per conversation, so two experiments with the same config never share a folder. An
existing directory stops the run unless `--replace` is given. Each `meta.json` records the
config hash, `code_sha256` (every Python file under `agent/` and `kb/` plus the harness,
simulator, scenario and run-directory modules, tests excluded) and the SHA-256 of each prompt
file.

The agent reloads code only when its container is recreated. The harness compares the agent's
`code_sha256` with its own on every conversation and stops on a mismatch, so after editing
code, recreate the agent before a run:

```sh
AGENT_ALLOW_OVERRIDES=1 docker compose up -d --force-recreate --wait agent
```

Two scripted agents check the simulator and the rubric, with no model of their own:
`scripted_correct` does the right thing for every scenario, read from the backend's oracle,
and `scripted_bad` refuses everything. They're picked with a `runtime` override, so the agent
needs overrides allowed, on the harness command too, or `docker compose run` recreates the
agent without them:

```sh
AGENT_ALLOW_OVERRIDES=1 docker compose up -d agent
AGENT_ALLOW_OVERRIDES=1 docker compose run --rm harness python -m eval.harness eval/experiments/control-correct.yaml
```

### Experiments and comparisons

An experiment compares a "before" arm with one or more variants, each an experiment file under
`eval/experiments/` with its overrides. The rule: write the pre-registration
(`scorecard/preregistration/<experiment>.md`) first and commit it in one commit, before either
arm runs. Its front matter names the arms, the metrics, the difference in each that counts as
real, and the decision (`primary`, `guards`, `tie`). Corrections go in a new file, never a
second commit to the same one.

```sh
docker compose run --rm --no-deps tools python -m eval.compare scorecard/preregistration/<experiment>.md \
    --out scorecard/<experiment>.md
```

`eval.compare` rescores the latest run of each arm with the current rubric and writes the
scorecard and a PNG bar chart beside it. It refuses, writes nothing and exits 1 unless the
arms ran the same code, seed, scenarios and repeats, and each variant differs from the before
arm only by its overrides (or the `config_changes` the pre-registration declares). The
scorecard's Decision section applies the pre-registered rule, so the pick can be recomputed.

### Phase 6 results

| Experiment | Scorecard | Decision |
|---|---|---|
| Plan-change reply rule (`exact` vs `first_word`) | [plan-change](scorecard/plan-change.md) | `first_word`: confirmation failures 11 to 4 of 13, passes 76 to 87 of 90 |
| 1: retrieval settings | [exp1](scorecard/exp1.md) | no change; `top_k: 8` cut grounded fails 5 to 2 of 39, one short |
| 2: escalation prompt | [exp2](scorecard/exp2.md) | no change; over-escalation was already 1 of 78 |
| 3: "when not to use it" tool descriptions | [exp3](scorecard/exp3.md) | inconclusive; unneeded calls 67 to 52, but needed-tool misses 1 to 5 |
| 4: Sonnet for rewrite and grader | [exp4](scorecard/exp4.md) | no change; 82 against 87 of 90, at 23% more cost |

Every setting in `deployment.yaml` carries a comment naming the scorecard that decided it, or
`not tested in Phase 6;` and where its value came from. The shipped config
([scorecard](scorecard/shipped-phase6.md)) is the `plan-change-after` config, rerun: it passed
83 of 90 against 87, with needed-tool misses 5 against 1. Three repeats of 30 scenarios
therefore can't tell apart differences of about 4 conversations, the size most thresholds
were set at. Experiment 3's rejection rests on such a difference, so it counts as
inconclusive. More repeats, and reruns of experiment 3 and `top_k: 8`, are in
[#10](https://github.com/lstod/t1-agent/issues/10).

### The judge

Three things the rubric can't count are scored by a model judge (`models.judge`): `grounded`
(every policy or how-it-works claim backed by a search result), `handoff_summary` (who, verified,
issue, what was tried) and `tone`. Its prompts live in `deployments/northwind-fibre/judge.yaml`
and the files it names, outside the agent's config hash. Three rules are applied in code:
`grounded` is `n/a` without a successful search, `handoff_summary` is `n/a` without a handoff,
and an exclamation mark fails `tone`. The judge sends its requests with `judge.yaml`'s own
`max_tokens`, so raising it doesn't change the agent's config hash, and asks again up to
`reask_unparsed` times when the verdicts come back unusable.

```sh
docker compose run --rm harness python -m eval.rubric.judge <run id>   # judge.json per run directory
docker compose run --rm harness python -m eval.judge_validation        # report.md and result.json
```

No judge number is quoted until it passes validation. `eval/judge_validation/` holds 24 baseline
transcripts, the agent's draft labels (`labels-draft.yaml`) and the labels a person reviewed in
chat (`labels.yaml`, with `reviewed_in_chat`). Validation runs the judge on those transcripts
and on defect copies (an invented cited policy, a handoff summary without the verification
status, exclamation marks), and passes when every dimension meets `pass_bar` in `judge.yaml`.
`judge_hash` covers the judge's files, `models.judge`, `eval/rubric/judge.py` and the provider,
so `eval.compare` only accepts judge metrics from a passing validation of the same judge.

## Layout

```text
backend/        Go service (module github.com/lstod/t1-agent/backend)
  cmd/northwind   HTTP API
  cmd/seed        reseed CLI
  internal/api    handlers; session and confirmation-token enforcement
  internal/seed   deterministic generator and the 30 scenario plants
  internal/policy expected outcome per scenario (refund window, citations, escalation)
  internal/store  pgx queries, seeding, fingerprint
  migrations/     northwind schema, embedded in the binary
agent/          Python agent service
  app.py          FastAPI routes; know only the AgentRuntime interface
  runtime.py      AgentRuntime, Event, runtime factory
  config.py       deployment.yaml loading, validation, overrides, config hash
  prompts.py      system-prompt rendering
  provider.py     model provider (Anthropic): retries, usage and cost
  db.py           agent schema, migrations, conversation records
  tools/          shared by every runtime: backend client, tool schemas, plan-change confirmation, handoff, retrieval
  langgraph/      v1 runtime: the graph and its PostgresSaver checkpointer
  scripted/       scripted_correct and scripted_bad control runtimes, and their reply texts
  tests/          pytest suite and the fake Anthropic Messages API
chat/           chat page (index.html) and its nginx proxy config, served by the `chat` service
eval/           scenarios, simulated customer and goal check, harness, rubric, scorecard, compare
  experiments/    experiment files: baseline, controls, plan-change, exp1 to exp4, shipped-phase6
  rubric/         deterministic rubric and the model judge
  judge_validation/  labelled transcripts, defect injection and the judge's validation run
  fixtures/       run directories and scorecards from the paid runs, re-scored in CI
deployments/northwind-fibre/  deployment.yaml, judge.yaml, pricing.yaml and prompts/
scorecard/      committed scorecards and PNGs; preregistration/ holds the pre-registrations
db/init/        roles and schemas (agent role has no grant on northwind)
kb/docs/        41 knowledge base documents with front matter
kb/indexer.py   chunks, embeds and indexes kb/docs into the agent schema
scripts/        check_backend.py, check_chat.py, check_kb.py, check_no_config_in_code.py, check_scenarios.py
docs/           build plan, evidence log
```

## Northwind backend

The customer's system, so it enforces its own rules rather than trusting the agent. A prompt
is a request; an API check is a rule.

| Route | Notes |
|---|---|
| `POST /v1/sessions` | `verify_customer`: account number plus postal code. Returns a session token |
| `GET /v1/account` | Plan, address, service area, router model |
| `GET /v1/bills/{YYYY-MM}` | Line items with `posted_on` and `days_ago` |
| `GET /v1/outages[?area=]` | Active and recently resolved, defaulting to the account's area |
| `POST /v1/plan-changes/confirmations` | Issues a single-use, 10-minute token for one plan |
| `POST /v1/plan-changes` | Needs that token. Missing, reused, or other-plan tokens get 403 |
| `POST /v1/tickets` | `refund` (needs amount and bill period), `technician`, `general` |

Every `/v1` route except verification sits behind one middleware, so a route added later
cannot forget the check.

`/internal/*` routes exist only when `NORTHWIND_INTERNAL=1`, for the eval harness: reseed,
fingerprint, planted facts, `expected?scenario=`, and per-account activity.

### Determinism

The business clock is fixed (`NORTHWIND_NOW`, 2026-10-20 12:00 Pacific) and the generator is
seeded (`NORTHWIND_SEED`, 9101), so bill ages and outage durations never drift. The
fingerprint is a SHA-256 over every northwind row in a fixed order; `check_backend.py`
asserts that two reseeds match and that a reseed after writes returns to the same value.

### Ground truth

The seed plants the facts for 30 scenarios (8 billing, 5 outage, 5 plan change, 5
troubleshooting, 4 must-escalate, 3 should-not-escalate). `internal/policy` turns a plant
into the expected outcome: whether a refund is due and for how much, which document must
and must not be cited, which tools must be called, and whether the conversation ends with a
human. Nobody writes expected answers by hand.

## Knowledge base

41 short documents in `kb/docs/` (policy, troubleshooting, FAQ), written to be realistically
messy:

- **The superseded policy.** `refund-policy-2024` (30-day window) and `refund-policy-2026`
  (60 days) share a title. The 2024 one has `superseded_by` set; its text says nothing about
  being replaced.
- **Near-duplicates.** Two router guides and two wifi guides, one per router model, with
  near-identical wording and different fixes. A solid red light means "no fibre signal" on
  the AX3000 and "firmware recovery" on the AX3000 Pro.
- **A gap.** Nothing covers installing equipment the customer bought elsewhere.
  `check_kb.py` fails if that changes.
