"""The knowledge-base indexer: front matter, chunking, embeddings and rebuilds.

Runs against the shared database and leaves the baseline index in place when it finishes.
"""

from __future__ import annotations

import math
import subprocess
import sys

import pytest

from agent import config
from agent.tests.conftest import ROOT, query
from kb import indexer

MODEL = "BAAI/bge-small-en-v1.5"


def chunk_rows() -> dict[str, dict]:
    return {r["id"]: r for r in query("SELECT id, doc_id, ordinal, text, tokens, embedding::text AS embedding "
                                      "FROM kb_chunks ORDER BY id")}


def vector(text: str) -> list[float]:
    return [float(x) for x in text.strip("[]").split(",")]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


@pytest.fixture(scope="module", autouse=True)
def baseline_index():
    indexer.build()
    yield
    indexer.build()


def test_documents_match_their_front_matter():
    rows = {r["id"]: r for r in query("SELECT * FROM kb_documents")}
    docs = indexer.documents()
    assert len(docs) == len(rows) == 41
    for d in docs:
        row = rows[d.id]
        assert (row["section"], row["title"], row["effective_date"], row["superseded_by"]) == \
            (d.section, d.title, d.effective_date, d.superseded_by)
    superseded = {r["id"]: r["superseded_by"] for r in rows.values() if r["superseded_by"]}
    assert superseded == {"refund-policy-2024": "refund-policy-2026"}


def test_every_chunk_is_embedded_searchable_and_within_size():
    size = config.load()["retrieval"]["chunk_size"]
    rows = query("SELECT c.doc_id, c.tokens, vector_dims(c.embedding) AS dims, length(c.tsv) AS lexemes "
                 "FROM kb_chunks c")
    assert {r["doc_id"] for r in rows} == {d.id for d in indexer.documents()}
    assert all(r["dims"] == 384 and r["lexemes"] > 0 and 0 < r["tokens"] <= size for r in rows)
    [idx] = query("SELECT * FROM kb_index")
    assert (idx["embedding_model"], idx["chunk_size"], idx["chunker_version"]) == (MODEL, size, indexer.CHUNKER_VERSION)
    assert (idx["documents"], idx["chunks"]) == (41, len(rows))
    assert idx["corpus_sha256"] == indexer.corpus_sha256()


def openings(doc_id: str, size: int = 256) -> list[str]:
    doc = indexer.parse(indexer.DOCS / f"{doc_id}.md")
    return [c.text for c in indexer.chunk(doc, size, MODEL)]


def test_refund_policy_chunks_one_per_section():
    texts = openings("refund-policy-2026")
    assert [t.split(" ", 3)[:3] for t in texts] == [
        ["Northwind", "Fibre", "refunds"], ["**Refund", "window.**", "A"], ["**Already", "credited.**", "If"],
        ["**How", "to", "process"], ["**What", "is", "not"]]


def test_router_guide_splits_at_its_bold_lead_lines():
    texts = openings("router-ax3000-troubleshooting")
    assert [t.splitlines()[0] for t in texts] == [
        texts[0].splitlines()[0], "**What the front light means**", "**Fixing a solid red light**",
        "**No internet with a white light**"]
    assert texts[0].startswith("This guide is for")
    assert "- **Solid red: no signal from the fibre terminal.**" in texts[1]


def test_a_long_section_splits_at_paragraph_boundaries():
    paragraph = "The router restarts itself when the firmware updates overnight. " * 4
    body = "**Updates**\n\n" + "\n\n".join([paragraph.strip()] * 5)
    count = indexer.token_counter(MODEL)
    texts = indexer.chunk_texts(body, 60, count, indexer.tokenizer(MODEL))
    assert len(texts) > 1
    assert all(count(t) <= 60 for t in texts)
    assert texts[0].startswith("**Updates**")
    assert all(t == paragraph.strip() for t in texts[1:])


def test_a_paragraph_longer_than_the_limit_is_cut_at_the_token_limit():
    body = "**Long**\n\n" + "Restart the fibre terminal and wait for the light. " * 30
    count = indexer.token_counter(MODEL)
    texts = indexer.chunk_texts(body, 40, count, indexer.tokenizer(MODEL))
    assert len(texts) > 3
    assert all(count(t) <= 40 for t in texts)


@pytest.mark.parametrize("size", [8, 13, 32])
def test_pieces_cut_inside_words_still_fit(size):
    body = "**Hyphenated**\n\n" + "Reprovisioning-unauthorised-interoperability-misconfiguration " * 20
    count = indexer.token_counter(MODEL)
    texts = indexer.chunk_texts(body, size, count, indexer.tokenizer(MODEL))
    assert all(count(t) <= size for t in texts)


def test_title_and_chunk_fit_the_chunk_size_together():
    count = indexer.token_counter(MODEL)
    for doc in indexer.documents():
        for c in indexer.chunk(doc, 64, MODEL):
            assert count(indexer.embed_input(doc, c.text)) <= 64


def test_rerunning_gives_the_same_index():
    before = chunk_rows()
    indexer.build()
    after = chunk_rows()
    assert list(before) == list(after)
    for cid, row in before.items():
        assert (row["doc_id"], row["ordinal"], row["text"], row["tokens"]) == \
            (after[cid]["doc_id"], after[cid]["ordinal"], after[cid]["text"], after[cid]["tokens"])
        assert cosine(vector(row["embedding"]), vector(after[cid]["embedding"])) >= 0.9999


def test_a_different_chunk_size_replaces_every_chunk():
    [before] = query("SELECT built_at, chunks FROM kb_index")
    indexer.build(config.load({"retrieval": {"chunk_size": 128}}))
    [idx] = query("SELECT * FROM kb_index")
    rows = query("SELECT tokens FROM kb_chunks")
    assert idx["chunk_size"] == 128 and idx["built_at"] > before["built_at"]
    assert idx["chunks"] == len(rows) > before["chunks"]
    assert all(r["tokens"] <= 128 for r in rows)


def test_the_command_line_indexer_exits_cleanly():
    out = subprocess.run([sys.executable, "-m", "kb.indexer"], cwd=ROOT, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "indexed 41 documents" in out.stdout
    [idx] = query("SELECT chunk_size FROM kb_index")
    assert idx["chunk_size"] == 256
