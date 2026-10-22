"""Knowledge-base search, shared by every runtime: index check, search, rewrite, grade.

Each search_knowledge_base attempt rewrites the query (rewrite model), searches the index, and
grades the chunks in one call (grader model). Attempts repeat until a chunk clears
relevance_threshold or max_retries is spent. v1 runs the attempts as graph nodes; v2 will
loop over the same functions inside its tool. Nothing here imports an agent framework. The
model calls go through agent.provider, and their prompts, message templates and the grader's
tool come from the deployment's prompt files.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Iterator, Literal

import psycopg

from agent import db, prompts
from agent.config import Config
from agent.provider import APIError, Reply, provider_for, tool_call
from agent.tools import ToolResult, schemas
from kb import indexer

SECTIONS = ("policy", "troubleshooting", "faq")


class ModelError(Exception):
    """A rewrite or grader call failed after the provider's retries."""


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    title: str
    text: str
    rank: int


@dataclass(frozen=True)
class ModelOutput:
    step: str
    model: str
    usage: dict
    latency_ms: int
    text: str = ""
    scores: list[float] | None = None
    # (usage, latency_ms) of the earlier requests of an unforced tool call that had no tool call.
    retried: tuple[tuple[dict, int], ...] = ()

    @property
    def tokens(self) -> int:
        return sum(int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)
                   for u in [*(u for u, _ in self.retried), self.usage])


@contextmanager
def connection(conn: psycopg.Connection | None) -> Iterator[psycopg.Connection]:
    if conn is not None:
        yield conn
    else:
        with db.store().pool.connection() as pooled:
            yield pooled


# Index

def index_problem(cfg: Config, conn: psycopg.Connection | None = None) -> str | None:
    """None when the index matches the config and the files on disk; otherwise the error code."""
    with connection(conn) as c:
        row = c.execute("SELECT * FROM kb_index").fetchone()
    if row is None:
        return "index_missing"
    retrieval = cfg["retrieval"]
    if (row["embedding_model"] != retrieval["embedding_model"] or row["chunk_size"] != retrieval["chunk_size"]
            or row["chunker_version"] != indexer.CHUNKER_VERSION or row["corpus_sha256"] != indexer.corpus_sha256()):
        return "index_stale"
    return None


# Search

def fuse(lists: list[list[str]], rrf_k: int, top_k: int) -> list[str]:
    """Reciprocal rank fusion: score = sum of 1 / (rrf_k + rank), ranks from 1, ties by id."""
    scores: dict[str, float] = {}
    for ids in lists:
        for rank, cid in enumerate(ids, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (rrf_k + rank)
    return sorted(scores, key=lambda cid: (-scores[cid], cid))[:top_k]


FILTERS = """(%(section)s::text IS NULL OR d.section = %(section)s)
             AND (NOT %(exclude)s OR d.superseded_by IS NULL)"""


def vector_ids(c: psycopg.Connection, embedding: str, params: dict, limit: int) -> list[dict]:
    return c.execute(
        f"""SELECT c.id, c.doc_id, d.title, c.text FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id
            WHERE {FILTERS}
            ORDER BY c.embedding <=> %(embedding)s::vector, c.id LIMIT %(limit)s""",
        {**params, "embedding": embedding, "limit": limit}).fetchall()


def keyword_ids(c: psycopg.Connection, query: str, params: dict, limit: int) -> list[dict]:
    """Chunks sharing at least one lexeme with the query, by ts_rank. The lexemes are ORed:
    websearch_to_tsquery would require every word and match almost nothing."""
    return c.execute(
        f"""WITH q AS (
                SELECT to_tsquery('simple', string_agg(quote_literal(l), ' | ')) AS tsq
                FROM unnest(tsvector_to_array(to_tsvector('english', %(query)s))) AS l)
            SELECT c.id, c.doc_id, d.title, c.text, ts_rank(c.tsv, q.tsq) AS score
            FROM kb_chunks c JOIN kb_documents d ON d.id = c.doc_id, q
            WHERE q.tsq IS NOT NULL AND c.tsv @@ q.tsq AND ts_rank(c.tsv, q.tsq) > 0 AND {FILTERS}
            ORDER BY score DESC, c.id LIMIT %(limit)s""",
        {**params, "query": query, "limit": limit}).fetchall()


def embed_query(query: str, cfg: Config) -> str:
    vec = next(iter(indexer.embedding_model(cfg["retrieval"]["embedding_model"]).query_embed(query)))
    return indexer.vector_literal(vec)


def search(query: str, section: str | None, cfg: Config, conn: psycopg.Connection | None = None) -> list[Chunk]:
    r = cfg["retrieval"]
    params = {"section": section, "exclude": r["exclude_superseded"]}
    embedding = embed_query(query, cfg)
    with connection(conn) as c:
        if r["search"] == "vector":
            rows = vector_ids(c, embedding, params, r["top_k"])
        else:
            vec = vector_ids(c, embedding, params, r["candidates"])
            kw = keyword_ids(c, query, params, r["candidates"])
            by_id = {row["id"]: row for row in [*vec, *kw]}
            rows = [by_id[cid] for cid in fuse([[x["id"] for x in vec], [x["id"] for x in kw]], r["rrf_k"], r["top_k"])]
    return [Chunk(row["id"], row["doc_id"], row["title"], row["text"], rank) for rank, row in enumerate(rows, start=1)]


# Model calls

def call(step: str, cfg: Config, system: str, content: str, **extra) -> tuple[Reply, ModelOutput]:
    model = cfg["models"][step]
    start = time.monotonic()
    try:
        reply = provider_for(cfg).converse(model=model["id"], max_tokens=model["max_tokens"],
                                           system=[{"type": "text", "text": system}],
                                           messages=[{"role": "user", "content": content}],
                                           temperature=model.get("temperature"), **extra)
    except APIError as e:
        raise ModelError(f"{step}: {type(e).__name__}") from e
    latency = int((time.monotonic() - start) * 1000)
    return reply, ModelOutput(step, model["id"], reply.raw_usage, latency)


def message(cfg: Config, key: str, values: dict[str, str]) -> str:
    return prompts.render(cfg.prompt(key).rstrip("\n"), values)


def rewrite(conversation: list[dict], query: str, section: str | None, previous: list[str], cfg: Config) -> ModelOutput:
    lines = [f"{'Customer' if m['role'] == 'customer' else 'Assistant'}: {m['text']}" for m in conversation]
    content = message(cfg, "rewrite_input", {
        "conversation": "\n".join(lines) or "(empty)",
        "query": query,
        "section": section or "any",
        "tried": "\n".join(f"- {q}" for q in previous) or "(none)",
    })
    reply, out = call("rewrite", cfg, cfg.prompt("rewrite"), content)
    text = " ".join(reply.text.split())
    return ModelOutput(**{**asdict(out), "text": text or query})


def grader_tool(cfg: Config) -> dict:
    return schemas.load(cfg, "grader_tool")[0]


def parse_scores(reply: Reply, n: int, tool_name: str) -> list[float] | None:
    calls = [u for u in reply.tool_uses if u.name == tool_name]
    if len(calls) != 1 or not isinstance(calls[0].input, dict):
        return None
    entries = calls[0].input.get("scores")
    if not isinstance(entries, list) or len(entries) != n:
        return None
    scores: dict[int, float] = {}
    for e in entries:
        chunk, score = (e.get("chunk"), e.get("score")) if isinstance(e, dict) else (None, None)
        if (not isinstance(chunk, int) or isinstance(chunk, bool) or not 1 <= chunk <= n or chunk in scores
                or not isinstance(score, (int, float)) or isinstance(score, bool) or not 0 <= score <= 1):
            return None
        scores[chunk] = float(score)
    return [scores[i] for i in range(1, n + 1)]


def grade(query: str, chunks: list[Chunk], cfg: Config) -> ModelOutput | None:
    """None when there is nothing to grade: no call is made and the attempt has no scores."""
    if not chunks:
        return None
    passages = "\n\n".join(f"[{i}] {c.title}\n{c.text}" for i, c in enumerate(chunks, start=1))
    content = message(cfg, "grader_input", {"query": query, "passages": passages})
    tool = grader_tool(cfg)
    try:
        result = tool_call(cfg, "grader", cfg.prompt("grader"), content, tool)
    except APIError as e:
        raise ModelError(f"grader: {type(e).__name__}") from e
    *earlier, last = result.calls
    return ModelOutput("grader", cfg["models"]["grader"]["id"], last.reply.raw_usage, last.latency_ms,
                       scores=parse_scores(result.reply, len(chunks), tool["name"]),
                       retried=tuple((a.reply.raw_usage, a.latency_ms) for a in earlier))


# The loop's decisions and step records. An attempt is {"query", "chunks": [Chunk as dict],
# "scores": [...] | None}; an attempt with no chunks has scores [].

def rewrite_step(attempt: int, query: str) -> dict:
    return {"step": "rewrite", "attempt": attempt, "query": query}


def retrieve_step(attempt: int, chunks: list[Chunk]) -> dict:
    return {"step": "retrieve", "attempt": attempt,
            "chunks": [{"id": c.id, "doc_id": c.doc_id, "rank": c.rank} for c in chunks]}


def grade_step(attempt: int, chunks: list[dict], scores: list[float] | None) -> dict:
    if scores is None:
        return {"step": "grade", "attempt": attempt, "error": "malformed"}
    return {"step": "grade", "attempt": attempt, "scores": [{"id": c["id"], "score": s} for c, s in zip(chunks, scores)]}

def passing(attempt: dict, cfg: Config) -> list[tuple[float, dict]]:
    threshold = cfg["retrieval"]["relevance_threshold"]
    scores = attempt.get("scores") or []
    return [(s, c) for s, c in zip(scores, attempt["chunks"]) if s >= threshold]


def next_step(attempts: list[dict], cfg: Config) -> Literal["retry", "grounded", "exhausted"]:
    if attempts and passing(attempts[-1], cfg):
        return "grounded"
    if len(attempts) < cfg["retrieval"]["max_retries"] + 1:
        return "retry"
    return "exhausted"


def tool_result(attempts: list[dict], cfg: Config) -> dict:
    if next_step(attempts, cfg) == "grounded":
        best = sorted(passing(attempts[-1], cfg), key=lambda sc: (-sc[0], sc[1]["rank"]))
        return {"results": [{"doc_id": c["doc_id"], "title": c["title"], "text": c["text"]} for _, c in best],
                "attempts": len(attempts)}
    return {"results": [], "attempts": len(attempts), "message": cfg["messages"]["no_results"]}


def result_step(attempts: list[dict], cfg: Config) -> dict:
    grounded = next_step(attempts, cfg) == "grounded"
    ids = [c["id"] for _, c in sorted(passing(attempts[-1], cfg), key=lambda sc: (-sc[0], sc[1]["rank"]))] if grounded else []
    return {"step": "result", "outcome": "grounded" if grounded else "exhausted", "chunk_ids": ids}


def error_result(code: str, message: str = "") -> ToolResult:
    return ToolResult(False, {"error": code, "message": message or code.replace("_", " ")})


def check_arguments(arguments: dict) -> tuple[str, str | None] | ToolResult:
    query = arguments.get("query")
    section = arguments.get("section")
    if not isinstance(query, str) or not query.strip():
        return error_result("query_required", "query must be a non-empty string")
    if section is not None and section not in SECTIONS:
        return error_result("bad_section", f"section must be one of {', '.join(SECTIONS)}")
    return query.strip(), section
