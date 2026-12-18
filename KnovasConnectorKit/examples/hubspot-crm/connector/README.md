# Knovas hubspot-crm connector

**Status: draft, written by the connector kit's generator (SS-1714).** Connector protocol 2.0, reading only: it
declares no action, so the Builder never offers it for writing. It reads with the connector kit's
`knovas_connector_kit.rest` (the kit's README, "A custom connector from an API description"); everything it reads is
in [`connector.json`](src/knovas_connector_hubspot_crm/connector.json).

## What it reads

| Stream | Record kind | Operation | Key | Version | Paging | Fields |
|---|---|---|---|---|---|---|
| `companies` | `company` | `GET /crm/v3/objects/companies` | `id` | `updatedAt` | cursor | 8 |
| `deals` | `deal` | `GET /crm/v3/objects/deals` | `id` | `updatedAt` | cursor | 8 |

A record's `external_id` is `<record kind>:<key>`. A mapping takes one kind with the `records` extractor's option
`record_kind`. Absence counts only after a complete listing of every stream (a `generation`); a listing that stopped
early reports nothing gone.

## Checks before the first recording (the generator's draft notes)

- [ ] streams[0] (getCompaniesPage): paging guessed as cursor (after from paging.next.after); check that the last page has no paging.next.after
- [ ] streams[1] (getDealsPage): paging guessed as cursor (after from paging.next.after); check that the last page has no paging.next.after

## Configuration (at the site)

A source of kind `hubspot_crm`. Its settings (from the Builder, or a `--settings` file) are optional:
`base_url` (`https://` and the host, with a path prefix if the API has one; default from `connector.json`) and
`max_pages` (per stream, default 1000).

The credential (`bearer`) comes from the site's environment, from the connector's own file `knovas-hubspot-crm.env`, never
from the Platform: `SYNC_CREDENTIAL_<SOURCE KEY>` (else `SYNC_CREDENTIAL_HUBSPOT_CRM`) and, beside it, the one host it may be
sent to, `SYNC_CREDENTIAL_<SOURCE KEY>_HOST` (else `SYNC_CREDENTIAL_HUBSPOT_CRM_HOST`), here `api.hubapi.com`. Without the host line there
is no credential. A `base_url` naming another host is refused before any call, and a redirect is never followed.

## Commands

```bash
PYTHONPATH=src:<path to KnovasConnectorKit/src> python -m knovas_connector_hubspot_crm <command>
```

| Command | |
|---|---|
| `record --source KEY --settings S.json --recording tests/recordings/main.json` | read the API once and keep its answers (needs the credential lines) |
| `replay --recording tests/recordings/main.json --out -` | the stream those answers give, offline |
| `dump-stream --source KEY --out KEY.jsonl [--settings S.json]` | the complete stream for `brain-runner plan --source records --stream KEY.jsonl` |
| `check --source KEY [--settings S.json]` | `source.ok` or a code |
| `serve` | run at the site behind Knovas Link (the image's default) |
| `declaration` | the protocol 2.0 declaration |

**A recording holds what the API answered.** A recording of a company's real source stays at that site. The tests in
this package carry made-up or anonymised answers only.

## Tests

```bash
pip install -r requirements.txt "pytest>=7.4,<9" && PYTHONPATH=<path to KnovasConnectorKit/src> python -m pytest -q tests
```

Offline: `tests/test_replay.py` compares the stream from `tests/recordings/main.json` with
`tests/expected-stream.jsonl`; `tests/test_conformance.py` runs the kit's conformance suite and holds the committed
`conformance-report.json` to a fresh run. After a change, write both again:

```bash
KNOVAS_WRITE_EXPECTED=1 python -m pytest -q tests/test_replay.py
cd tests && PYTHONPATH=../src:.:<kit src> python -m knovas_connector_kit.conformance harness:make_harness \
    > ../src/knovas_connector_hubspot_crm/conformance-report.json
```

## At a site

The image: `docker build -f KnovasConnectorKit/examples/hubspot-crm/connector/Dockerfile .` from the folder that holds `KnovasConnectorKit`.
[`deploy/docker-compose.hubspot-crm.yml`](deploy/docker-compose.hubspot-crm.yml) adds it beside Knovas Link.
