-- Brain Builder: signed components in «Datenflüsse» (BB-01; BUILDER_SIGNED_COMPONENTS, off by default).
--
-- A signed component is a piece of a company's own code that signs every report of a call with its own Ed25519 key.
-- Only the public half is here. ``signature`` is the component's public identifier (knv_sig_...), not a secret.
-- The one-time token that registers the key, and a person's MCP key, are random 256-bit values kept as SHA-256.
--
-- What a call carried is never stored: only which way it went (a short key per peer), its size, its outcome and when.
-- builder_signed_call keeps one day of calls, for the live list and so that a signed report counts once (its nonce).
-- The totals per peer stay. New tables only: no existing table changes.

CREATE TABLE IF NOT EXISTS builder_signed_component (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant            TEXT NOT NULL,
    signature         TEXT NOT NULL UNIQUE CHECK (signature ~ '^knv_sig_[0-9A-F]{4}(-[0-9A-F]{4}){3}$'),
    name              TEXT NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9._-]{0,60}$'),
    purpose           TEXT NOT NULL DEFAULT '' CHECK (length(purpose) <= 500),
    channel           TEXT NOT NULL CHECK (channel IN ('builder', 'mcp')),
    -- What its maker says it is: a part people see or one that runs behind, and whether it feeds Knovas or reads from it.
    layer             TEXT NOT NULL DEFAULT 'backend' CHECK (layer IN ('frontend', 'backend')),
    flow              TEXT NOT NULL DEFAULT 'in' CHECK (flow IN ('in', 'out')),
    state             TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'active', 'revoked')),
    token_hash        TEXT,
    token_expires_at  TIMESTAMPTZ,
    public_key        TEXT,
    created_by        UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    registered_at     TIMESTAMPTZ,
    revoked_at        TIMESTAMPTZ,
    first_seen_at     TIMESTAMPTZ,
    last_seen_at      TIMESTAMPTZ,
    requests          BIGINT NOT NULL DEFAULT 0,
    errors            BIGINT NOT NULL DEFAULT 0,
    bytes             BIGINT NOT NULL DEFAULT 0,
    UNIQUE (tenant, name),
    -- An active component always has the key its reports are checked against.
    CHECK (state <> 'active' OR public_key IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS builder_signed_hop (
    component      UUID NOT NULL REFERENCES builder_signed_component(id) ON DELETE CASCADE,
    direction      TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    peer           TEXT NOT NULL CHECK (peer ~ '^[a-z0-9][a-z0-9._-]{0,60}$'),
    requests       BIGINT NOT NULL DEFAULT 0,
    bytes          BIGINT NOT NULL DEFAULT 0,
    first_seen_at  TIMESTAMPTZ NOT NULL,
    last_seen_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (component, direction, peer)
);

CREATE TABLE IF NOT EXISTS builder_signed_call (
    component    UUID NOT NULL REFERENCES builder_signed_component(id) ON DELETE CASCADE,
    nonce        TEXT NOT NULL,
    at           TIMESTAMPTZ NOT NULL,
    source       TEXT,
    target       TEXT,
    bytes        BIGINT NOT NULL,
    duration_ms  INTEGER NOT NULL,
    ok           BOOLEAN NOT NULL,
    PRIMARY KEY (component, nonce)
);
CREATE INDEX IF NOT EXISTS builder_signed_call_latest ON builder_signed_call (component, at DESC);

-- A person's key for the MCP server: it creates signed components as that person, with their rights at that moment.
CREATE TABLE IF NOT EXISTS builder_signed_mcp_key (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant      TEXT NOT NULL,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key_hash    TEXT NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL,
    revoked_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS builder_signed_mcp_key_user ON builder_signed_mcp_key (tenant, user_id);
