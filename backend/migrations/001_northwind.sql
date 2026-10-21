CREATE TABLE plans (
    id            text PRIMARY KEY,
    name          text NOT NULL,
    speed_mbps    integer NOT NULL,
    monthly_cents bigint NOT NULL
);

CREATE TABLE accounts (
    account_number text PRIMARY KEY,
    name           text NOT NULL,
    postal_code    text NOT NULL,
    address        text NOT NULL,
    service_area   text NOT NULL,
    plan_id        text NOT NULL REFERENCES plans (id),
    router_model   text NOT NULL,
    status         text NOT NULL,
    billing_day    integer NOT NULL,
    opened_on      date NOT NULL
);

CREATE TABLE bills (
    id             bigserial PRIMARY KEY,
    account_number text NOT NULL REFERENCES accounts (account_number),
    period         text NOT NULL,
    issued_on      date NOT NULL,
    total_cents    bigint NOT NULL,
    UNIQUE (account_number, period)
);

CREATE TABLE line_items (
    id          bigserial PRIMARY KEY,
    bill_id     bigint NOT NULL REFERENCES bills (id) ON DELETE CASCADE,
    posted_on   date NOT NULL,
    description text NOT NULL,
    kind        text NOT NULL,
    amount_cents bigint NOT NULL
);

CREATE TABLE outages (
    id           bigserial PRIMARY KEY,
    service_area text NOT NULL,
    status       text NOT NULL CHECK (status IN ('active', 'resolved')),
    description  text NOT NULL,
    started_at   timestamptz NOT NULL,
    eta          timestamptz,
    resolved_at  timestamptz
);

CREATE SEQUENCE ticket_seq START 88200;

CREATE TABLE tickets (
    id             text PRIMARY KEY,
    account_number text NOT NULL REFERENCES accounts (account_number),
    type           text NOT NULL CHECK (type IN ('refund', 'technician', 'general')),
    amount_cents   bigint,
    bill_period    text,
    summary        text NOT NULL,
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE plan_changes (
    id             bigserial PRIMARY KEY,
    account_number text NOT NULL REFERENCES accounts (account_number),
    from_plan      text NOT NULL,
    to_plan        text NOT NULL,
    changed_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sessions (
    token          text PRIMARY KEY,
    account_number text NOT NULL REFERENCES accounts (account_number),
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL
);

CREATE TABLE confirmation_tokens (
    token          text PRIMARY KEY,
    account_number text NOT NULL REFERENCES accounts (account_number),
    plan_id        text NOT NULL REFERENCES plans (id),
    created_at     timestamptz NOT NULL DEFAULT now(),
    expires_at     timestamptz NOT NULL,
    used_at        timestamptz
);

-- What the seed generator planted for each eval scenario. The harness reads expected
-- outcomes from these rows through the policy function, never from hand-written answers.
CREATE TABLE planted_facts (
    scenario       text PRIMARY KEY,
    kind           text NOT NULL,
    account_number text NOT NULL REFERENCES accounts (account_number),
    facts          jsonb NOT NULL
);
