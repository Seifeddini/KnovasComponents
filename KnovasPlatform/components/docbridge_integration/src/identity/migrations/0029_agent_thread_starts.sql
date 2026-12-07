-- The threads this Platform started in the Agents service, and for whom (SS-1243 S13; DEC-0099, review fix of
-- 7 Dec 2026).
--
-- The Platform signs a thread grant (a 15-minute token in a person's name, typ knovas-delegation+jws) only for a
-- thread it started itself, for the account that started it and the Brain Person that account was at the start. The
-- Agents service's due list (GET /v1/grants/due) names threads, persons and accounts, but it is never trusted alone:
-- a thread id, account or person the Platform did not record here gets no grant. So the Agents service cannot make
-- the Platform sign for anybody.
--
-- Ids only: the thread's UUID, the account's id and the Person's key (PERS-…). No goal, no text, no token. A row goes
-- with its account (ON DELETE CASCADE); rows older than 90 days are deleted by the grant job (a thread ends long
-- before: 60 steps).
--
-- New table only: no existing table, column, index, constraint or trigger changes. One installation per database,
-- as in the rest of identity/: no tenant column.

CREATE TABLE IF NOT EXISTS agent_thread_starts (
    thread_id   UUID        PRIMARY KEY,
    account_id  UUID        NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    person      TEXT        NOT NULL CHECK (person ~ '^PERS-[A-Za-z0-9._-]{1,120}$'),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS agent_thread_starts_started_at ON agent_thread_starts (started_at);
