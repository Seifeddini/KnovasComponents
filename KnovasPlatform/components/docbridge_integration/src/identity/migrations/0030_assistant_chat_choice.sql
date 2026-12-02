-- The model and the effort a chat of the Knovas Assistent chose (PMVP-25 follow-up, plan
-- FEAT-2026-11-19-platform-mvp): a follow-up in the same chat keeps them (src/assistant/choice.py).
--
-- NULL is "the settings' default" (assistant.model or the catalog's selection; assistant.effort). Only values the
-- route checked against what is offered are written (assistant.choice.resolve); a stored value that is no longer
-- offered is read as the default. No existing row changes: both columns are new and NULL.

ALTER TABLE assistant_chats ADD COLUMN IF NOT EXISTS model VARCHAR(80) NULL;
ALTER TABLE assistant_chats ADD COLUMN IF NOT EXISTS effort VARCHAR(10) NULL;
