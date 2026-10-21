"""Knowledge-base search, shared by every runtime: index check, search, rewrite, grade.

Each search_knowledge_base attempt rewrites the query (rewrite model), searches the index, and
grades the chunks in one call (grader model). Attempts repeat until a chunk clears
relevance_threshold or max_retries is spent. v1 runs the attempts as graph nodes; v2 will
loop over the same functions inside its tool. Nothing here imports an agent framework, and
the model calls go through the anthropic SDK, which honours ANTHROPIC_BASE_URL.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Any, Iterator, Literal

import anthropic
import psycopg

from agent import db
from agent.config import Config
from agent.tools import ToolResult
from kb import indexer

NO_RESULTS = "no relevant documents"
# Per request, before the SDK's two retries. The SDK default (600 s) could hold a turn for half an hour.
MODEL_TIMEOUT_S = 30.0
SECTIONS = ("policy", "troubleshooting", "faq")
GRADE_TOOL = {
    "name": "record_grades",
    "description": "Record one relevance score from 0 to 1 for every numbered passage.",
    "input_schema": {
        "type": "object",
        "properties": {
            "scores": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"chunk": {"type": "integer"}, "score": {"type": "number"}},
                    "required": ["chunk", "score"],
                },
            },
        },
        "required": ["scores"],
    },
}


class ModelError(Exception):
    """A rewrite or grader call failed after the SDK's retries."""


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

    @property
    def tokens(self) -> int:
        return int(self.usage.get("input_tokens") or 0) + int(self.usage.get("output_tokens") or 0)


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

@lru_cache(maxsize=1)
def client() -> anthropic.Anthropic:
    return anthropic.Anthropic(timeout=MODEL_TIMEOUT_S)


def call(step: str, cfg: Config, system: str, content: str, **extra) -> tuple[Any, ModelOutput]:
    model = cfg["models"][step]
    start = time.monotonic()
    try:
        resp = client().messages.create(model=model["id"], max_tokens=model["max_tokens"], system=system,
                                        messages=[{"role": "user", "content": content}], **extra)
    except anthropic.APIError as e:
        raise ModelError(f"{step}: {type(e).__name__}") from e
    latency = int((time.monotonic() - start) * 1000)
    return resp, ModelOutput(step, model["id"], resp.usage.model_dump(), latency)


def rewrite(conversation: list[dict], query: str, section: str | None, previous: list[str], cfg: Config) -> ModelOutput:
    lines = [f"{'Customer' if m['role'] == 'customer' else 'Assistant'}: {m['text']}" for m in conversation]
    tried = "\n".join(f"- {q}" for q in previous) or "(none)"
    content = (f"Conversation:\n{chr(10).join(lines) or '(empty)'}\n\n"
               f"Assistant's query: {query}\nSection: {section or 'any'}\nQueries already tried:\n{tried}")
    resp, out = call("rewrite", cfg, cfg.prompt("rewrite"), content)
    text = " ".join("".join(b.text for b in resp.content if b.type == "text").split())
    return ModelOutput(**{**asdict(out), "text": text or query})


def parse_scores(resp: Any, n: int) -> list[float] | None:
    calls = [b for b in resp.content if b.type == "tool_use" and b.name == GRADE_TOOL["name"]]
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
    content = f"Question: {query}\n\nPassages:\n\n{passages}"
    resp, out = call("grader", cfg, cfg.prompt("grader"), content, tools=[GRADE_TOOL],
                     tool_choice={"type": "tool", "name": GRADE_TOOL["name"]})
    return ModelOutput(**{**asdict(out), "scores": parse_scores(resp, len(chunks))})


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
    return {"results": [], "attempts": len(attempts), "message": NO_RESULTS}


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
