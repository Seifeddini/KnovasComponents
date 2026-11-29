# Document administration and folder access rules

The administration console (sidebar entry **Verwaltung**, visible to users
holding the `admin` role) has three tabs: **Personen**, **Dokumente** and
**Zugriffsgruppen**. This page describes the last two and the access model
behind them.

Design: `docs/superpowers/specs/2026-08-29-admin-document-rbac-design.md`.
Backend invariant: GI-ACCESSROLES-10 (folder indirection preserves
visibility), checked by the Alloy model `document_acl_filter.als` in
KnowledgeBase.

## Dokumente

Lists every document the tenant has uploaded — **as far as the signed-in
administrator may see it**. Ethical walls bind the administrator too (design
decision D1): a document the administrator's own access groups exclude does
not appear here, and there is no "show everything" switch anywhere in the
console. The count shown above the list is the backend's aggregate for the
active filter, not the number of rows loaded.

Filters: folder prefix, access group, *nur ohne Gruppe* (unrestricted
documents) and *nur Konflikte* (see Deduplication below).

### Per-document access

Select one or more rows, tick the groups in *Auswahl einer Zugriffsgruppe
zuordnen*, and submit. Semantics:

- **Replace, not merge.** The selected documents end up with exactly the
  ticked groups. Ticking nothing releases them (unrestricted).
- **You may only assign groups you dominate.** The backend refuses a group
  outside the administrator's own subtree, and the console never asks for a
  system principal to get around that.
- Every change is audited (`document.acl_changed`) with the acting
  administrator, the pointers and the resulting groups.

### Gesamten Bestand löschen

At the foot of the Dokumente tab: erases every document of the tenant at
Knovas (`DELETE /secured/delete_all_documents`). There is no undo. The
administrator types the tenant id shown on the page; a mistyped id never
leaves the Platform. The purge is a guarded action (`purge_all_documents`,
see Freigaben): an administrator acting alone runs it at once, in strict mode
it is queued and runs when a second person confirms it on the Freigaben tab.
Both paths go through `execute_corpus_purge`
(`src/web_interface/admin_documents.py`), so they say the same thing and leave
the same record.

The console says "nothing was deleted" only when that is known, and
otherwise says what Knovas's answer stands for (SS-1099, SS-1166; the
answers are Knovas's `Secure_API.md`, "Delete all documents"):

| Knovas answers | The documents | The console says | Audit entry (outcome) | A Freigaben request |
|---|---|---|---|---|
| 200 (even when its body is cut or unreadable) | all deleted | *Der gesamte Dokumentbestand dieses Mandanten wurde geloescht.* | `documents.purged_all` (`ok`) | executed |
| 500 `TENANT_PURGE_INCOMPLETE`, or any error with `documents_removed: true`, or an older Knovas's 200 with `-1` for a table | gone from search; the categories in `failed_steps` still hold records | *Die Dokumente sind aus der Suche entfernt, die Löschung ist aber nicht vollständig (offen: Dokumentfelder, Uploads). Bitte die Löschung erneut ausführen: das ist sicher, schliesst die Löschung ab und löscht auch alles, was seither hochgeladen wurde.* | `documents.purge_incomplete` (`error`), with `failed_steps` | stays approved; *Ausführen* finishes it |
| 503 `TENANT_PURGE_BUSY` | this request deleted nothing (another purge may be running) | *Diese Anfrage hat nichts gelöscht: … Wie weit eine frühere Löschung ist, zeigt die Dokumentliste. Bitte in N Sekunden erneut versuchen.* (N from `Retry-After`; 60 without one) | `documents.purge_refused` (`denied`) | stays approved |
| no answer (read timeout, connection broken after sending), a 5xx without `documents_removed` (an older Knovas's `INTERNAL_ERROR` among them: it can follow a deleted search index), a 2xx other than 200, a 3xx, or an error the client does not know | not known | *… Ob gelöscht wurde, ist offen: die Dokumentliste zeigt den Stand. Bitte erneut ausführen oder Knovas kontaktieren; ein erneuter Lauf löscht auch alles, was seither hochgeladen wurde.* | `documents.purge_outcome_open` (`error`) | stays approved |
| `documents_removed: false`, a 4xx (a refused confirmation, 429), or a request that provably never left (no connection, a server certificate that failed verification, nobody signed in) | nothing deleted | *Der Bestand wurde NICHT geloescht — …* | `documents.purge_failed` (`error`) | stays approved |

- **The page is a redirect.** The purge answers `303` to `/admin/documents`
  with the sentence above shown once (Post/Redirect/Get): the inventory page,
  which reads Knovas again, is not part of the purge's wait, and reloading it
  does not send the purge again.
- **Running it again is safe**, and it also deletes everything uploaded
  since. Knovas finishes an incomplete purge, and answers 200 on a tenant that
  is already empty. The console never repeats the call on its own: it is sent
  exactly once, whatever comes back.
- **Every attempt is on record**, with `via: alone` (an administrator acting
  alone; a completed or incomplete purge also writes `approval.bypassed`) or
  `via: approval`. The entries hold step categories, flags, codes and counts,
  never a document's name. `failed_steps` is never empty: `unbekannt` stands
  for steps Knovas did not name, or named in a form that is not a list of
  strings.
- **Step categories** read in German on the page: `document_records`
  (Dokumentdatensätze), `document_fields` (Dokumentfelder),
  `knowledge_graph_links` (Verknüpfungen im Wissensgraphen), `source_links`
  (Verknüpfungen zu den Quellen), `change_sets` (Änderungssätze), `uploads`
  (Uploads), `summaries` (Zusammenfassungen), `search_index` (Suchindex).
  Anything else, such as an older Knovas's `postgres:<table>`, is shown as it
  is.
- **An approved request does not expire.** Its row on the Freigaben tab shows
  the last attempt, when and by whom it was made, and how it ended
  (`approval.execution_failed`), so an old approval is not carried out blindly.

**Waiting.** Knovas waits up to about 20 s for uploads that are being stored
before it deletes anything, then deletes. So the purge alone waits
`api.purge_read_timeout` (`SEMANTIX_PURGE_READ_TIMEOUT`, default 150 s, clamped
to 30 to 160 s; connecting at most 10 s) instead of the ordinary
`SEMANTIX_HTTP_READ_TIMEOUT`. The limit is nginx's: every nginx in front of
docbridge-web answers 504 after `proxy_read_timeout` (180 s) while the request
goes on, whereas gunicorn's gthread worker does not end a long request.
Connect plus the largest read timeout plus 10 s for the audit entries and the
redirect fit under it (`tests/test_web_timeouts.py` pins that against every
nginx conf); raising nginx's timeout does not raise the cap.

## Zugriffsgruppen

The group tree, and the **Ordnerregeln** (folder rules).

### Ordnerregeln

A folder rule maps a pointer prefix (for example `rc-sync/mandate/muster/`)
to a set of groups.

- **Longest matching prefix wins.** A rule on `rc-sync/mandate/` and a rule
  on `rc-sync/mandate/muster/` both exist; a document under `muster/` is
  governed by the more specific one.
- **New documents inherit at ingest.** A document filed under a governed
  prefix is born with that rule; it is never ingested unrestricted and then
  repaired.
- **Changing a rule is one write and takes effect immediately.** Documents
  carry a reference to the rule, not a copy of its groups, so re-classifying a
  folder rewrites one row. This is the point of the design and the screen says
  so.
- **Existing documents adopt a rule only through a backfill.** Documents that
  were ingested before the rule existed keep their own ACL until a backfill
  runs. The backfill is streaming and resumable and reports progress; a
  partially applied rule is never shown as applied.

### Deduplication

Identical content filed in two folders is **one document with one ACL**.
Where two folder rules would govern the same content, the most restrictive
applies. Where the two rules leave **no reader at all**, the document is
parked as a conflict for a human decision rather than silently released or
silently hidden. The *nur Konflikte* filter on the Dokumente tab finds those.

## Freigaben (four-eyes)

Access changes made in the console — per-document groups, folder rules — and
the purge of the whole corpus are guarded actions. Whether they run
immediately depends on who acts:

- **An administrator acts alone**, by decision (2026-08-14). The change runs and
  an `approval.bypassed` row records who did what. The Freigaben tab lists these
  under *Umgehungen durch Administratoren*; they are never hidden.
- **Strict mode** (*Strikt* on the Freigaben tab) makes administrators queue like
  everyone else.
- A queued request waits for a second person holding the `approver` or `admin`
  role. The requester cannot confirm their own. On approval the console carries
  the change out and marks the request executed; on rejection the reason is kept.
- An approved request whose execution failed, or whose kind the console cannot
  execute, stays visible on the Freigaben tab under *Freigegeben, noch nicht
  ausgeführt*, with an *Ausführen* button to retry where the console can
  execute it.
- Requests expire after 24 hours.

Every guarded action the console offers today is administrator-only, so with
the bypass on nothing ever queues; the control is effective only in strict
mode (*Strikt* on the Freigaben tab). Say that to a buyer rather than letting
the word four-eyes imply more.

## Knovas Connector

`sources[].access_groups` in the sync request assigns groups to every
document ingested from that source, and Knovas Connector passes them to
`/secured/init_document_transmission` so the documents are born walled.
Omit the key for unrestricted folders; an empty array is treated as omitted so
that a backend folder rule can still apply.

**Caveat — `sequential_subfolders`.** With that option enabled,
Knovas Connector processes exactly one source per cycle and logs a warning if
more than one is configured. Per-source `access_groups` still apply, but only
the first source is walked, so put the walled folder in its own sync
configuration rather than relying on a second source entry.

## Ingestion

The Ingestion tab (`admin` and `ingestion_manager`) edits one profile: folders
with their access groups, file kinds, schedule, throughput, age cut-off. Folders
are picked from a tree of the watch root (expand for children, *Hinzufügen* to
put a path on the profile); paths are not typed. *Vorschau*
asks Knovas Connector what each folder holds without saving anything.
*Speichern und übertragen* compiles the profile into the two Knovas Connector
documents, validates both against their schemas, saves a new version and pushes
config-then-folders; if the folder list is refused, the previous config is put
back. Every version stays; *Wiederherstellen* copies an old one forward.

**What übertragen got you.** The notice names one of three outcomes, because
reaching Knovas Connector and running are not the same thing. *Abgleich
gestartet* -- the scheduler was idle and has been started, and the new folder
list is being indexed now. *Wird beim nächsten Durchlauf wirksam* -- a worker is
already running; it re-reads the folder list and the schedule at the top of its
next cycle, so the change lands then, not this second. *Der Abgleich wird von
Hand gestartet* -- the profile is stored on Knovas Connector but nothing is
running: that is what the *Nur wenn ich starte* schedule means, and the
administrator starts and stops the worker with the Start and Anhalten buttons on
this tab. The same sentence appears with *Start fehlgeschlagen: ...* appended
when the profile arrived but starting the worker failed -- the profile is not
rolled back in that case, since undoing the schedule would leave it disagreeing
with the folder list that was already accepted.

Saving, restoring and stopping the sync are four-eyes guarded
(`ingestion_profile_change`); see Freigaben. Starting and previewing are not.
Approving an ingestion change is not enough to carry it out: Knovas Connector
admits only `admin` and `ingestion_manager`, so a pure `approver` who confirms
one is told that on the Freigaben row, and the request waits under *Freigegeben,
noch nicht ausgeführt* until an admin or ingestion manager executes it. When the
approver holds one of those roles the change runs on their click. Either way the
version records both people -- `created_by` the requester, `approved_by` the
executor.

Knovas Connector accepts the administrator's own Platform-signed principal in
`X-Platform-Principal` (`RC_PLATFORM_BROKER_PUBKEY_PATH`); nobody needs a Knovas
employee token, a shell on the host, or `chmod`.

Knovas Connector must also have `RC_SYNC_CONFIG_API_ENABLED=true`: *Speichern und
übertragen* reads and writes `/sync/config`, and that API is off by default --
without it the push fails at its first call. The root `docker-compose.yml` sets it.

**Neu extrahieren.** After an extractor upgrade the tab shows *N Dokumente
mit älterer Extraktion*: the Knovas Connector's `/sync/status` →
`extraction.outdated`, the documents whose extraction stamp (knovas-extract
version and git commit, PDF and DOCX text modes, the OCR engine in force --
`off` while OCR is disabled -- and its languages, DPI, sentence gate) is not
the current one. Only an `admin` gets the *Neu extrahieren* button
(`POST /admin/ingestion/reextract`). The first click shows count, cost and
duration — computed like a field change's, with the Connector's
`RC_REEXTRACT_PER_CYCLE` — and nothing is queued until that confirmation,
which carries the count it showed, is sent; a count that grew since is
confirmed again. The Connector then re-extracts at most that many documents
per cycle and uploads only those whose text, page numbers, fields, title or
description changed — each such upload is billed; the first round after the
release that introduced this uploads all of them, since no comparison hash
exists yet -- except a scan the cycle's OCR budget would read less completely
than the text Knovas holds: it is not sent (`extraction.kept`), and
`scripts/backfill_partial_ocr.py` brings a still-partial one up with its larger
budget. The request is audited as `ingestion.reextract_requeued` with
counts only. An older Connector is named: *Knovas Connector zu alt – bitte
aktualisieren*.

## Scale

The Dokumente list pages by **keyset cursor**: the backend returns
`next_after`, the browser hands it straight back for the next page. There is
no page number and no total page count, deliberately — an offset walk fails
on a large tenant, and the console must never hold the corpus. The screen
holds one page at a time.

## What is not enforced yet

Until the principal assertion is minted on every Knovas call and verified by
the backend (SS-340, SS-342, SS-343), search still resolves every request as
unasserted and returns unrestricted documents only. Rules and ACLs set here
are recorded and will take effect once that chain is live. The console must
not be read as proof of enforcement before then — see REQ-A4 on SS-326.
