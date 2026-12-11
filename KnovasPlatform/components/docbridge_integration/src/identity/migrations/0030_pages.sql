-- «Seiten»: pages an AI center thread built and the person saved (SS-1612 E16 S1/S4; plan in the KnowledgeBase
-- repository, docs/epics/SS-1612/).
--
-- A page is a custom view (DEC-0073) whose files come from this database instead of the views folder: a manifest
-- (title, entry, scripts, styles, the types and facts it reads) and its text files. Each save is a new version,
-- named by the sha256 of its canonical JSON (the digest the person approved on the «page review» card). Code only:
-- a page holds no Brain content. What it shows is read at view time, as the viewer, through the custom views' read
-- (manifest reads ∩ the viewer's own rights).
--
-- Who sees a page (D2, assumed 11 Dec 2026): the owner sees the current version. A page is shared with Platform
-- roles only once an administrator approved one version for them (shared_version, shared_roles); the others see
-- exactly that version, whatever the owner saves later. A retired page is seen by nobody; its rows stay.
--
-- The Brain's Page node (type Page, key PAGE-<uuid>) records the page as knowledge: who owns it, which agent coded
-- it, what it reads. brain_written says whether that node is up to date with this row.
--
-- New tables only: no existing table, column, index, constraint or trigger changes. One installation per database,
-- as in the rest of identity/: no tenant column.

CREATE TABLE IF NOT EXISTS pages (
    id                     UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id          UUID         NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    owner_person           TEXT         NOT NULL CHECK (owner_person ~ '^PERS-[A-Za-z0-9._-]{1,120}$'),
    title                  VARCHAR(120) NOT NULL CHECK (length(btrim(title)) > 0),
    status                 VARCHAR(8)   NOT NULL DEFAULT 'saved' CHECK (status IN ('saved', 'shared', 'retired')),
    current_version        INTEGER      NOT NULL CHECK (current_version >= 1),
    -- The thread that built it: later saves from the same thread are new versions of this page.
    thread_id              UUID         NOT NULL,
    shared_version         INTEGER      NULL CHECK (shared_version >= 1),
    shared_roles           TEXT[]       NOT NULL DEFAULT '{}',
    shared_by              UUID         NULL REFERENCES users (id) ON DELETE SET NULL,
    shared_at              TIMESTAMPTZ  NULL,
    -- An open request to share one version with some roles; an administrator approves or declines it.
    share_request_version  INTEGER      NULL CHECK (share_request_version >= 1),
    share_request_roles    TEXT[]       NOT NULL DEFAULT '{}',
    share_requested_at     TIMESTAMPTZ  NULL,
    brain_written          BOOLEAN      NOT NULL DEFAULT false,
    created_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CHECK ((status = 'shared') = (shared_version IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_pages_thread ON pages (thread_id, owner_user_id);
CREATE INDEX IF NOT EXISTS idx_pages_owner ON pages (owner_user_id);
CREATE INDEX IF NOT EXISTS idx_pages_share_request ON pages (share_requested_at) WHERE share_request_version IS NOT NULL;

CREATE TABLE IF NOT EXISTS page_versions (
    page_id     UUID         NOT NULL REFERENCES pages (id) ON DELETE CASCADE,
    version     INTEGER      NOT NULL CHECK (version >= 1),
    digest      CHAR(64)     NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    manifest    JSONB        NOT NULL,
    files       JSONB        NOT NULL,
    coded_by    TEXT         NOT NULL CHECK (coded_by ~ '^AGENT-[A-Za-z0-9._-]{1,120}$'),
    saved_by    UUID         NULL REFERENCES users (id) ON DELETE SET NULL,
    saved_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (page_id, version),
    UNIQUE (page_id, digest)
);
