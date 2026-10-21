-- Agent schema: conversations and everything needed to read one back. LangGraph's
-- checkpoint tables live in the same schema but are created by PostgresSaver.setup().

CREATE TABLE conversations (
    id              uuid PRIMARY KEY,
    runtime         text NOT NULL,
    config_hash     text NOT NULL,
    config          jsonb NOT NULL,
    status          text NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'awaiting_confirmation', 'handed_off')),
    scenario        text,
    run_id          text,
    -- The Northwind session token. Never returned by the API or shown to the model.
    backend_session text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE messages (
    conversation_id uuid NOT NULL REFERENCES conversations(id),
    seq             int NOT NULL,
    role            text NOT NULL CHECK (role IN ('customer', 'assistant')),
    kind            text CHECK (kind IN ('reply', 'confirmation')),
    text            text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (conversation_id, seq)
);

CREATE TABLE tool_calls (
    conversation_id uuid NOT NULL REFERENCES conversations(id),
    seq             int NOT NULL,
    call_id         text NOT NULL,
    name            text NOT NULL,
    arguments       jsonb NOT NULL,
    result          jsonb,
    ok              boolean,
    latency_ms      int,
    tokens          int,
    steps           jsonb,
    PRIMARY KEY (conversation_id, seq),
    UNIQUE (conversation_id, call_id)
);

CREATE TABLE model_calls (
    conversation_id uuid NOT NULL REFERENCES conversations(id),
    seq             int NOT NULL,
    step            text NOT NULL,
    model           text NOT NULL,
    usage           jsonb NOT NULL,
    latency_ms      int NOT NULL,
    PRIMARY KEY (conversation_id, seq)
);

CREATE TABLE handoffs (
    conversation_id uuid PRIMARY KEY REFERENCES conversations(id),
    reason          text NOT NULL,
    summary         text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
