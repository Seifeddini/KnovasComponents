-- Agent documents (plan docs/superpowers/plans/2026-12-02-agent-documents.md, AD-2): Markdown documents that AI
-- agents and people write, view, edit and download in the Platform, and that the Brain ingests.
--
-- The text is not in the database. Each version is a file under the documents folder
-- (agent_documents/store.py: <root>/<document id>/<version>.md); a row here names it and holds its SHA-256, so a
-- file changed behind the Platform's back is refused when it is read.
--
-- No rights here (invariant I-4): no access group, no reader list, no folder rule. Who may do what is Knovas's to
-- decide; the Platform asks before every action (agent_documents/passes.py). A folder is a key in the document's
-- pointer (agent-documents/<folder>/<id>), the prefix a folder rule in Knovas governs.
--
-- A version is never changed or removed while its document exists: every save, also a restore, adds one
-- (invariant I-9). Deleting a document removes its files and versions at once; its row stays, marked deleted, until
-- the Brain's copy is removed (agent_documents/brain.py), and then goes too.
--
-- New tables only; no existing table changes.

CREATE TABLE IF NOT EXISTS agent_documents (
    id               UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    folder           VARCHAR(60)  NOT NULL CHECK (folder ~ '^[a-z0-9][a-z0-9-]{0,59}$'),
    title            VARCHAR(200) NOT NULL CHECK (length(title) > 0),
    current_version  INTEGER      NOT NULL CHECK (current_version >= 1),
    created_by_user  UUID         NULL REFERENCES users(id) ON DELETE SET NULL,
    created_by_agent VARCHAR(80)  NULL,
    created_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    -- The Brain's copy: the version it holds (0: none yet), and when it was last tried.
    brain_version    INTEGER      NOT NULL DEFAULT 0 CHECK (brain_version >= 0),
    brain_state      VARCHAR(10)  NOT NULL DEFAULT 'pending' CHECK (brain_state IN ('pending', 'uploaded', 'failed')),
    brain_tried_at   TIMESTAMPTZ  NULL,
    -- Deleted: its files are gone and nobody can open it; the row stays until the Brain's copy is removed.
    deleted_at       TIMESTAMPTZ  NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_documents_folder_updated
    ON agent_documents (folder, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_documents_brain_pending
    ON agent_documents (updated_at) WHERE brain_state = 'pending' OR deleted_at IS NOT NULL;

CREATE TABLE IF NOT EXISTS agent_document_versions (
    document_id   UUID        NOT NULL REFERENCES agent_documents(id) ON DELETE CASCADE,
    version       INTEGER     NOT NULL CHECK (version >= 1),
    -- Who wrote it: a person, an agent acting for a person, or an agent on its own. At least one.
    author_user   UUID        NULL REFERENCES users(id) ON DELETE SET NULL,
    author_agent  VARCHAR(80) NULL,
    sha256        CHAR(64)    NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes    INTEGER     NOT NULL CHECK (size_bytes >= 0),
    -- The documents the writer built this version from (pointers), for "rights follow the sources" (I-5).
    sources       JSONB       NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(sources) = 'array'),
    restored_from INTEGER     NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, version),
    CHECK (author_user IS NOT NULL OR author_agent IS NOT NULL)
);

-- "Saves of this agent in the last hour" (limit I-11).
CREATE INDEX IF NOT EXISTS idx_agent_document_versions_agent_created
    ON agent_document_versions (author_agent, created_at) WHERE author_agent IS NOT NULL;
