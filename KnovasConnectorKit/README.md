# Knovas connector kit

**Status: draft, for connector protocol 2.0 (v2.0, approved by the founder on 2026-11-10, amended the same day: D-14,
D-15).** BET-2026-11-write-back, item
WB-11; feature plan FEAT-2026-11-10-write-back, Phase A (tasks A-3, A-4). Knovas Link speaks v2 from task A-5 (behind
`LINK_PROTOCOL_V2`), the GitHub connector is on the kit since C-3 (behind `SYNC_PROTOCOL_V2`), and the Jira connector
runs at a site as its own component since J-4. This package is the only copy of the kit: the Jira connector's image
and the sync component's image both install it from this folder (the vendored copies were removed on 2026-11-23).

A **connector** reads one kind of source at a company's site and carries out the actions it declares, behind the
site's Knovas Link ([connector protocol v2](../KnovasPlatform/docs/connector-protocol-v2.md)). This kit is what every
connector is built on, so that a new kind of source is one connector package and no change to the Brain, Link, the
runner or the Platform (SPEC-write-back-13).

| Module | What |
|---|---|
| `knovas_connector_kit.contracts` | The v2 schemas and codes (a byte-for-byte copy of `KnovasLink/contracts/v2`, checked against its lock) and validators |
| `knovas_connector_kit.canonical` | Canonical JSON (RFC 8785, for the values the protocol allows) and the parameter hash a permit binds |
| `knovas_connector_kit.permits` | Decoding and verifying permits (JWS compact, Ed25519, the key's window checked at the permit's `iat`; only the one canonical encoding; an unreadable token is `permit_bad_signature`, never an error), the pinned key ring |
| `knovas_connector_kit.connector` | `Connector`: the base class; `handle(job)` checks the job and the answer against the contract, re-checks that each permit binds its own step, and turns an exception into `failed internal` logged by its type only |
| `knovas_connector_kit.gate` | `LinkGate`: a reference of Knovas Link's checks in the Alloy model's order, with the used-permit store (a permit reserved before the connector runs, its first result never replaced) and the write log (every refusal too), for tests and the suite. It covers every step of "What Knovas Link checks" (1 to 8); Link has its own implementation, and `KnovasLink/tests/test_protocol_v2.py::test_links_verdicts_agree_with_the_kits_reference` holds the two together, refusal by refusal |
| `knovas_connector_kit.example` | A fake source of records and an example connector over it, with its harness |
| `knovas_connector_kit.conformance` | The conformance suite: seven properties, a report with its SHA-256 |

## Writing a connector

Subclass `Connector`, return the declaration (`declaration.schema.json`), and implement `read` and, for each action
you declare, `preview`, `act`, `reread`, and for `native_review` also `review_outcome` and `unstage`. Rules the suite
checks:

- a read of the same source from the same state gives the same stream; absence is reported only through a complete
  `generation` or a `tombstone`, never from a listing the source cut;
- `preview` writes nothing and is `exact: false` whenever it cannot say exactly what will change (a computed field);
- every change, value, difference and conflict names its `step`, the index into the job's `args.steps` (for a receipt,
  the step of its permit in its `act` job: keep it with the marker of the write, so a `reread` or `review_outcome`
  names it too), so two actions on one item are told apart (D-14). `handle` refuses a `preview` or `act` answer whose
  steps are not the job's (`failed internal`); give the harness `same_item_steps()` so the suite checks two on one
  item;
- `act` writes only while each target is at its permit's `expected_version` (else `conflict`, nothing written), keeps
  the permit id with the change in the source, re-reads after writing and answers receipts from that re-read;
- `grouping` (D-24): `atomic` writes several steps of one act all or none on any items, `item` all or none on one item
  (the Brain sends one act per item; `handle` refuses an act spanning items `grouping_unsupported`), `none` one step
  per act; a preview's `grouping` is what its steps share (`connector.grouping_of`);
- a repeat of a permit (also after a crash between the write and the answer) finds the earlier write by its permit id
  and answers its receipt without writing again;
- no result, stream message, log line or error carries the source's credential: log exceptions by their type only.

## Passing the suite

Give the suite a harness (`knovas_connector_kit/conformance/harness.py` says what it holds) and run it:

```bash
python -m knovas_connector_kit.conformance my_connector.harness:make_harness
```

A package keeps that report beside its code as `conformance-report.json` (`> <package>/conformance-report.json`), and
its declaration takes `passed` and `report_sha256` from it with `knovas_connector_kit.conformance.stamp.read`, never
from a constant: only from a report that is intact, of this suite, without a failure, and made for exactly this
package (`connector.package_sha256`, `stamp.package_digest` over its Python files with LF line endings). Anything else
gives no property and a zero hash. The package's tests hold the committed report to a fresh run, and its image build
reads it, so a stale report or a zero hash does not ship.

The report lists the properties passed; the declaration's `conformance` names them and the report's SHA-256. The
Builder offers a source for reading only with `replay_changes_nothing`, `deletion_guard` and
`no_credential_leaves_site`, for writing only with `preview_equals_receipt`, `exactly_once`, `permit_refusals` and
`no_credential_leaves_site`, and `native_review` only with `review_outcome` (GI-CONN-08).

## A custom connector from an API description

**Status: draft (SS-1714, epic SS-1706 "Onboard a client in one week").** When a client has a system no standard
connector covers, a connector that reads it is one package on this kit, built in at most two working days, that runs
at the site behind Knovas Link and feeds the Brain through the normal mappings (`records` extractor). It reads only:
it declares no action, so the Builder never offers it for writing.

| Module | What |
|---|---|
| `knovas_connector_kit.rest` | `RestRecordsConnector`: reads an HTTP/JSON API from a package's `connector.json` (`rest/spec.py` says its form). The kit owns paging (`cursor`, `offset`, `page`, `none`), one `record` per item (`external_id` `<record_kind>:<key>`), its version (the item's change field, else a hash of the record), the state, tombstones and the `generation` after a complete listing of every stream, the credential bound to one host, retries on 429 and 5xx, code-only errors. `cli.py` is every package's command line: `serve`, `dump-stream`, `record`, `replay`, `check`, `declaration`. `replay.py` records the API's answers once and replays them offline, and is the conformance harness of such a package. HTTP is the standard library's: no new dependency |
| `knovas_connector_kit.site` | The site loop behind Knovas Link for a connector that reads: registration with the declaration, heartbeat, per-source checks, `probe`; `run` is refused (the stream reaches the Brain through `dump-stream` and the mapping runner) |
| `knovas_connector_kit.openapi` | The generator: an OpenAPI 3 description (JSON, or YAML with PyYAML) and a short configuration in, a package out. Every guess is a draft note in `connector.json` and in the package's README |

The package's author writes only `connector.json` (through the generator's short configuration) and, if an item needs
it, `transform(stream, item)`. The worked example is [`examples/hubspot-crm`](examples/hubspot-crm): a hand-written
excerpt of HubSpot's CRM v3 description (companies and deals, a private app's token, cursor paging on `after`), its
short configuration, and the package exactly as the generator writes it, with made-up recorded answers. No test calls
HubSpot.

### Build a custom connector in two days

**Day 1, morning: generate.** Get the system's OpenAPI 3 description (or write the excerpt of the list operations by
hand, as the example does). Write the short configuration: per kind of record the `operation` (its `operationId`, a
`GET` that lists), `record_kind`, `primary_key`, `cursor_field` (a value that moves on every change, such as an update
time), the `fields` a mapping will read (the item schema's scalars when left out), `links` to other records, and
`auth` (else the description's security scheme). Then:

```bash
PYTHONPATH=KnovasConnectorKit/src python -m knovas_connector_kit.openapi \
    --spec openapi.json --config connector.config.json --out <package folder>
```

Read the draft notes it prints: paging, items, fields and authentication it guessed.

**Day 1, afternoon: record and fix.** With a sandbox or the client's test account, put the credential and its host
into the environment (`SYNC_CREDENTIAL_<SOURCE KEY>` and `SYNC_CREDENTIAL_<SOURCE KEY>_HOST`) and read the API once:

```bash
cd <package folder> && PYTHONPATH=src:<kit>/src python -m <package> record --source <key> \
    --settings settings.json --recording tests/recordings/main.json
PYTHONPATH=src:<kit>/src python -m <package> replay --recording tests/recordings/main.json --out -
```

Compare the stream with the system's screen: keys, versions, fields, links, the number of records. Fix what the notes
named in `connector.json` (authentication, paging, the items' path, fields) or in `transform`, and replay again: no
call to the API. Before the recording goes into the repository, replace every real value with a made-up one; a
recording of a client's real data stays at the client's site.

**Day 2, morning: prove.** Write the expected stream and the conformance report, and run the package's tests
(offline):

```bash
KNOVAS_WRITE_EXPECTED=1 python -m pytest -q tests/test_replay.py
cd tests && PYTHONPATH=../src:.:<kit>/src python -m knovas_connector_kit.conformance harness:make_harness \
    > ../src/<package>/conformance-report.json && cd .. && python -m pytest -q tests
```

The suite needs a stream of the recording with at least two pages (it cuts the listing to one page). Then plan the
stream through the client's mappings, a dry run only: `brain-runner plan --config <brain-config.yaml> --source records
--stream <key>.jsonl --dry-run`, with a mapping per record kind:

```yaml
source: {extractor: records, glob: "company:*", select: "@", as: r, options: {record_kind: company}}
emits:
  - type: <a node type of the client's ontology>
    identify: [key]
    key: r.external_id
    name: r.fields.name
```

**Day 2, afternoon: ship.** Build the image (`docker build -f <package path>/Dockerfile .` from the folder that holds
`KnovasConnectorKit`; it is not built when the conformance report is not the package's), add
`deploy/docker-compose.<name>.yml` beside the site's install package, put the credential into `knovas-<name>.env`, add
the component to Link's `LINK_COMPONENTS`, create the source of its kind in the Builder (generic settings form,
`BUILDER_PROTOCOL_V2`), and check it (`check`, or *Verbindung prüfen*). From there the stream goes through the usual
onboarding: `dump-stream`, then plan, dry run, a person's approved apply, schedule.

**What it does not do yet.** Only `GET` listings without path parameters (no per-parent listings, no `POST` search);
every read lists everything (the deletion guard needs a complete listing; a server-side "changed since" filter is not
built); no OAuth token refresh; no `document` messages (records only); no write actions. Recording and replay keep
JSON answers only.

## Tests

```bash
cd KnovasConnectorKit && pip install -r requirements.txt "pytest>=7.4,<9" && python -m pytest -q tests
```

`tests/test_rest.py`, `tests/test_site.py` and `tests/test_openapi.py` cover the custom connector: paging, versions,
tombstones only after a complete listing, the credential's one host and header, record and replay, the site loop
against a fake Link, the generator's guesses, and the HubSpot example (generated exactly, its own offline tests run,
its `dump-stream` is what the mapping runner reads).

`tests/test_conformance_suite.py` runs the suite on the example connector (every property passes, also when its actions
declare only `native_review`) and on one mutant per property (`tests/mutants.py`), each of which fails exactly its own
property; the further mutants (`EXTRA`: one writes past the preview's version, one names changes by their item instead
of their step, one stages a repeat a second time, one stages past the preview's version, one's own permit check
ignores the staging and the site, one writes an act's steps one by one) fail only theirs. With `set_fields` declared
`grouping: item` (D-24) the example passes too, and two more mutants fail `preview_equals_receipt`: one writes an act
whose steps span items, one writes an item's steps one by one (partly, when the second finds the item moved).

The write properties check each staging the connector's actions declare (the verifier's finding M3 on Phase A): a
connector that only stages passes them, its receipts taken from the accepted review; `exactly_once` delivers a staging
`act` twice and wants the same stage back; `permit_refusals` checks the connector's own binding of the staging and the
site.

A permit lives at most 3 hours (`permits.MAX_LIFETIME_SECONDS = 10800`, D-15); the suite's stand-in for the Brain signs
for that long.
