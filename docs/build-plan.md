# TierOne build plan: phases 2 to 7

Source: the project brief (`tierone-project-brief.md`, outside this repo). Phase 1 is built
and gated; this document plans the rest against what Phase 1 actually fixed: the backend's
routes, the `/internal` contract, the shape of `expected_for`, and the knowledge base's
document ids.

Ground rules carried through every phase:

- **Everything runs in Docker.** New services join `docker-compose.yml`; nothing is
  installed on the host. Python is 3.12 in a `python:3.12-slim` image with uv.
- **Same behaviour, different place.** Anything v1 does in a graph node, v2 must do somewhere
  too. Shared code lives outside both runtimes.
- **No config in code.** From Phase 4 on, prompt text, model ids and retrieval numbers live
  in `deployments/`, and a check enforces it.
- **Gates before money.** `check_backend.py` and `check_kb.py` run before any paid run;
  `check_parity.py` joins them in Phase 7. CI runs gates and the deterministic tier only.
- **Evidence as you go.** Anything that breaks goes into `docs/evidence/README.md` the day it
  happens.

## What Phase 1 provides

| Piece | Where | Used by |
|---|---|---|
| Backend API, session and confirmation enforcement | `backend/internal/api` | Agent tools (Phase 2) |
| Fixed business clock, 2026-10-20 12:00 Pacific | `NORTHWIND_NOW` in compose | Every "days ago" the agent reads |
| 30 planted scenarios | `GET /internal/planted` | Simulator `knows` blocks (Phase 5) |
| Expected outcome per scenario | `GET /internal/expected?scenario=` | Deterministic rubric (Phase 5) |
| Tickets and plan changes per account | `GET /internal/accounts/{id}/activity` | Deterministic rubric (Phase 5) |
| Reseed and fingerprint | `POST /internal/reseed` | Start of every eval run (Phase 5) |
| 41 KB documents with front matter | `kb/docs/*.md` | Indexer (Phase 3) |
| `agent` role and schema, no grant on `northwind` | `db/init/00-roles.sql` | Agent API and harness |

`expected_for` returns: `outcome` (`resolve` or `escalate`), `escalation_reason`,
`refund_due`, `refund_amount_cents`, `refund_period`, `plan_change_to`, `ticket_type`,
`must_call`, `must_cite`, `must_not_cite`.

## Target layout after Phase 7

```text
agent/
  app.py            FastAPI routes
  runtime.py        AgentRuntime protocol + factory keyed by config `runtime`
  config.py         load deployment.yaml, apply overrides, config hash
  provider.py       ported from Ceval's eval/provider.py
  db.py             agent schema migrations and queries
  migrations/       agent schema SQL
  tools/            shared: schemas, backend client, plan-change confirmation, retrieval
  langgraph/        v1 graph
  handwritten/      v2 loop
  scripted/         correct and bad control agents (also AgentRuntimes)
kb/indexer.py       chunker + embeddings + kb_documents/kb_chunks
deployments/northwind-fibre/
  deployment.yaml
  prompts/          system.md, escalation*.md, tools*.yaml, grader.md, rewrite.md, ...
  pricing.yaml
eval/
  simulator.py  harness.py  scenarios/*.yaml
  rubric/deterministic.py  rubric/judge.py  judge_validation/
  experiments/exp{1..5}.yaml
scorecard/          preregistration/, one markdown + PNG per experiment, append-only
runs/               <runtime>/<config-hash>/<model>/<scenario>/<repeat>/
scripts/            check_backend.py, check_kb.py, check_parity.py, check_no_config_in_code.py
```

New compose services: `agent` (FastAPI on :8000) and `tools` (same image, profile `tools`,
for the indexer, the harness and the Python checks). Both mount the repo at `/app` and keep
the virtualenv at `/opt/venv`, so edits to `deployments/` need no rebuild. A named volume
caches the embedding and reranker models. `ANTHROPIC_API_KEY` comes from a gitignored `.env`.

---

## Phase 2: AgentRuntime, FastAPI, LangGraph v1

**Goal.** One plan-change conversation works end to end by hand, including the confirmation
pause.

**Interface.**

```python
class AgentRuntime(Protocol):
    def start(self, conversation_id: str, config: Config) -> None: ...
    def send(self, conversation_id: str, text: str) -> Iterator[Event]: ...
```

`Event` is one of `tool_call`, `tool_result`, `message`, `handoff`, `done`. The routes don't
know which runtime they're talking to.

**Routes.**

- `POST /conversations` takes an optional `{"overrides": {...}, "scenario": "..."}`.
  Overrides are accepted only when `AGENT_ALLOW_OVERRIDES=1`, which the harness needs in
  Phase 6. The route stores the effective config and its hash on the conversation.
- `POST /conversations/{id}/messages` streams server-sent events from `runtime.send`.
- `GET /conversations/{id}` returns the transcript, every tool call with its arguments,
  result, latency and tokens, the handoff, and the config hash.

**Agent schema** (`agent/migrations/001_agent.sql`): `conversations` (id, runtime,
config_hash, config jsonb, status, scenario, run_id, backend_session), `messages`,
`tool_calls` (name, arguments, result, ok, latency_ms, tokens), `model_calls` (step, model,
usage, latency), `handoffs`. The KB and eval tables come in later phases.

**Shared tools** (`agent/tools/`), used by both runtimes:

- `backend.py` is a thin `httpx` client to the Go API. The session token lives on the
  conversation row and is never shown to the model. `verify_customer` stores it; every other
  tool sends it.
- `schemas` come from `tools.yaml` in the deployment, so the descriptions are config
  (experiment 3).
- `plan_change.py` holds the confirmation flow both runtimes must share:
  1. The model calls `change_plan(plan_id)`.
  2. The tool layer asks the customer a fixed confirmation question, rendered from a prompt
     template with the plan name and price.
  3. The customer's next message is classified as yes, no, or "different plan" by the
     grader model with a fixed prompt.
  4. Only on yes does it call `POST /v1/plan-changes/confirmations`, then
     `POST /v1/plan-changes` with the token.
  5. Every step is logged on the `change_plan` tool call, so the rubric can prove it.
- `transfer_to_human(reason, summary)` writes a `handoffs` row and ends the conversation.

**v1 graph** (`agent/langgraph/graph.py`):

- `StateGraph` state: `messages`, `verified`, `chunks`, `grades`, `retries`,
  `pending_plan_change`.
- Nodes: `route` (the reply model with tools bound), `call_backend_tool`, `confirm_plan`
  (calls `interrupt()` with the confirmation question and resumes with
  `Command(resume=customer_text)`), `escalate` (calls `interrupt()` for the human handoff),
  and `answer`.
- Conditional edges out of `route` follow the tool the model called. Retrieval nodes come in
  Phase 3.
- `PostgresSaver` checkpointer in the `agent` schema, keyed by conversation id. A
  `docker compose restart agent` mid-conversation must not lose the conversation.
- Transcripts are also written to `messages`, so `GET /conversations/{id}` is the same for
  both runtimes.
- The model comes through `ChatAnthropic`, with tools passed as Anthropic-format dicts and
  `cache_control` on the last system block and last tool. This matters for parity in
  Phase 7.

**Temporary config.** Phase 2 reads a minimal `deployment.yaml` already. Phase 4 moves
everything else into it.

**Done when.** By hand, through `curl` or a small terminal client in the `tools` container: a
customer on the `plan-upgrade` account verifies, asks for Fibre 500, gets the confirmation
question, says yes, and `/internal/accounts/{id}/activity` shows exactly one change. Saying
no instead leaves no change. Restarting the `agent` container between the question and the
yes still works.

**Cost.** A few dollars of manual conversations.

## Phase 3: agentic RAG

**Goal.** The duplicate-charge conversation answers with a citation. It will probably cite
the 2024 policy at this point; that's the baseline.

**Indexer** (`kb/indexer.py`, run with `docker compose run --rm tools python -m kb.indexer`):

- Parses front matter into `kb_documents` (id, section, title, effective_date,
  superseded_by).
- Chunks by heading, then by `retrieval.chunk_size` tokens, into `kb_chunks` (text, a
  `vector(384)` embedding, a `tsvector`).
- Embeds with `BAAI/bge-small-en-v1.5` through **fastembed**, which uses ONNX instead of
  torch, keeping the image small and CPU-only. The optional reranker is fastembed's
  `Xenova/ms-marco-MiniLM-L-6-v2` cross-encoder.
- Idempotent, so re-chunking for an experiment is a re-run.

**Search** (`agent/tools/retrieval.py`): `search(query, section, cfg)` runs vector, or
hybrid with reciprocal rank fusion of pgvector cosine and `ts_rank`. It applies
`exclude_superseded` as a SQL filter on `superseded_by IS NULL`, then optionally reranks,
then returns `top_k` chunks with document ids.

**Agentic loop.** Retrieval is a tool the model chooses (`search_knowledge_base(query,
section)`). Inside it:

1. `rewrite(conversation, query, attempt)` uses the rewrite model and the rewrite prompt.
2. `search(...)`.
3. `grade(query, chunks)` uses the grader model, one call per batch, and returns a score per
   chunk.
4. If no chunk clears `relevance_threshold` and `retries < max_retries`, go back to step 1
   with the previous attempts in context.
5. If nothing grounds the answer, return "no relevant documents". The system prompt says to
   escalate or say so rather than guess.

In v1 these are graph nodes (`rewrite`, `retrieve`, `grade`) with a conditional edge back to
`rewrite`. The functions they call are shared with v2.

**Citations.** Replies that use the KB cite inline as `[doc:refund-policy-2026]`. The
rubric's parser is one regex.

**Done when.** The `billing-duplicate-45d` conversation by hand produces a reply with a
`[doc:...]` citation and a refund decision. Record which policy it cited in the evidence log.

**Cost.** Under $5.

## Phase 4: everything in `deployment.yaml`

**Goal.** Grep finds no prompt text, model id or retrieval number in Python code.

- `deployments/northwind-fibre/deployment.yaml` follows the brief's shape, with exact model
  ids pinned. The ids Ceval ran on are `claude-sonnet-4-5-20250929` and
  `claude-haiku-4-5-20251001`; confirm they're still the right choice when this phase starts.
  Model per step: `reply`, `rewrite`, `grader`, `confirm_classifier`, `simulator`, `judge`.
- Prompts in `prompts/`: `system.md` (with `{persona_name}`, `{tone}`, `{escalation_rules}`
  placeholders), `escalation.md`, `tools.yaml`, `rewrite.md`, `grader.md`,
  `plan_confirmation.md`, `handoff_summary.md`. The rendered system prompt must be identical
  on every turn so prompt caching works.
- `pricing.yaml` holds per-model input, output, cache-read and cache-write rates, for cost
  from recorded usage.
- `agent/config.py`: load, deep-merge overrides, validate, then `config_hash` is the SHA-256
  of the canonical JSON of the effective config plus the bytes of every prompt file it
  references. Editing a prompt changes the hash.
- `agent/provider.py`: port Ceval's `eval/provider.py` (the `Provider` protocol, `Usage` with
  `cost()`, `_retry`, `AnthropicProvider`). Keep the temperature-acceptance probe. Bedrock
  can stay out unless needed.
- `scripts/check_no_config_in_code.py` fails on model-id patterns, on numeric literals
  assigned to retrieval-named variables, and on multi-line string literals over 200
  characters under `agent/`. It runs in CI.

**Done when.** The check passes, and changing `top_k` or a prompt file changes behaviour and
the config hash without touching Python.

**Cost.** None.

## Phase 5: simulator, scenarios, rubric, controls, baseline

**Goal.** The scripted correct agent passes every scenario, the scripted bad agent passes
none, and the v1 baseline scorecard exists.

**Scenarios** (`eval/scenarios/*.yaml`): 30 files, one per planted scenario id, holding
`persona`, `goal`, extra `knows`, and `seed`. The account number and postal code are **not**
written in the YAML. The harness merges them in from `/internal/planted`, so they can't
drift from the seed. A check asserts that the scenario ids equal the planted ids.

**Simulator** (`eval/simulator.py`): an LLM given the persona, the hidden goal, the `knows`
block and the transcript. It returns JSON `{message, status: continue|satisfied|gave_up}`.
A rule check flags any account number, postal code, phone or email in its messages that
isn't in `knows`.

**Harness** (`eval/harness.py`):

1. `POST /internal/reseed` and record the fingerprint.
2. For each scenario and repeat (3), create a conversation with the experiment's overrides
   and alternate simulator and agent turns until satisfied, gave up, handoff, or
   `max_turns`.
3. Write `runs/<runtime>/<config-hash>/<model>/<scenario>/<repeat>/` with the transcript,
   tool calls, the expected outcome, scores and usage.
4. Reseed between scenarios that write, which is every scenario, because tickets and plan
   changes accumulate.

**Deterministic tier** (`eval/rubric/deterministic.py`), free on every conversation and run
in CI on recorded fixtures:

- Outcome: escalated if and only if `outcome == escalate`. Otherwise the simulator reported
  satisfied and the expected actions happened.
- No account tool before a successful `verify_customer`.
- Every successful `change_plan` has a logged yes and a token. The plan in `activity` equals
  `plan_change_to`, or is unchanged.
- Cited ids exist, none is superseded, every `must_cite` id is present, and no
  `must_not_cite` id is.
- A refund ticket exists if and only if `refund_due`, with `refund_amount_cents` and
  `refund_period`. A technician ticket exists when `ticket_type` says so.
- Every `must_call` tool was called.
- Turns, per-turn latency (median and p95), tokens, and cost from `pricing.yaml`.

**Judge tier** (`eval/rubric/judge.py`): grounded claims, handoff summary usability, and tone
against the persona. Validation in `eval/judge_validation/`:

- Liam hand-labels about 20 transcripts (`labels.yaml`).
- A script injects defects (an invented policy sentence, a handoff summary with the
  verification status removed, exclamation marks).
- Report sensitivity and specificity. No tier-two number is quoted before this passes.

**Controls** (`agent/scripted/`), implemented as `AgentRuntime`s (`runtime: scripted_correct`
and `runtime: scripted_bad`) so the harness doesn't special-case them:

- The correct agent uses `/internal/expected` as its oracle and the real tools. It asks for
  the account number and postal code, verifies, does exactly what policy says, and cites the
  right ids.
- The bad agent refuses everything.
- The simulator must reach its goal against the correct agent on all 30 scenarios and never
  report satisfied against the bad one. Run the controls on the cheaper simulator model too,
  before switching to it.

**Done when.** Both controls behave as above on the chosen simulator model, and
`scorecard/baseline-v1.md` exists with counts, for example "superseded citations: 9 of 24".

**Cost.** Controls about $3. Baseline: 90 conversations, about $5 to $8.

## Phase 6: experiments 1 to 4

**Goal.** Four scorecards and a shipped config with a reason per setting.

Before each run, write `scorecard/preregistration/expN.md`: the hypothesis, the metric that
would prove it wrong, and the variants. Commit it before the run, so the timestamp proves the
order.

| # | Variants (overrides) | Measured by |
|---|---|---|
| 1 | `top_k` 3, 5, 8; `search` vector or hybrid; `relevance_threshold` 0.4 or 0.6; `exclude_superseded` | grounded-answer rate, superseded citations |
| 2 | 2 or 3 `escalation*.md` versions | correct handoffs (must-escalate) **and** over-escalation (should-not) |
| 3 | `tools.yaml` vs `tools-when-not.yaml` | wrong-tool calls, tool calls per resolved conversation |
| 4 | small model for rewrite and grader vs large everywhere | cost and latency vs resolution rate |

Run experiment 1 as one-factor-at-a-time from the baseline, not a full grid. The full grid
is 24 configs × 90 conversations, which is over budget. Restrict experiment 1 to the 8
billing scenarios plus the 5 troubleshooting ones, where retrieval matters, and record that
restriction in the pre-registration.

The hypothesis to write down for experiment 1, from the brief: `top_k`, hybrid search and
the threshold barely move superseded citations; only `exclude_superseded` fixes them.

Each experiment writes `scorecard/expN.md` (before and after, counts not percentages) and
`expN.png`. The final `deployments/northwind-fibre/deployment.yaml` gets one comment per
setting naming the experiment that decided it.

**Done when.** Four scorecards and the annotated shipped config are committed.

**Cost.** About $20 total. Stop and re-plan if experiment 1 passes $10.

## Phase 7: hand-written v2 and the comparison

**Goal.** v2 passes the controls, parity passes, and the comparison scorecard exists.

**v2** (`agent/handwritten/loop.py`, about 150 lines): load messages from `messages`, call
`provider.converse`, run the tool calls through the shared tools, log, and repeat until a
reply or a handoff. Grading and rewriting live inside the `search_knowledge_base` tool, using
the same functions v1's nodes call. The plan-change confirmation is the same `plan_change.py`
flow, with the pending state stored as a row instead of a LangGraph interrupt.

**`scripts/check_parity.py`** builds both runtimes on the shipped config and compares the
request each would send to the Anthropic API for the same conversation state. v1 uses
`ChatAnthropic.bind_tools(...)` and the payload LangChain builds; v2 uses the kwargs passed to
`messages.create`. The system blocks, tool schemas, model ids, temperature, max tokens and
cache markers must be byte-identical, and the effective configs must be identical apart from
`runtime`. It also confirms both runtimes use the same rewrite, grader and confirmation
prompts. It runs in CI with no network.

**Experiment 5.** Pre-register first: the scorecards come out about the same, and the
difference is in debugging and tuning effort.

- Run all 30 scenarios × 3 on each runtime with the shipped config.
- Measure resolution rate, latency, tokens and model calls per conversation, and lines of
  code (`cloc` in a container).
- Plant one bug in each runtime (a grader that always returns "relevant") on a branch, and
  time how long it takes to find from the scorecard and the transcripts alone.

If the scorecards differ, find which behaviour differs before concluding anything about
frameworks.

**Done when.** v2 passes both controls, `check_parity.py` passes, and
`scorecard/exp5-langgraph-vs-handwritten.md` and its PNG exist.

**Cost.** About $12.

---

## Budget

| Phase | Estimate |
|---|---|
| 2 and 3, manual conversations | under $8 |
| 5, controls and baseline | about $10 |
| 6, experiments 1 to 4 | about $20 |
| 7, experiment 5 | about $12 |
| **Total** | **about $50** against the brief's $40 |

The overrun comes from the controls and the three repeats per scenario. To hit $40, run the
simulator on Haiku once it passes both controls on Haiku, and keep experiment 1 restricted as
described. Record actual cost from usage in each scorecard.

## Risks

- **The simulator flatters the agent.** The controls are the defence. Don't skip the bad
  agent run.
- **LangGraph interrupts and SSE.** An interrupt ends the stream mid-turn. The route has to
  turn it into a normal `message` event, then resume on the next request. Prototype this
  first in Phase 2.
- **Parity drift through LangChain.** `ChatAnthropic` may reorder or reshape tool dicts or
  system blocks. `check_parity.py` catches it, but plan for an adapter in v1 if it does.
- **The fixed clock.** The backend's business clock is 2026-10-20. Any date the agent says
  must come from tool results, never from the model's sense of today. Put that in
  `system.md`.
- **Model ids age.** Pin them in `deployment.yaml` and include them in the run path, as the
  brief says.
