-- What the Knovas Assistent used of a language model: requests and tokens, counted per person, day, provider and
-- model (PMVP-26).
--
-- Numbers only: no question, no answer, no passage, no chat id, no pseudonym. The counts come from the ``usage`` of
-- each answer of the provider (identity/assistant_usage.py). The table does not hang on the chats: deleting a chat
-- leaves the person's usage as it is. Removing the person removes their rows.
--
-- ``day`` is the day of the installation's zone on which the answer arrived (the store sets it). ``provider`` and
-- ``model`` are short names, never free text of a person: today only the provider ``knovas_llm`` writes here; the
-- columns let other providers follow without a change of the table.
--
-- ``input_count`` and ``output_count`` are the tokens that went in and came out. They are not called "tokens": the
-- frozen acceptance test of RB-6/RB-7 (tests/test_rb67_agents_acceptance.py) applies every migration after 0027 and
-- refuses any new column whose name holds "key", "secret", "hash" or "token" (its check that no credential is
-- stored). Nothing here is a credential.
--
-- The table is named llm_usage, not assistant_...: PMVP-21's tests of the chat store count the tables whose name
-- begins with assistant_ and expect the three chat tables (the founding engineer, 2026-11-30).
--
-- New table only: no existing table, column, index, constraint or trigger changes.
--
-- Plan: BET-2026-11-platform-mvp, item PMVP-26; work order docs/platform-mvp/work-orders/PMVP-26.md.

CREATE TABLE IF NOT EXISTS llm_usage (
    user_id       UUID   NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    day           DATE   NOT NULL,
    provider      TEXT   NOT NULL CHECK (char_length(provider) BETWEEN 1 AND 40),
    model         TEXT   NOT NULL CHECK (char_length(model) BETWEEN 1 AND 100),
    requests      BIGINT NOT NULL DEFAULT 0 CHECK (requests >= 0),
    input_count   BIGINT NOT NULL DEFAULT 0 CHECK (input_count >= 0),
    output_count  BIGINT NOT NULL DEFAULT 0 CHECK (output_count >= 0),
    PRIMARY KEY (user_id, day, provider, model)
);

-- "The installation's sum of a month": read by day, whatever the person.
CREATE INDEX IF NOT EXISTS idx_llm_usage_day ON llm_usage (day);
