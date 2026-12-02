-- What became of a draft the Knovas Assistent wrote in a chat (plan 2026-12-02-agent-documents, AD-4).
--
-- The draft itself is part of the stored answer (assistant_messages.text). A row here exists once the person saved or
-- discarded it: turn is the answer's place in its chat (1 is the first), document_id and version what it was saved as,
-- so a later draft that changes it becomes the document's next version. Deleting the chat deletes the row, never the
-- document; deleting the document keeps the row without it.
--
-- New table only; no existing table changes.

CREATE TABLE IF NOT EXISTS agent_document_drafts (
    chat_id     UUID        NOT NULL REFERENCES assistant_chats(id) ON DELETE CASCADE,
    turn        INTEGER     NOT NULL CHECK (turn >= 1),
    state       VARCHAR(9)  NOT NULL CHECK (state IN ('saved', 'discarded')),
    document_id UUID        NULL REFERENCES agent_documents(id) ON DELETE SET NULL,
    version     INTEGER     NULL CHECK (version >= 1),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, turn)
);
