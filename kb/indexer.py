"""Index kb/docs into the agent schema: documents, chunks, embeddings and full-text vectors.

    docker compose run --rm tools python -m kb.indexer

Reads embedding_model and chunk_size from the deployment config, the same file the agent
reads. The documents have no markdown headings; each section opens with a bold lead
(`**Refund window.** ...` or a `**What the front light means**` line), so a paragraph that
starts with `**` starts a section. Sections over chunk_size tokens are packed at paragraph
boundaries. Every run replaces the whole index in one transaction, so re-chunking is a re-run
and a search never sees half of each.
"""

from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Callable

from fastembed import TextEmbedding
from tokenizers import Tokenizer

from agent import config as agent_config
from agent import db

DOCS = Path(__file__).resolve().parent / "docs"
# Raise whenever the chunking rule or the embedded text changes: search refuses an index
# built by another version.
CHUNKER_VERSION = 1


@dataclass(frozen=True)
class Document:
    id: str
    section: str
    title: str
    effective_date: date
    superseded_by: str | None
    body: str


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    ordinal: int
    text: str
    tokens: int


def parse(path: Path) -> Document:
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", path.read_text(), re.S)
    if not match:
        raise ValueError(f"{path.name}: no front matter")
    meta = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return Document(id=meta["id"], section=meta["section"], title=meta["title"],
                    effective_date=date.fromisoformat(meta["effective_date"]),
                    superseded_by=meta.get("superseded_by") or None, body=match.group(2).strip())


def documents(docs_dir: Path = DOCS) -> list[Document]:
    return [parse(p) for p in sorted(docs_dir.glob("*.md"))]


def corpus_sha256(docs_dir: Path = DOCS) -> str:
    h = hashlib.sha256()
    for path in sorted(docs_dir.glob("*.md")):
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


@lru_cache(maxsize=2)
def embedding_model(name: str) -> TextEmbedding:
    return TextEmbedding(name)


@lru_cache(maxsize=2)
def tokenizer(name: str) -> Tokenizer:
    tok = Tokenizer.from_file(str(Path(embedding_model(name).model._model_dir) / "tokenizer.json"))
    tok.no_truncation()
    tok.no_padding()
    return tok


def token_counter(name: str) -> Callable[[str], int]:
    tok = tokenizer(name)
    return lambda text: len(tok.encode(text, add_special_tokens=False).ids)


def sections(body: str) -> list[list[str]]:
    """Paragraphs grouped into sections. A list item (`- **...**`) is not a lead."""
    out: list[list[str]] = []
    for para in (p.strip() for p in re.split(r"\n\s*\n", body)):
        if not para:
            continue
        if para.startswith("**") or not out:
            out.append([para])
        else:
            out[-1].append(para)
    return out


def split_paragraph(para: str, size: int, tok: Tokenizer) -> list[str]:
    """Cut at token offsets. A cut inside a word can re-encode to more tokens, so each piece
    is re-counted and shortened until it fits."""
    offsets = tok.encode(para, add_special_tokens=False).offsets
    count = lambda text: len(tok.encode(text, add_special_tokens=False).ids)  # noqa: E731
    pieces, start = [], 0
    while start < len(offsets):
        end = min(start + size, len(offsets))
        while end - start > 1 and count(para[offsets[start][0]:offsets[end - 1][1]]) > size:
            end -= 1
        pieces.append(para[offsets[start][0]:offsets[end - 1][1]].strip())
        start = end
    return [p for p in pieces if p]


def chunk_texts(body: str, size: int, count: Callable[[str], int], tok: Tokenizer) -> list[str]:
    texts: list[str] = []
    for paras in sections(body):
        current = ""
        for para in paras:
            joined = f"{current}\n\n{para}" if current else para
            if count(joined) <= size:
                current = joined
                continue
            if current:
                texts.append(current)
            if count(para) <= size:
                current = para
            else:
                texts.extend(split_paragraph(para, size, tok))
                current = ""
        if current:
            texts.append(current)
    return texts


def embed_input(doc: Document, text: str) -> str:
    return f"{doc.title}\n\n{text}"


def chunk(doc: Document, size: int, model: str) -> list[Chunk]:
    """The title is embedded with every chunk, so it comes out of the budget; otherwise a
    chunk near 480 tokens could pass the model's 512-token input and lose its tail."""
    count = token_counter(model)
    budget = size - count(embed_input(doc, ""))
    return [Chunk(f"{doc.id}#{i}", doc.id, i, text, count(text))
            for i, text in enumerate(chunk_texts(doc.body, budget, count, tokenizer(model)))]


def vector_literal(values) -> str:
    return "[" + ",".join(f"{float(v):.7g}" for v in values) + "]"


def build(cfg: agent_config.Config | None = None, docs_dir: Path = DOCS) -> dict:
    cfg = cfg or agent_config.load()
    retrieval = cfg["retrieval"]
    model, size = retrieval["embedding_model"], retrieval["chunk_size"]
    docs = documents(docs_dir)
    corpus = corpus_sha256(docs_dir)
    by_id = {d.id: d for d in docs}
    chunks = [c for d in docs for c in chunk(d, size, model)]
    vectors = list(embedding_model(model).passage_embed([embed_input(by_id[c.doc_id], c.text) for c in chunks]))

    pool = db.open_pool()
    try:
        db.migrate(pool)
        with pool.connection() as conn, conn.transaction():
            conn.execute("LOCK TABLE kb_index, kb_chunks, kb_documents IN EXCLUSIVE MODE")
            conn.execute("DELETE FROM kb_chunks")
            conn.execute("DELETE FROM kb_documents")
            conn.execute("DELETE FROM kb_index")
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO kb_documents (id, section, title, effective_date, superseded_by) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    [(d.id, d.section, d.title, d.effective_date, d.superseded_by) for d in docs])
                cur.executemany(
                    "INSERT INTO kb_chunks (id, doc_id, ordinal, text, tokens, embedding, tsv) "
                    "VALUES (%s, %s, %s, %s, %s, %s::vector, to_tsvector('english', %s))",
                    [(c.id, c.doc_id, c.ordinal, c.text, c.tokens, vector_literal(v),
                      f"{by_id[c.doc_id].title} {c.text}") for c, v in zip(chunks, vectors)])
            conn.execute(
                "INSERT INTO kb_index (embedding_model, chunk_size, chunker_version, corpus_sha256, documents, chunks) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (model, size, CHUNKER_VERSION, corpus, len(docs), len(chunks)))
    finally:
        pool.close()
    return {"documents": len(docs), "chunks": len(chunks), "embedding_model": model, "chunk_size": size}


def main() -> int:
    summary = build()
    print(f"indexed {summary['documents']} documents into {summary['chunks']} chunks "
          f"({summary['embedding_model']}, chunk_size {summary['chunk_size']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
