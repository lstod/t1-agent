"""Shared retrieval: search against the real index, the index check, fusion, and the
rewrite and grade calls against the fake Messages API. Needs the baseline index built."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from agent import config, db, provider
from agent.tests.fake_anthropic import error, text, tool
from agent.tools import retrieval
from agent.tools.retrieval import Chunk

QUERY = "charged twice for the same month, can I get a refund"


@pytest.fixture(scope="module")
def conn():
    with db.connect() as c:
        yield c


@pytest.fixture
def cfg():
    return config.load()


def with_settings(**retrieval_settings) -> config.Config:
    return config.load({"retrieval": retrieval_settings})


def docs(chunks: list[Chunk]) -> set[str]:
    return {c.doc_id for c in chunks}


# Search

def test_vector_search_finds_both_refund_policies(conn, cfg):
    chunks = retrieval.search(QUERY, None, cfg, conn)
    assert len(chunks) == 5 and [c.rank for c in chunks] == [1, 2, 3, 4, 5]
    assert {"refund-policy-2024", "refund-policy-2026"} <= docs(chunks)
    distances = [r["d"] for r in conn.execute(
        "SELECT embedding <=> %s::vector AS d FROM kb_chunks WHERE id = ANY(%s)",
        (retrieval.embed_query(QUERY, cfg), [c.id for c in chunks])).fetchall()]
    assert len(distances) == 5
    ordered = [conn.execute("SELECT embedding <=> %s::vector AS d FROM kb_chunks WHERE id = %s",
                            (retrieval.embed_query(QUERY, cfg), c.id)).fetchone()["d"] for c in chunks]
    assert ordered == sorted(ordered)


def test_excluding_superseded_drops_the_2024_policy(conn):
    chunks = retrieval.search(QUERY, None, with_settings(exclude_superseded=True), conn)
    assert len(chunks) == 5 and "refund-policy-2024" not in docs(chunks)


@pytest.mark.parametrize("search", ["vector", "hybrid"])
def test_section_filter(conn, search):
    chunks = retrieval.search(QUERY, "faq", with_settings(search=search), conn)
    assert chunks and all(d.startswith("faq-") for d in docs(chunks))


def test_fusion_follows_the_formula():
    # a: 1/61 + 1/62; b: 1/62 + 1/61; c: 1/63; d: 1/63. Ties broken by id.
    assert retrieval.fuse([["a", "b", "c"], ["b", "a", "d"]], 60, 4) == ["a", "b", "c", "d"]
    assert retrieval.fuse([["x", "y"], ["y"]], 60, 2) == ["y", "x"]
    assert retrieval.fuse([["b", "a", "c"], []], 60, 3) == ["b", "a", "c"]
    assert retrieval.fuse([[], []], 60, 3) == []


def test_hybrid_keyword_list_matches_query_words(conn, cfg):
    rows = retrieval.keyword_ids(conn, QUERY, {"section": None, "exclude": False}, 20)
    assert rows and all(r["score"] > 0 for r in rows)
    lexemes = {r["l"] for r in conn.execute(
        "SELECT unnest(tsvector_to_array(to_tsvector('english', %s))) AS l", (QUERY,)).fetchall()}
    for r in rows:
        tsv = conn.execute("SELECT tsvector_to_array(tsv) AS a FROM kb_chunks WHERE id = %s", (r["id"],)).fetchone()["a"]
        assert lexemes & set(tsv)


@pytest.mark.parametrize("exclude", [False, True])
def test_hybrid_search_returns_top_k_distinct_chunks(conn, exclude):
    chunks = retrieval.search(QUERY, None, with_settings(search="hybrid", exclude_superseded=exclude), conn)
    assert len(chunks) == 5 == len({c.id for c in chunks})
    if exclude:
        assert "refund-policy-2024" not in docs(chunks)


# Index check

def test_index_matches_the_baseline(conn, cfg):
    assert retrieval.index_problem(cfg, conn) is None


@pytest.mark.parametrize("change,expected", [
    ("DELETE FROM kb_index", "index_missing"),
    ("UPDATE kb_index SET chunk_size = 128", "index_stale"),
    ("UPDATE kb_index SET embedding_model = 'BAAI/bge-base-en-v1.5'", "index_stale"),
    ("UPDATE kb_index SET chunker_version = chunker_version + 1", "index_stale"),
    ("UPDATE kb_index SET corpus_sha256 = 'edited'", "index_stale"),
])
def test_index_problems(conn, cfg, change, expected):
    with conn.transaction(force_rollback=True):
        conn.execute(change)
        assert retrieval.index_problem(cfg, conn) == expected


# Rewrite and grade, against the fake

@pytest.fixture
def sdk(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    provider.provider_for.cache_clear()
    yield fake
    provider.provider_for.cache_clear()


def chunks_of(n: int) -> list[Chunk]:
    return [Chunk(f"doc-{i}#0", f"doc-{i}", f"Title {i}", f"text {i}", i) for i in range(1, n + 1)]


def test_rewrite_request(sdk, cfg):
    sdk.script(text("  duplicate charge \n refund window "))
    convo = [{"role": "customer", "text": "I was charged twice"}, {"role": "assistant", "text": "Let me check."}]
    out = retrieval.rewrite(convo, "refund for duplicate charge", "policy", ["refund policy"], cfg)
    assert out.text == "duplicate charge refund window"
    assert (out.step, out.model) == ("rewrite", "claude-haiku-5-5") and out.tokens == 120
    body = sdk.requests[0]["body"]
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 128 and "temperature" not in body
    assert body["system"] == [{"type": "text", "text": cfg.prompt("rewrite")}]
    content = body["messages"][0]["content"]
    for part in ("Customer: I was charged twice", "Assistant: Let me check.", "refund for duplicate charge",
                 "Section: policy", "- refund policy"):
        assert part in content
    assert content == (cfg.prompt("rewrite_input").rstrip("\n")
                       .replace("{conversation}", "Customer: I was charged twice\nAssistant: Let me check.")
                       .replace("{query}", "refund for duplicate charge").replace("{section}", "policy")
                       .replace("{tried}", "- refund policy"))
    assert "tools" not in body and "cache_control" not in str(body)


def test_an_empty_rewrite_falls_back_to_the_query(sdk, cfg):
    sdk.script(text("   "))
    assert retrieval.rewrite([], "static ip", None, [], cfg).text == "static ip"


def test_grade_request_and_scores(sdk, cfg):
    sdk.script(tool("record_grades", scores=[{"chunk": 2, "score": 0.9}, {"chunk": 1, "score": 0.1},
                                             {"chunk": 3, "score": 0}]))
    out = retrieval.grade("refund for duplicate charge", chunks_of(3), cfg)
    assert out.scores == [0.1, 0.9, 0.0] and out.model == "claude-haiku-5-5"
    body = sdk.requests[0]["body"]
    assert body["model"] == "claude-haiku-5-5" and body["system"] == [{"type": "text", "text": cfg.prompt("grader")}]
    assert body["tool_choice"] == {"type": "tool", "name": "record_grades"}
    assert body["tools"] == yaml.safe_load(cfg.prompt("grader_tool"))
    assert "temperature" not in body and "cache_control" not in str(body)
    content = body["messages"][0]["content"]
    assert "Question: refund for duplicate charge" in content
    assert "[1] Title 1\ntext 1" in content and "[3] Title 3\ntext 3" in content
    passages = "\n\n".join(f"[{i}] Title {i}\ntext {i}" for i in (1, 2, 3))
    assert content == (cfg.prompt("grader_input").rstrip("\n").replace("{query}", "refund for duplicate charge")
                       .replace("{passages}", passages))


def test_a_top_k_override_changes_what_the_grader_sees(sdk, conn):
    cfg = with_settings(top_k=3)
    assert cfg.hash != config.load().hash
    chunks = retrieval.search(QUERY, None, cfg, conn)
    assert len(chunks) == 3
    sdk.script(tool("record_grades", scores=[{"chunk": i, "score": 0.5} for i in (1, 2, 3)]))
    assert retrieval.grade(QUERY, chunks, cfg).scores == [0.5, 0.5, 0.5]
    content = sdk.requests[0]["body"]["messages"][0]["content"]
    assert "[3] " in content and "[4] " not in content


@pytest.mark.parametrize("reply", [
    text("1: 0.9, 2: 0.1"),
    tool("record_grades", scores=[{"chunk": 1, "score": 0.9}]),
    tool("record_grades", scores=[{"chunk": 1, "score": 0.9}, {"chunk": 1, "score": 0.2}]),
    tool("record_grades", scores=[{"chunk": 1, "score": 0.9}, {"chunk": 2, "score": 1.5}]),
    tool("record_grades", scores=[{"chunk": 1, "score": 0.9}, {"chunk": 3, "score": 0.5}]),
    tool("record_grades", scores=[{"chunk": 1, "score": True}, {"chunk": 2, "score": 0.5}]),
    tool("record_grades", scores="high"),
    tool("something_else", scores=[]),
])
def test_malformed_grades(sdk, cfg, reply):
    sdk.script(reply)
    assert retrieval.grade("q", chunks_of(2), cfg).scores is None


def test_nothing_to_grade_makes_no_call(sdk, cfg):
    assert retrieval.grade("q", [], cfg) is None
    assert sdk.requests == []


def test_a_sonnet_grader_is_unforced_and_asked_again(sdk):
    cfg = config.load({"models": {"grader": {"id": "claude-sonnet-5-5"}}})
    sdk.script(text("Chunk 1 is relevant."), tool("record_grades", scores=[{"chunk": 1, "score": 0.9},
                                                                           {"chunk": 2, "score": 0.1}]))
    out = retrieval.grade("q", chunks_of(2), cfg)
    assert [r["body"]["tool_choice"] for r in sdk.requests] == [{"type": "auto"}] * 2
    assert out.scores == [0.9, 0.1] and out.model == "claude-sonnet-5-5"
    assert len(out.retried) == 1 and out.retried[0][0]["input_tokens"] == 100 and out.tokens == 240


def test_a_sonnet_grader_that_never_calls_is_malformed(sdk):
    cfg = config.load({"models": {"grader": {"id": "claude-sonnet-5-5"}}})
    sdk.script(text("no tool"), text("still no tool"))
    out = retrieval.grade("q", chunks_of(2), cfg)
    assert out.scores is None and len(sdk.requests) == 2
    assert retrieval.grade_step(1, [{"id": "a"}, {"id": "b"}], out.scores) == {
        "step": "grade", "attempt": 1, "error": "malformed"}


def test_grader_api_errors_are_model_errors(sdk):
    cfg = config.load({"provider": {"backoff_s": 0}})
    sdk.script(error(500, times=3))
    with pytest.raises(retrieval.ModelError):
        retrieval.grade("q", chunks_of(2), cfg)


def test_model_errors_after_the_sdk_retries(sdk):
    cfg = config.load({"provider": {"backoff_s": 0}})
    sdk.script(error(500, times=3))
    with pytest.raises(retrieval.ModelError):
        retrieval.rewrite([], "q", None, [], cfg)
    assert len(sdk.requests) == cfg["provider"]["max_attempts"] == 3


# Decisions

def attempt(scores: list[float] | None, n: int = 3) -> dict:
    return {"query": "q", "chunks": [{"id": f"d{i}#0", "doc_id": f"d{i}", "title": f"T{i}", "text": f"t{i}",
                                      "rank": i} for i in range(1, n + 1)], "scores": scores}


def test_next_step_with_two_retries(cfg):
    assert cfg["retrieval"]["max_retries"] == 2
    assert retrieval.next_step([attempt([0.1, 0.4, 0.2])], cfg) == "grounded"
    assert retrieval.next_step([attempt([0.1, 0.39, 0.2])], cfg) == "retry"
    assert retrieval.next_step([attempt(None)], cfg) == "retry"
    assert retrieval.next_step([attempt([0.1] * 3)] * 2, cfg) == "retry"
    assert retrieval.next_step([attempt([0.1] * 3)] * 3, cfg) == "exhausted"
    assert retrieval.next_step([attempt(None)] * 2 + [attempt([0.9, 0, 0])], cfg) == "grounded"


def test_tool_result_shapes(cfg):
    grounded = retrieval.tool_result([attempt([0.1] * 3), attempt([0.5, 0.2, 0.9])], cfg)
    assert grounded == {"attempts": 2, "results": [{"doc_id": "d3", "title": "T3", "text": "t3"},
                                                   {"doc_id": "d1", "title": "T1", "text": "t1"}]}
    assert retrieval.result_step([attempt([0.5, 0.2, 0.9])], cfg) == \
        {"step": "result", "outcome": "grounded", "chunk_ids": ["d3#0", "d1#0"]}
    exhausted = [attempt([0.1] * 3)] * 3
    assert retrieval.tool_result(exhausted, cfg) == {"results": [], "attempts": 3, "message": "no relevant documents"}
    assert retrieval.result_step(exhausted, cfg)["outcome"] == "exhausted"


def test_ties_keep_search_rank(cfg):
    result = retrieval.tool_result([attempt([0.8, 0.8, 0.8])], cfg)
    assert [r["doc_id"] for r in result["results"]] == ["d1", "d2", "d3"]


def test_retrieval_imports_no_agent_framework():
    tree = ast.parse(Path(retrieval.__file__).read_text())
    modules = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    modules |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not any(m.split(".")[0] in ("langgraph", "langchain", "langchain_core", "langchain_anthropic")
                   for m in modules)
    assert "anthropic" not in {m.split(".")[0] for m in modules}


@pytest.mark.parametrize("module", ["provider", "prompts", "config"])
def test_shared_modules_import_no_agent_framework(module):
    tree = ast.parse((Path(retrieval.__file__).parents[1] / f"{module}.py").read_text())
    modules = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    modules |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not any(m.split(".")[0] in ("langgraph", "langchain", "langchain_core", "langchain_anthropic")
                   for m in modules)


def test_an_overridden_no_results_message_is_the_exhausted_result():
    cfg = config.load({"messages": {"no_results": "nothing found"}})
    assert retrieval.tool_result([attempt([0.1] * 3)] * 3, cfg)["message"] == "nothing found"
