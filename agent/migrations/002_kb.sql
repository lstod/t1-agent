-- Knowledge base: documents, chunks with an embedding and a full-text vector, and a record of
-- how the index was built. Written only by kb/indexer.py, which replaces every row at once.
-- vector(384) is the dimension of BAAI/bge-small-en-v1.5.

CREATE TABLE kb_documents (
    id              text PRIMARY KEY,
    section         text NOT NULL CHECK (section IN ('policy', 'troubleshooting', 'faq')),
    title           text NOT NULL,
    effective_date  date NOT NULL,
    superseded_by   text
);

CREATE TABLE kb_chunks (
    id              text PRIMARY KEY,
    doc_id          text NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
    ordinal         int NOT NULL,
    text            text NOT NULL,
    tokens          int NOT NULL,
    embedding       vector(384) NOT NULL,
    tsv             tsvector NOT NULL,
    UNIQUE (doc_id, ordinal)
);

CREATE INDEX kb_chunks_tsv ON kb_chunks USING gin (tsv);

CREATE TABLE kb_index (
    singleton       boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    embedding_model text NOT NULL,
    chunk_size      int NOT NULL,
    chunker_version int NOT NULL,
    corpus_sha256   text NOT NULL,
    documents       int NOT NULL,
    chunks          int NOT NULL,
    built_at        timestamptz NOT NULL DEFAULT now()
);
