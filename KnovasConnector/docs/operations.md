# Operations

Day-to-day curl examples: [local-commands.md](local-commands.md). First-time setup: [SETUP.md](SETUP.md).

## Health

`GET /health` is unauthenticated. Use for load balancers and Knovas admin probes.

- HTTP **200** — `"status":"ok"`; config, watch roots, and scheduler checks are healthy.
- HTTP **503** — `"status":"degraded"`; inspect `checks` (missing env, unreadable watch roots, or scheduler error) before routing traffic.

## Metrics

`GET /metrics` exposes Prometheus format. Unauthenticated — restrict at the network edge if needed.

Document fields add four counters (see [Document fields](#document-fields)). Every label value comes from a closed set, anything else counts as `other`, so no field key, value, path or pointer can become a label.

Extraction adds four series, counted in the API process from what each extraction returns (the extraction child's own registry dies with it):

| Series | Labels | Meaning |
|--------|--------|---------|
| `rc_build_info` | `rc_version`, `knovas_extract_version`, `pdf_text_mode`, `docx_text_mode`, `ocr_engine` (`auto`, `tesserocr`, `cli`, `mupdf`; `off` while `RC_PDF_OCR_ENABLED=false`) | always 1, set at start |
| `rc_ocr_pages_total` | `result`: `ocr` (text from OCR), `failed` (OCR failed, the page stays empty), `skipped` (time budget, page cap, pixel cap or no OCR engine) | PDF pages |
| `rc_ocr_seconds_total` | — | wall-clock seconds knovas-extract spent on OCR |
| `rc_extract_warnings_total` | `class`: `ocr`, `layout`, `metadata`, `markdown`, `tables`, `sentences`, `other` | the library's warnings by class, never their text; `ocr` includes the informational "OCR applied to N of M pages" line, so watch the `failed` and `skipped` results of `rc_ocr_pages_total` for trouble |

`GET /sync/status` names the same extractor and settings:

```json
"extraction": {"knovas_extract_version": "0.4.0a1", "knovas_extract_commit": "2c95cbc0a8e1cae072f0e0b6f63200d84a29a672", "pdf_text_mode": "layout", "docx_text_mode": "layout", "ocr_engine": "auto"}
```

`knovas_extract_commit` is the git commit the library was installed from (`null` for a release from PyPI): until 0.4.0a1 is on PyPI the images install a pinned commit, and two pins share the version string. The Platform's *Verwaltung → System* compares both (version and commit) with its own and warns when they differ.

## Logs

- Structured logs use file **basenames** only (not full paths).
- JWT, instance tokens, PEMs, and file contents are never logged.
- Document-field code logs codes and counts only (`doc_fields outcome=staged staged=3 warnings=2`): never a value, a template capture, a relative path or a pointer.

Docker logs:

```bash
docker compose logs -f knovas-connector
```

## Continuous sync

- Check `GET /sync/status` for `scheduler_state`, `last_run_at`, `files_synced_local`, and `document_sync` (`synced`, `pending`, `modified`, `excluded_max_age`).
- `files_processed` only increases when a full scheduler cycle completes (continuous mode may run one very long cycle over thousands of files). Prefer `files_synced_local` or `GET /sync/status?live=1` for progress while syncing.
- Use `GET /sync/status?live=1` for lightweight progress (`files_synced_local` from SQLite). Use `GET /sync/status?live=1&deep_scan=1` for a full corpus inventory (expensive on huge trees).
- Sync state is stored in **SQLite** (`.rc-sync-state.db` beside `RC_SYNC_STATE_PATH`). Legacy `.rc-sync-state.json` is imported once on first start and renamed to `.json.migrated`.

### Stop sync

Stop the **background worker** with `POST /sync/stop`. The RC API stays up; only continuous ingestion stops.

```bash
export RC_BASE=http://127.0.0.1:5001   # or your HTTPS edge URL

# Local bypass (no JWT) when RC_INTERNAL_LOCAL_BYPASS=true:
curl -sS -X POST "$RC_BASE/sync/stop" \
  -H "Content-Type: application/json" -d '{}'

# Production:
curl -sS -X POST "$RC_BASE/sync/stop" \
  -H "Authorization: Bearer $EMPLOYEE_JWT" \
  -H "Content-Type: application/json" -d '{}'

curl -sS "$RC_BASE/sync/status"
```

`/sync/stop` takes no arguments, but every state-changing RC route requires
`Content-Type: application/json` and a body — a bare POST returns
`400 {"error":"Request body must be JSON"}`. `GET /sync/status` is unaffected.

Confirm stop: `"scheduler_state": "not_running"` and `"worker_alive": false`.

The worker completes the **current file upload** before exiting (`pause_policy`: `finish_current_unit_then_pause`). Already-synced paths remain in SQLite; stopping does not roll back uploads.

To prevent sync from auto-starting after a container restart, set `"enabled": false` in `knovas_connector_sync.json` or leave `RC_SYNC_AUTO_START_CONTINUOUS=false` (default).

**Documents removed from the source** are removed from Knovas at the end of a complete scan (`ingestion.delete_on_remove`, on by default). A document is kept when the scan could not read it or a folder above it, because a dropped share or a changed permission looks the same as a deletion; the cycle then logs `document(s) NOT removed from Knovas` and reports the count in its errors. A folder that stays unreadable keeps its documents until it can be read again; a locked folder without tracked documents changes nothing.

**The deletion guard** (since 2026-11-30, SS-1184; GI-CONN-02) holds every removal of a cycle when the removals are more than `RC_DELETE_GUARD_MAX_SHARE` of the tracked documents (default 0.2) and at least `RC_DELETE_GUARD_MIN` of them (default 3) — the rule and defaults of brain-runner's guard — or when a source was read completely and came back empty (an unmounted share is an empty, readable mount point). Nothing is removed; the cycle logs `Deletion guard: n document(s) NOT removed from Knovas` and reports it in its errors, and `GET /sync/status` shows `removals_held` (`count`, `tracked`, `share`, `reasons`, `held_at`, `approved`; no path). A person who checked the source approves with `POST /sync/removals/approve {"count": n}`, naming the count shown (409 when nothing is held or the count differs); the next cycle removes exactly that set, and a set that changed meanwhile is held again with its new count. When every source is empty nothing is removed at all, as before. The empty-source rule reads folders; a Microsoft 365 source is covered by the share rule only.

**When the Platform runs the Knovas Connector**, a dry run lists the documents it would remove and reports their count as `retired`; an apply removes exactly those after its uploads. When the guard holds them the dry run and the apply report `held`, and the Platform shows the held plan on the connector's page: a person who may publish approves it with a reason (`approve_plan`) or rejects it (`reject_plan`). Until 2026-11-30 this mode removed nothing, so a document deleted at the source stayed searchable.

**Do not confuse** `POST /sync/stop` with `docker compose down` — the latter kills the container and may interrupt an in-flight upload. Stop the worker first, then restart or upgrade the image.

## Re-send what Knovas does not hold (reconcile)

Since SS-875. Between 29 October and 4 November 2026 Knovas answered uploads `200` and could not store them; the Knovas Connector recorded them as synced and never sent them again, so they are missing from search. `POST /sync/reconcile` finds such documents and re-sends only those, instead of resetting the whole sync state (which re-sends, and bills, everything).

It walks Knovas's document inventory (`GET /secured/documents`, every active document this connector's certificate may read, with all of its pointers), maps each tracked document to its identifier (`<identifier_prefix>/<relative path>`, as the upload does) and counts those Knovas does not hold. `since` / `until` (ISO 8601; a date alone is midnight UTC) limit it to documents uploaded in that window. Never uploaded documents (`skip:…`) are not counted.

1. **Dry run** — counts only, nothing changes:
   ```bash
   curl -sS -X POST "$RC_BASE/sync/reconcile" \
     -H "Authorization: Bearer $EMPLOYEE_JWT" -H "Content-Type: application/json" \
     -d '{"since": "2026-10-29", "until": "2026-11-05"}'
   # {"tracked": 51234, "in_window": 3120, "held_by_knovas": 410, "missing": 2710, "pages": 52}
   ```
2. **Apply** — repeat with the dry run's `missing` as `count`. Those documents are forgotten in the sync state (their OCR cache stays) and the worker wakes; the next cycles send them again within `max_files_per_cycle`. **Each is a billed upload.**
   ```bash
   curl -sS -X POST "$RC_BASE/sync/reconcile" \
     -H "Authorization: Bearer $EMPLOYEE_JWT" -H "Content-Type: application/json" \
     -d '{"since": "2026-10-29", "until": "2026-11-05", "count": 2710}'
   # {..., "missing": 2710, "requeued": 2710}
   ```
3. A second dry run after the cycles finished answers `"missing": 0`.

Refusals change nothing: `409 count_mismatch` (the count changed since the dry run: run it again), `409 no_sync_body` (no sync has run yet), `502 inventory_unreadable` (a page of the inventory failed: Knovas busy or unreachable; retry later). The inventory reads a bounded number of documents per request, so a large tenant takes many requests: run it outside business hours. Answers and logs carry counts only, never a path.

When `missing` is close to `in_window` although Knovas was healthy for most of the window, check the certificate's view first (a certificate that may not read every document sees fewer): the re-sent documents are billed.

## Document fields

Configuration and costs: [configuration.md](configuration.md#per-source-document-fields-dokumentfelder). Since Knovas 1.5.0, document fields are on for every account; where Knovas has them off (or the server is older), the Knovas Connector still sends them where configured, the server ignores them, and nothing else changes.

### Status

`GET /sync/status` (authenticated) carries two additions — keys, codes and counts, never values:

```json
"capabilities": ["source_fields_v1", "field_templates_v1", "metadata_fields_v1", "fields_requeue_v1", "metadata_fields_v2"],
"doc_fields": {
  "enabled": true,
  "server": "accepted",
  "per_cycle": 100,
  "documents": {"with_fields": 1234, "pending_reupload": 56, "refused": 3, "not_accepted": 0, "reupload_failed": 1},
  "last_cycle": {"staged": 40, "not_accepted": 0, "cleared": 0, "none": 12,
                 "refused": {"unknown_field": 2}, "reupload_failed": {}, "rel_collisions": 0, "requeued": 0},
  "warnings": [{"code": "unresolved_entity", "key": "party", "count": 12},
               {"code": "ambiguous_date", "key": "document_date", "count": 1}],
  "dropped": {},
  "unknown_keys": ["mandat"],
  "suggest": {"mandat": ["mandant"]},
  "template_errors": {"field_template_invalid": 0}
}
```

- `capabilities` tells the Platform which sync-body keys this Knovas Connector understands; an older one reports none, and the Platform then refuses to push a profile that uses fields ("Der Knovas Connector ist zu alt").
- `metadata_fields_v2`: the sync body may carry the file-property items `keywords` and `document_status`; the Platform sends them only to a Knovas Connector that reports it.
- `enabled` is `RC_DOC_FIELDS`. `server` is `accepted` once an answer carried the fields echo (or a fields refusal, which also shows the feature is on), `not_accepted` when fields were sent and no echo came back (feature off at Knovas, or an older server), `unknown` before either. "Not accepted" never means "stored".
- `documents.pending_reupload` estimates the documents still to be re-sent: `fields_changed` from the last scan not yet done, plus those requeued since (before the first cycle after a start, the stored requeued rows). `refused`, `not_accepted` and `reupload_failed` are the stored outcomes. `server` follows the latest cycle that got an answer, so idle cycles do not turn it back to `unknown`.
- `unknown_keys` / `suggest` hold registry keys only (at most 20, from the last cycle): a configured key Knovas does not know, and the keys it suggests instead.
- `warnings` lists Knovas's upload warnings of the last cycle per code and field key, the most frequent first, at most 50. The key is the field's key, never a value or the warning's JSON path; what is not key-shaped is reported as `""`. Before this release the block was `{code: count}`; the `POST /sync` summary keeps that shape, and the metric `rc_doc_fields_warnings_total` stays per code.
- `document_sync.fields_changed` (also in `?live=1`) counts files whose content is synced but whose field configuration changed.

`/health` is unchanged (it is unauthenticated). A `POST /sync` answer adds `document_sync.fields_changed`, a per-transmission `fields` entry `{outcome, staged, warning_codes}` when the init carried fields, and a top-level `doc_fields` summary of the run.

Outcomes per document: `staged` (the echo came back), `cleared` (`{}` was sent and echoed: the document's upload-layer values were removed), `not_accepted` (fields sent, no echo), `refused:<code>` (indexed without fields after a refusal), `none` (nothing to send), `reupload_failed:<class>` (left the re-upload queue after `RC_FIELDS_REUPLOAD_MAX_ATTEMPTS`).

### Re-send on request

```bash
curl -sS -X POST "$RC_BASE/sync/doc-fields/requeue" \
  -H "Authorization: Bearer $EMPLOYEE_JWT" \
  -H "Content-Type: application/json" -d '{"outcome": "not_accepted"}'
# {"requeued": 140}
```

`outcome` is `not_accepted`, `refused`, `reupload_failed` or `all`; anything else is a 400. The matching documents the last cycle's scan reached become `fields_changed` and are re-sent within `RC_FIELDS_REUPLOAD_PER_CYCLE` per cycle (a document no scan visits again — a completed subfolder of a sequential import, a removed file kept by `delete_on_remove: false` — is not queued and keeps its outcome; before the first cycle after a start the request is not limited); a running worker starts its next cycle at once. Same authorization as `/sync/start` (the Platform's Ingestion tab offers it as *Erneut senden*). **Each re-sent document is a full, billed upload with a fresh extraction and OCR** — see [configuration.md](configuration.md#re-uploads-and-what-they-cost). Documents recorded `not_accepted` are queued automatically the first time Knovas answers with an echo, or when the hourly capability probe finds the feature on (those that cycle's scan reached; log line `doc_fields probe=on|off|unknown requeued=n`; see [configuration.md](configuration.md#re-uploads-and-what-they-cost)). A fields re-send that keeps failing never counts toward the extraction retries of `RC_EXTRACT_MAX_RETRIES`: Knovas already holds its text, so it is not recorded partial and leaves the queue as `reupload_failed:extract`.

### Metrics

| Counter | Labels |
|---------|--------|
| `rc_doc_fields_uploads_total{outcome}` | `staged`, `cleared`, `not_accepted`, `none`, `refused`, `reupload_failed`, `other` |
| `rc_doc_fields_refusals_total{code}` | `invalid_fields`, `unknown_field`, `ambiguous_field`, `fields_too_large`, `doc_fields_unavailable`, `doc_fields_ingest_unavailable`, `assertion_rejected`, `other` |
| `rc_doc_fields_warnings_total{code}` | the echo warning codes (`invalid_value`, `checksum_failed`, `type_mismatch`, `restricted_identifier`, `cap_exceeded`, `ambiguous_date`, `ambiguous_number`, `unresolved_entity`, `ambiguous_entity`, `key_looks_personal`), `other` |
| `rc_doc_fields_client_dropped_total{reason}` | values left out before sending: `system_key`, `value_too_long`, `cap_exceeded`, `too_large`, `invalid_value`, `other` |

### State

The SQLite `documents` table gains five columns (`fields_digest`, `fields_sent`, `fields_outcome`, `fields_warning_codes`, `fields_attempts`), added on first start; an older Knovas Connector ignores them. `fields_digest` is a hash of the configuration, never the values. Resetting the sync state (above) also forgets which documents had fields: the next full upload sends them again.

## Large corpora (100s of GB)

- Set **`sequential_subfolders`: true** in `knovas_connector_sync.json` when the sync source root contains many top-level folders (e.g. WinJur bucket dirs). RC processes **one subfolder per cycle**, then advances automatically when that folder has no pending uploads.
- Set `max_files_per_cycle` (e.g. 200–500) to cap uploads per cycle.
- Set `max_scan_entries_per_cycle` (e.g. 10000) to cap **directory visits** per cycle on slow SMB mounts (important when most files are unsupported types such as legacy `.doc`).
  **Only together with `sequential_subfolders`**, which keeps its place between cycles. Without it every cycle starts again at the top of the share, so on a share with more folders than the cap the same folders are read every time and the rest never — new documents there are not ingested, and nothing counts as an error. The scheduler state reads `scan_limit_reached`. For continuous sync of such a share set the cap to `0` (the whole share each cycle, backing off to `scan_interval_idle_max_seconds` while nothing changes); `./scripts/doctor.sh` prints the command.
- A `sequential_subfolders` pass ends (`subfolders_complete`) once every folder is done, and from then on nothing is read. It suits a one-time import of a large archive, not a share that keeps changing.
- Use a **24h sync window** (`00:00`–`23:59`) for initial backfill; the default is no longer limited to business hours.
- Use `scan_interval_idle_max_seconds` so steady-state rescans back off when nothing is pending.
- `POST /sync` responses cap `transmissions` (default 100 entries); counts in `document_sync` remain full.
- **Do not** use `GET /sync/status?deep_scan=1` on huge trees — it is capped by `max_scan_entries_per_cycle` but still runs in the HTTP worker. Prefer logs and `GET /sync/status?live=1`.
- Example scheduler config for WinJur: [config/knovas_connector_sync.winjur.example.json](../config/knovas_connector_sync.winjur.example.json).
- Uploads stream file parts (bounded RAM per file). Initial ingest wall-clock still depends on Knovas ingestion rate limits.

## Scanned PDFs (OCR)

Image pages of PDFs are ingested via Tesseract when knovas-extract 0.4 (per-page OCR) and `tesseract-ocr` are present in the RC image (`RC_PDF_OCR_ENABLED=true` by default; `RC_TESSERACT_LANG=deu+eng`). The tuning variables (`RC_OCR_*`, `RC_EXTRACT_*`, `RC_PDF_TEXT_MODE`) are listed in [configuration.md](configuration.md#extraction-ocr-and-page-markers).

**OCR settings the library refuses.** The Connector checks `RC_TESSERACT_LANG` (language packs joined by `+`), `RC_OCR_DPI` (30–1200), `RC_OCR_PAGE_TIMEOUT_SECONDS` and `RC_OCR_MAX_PAGES` (at least 1) itself and replaces an invalid value by its default, with one warning naming the setting. Should the library still refuse the OCR options, every PDF fails with `extraction configuration invalid: <setting>`: retried every cycle, never counted toward `RC_EXTRACT_MAX_RETRIES`, never parked or recorded partial. Correct the setting in `knovas.env`, then `./scripts/setup.sh && ./scripts/start.sh`.

`./scripts/doctor.sh` checks the OCR settings in `knovas.env` by the Knovas Connector's rules (`RC_TESSERACT_LANG` language packs joined by `+`, `RC_OCR_DPI` 30–1200, `RC_OCR_PAGE_TIMEOUT_SECONDS` and `RC_OCR_MAX_PAGES` at least 1) and names each invalid setting in its section about the Knovas Connector.

PDFs that failed with `no extractable text` before OCR was enabled were recorded as `skip:unconvertible` in SQLite. The extraction stamp covers the OCR switch, so once OCR is on they count as outdated and *Neu extrahieren* re-reads them ([Re-extraction after an extractor upgrade](#re-extraction-after-an-extractor-upgrade)). Otherwise they do not retry until those rows are removed:

```bash
sqlite3 /var/rc-state/.rc-sync-state.db \
  "DELETE FROM documents WHERE transmission_key_id LIKE 'skip:%';"
```

Then restart continuous sync or wait for the next cycle.

### Documents parked by the markdown expansion guard

Releases before 0.2.0 asked the extractor for markdown on every document. Its expansion guard raised `resource limit exceeded: markdown expansion ratio` on mixed PDFs (digital cover + scanned body) and on DOCX with large tables, and on `.eml`/`.msg` with HTML bodies, and the RC parked each such file as `skip:unconvertible` — forever. 0.2.0 no longer requests markdown. The SQLite state keeps only the `skip:` key, not the message, so the recipe re-queues every parked file of these types (one that is genuinely unconvertible is parked again after one extraction):

```bash
sqlite3 /var/rc-state/.rc-sync-state.db \
  "DELETE FROM documents WHERE transmission_key_id LIKE 'skip:%' AND (
     LOWER(relative_path) LIKE '%.pdf' OR LOWER(relative_path) LIKE '%.docx'
     OR LOWER(relative_path) LIKE '%.eml' OR LOWER(relative_path) LIKE '%.msg');"
```

The messages that identify the parked files are in the RC log (`Upload failed path=… error=resource limit exceeded: markdown expansion ratio …`). Then wait for the next cycle.

### Partial documents and the backfill

A document whose text landed only in part is recorded **partial**, not parked (GI-EXTRACT-02):

- the OCR page or time budget tripped on a long scan — the library returned the text pages with the skipped pages COUNTED (`ocr_pages_skipped`), the document was uploaded as is;
- OCR failed on some pages (`ocr_pages_failed`) — those pages are empty;
- no OCR engine was available: the pages that needed OCR are counted as skipped and the note says `ocr_backend: none` (`rc_ocr_backend_degraded_total` counts these documents);
- the extraction child was killed on the wall-clock ceiling or died (`extractor died (exit -9)`) `RC_EXTRACT_MAX_RETRIES` times in a row — note `extract_retries_exhausted`.

A born-digital PDF is never partial: knovas-extract 0.4 reports `ocr_backend: none` with zero skipped pages for it, which only says that no page needed OCR. The note carries `ocr_pages_skipped`, `ocr_pages_failed`, `ocr_pages`, `text_pages` and `ocr_backend` as far as the library reported them.

Notes `{"reason": "ocr_backend_none"}` were written by the rule before this release for exactly such born-digital PDFs; the backfill clears them without an upload (`cleared=` in its summary line).

A partial file is not re-uploaded by the incremental cycle (its fingerprint is stored; `document_sync` counts it as `synced`) but stays listed for the nightly pass. The pass sends a document again only while that helps, because every upload is billed: a result that is still partial with no fewer pages missing (a page that fails again, the pixel cap, no OCR engine) is noted `backfill_unchanged`, and later runs skip the document (`unchanged=` in the summary line). `--retry-unchanged` sends those again, for example once an OCR engine is installed; a file that changes is uploaded by the cycle and gets a fresh note. `POST /sync` responses carry `partial` on the transmission entry; `/metrics` has `rc_ocr_partial_total`, `rc_extract_retry_total`, `rc_ocr_backend_degraded_total`, `rc_skip_unconvertible_total`.

```bash
# what is recorded, nothing uploaded
docker compose --env-file knovas.env run --rm knovas-connector \
  python /app/scripts/backfill_partial_ocr.py --dry-run
# the pass: a budget trip is re-extracted with a 5000-page / 1800 s budget,
# failed OCR pages with a 120 s page timeout, exhausted retries with OCR
# disabled; a clean upload clears the note, an unchanged result is not re-sent
docker compose --env-file knovas.env run --rm knovas-connector \
  python /app/scripts/backfill_partial_ocr.py
```

Like the scan, the pass never follows a symbolic link: a partial file replaced by a link, or reached through a linked folder, is not read and counts as `missing=`, left for the prune like a removed file — the scan does not see it either.

Run it outside the sync window (one document at a time, full OCR). Inspect the notes directly: `sqlite3 /var/rc-state/.rc-sync-state.db "SELECT relative_path, note_json FROM partial_documents;"`. Removing a row from `partial_documents` forgets the note without touching the fingerprint.

### OCR disk cache

OCR output is cached per page image in `/var/rc-state/.rc-ocr-cache.db` (beside `RC_SYNC_STATE_PATH`, mode 0600, SQLite), so a re-sync of a synced folder, the backfill and the shadow run's second rendering perform no OCR for pages already seen. The key includes the engine, language, dpi and preprocessing fingerprint, so a changed `RC_OCR_ENGINE` or `RC_TESSERACT_LANG` never serves stale text.

- **Retention:** least-recently-used entries are evicted above `RC_OCR_CACHE_MAX_MB` (default 512 MiB). A document's entries are purged when it is removed from Knovas (pruned from the share, `remove_tracked`); an entry two documents share stays until the last of them goes.
- **Off-switch:** `RC_OCR_CACHE_MAX_MB=0` — no file is created and every lookup misses. Delete an existing file by hand after switching it off: `rm /var/rc-state/.rc-ocr-cache.db`.
- **Reset:** when you reset the sync state by hand (`DELETE FROM documents …`), remove the cache file as well; it is a copy of document text at rest and belongs to the same lifecycle. Code paths that reset the state (`SyncStateStore.reset_all`) drop it.
- The cache is opened only in the forked extraction child; the API worker never holds it open.

## Re-extraction after an extractor upgrade

Every upload records an **extraction stamp** — 16 hex characters of a hash over the installed knovas-extract version and its git commit (so a pin bump that keeps the version string still counts), `RC_PDF_TEXT_MODE`, `RC_DOCX_TEXT_MODE`, the OCR engine in force (`RC_OCR_ENGINE`, or `off` while `RC_PDF_OCR_ENABLED` is false, as `extraction.ocr_engine` reports it), `RC_TESSERACT_LANG`, `RC_OCR_DPI`, `RC_SENTENCE_EMIT_MAX_BYTES` and an internal schema number — and the sha256 of exactly what it carried (every part with its page and sentence number, the field values, title and description). A document whose stamp is not the current one — or that has none, because it was synced before this release — was produced by an **older extraction**: switching OCR on or adding a language makes the scans uploaded before outdated. Nothing is re-extracted by itself: every upload is billed. The backfill's one-off settings (its larger OCR budget, and OCR off after exhausted retries) are no new extraction: its uploads record the stamp of the Connector's own settings, so a document it landed with OCR off is not queued again to be read with OCR on, into the page that hung.

`GET /sync/status` reports them, counts only:

```json
"extraction": {"knovas_extract_version": "0.4.0a1",
               "knovas_extract_commit": "2c95cbc0a8e1cae072f0e0b6f63200d84a29a672",
               "pdf_text_mode": "layout", "docx_text_mode": "layout", "ocr_engine": "auto",
               "outdated": 1234, "queued": 0, "kept": 0, "per_cycle": 100}
```

The Platform's Ingestion tab shows `outdated` as *N Dokumente mit älterer Extraktion* and offers *Neu extrahieren* to an administrator after a confirmation that states count, cost and duration. It calls:

```bash
curl -sS -X POST "$RC_BASE/sync/reextract/requeue" \
  -H "Authorization: Bearer $EMPLOYEE_JWT" \
  -H "Content-Type: application/json" -d '{}'
# {"requeued": 1234}
```

Same authorization as `/sync/doc-fields/requeue`; no body is read. Every outdated document is queued (state column `resend_reason = 'reextract'`; a document already queued is not counted again) and a running worker starts its next cycle at once. Each cycle then takes — after new, modified and field re-uploads, and within `max_files_per_cycle` — at most `RC_REEXTRACT_PER_CYCLE` queued documents its scan reached, partial ones first, then PDFs, Word files, e-mails and the rest, and re-extracts each one:

- **unchanged** — the upload would carry exactly what Knovas holds: nothing is sent and nothing billed; the stamp is updated and the partial note follows the new extraction (a born-digital PDF an older release recorded partial leaves the backfill list). A note that stays partial keeps the backfill's `backfill_unchanged` mark: Knovas holds the text that pass could not improve, so its next run does not send it again;
- **kept** — the result misses more OCR pages (skipped plus failed) than the text Knovas holds, as its partial note counts them (no note: none). Typically a large scan the backfill completed with its 5000-page / 1800 s budget, read again within the cycle's `RC_OCR_MAX_PAGES` / `RC_OCR_TIME_BUDGET_SECONDS`. Nothing is sent and nothing billed; Knovas, the search-context sidecar and the partial note keep what they hold. The stamp is updated, so the document leaves the queue and a later request does not read it again for nothing; `extraction.kept` counts it until an upload replaces that text. A partial document stays on the backfill list, and the backfill's larger budget brings it to the new extraction. A complete one is not on that list (the backfill takes partial documents only): it keeps the older extraction's text until the file changes, or until the stamp changes again and a request queues it;
- **changed** — uploaded in place (same identifier): **a billed upload**;
- **unconvertible** — the stamp is updated, nothing is sent;
- **any other failure** — tried again on the next cycle, at most 3 times; the document stays outdated, and the next request queues it again. It never counts toward `RC_EXTRACT_MAX_RETRIES` and is never recorded partial: Knovas still holds its last upload.

Documents uploaded before this release have no hash, so the **first** re-extraction uploads every one of them; later upgrades upload only what changed. A document whose retries ran out (note `extract_retries_exhausted`) has no OCR counts to compare and is never kept. Field re-uploads are not held back either: only an upload delivers their values, so a large scan is sent within the cycle's budget and its partial note lists it for the backfill. While queued documents wait, the worker does not back off and a sequential subfolder does not advance. A queued document no scan reaches any more (a completed subfolder of a sequential import, a removed file kept by `delete_on_remove: false`) stays queued and counted. Each cycle that re-extracts logs one line of counts: `reextract uploaded=… unchanged=… kept=… failed=… reached=…`.

The SQLite `documents` table gains `extraction_stamp`, `text_sha256`, `resend_reason` (`reextract` while queued, `kept` after a kept re-extraction) and `resend_attempts` on first start; an older Knovas Connector ignores them, and a row it rewrites counts as outdated again.

## Upgrades

1. Stop continuous worker (`POST /sync/stop` — remember the `-d '{}'` body).
2. Replace image or package; preserve `.env`, certs, state, and config volumes.
3. Verify `/health`, then run a test `GET /discover`.
4. Rerun `scripts/build_context_sidecars.py --force` when the release changes extraction (see [configuration.md](configuration.md#search-context-sidecars)), and re-queue files the previous release parked (above).
5. 0.3.0 (document fields) needs nothing: the new state columns are added on start, and a document's empty digest equals "no fields configured", so nothing is re-sent until a source is configured with fields.

Use a **single** Gunicorn worker process (`-w 1`, with `-k gthread --threads 4` as in the image) when running from source; multiple worker processes conflict on scheduler state.
