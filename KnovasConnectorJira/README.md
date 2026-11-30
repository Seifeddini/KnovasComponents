# Knovas Jira connector

**Status: draft, off unless a site runs it.** Connector protocol 2.0 (approved 2026-11-10). BET-2026-11-write-back,
item WB-07; feature plan FEAT-2026-11-10-write-back, Phase D (tasks J-1, J-2, J-4). Built on the
[connector kit](../KnovasConnectorKit/README.md) and tested against a fake Jira only (no test calls a real Jira). Since
J-4 it has an image (`jira-connector`, from the release workflow) and runs at a site as its own component behind
Knovas Link ("At a site" below), and `dump-stream` writes a source's record stream for a Brain mapping run. Card:
[`L3-JIRA-CONNECTOR`](../docs/components/L3-jira-connector.md); what it relies on in Jira:
[`EXT-JIRA-API`](../docs/components/EXT-jira-api.md).

It reads one Jira Cloud project's issues as `record` streams and carries out three actions behind the site's Knovas
Link, each under one permit the Brain signed after a person approved an exact preview.

## Configuration (at the site)

A source of kind `jira` names its site and project in its settings; nothing in the package names either.

```json
{"key": "jira-main", "kind": "jira", "access": "read_write",
 "settings": {"site": "https://<your-site>.atlassian.net", "project": "<PROJECT KEY>",
              "fields": ["summary", "status", "assignee", "duedate"], "computed_fields": []}}
```

- `site`: `https://` and the host only (no user, password or path); `project`: the project key.
- `fields` (optional): the field ids a record carries; default `summary, description, status, assignee, duedate,
  priority, labels, issuetype, created, resolutiondate`: what a Brain mapping of an issue reads, and no more (the
  recommendation for the founder's decision D-34): no reporter or other person but the assignee, no resolution, no
  comments, attachments or worklog. With `fields` given, a record carries exactly those (list every field the mapping
  reads); a field the settings do not name never reaches a record. The parent is the record's one link; `issuelinks`,
  `parent` and `subtasks` are never fields.
- `computed_fields` (optional): fields an automation sets. They are never written, and a preview that would set one is
  inexact (it cannot be approved). Fields the edit metadata does not let the credential set count as computed too.
- The credential is read from the site's environment: `SYNC_CREDENTIAL_<SOURCE KEY>` (upper case, other characters as
  `_`), else `SYNC_CREDENTIAL_JIRA`, at a site from the connector's own file `knovas-jira.env`, which no other service
  reads (below, "At a site"). `<account email>:<API token>` is sent as basic authentication, a bare token as a
  bearer token. It never leaves the site: not in a result, a stream message, a log line or an error.
- The one host the credential may be sent to is named beside it, in `SYNC_CREDENTIAL_<SOURCE KEY>_HOST` (for
  `SYNC_CREDENTIAL_JIRA`: `SYNC_CREDENTIAL_JIRA_HOST`), the host name only, never taken from the other line:

  ```bash
  # knovas-jira.env at the site (never knovas-sources.env: the sync component reads that one)
  SYNC_CREDENTIAL_JIRA_MAIN=<account email>:<API token>
  SYNC_CREDENTIAL_JIRA_MAIN_HOST=<your-site>.atlassian.net
  ```

  The settings come from the Platform, so `site` must be `https://` and exactly that host: a `site` naming any other
  host is refused `jira.bad_settings` before any request is made, and a credential without its host line is
  `jira.no_credential`. Every request goes to that host, and a redirect is never followed (it answers
  `jira.http_3xx`), so the credential reaches no other host (GI-CONN-07).

The account needs *Browse projects* (reading), *Edit issues*, *Assign issues* and *Transition issues* (the actions).

## What it reads

One `record` per issue: `external_id` the issue key, `version` the issue's **change-log position** (the id of its newest
change-log entry, `0` for none), `payload.fields` by field id (a person as their account id, never a name, a login or
an e-mail address, and null when Jira gives none; whole numbers as integers, other numbers as strings; a rich-text
field such as the description as plain text, below), `payload.computed` (from the edit metadata and the settings),
`payload.links` (the parent only, `{"relation": "parent", "external_id": <key>}`).

**What it reads and what it carries.** The listing asks Jira for the settings' fields and the parent, with the change
log and the edit metadata. Of the change log only the newest entry's id reaches the record (its version): never an
earlier value, an author or a name. Of the edit metadata only which of the settings' fields are computed. Issue links
and sub-tasks are not read. Issue properties are read only for the permit markers (`knovas.permit.<permit id>`), by
`act` and `reread`. A preview or an act reads the settings' fields and the fields its actions write (assignee, due
date, status), whatever the settings name. Comments, attachments and worklogs are not among the defaults; named in
`fields`, a comment or worklog field is null and an attachment field the attachments' ids, never their content.
A listing Jira marks as its last page is complete: then `tombstone`s for issues gone since the last state, a
`generation` and a `state`. A cut listing reports no absence.

**Rich text as plain text** ([`adf.py`](src/knovas_connector_jira/adf.py)). Jira's API v3 gives the description (and
the environment, a paragraph custom field) in Atlassian Document Format; the record carries it as plain text, never
HTML: blocks separated by a blank line; a heading's text alone; a code block's text as it is, without a fence; `- `
before a bullet item, `1. ` (from the list's start) before an ordered one, `- [x] ` / `- [ ] ` for a task, two spaces
more per level; a table row per line, cells separated by ` | `; marks dropped, a link as its text (never its address),
a smart link card as its URL, a mention as `@` and the account id (never the name), an emoji, a date (`YYYY-MM-DD`)
or a status as its text; attachments, media and extensions left out. At most **32,768 bytes of UTF-8** (32 KiB, half
of the protocol's 64 KiB for one value, whatever the script: a CJK character is three bytes, an emoji four): longer
text is cut on a character boundary, never inside one, and ends with `…` within the bound, as is the text read when the
walk stops after 20,000 nodes or 64 levels. A document without text is `null`.

## What it writes

| Action | Parameter | Jira call | Refused when |
|---|---|---|---|
| `set_assignee` | `assignee`: an account id, or null | edit (`PUT /rest/api/3/issue/{key}`) | the account cannot be assigned (`assignee_not_assignable`) |
| `transition_issue` | `status`: the status's name | the one available transition to it | none (`transition_unavailable`), several (`transition_ambiguous`), required screen fields (`transition_needs_fields`) |
| `set_due_date` | `due_date`: `YYYY-MM-DD`, or null | edit | — |

All three: `preview: exact`, `staging: [direct]`, `inverse: null` (no undo in V1). The two field edits declare
`grouping: item` (protocol v2.0 as amended 2026-11-10, D-24): several of them on one issue go in one edit call (one
change-log entry), all or none, and come back as one receipt per step; the Brain sends one act per issue.
`transition_issue` declares `grouping: none` and goes alone. An act whose steps name several issues is the Brain's
error and is refused `grouping_unsupported` before any issue is read (Jira cannot write two issues all or none), two
steps setting one field of one issue `same_field_twice`. A value equal to the current one is refused (`no_change`). Each write carries one issue property
`knovas.permit.<permit id>` per step in the same request: a repeat, or a delivery after a lost answer, finds them and
answers the receipts without writing again. A receipt comes from reading the issue again (values before and after,
differences from the approved value, side effects by field name, the new change-log position). A change log that moved
past a permit's expected version is a `conflict` (`version_changed`) naming the first such step, and nothing is
written. Every change, difference and conflict names its `step` (the index into the job's steps).

## At a site (behind Knovas Link)

The image `jira-connector` (`Dockerfile`; built from the repository's root, `docker build -f
KnovasConnectorJira/Dockerfile .`, so that it installs the connector kit from `../KnovasConnectorKit`;
`Dockerfile.dockerignore` lets nothing else into the context) runs `knovas-connector-jira serve`: it registers with Link as its own component, kind `jira`, with its
declaration and the job kinds `probe`, `preview`, `act`, `reread`; sends its heartbeat every 30 seconds; reports per
source whether it can read it (`source.ok`, or the Jira code such as `jira.unauthorized`) on the command `check` and
whenever the sources or their settings changed; refuses `run` (it runs no mappings); and answers Link's jobs through
the connector. It holds no Knovas certificate or token and opens no port.

| Setting | |
|---|---|
| `SYNC_LINK_URL` | Link's local API, `http://knovas-link:8460` |
| `SYNC_NAME` | the name Link wrote its token for (default `jira-connector`) |
| `SYNC_LINK_TOKEN_FILE` | default `/link/token` (Link's folder for it, mounted read only) |
| `SYNC_INTERVAL_SECONDS` | between heartbeats (default 30) |
| `SYNC_CREDENTIAL_<KEY>`, `SYNC_CREDENTIAL_<KEY>_HOST` | the source's credential and its host, from `knovas-jira.env` |

[`deploy/docker-compose.jira.yml`](deploy/docker-compose.jira.yml) adds it to the Builder's install package without
changing the package: copy it beside the package's `docker-compose.yml` and put in the site's `.env`:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.override.yml:docker-compose.jira.yml
JIRA_CONNECTOR_IMAGE=ghcr.io/<owner, lower case>/jira-connector
JIRA_CONNECTOR_DIGEST=sha256:<from the release run's summary>
```

and the credential with its host into a file of its own beside them, `knovas-jira.env` (readable by its owner only:
`chmod 600 knovas-jira.env`), which only `jira-connector` reads:

```bash
SYNC_CREDENTIAL_<SOURCE KEY>=<account email>:<API token>
SYNC_CREDENTIAL_<SOURCE KEY>_HOST=<your-site>.atlassian.net
```

Never into `knovas-sources.env`: the sync component reads that file, and the Platform names the sources it checks and
the addresses an HTTP/JSON source is read from, so a Jira credential there could be sent elsewhere by whoever controls
the Platform's configuration (verifier KC-3 N5). The sync component also refuses, as a second wall, any credential with
a `_HOST` line beside it. Without `knovas-jira.env` compose refuses to start.

It also sets, on `knovas-link`, `LINK_PROTOCOL_V2=true` (Link takes declarations and routes v2 jobs only then) and
`LINK_COMPONENTS=jira-connector` (Link writes this component's token from its start, before any source names it).
Then `docker compose up -d`. The Platform needs `BUILDER_PROTOCOL_V2=true` to keep a component of the kind `jira`
and offer its sources (the generic settings form; [connect-a-site.md](../KnovasPlatform/docs/connect-a-site.md)
§ 3). The site and the project come from the source's settings in the Builder, after Prüfen & Veröffentlichen; the
credential and its host from `knovas-jira.env` (above), never from the Platform.

## `dump-stream`: a source's record stream for the Brain mapping

```
knovas-connector-jira dump-stream --source <source key> --out <file.jsonl | -> [--settings <file.json>]
```

This interface is stable; a mapping run (brain-runner's record source, `RecordSource.from_file`) builds on it.

- **Output:** one complete read of the source from no earlier state, as JSON Lines, one stream message
  (`stream-message.schema.json`, protocol 2.0) per line, keys sorted, in the stream's order: a `record` per issue of
  the project (by key), then one `generation` with `complete: true` and its counts, then the `state`. Every message
  names the source key as `source`. The same project gives the same bytes. `-` writes to standard output; a file is
  written whole or not at all, readable by its owner only.
- **Settings:** without `--settings`, the source of that key as Knovas Link holds it from the Builder's published
  configuration for this component (`SYNC_LINK_URL`, `SYNC_NAME`, `SYNC_LINK_TOKEN_FILE`, as for `serve`). With
  `--settings`, a JSON object of a Jira source's settings, no other keys: `{"site": "https://<your-site>.atlassian.net",
  "project": "<PROJECT KEY>", "fields": [...]}`, optional `computed_fields`, `page_size`.
- **Credential:** `SYNC_CREDENTIAL_<SOURCE KEY>` and `SYNC_CREDENTIAL_<SOURCE KEY>_HOST` (else the `_JIRA` pair) from
  the environment, as for every Jira call; never an argument, never in the output.
- **Exit codes:** `0` written; `2` usage, settings or configuration (`dump.bad_settings_file`, `dump.no_link`,
  `dump.unknown_source`, `dump.not_a_jira_source`, `jira.bad_settings`, `jira.no_credential`); `3` a Jira call failed
  (`jira.unauthorized`, `jira.http_<status>`, `jira.rate_limited`, `jira.unreachable`); `4` Jira cut the listing
  (`dump.listing_cut`): not complete, nothing written. Standard error carries one line, `dump-stream: <code>` or
  `dump-stream: <n> records, generation <id>, <m> messages`; never a key, a value, the site or the credential.

Through the container, with the service's environment:

```bash
# at the site (settings from the Builder through Link, credential from knovas-jira.env)
docker compose run --rm -T jira-connector dump-stream --source <source key> --out - > <source key>.jsonl
# from a checkout of this repository, without Link (knovas.env: JIRA_CONNECTOR_ENV_FILE names the credential file)
docker compose --env-file knovas.env --profile jira-connector run --rm -T \
  -v "$PWD/jira-settings.json:/settings.json:ro" jira-connector \
  dump-stream --source <source key> --settings /settings.json --out - > <source key>.jsonl
```

Or without Docker, from this folder: `PYTHONPATH=src:../KnovasConnectorKit/src python -m knovas_connector_jira
dump-stream …` (after `pip install -r requirements.txt`), with the two credential lines in the environment.

## Tests

```bash
cd KnovasConnectorJira && pip install -r requirements.txt "pytest>=7.4,<9" PyYAML && python -m pytest -q tests
```

`tests/fake_jira.py` is an in-process Jira written from Atlassian's REST API v3 document, `tests/fake_link.py` an
in-process Knovas Link local API; `tests/harness.py` is the conformance harness
(`python -m knovas_connector_kit.conformance harness:make_harness` from `tests/` with both `src` folders on the path).
Its report is committed as `src/knovas_connector_jira/conformance-report.json` and is what the declaration names;
after any change of the package, regenerate it (the command is in `connector.conformance_stamp`), or
`test_conformance.py` fails and the image is not built.
`test_site.py` runs the component behind Link, `test_dump.py` the dump, `test_image.py` the image, its build context,
the kit it installs and both compose files. The tests take the kit from `../KnovasConnectorKit/src` (`pythonpath` in
`pyproject.toml`), as the image installs it.
