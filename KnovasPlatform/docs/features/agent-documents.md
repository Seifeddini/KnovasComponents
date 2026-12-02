# Dokumente: documents written by AI agents

For administrators of a Platform installation. State 2 December 2026, plan
[`docs/superpowers/plans/2026-12-02-agent-documents.md`](../../../docs/superpowers/plans/2026-12-02-agent-documents.md)
(bet `BET-2026-11-brain-builder`).

AI agents and people write Markdown documents in the Platform. A document opens as a formatted page, is edited
beside a live preview, keeps every earlier version, and downloads as a `.md` file. The Brain ingests it, so search
and the Knovas Assistent find it.

## Switching it on

In `knovas.env`:

```sh
AGENT_DOCUMENTS_ENABLED=true
```

Then `./scripts/start.sh`. The menu shows **Dokumente**. It needs personal accounts (the default). While the switch is
off, nothing of the feature is reachable.

## Where the documents are

Each version is one file, `/app/data/agent-documents/<document id>/<version>.md`, on the Platform's data volume
(`docbridge_integration_data`). A GitHub update or a new image never touches it. **Back up that volume**; the
database (titles, folders, authors, versions) and the files belong together.

A file changed on the server by hand is refused when someone opens it ("beschädigt"), never shown: the database
holds each version's checksum.

## What people and agents can do

- **List, open, download** any document; filter by folder.
- **Neues Dokument**: a title, a folder (lower-case letters, digits and dashes; `allgemein` by default) and the text.
- **Bearbeiten**: the text beside its preview. Saving makes a new version. If someone else saved in the meantime,
  the save is refused with a note, so nobody overwrites another person's change unseen.
- **Fassungen**: every version with its author and date; open one, or **Wiederherstellen** it (that saves its text as
  a new version).
- **Dokument löschen**: removes the document, its versions and its files.
- **Ask the Knovas Assistent to write one** (answer mode «Wissensgraph»): "write a one-page summary of …". It looks up
  what it needs, writes ordinary Markdown and shows a preview in the chat with **Speichern** and **Verwerfen**. Only
  «Speichern» puts it into `allgemein`, from where the Brain ingests it like every document here. "Make it shorter" gives
  a new draft; saving that adds a version, or a document of its own when someone changed the saved one meanwhile. Facts
  from the company's data carry a source number and the document ends with its sources; the preview names numbers that
  stand in none of them and counts paragraphs without a source. That is a help, not a check: read it before saving.
  A source in an answer that is such a document is marked «vom Assistenten erstellt».
- **Als Dokument speichern** on a chat of the Knovas Assistent: the assistant writes the chat (questions, statements
  with their reference numbers, quotes, the list of sources) as a document in `allgemein`, for the person signed in.
  The sources are recorded with the version.

Agents may create and edit; deleting and restoring are for people. Limits: 500 KB of text per document, 60 saves per
agent per hour.

## Access rights: not yet switched on

The design is that Knovas holds every rule and the Platform asks Knovas for a signed pass before every action. That
Knovas side is not built yet (founders' decision of 2 December 2026). Until it is:

- **every signed-in person sees and changes every document**;
- in the Brain, documents are **without an access group**, so everyone who can search finds them, unless you put a
  folder rule on `agent-documents/` (or on one folder, `agent-documents/<folder>/`) under Verwaltung →
  Zugriffsgruppen → Ordnerregeln.

The list page says so. There is no setting that changes this; the check is switched on by an update.

## The record

Every action and every refusal writes a row in the audit log (`agent_document.list`, `.read`, `.download`, `.create`,
`.edit`, `.restore`, `.delete`) with the document's id and `"pass": "unchecked"` while the check is off. Never a
title or text.

## Into the Brain

About a minute after the last save, the Platform sends the newest version to the Brain as
`agent-documents/<folder>/<document id>`, sharing the tenant's upload budget with Experimente (2 documents a minute).
A deleted document is removed from the Brain the same way. A failed upload is tried again after five minutes.
