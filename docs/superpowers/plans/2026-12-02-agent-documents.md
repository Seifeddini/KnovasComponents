# Plan: agent documents (draft)

| | |
|---|---|
| Item | `FEAT-2026-12-02-agent-documents`, bet `BET-2026-11-brain-builder` (named by the founders, 2026-12-02) |
| Decisions | D1 to D13 below, recorded as one `DEC-…` in AD-0 |
| Jira | Knovas side (AD-0 contract, AD-1, AD-6): epic SS-1224 |
| Class | critical (access rights, a signing key, the certificates bundle, a migration). Management approves before AD-1; both founders before production. |
| Repos | KnowledgeBase (Knovas Core, the gateway), KnovasComponents (the Platform) |

## Decisions (founders, 2026-12-02)

- **D1** Agents write Markdown documents. People view, edit and download them, and the Brain ingests them.
- **D2** Knovas Core holds every rule. The Platform only enforces them.
- **D3** Every action on a document needs a **pass** signed by Knovas. A pass is valid for 10 minutes.
- **D4** If Knovas can't be reached, everything is refused.
- **D5** Knovas keeps a record of every pass: who, which document, which action, and when.
- **D6** Outside agents (through the Knovas gateway) may write.
- **D7** A new folder automatically gets the rights of whoever creates it. Only administrators can change them afterwards.
- **D8** Agents may change documents that people have edited.
- **D9** Limits per agent apply (the values are in I-11).
- **D10** A document is readable only by people who may read both its folder and every one of its sources.
- **D11** The Platform side is built first, **with the check off**: until the Knovas side (SS-1224) exists,
  `require_pass` grants every signed-in, active person every action (an agent: `create` and `edit`), and every pass
  says it was not checked. The switch is a constant in code (`passes.CHECKED_BY_KNOVAS`), not a setting.
- **D12** The limits of I-11 are confirmed: 500 KB per document, 60 saves per agent per hour.
- **D13** Tests for the Platform side are written with the code (no frozen tests before it), for this build.

## Invariants

Each invariant gets a frozen acceptance test before anything is built.

- **I-1 One check.** Every Platform route that lists, reads, downloads, creates, edits, restores or deletes an agent
  document calls `require_pass(subject, target, action)` before it touches a file. A test enumerates the module's routes
  and fails on any route that doesn't call it.
- **I-2 What a pass is.**
  - It is Ed25519, signed by a Knovas key from the certificates bundle. The algorithm is fixed and never read from the
    token.
  - `typ` is `knovas-docpass+jws`, and `tid` is this tenant.
  - Subject, agent, document(s) and action equal those of the request.
  - `exp − iat` ≤ 600 s.
  - Knovas signs only a yes; anything else counts as no.
  - A pass may be reused for the same subject, target and action until it expires.
- **I-3 Refuse on any failure.** The Platform refuses when Knovas can't be reached, takes longer than 5 s, sends a
  malformed answer, or uses an unknown key.
  - No setting, flag, environment variable, administrator override or "dev mode" turns the check off.
  - Tests use a test key and a fake Core, never a bypass.
  - A test asserts the module reads no setting except the Core address and the key file.
- **I-4 No rules in the Platform.** The Platform stores no access groups for documents or folders. It never sends
  groups when it uploads an agent document; Core attaches the rights from its own record.
- **I-5 Rights follow sources** (D10). A document's readers = the folder's readers ∩ the readers of every source, by
  Core's existing dedup rule.
  - The sources are the ones the writer declares, plus everything that agent read through Knovas in the last 10 minutes.
  - If no reader remains, the save is refused.
  - A folder's rights (D7): a person's own groups; for an agent, its roles' groups narrowed to its person.
- **I-6 Knovas never connects to the client's server.** Writes from outside agents wait in Core. The Platform
  fetches them and needs a pass for each one.
- **I-7 Files stay in one place.** Files live only under `/app/data/agent-documents/`, named by a generated id.
  Titles and anything an agent sends never become part of a path.
- **I-8 Safe display.** Text is escaped before it is formatted (the rule in `markdown.js`). No raw HTML; links only
  `http(s):` and `mailto:`.
- **I-9 No lost edits.**
  - A save names the version it started from. If another save came first, it is refused.
  - Every save is a new version, and a restore is a new save.
- **I-10 Everything is recorded.** The Platform writes an audit row for every action and every refusal. Core keeps a
  record of every pass (D5).
- **I-11 Fixed limits.** These are constants in the contract, not settings:
  - the text is at most 500 KB;
  - each agent makes at most 60 saves per hour;
  - Brain uploads share the tenant's existing per-minute budget.

## Contract

`contracts/agent-documents/` lives in both repositories, with a `contracts.lock` (sha-256) in each, and a test in each
fails on a mismatch. Changing the contract takes a new `DEC-…` and a change to both repositories in step.

It fixes:

- the pass;
- the actions: `list read download create edit restore delete`. Agents get `create` and `edit` only;
- the Core calls:
  - a pass for one document;
  - a pass for a list of up to 200 documents;
  - registering a folder or document, where Core answers with the rights it decided;
  - the outside-agent inbox (fetch, report the result);
  - ingest with `rights_from: registered` instead of `access_groups`;
- the inbox item;
- the limits;
- the error codes.

## Work packages

Each package gets:

- its own work order, branch and worktree;
- frozen tests first, written by the coordinator, with their blob ids added to `docs/platform-mvp/frozen-tests.txt`;
- one building session and a fresh verifying session;
- docs, its card and the management page updated in the same change.

| # | Repo | Builds | After |
|---|---|---|---|
| AD-0 | both | `DEC-…`, this FEAT in KnowledgeBase, contract and lock, card `L2-PLATFORM-AGENT-DOCS` (I-1 to I-11 as contract lines), frozen tests, management approval | bet named |
| AD-1 | KnowledgeBase | signing key and its rotation; passes (one, list); the pass record; folder and document rights (D7, I-5); ingest by registered rights | AD-0 |
| AD-2 | KnovasComponents | the key in the certificates bundle and its check in `setup.sh`; `require_pass`; migration `0029_agent_documents` (folders, documents, versions: no rights columns); the storage volume; the audit; client notice (D4, D5) | AD-1 |
| AD-3 | KnovasComponents | pages: list, view, edit with preview, versions, restore, download | AD-2 |
| AD-4 | KnovasComponents | the Knovas Assistant's "save as document" and edit | AD-2 |
| AD-5 | KnovasComponents | upload to the Brain after a save (debounced), removal on delete | AD-2 |
| AD-6 | both | gateway tools `create_document`, `edit_document`; the Core inbox; the Platform fetches it every 10 s | AD-1, AD-2 |

## Guards against drift

- The verifier runs the check in `frozen-tests.txt`. A builder never edits a frozen test.
- The contract lock is kept in both repositories.
- A package changes only the paths of its card (`map-check --scope touched`).
- There is no switch that turns the check off (I-3's test).
- **One word:** "pass" (code: `docpass`). Not "approval", which already means the four-eyes «Freigaben» and the
  Builder's approvals, and not "permit" (`identity/approvals.py`).
- **Stop instead of guessing:** anything outside this plan or the contract, a new setting, or two failed gate attempts
  ends the run with a decision request.
- **Out of scope; refuse:**
  - other file types;
  - PDF or Word export;
  - live co-editing;
  - passes for search hits or for originals on the share;
  - agents deleting documents.

## Where it stands (2026-12-02)

Built on branch `cl/practical-dirac-4uo5u8`, not yet verified by a fresh session:

- AD-2 (without the key and the bundle check: no Knovas key exists yet), AD-3, AD-5, and AD-4 as "Als Dokument
  speichern" on a chat of the Knovas Assistent (the assistant writes the chat for the signed-in person).
- Code: `KnovasPlatform/components/docbridge_integration/src/agent_documents/`, the routes
  `web_interface/agent_documents_routes.py`, migration `0029_agent_documents.sql`; tests
  `tests/test_agent_documents.py`; guide `KnovasPlatform/docs/features/agent-documents.md`.
- AD-4 also (the founder, 2026-12-02): the assistant writes documents itself (`assistant/drafting.py`, tool
  `write_document`, mode «Wissensgraph»), previewed in the chat and saved by the person (`agent_documents/drafts.py`,
  migration `0031_agent_document_drafts.sql`). Its tests (`tests/test_agent_document_drafts.py`) were not run.
- Off unless `AGENT_DOCUMENTS_ENABLED=true`.

Not built: AD-0 (contract, card, `DEC-…`), AD-1 and AD-6 (SS-1224). With the check off (D11), I-2, I-3 and I-5 do not
hold yet; I-4 holds because the Platform sends no groups, so documents are unrestricted in the Brain unless a folder
rule on `agent-documents/` restricts them.

## Open

- AD-0: the contract, the card `L2-PLATFORM-AGENT-DOCS` and the `DEC-…` record.
