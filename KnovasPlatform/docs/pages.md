# Seiten: pages built in the AI center

A **page** is a custom view ([custom-views.md](custom-views.md)) that an AI center thread wrote for a person and the
person saved. Its files live in the Platform's database instead of the views folder; everything else is the custom
views': the locked frame, the policy, the bridge and the read (the manifest's types and facts, as the person who opens
the page). Plan and decisions: KnowledgeBase `docs/epics/SS-1612/` (AI center E16).

## How a page comes about

1. A person asks a thread in «KI-Chat» or «KI-Threads» for a page ("show me our data flows per entry point").
2. The thread looks up the types it needs (`brain_map`) and calls `propose_page` with a manifest and files. The
   Agents service offers that tool only to an agent whose roles may use it (`may_use TOOL-propose-page`), and refuses
   a page that reads a type or fact the agent cannot see (`reads_beyond_agent_roles`). What an agent can build
   depends on its roles.
3. The thread asks with the card **Seite prüfen** (`page_review`). «Vorschau öffnen» shows exactly that proposal
   under «Eigene Ansichten» (`/custom-views/draft-<thread>-<digest>`), read as the person.
4. «Speichern» stores exactly the reviewed bundle (the Platform recomputes its digest) as a new page, or as the next
   version of the page that thread saved before, and records a `Page` node in the Brain, written as the person
   (`owned_by` the person, `coded_by` the agent). «Änderungen wünschen» sends the person's words back to the thread.

## Who sees a page

| Who | Sees |
|---|---|
| The person who saved it | every version; the current one on screen; roll back, share request, retire |
| People with a Platform role it is shared with | only the version an administrator approved, until it is taken back |
| An administrator | the open share requests; previews and approves or declines exactly the requested version and roles (an approval sends both; a request changed since is refused) |
| Anyone else | nothing (404, as for a view that does not exist) |

A shared page still reads the Brain as the person who opens it: sharing gives the code, never data.

## The library

`/seiten` lists the person's pages and the pages shared with them: open, versions, roll back, «Freigabe beantragen»
(with some of the person's own roles), «Freigabe zurücknehmen», «Stilllegen», «Im Brain eintragen» (when the Brain
write failed). Administrators also see «Freigaben, die auf Sie warten».

## Rules for a page's code (the page kit)

The rules of [custom-views.md](custom-views.md), sections 4 to 7, plus:

- No `links` in the manifest: a page cannot open outside addresses.
- `roles` stays empty: who sees the page is decided in the Platform.
- At most 12 files, 256 KiB a file, 768 KiB a page.
- Read with `knovas.read({type, facts, where, linked, links, limit})` and draw with DOM methods and `textContent`.
  The frame enforces Trusted Types: `innerHTML` throws, and a `<style>` built by script is refused. Style with the
  page's own `.css` file; set single properties through `element.style`.

**Example:** [`../examples/pages/datenfluesse/`](../examples/pages/datenfluesse/), the data flows of the Brain
(entry points, hops, their ends per environment, proof) read with `knovas.read`. It is a valid page bundle and a
valid folder view; an agent may start from it.

## Switches

`CUSTOM_VIEWS_ENABLED=true`, `CUSTOM_VIEWS_PAGES_ENABLED=true`, `AGENTS_VIEW_ENABLED=true` and
`ONTOLOGY_SOURCE=graph`. Pages need no views folder. Migration `0030_pages` adds two tables (`pages`,
`page_versions`) and changes nothing else.

## Audit

`page.saved`, `page.rolled_back`, `page.share_requested`, `page.share_approved`, `page.share_declined`,
`page.unshared`, `page.retired` in `audit_log` (ids, versions, digests, roles; never file content); each read of a page
is `custom_view.read` with the page's view id.
