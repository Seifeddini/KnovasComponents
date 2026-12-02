# Connector protocol v2: reading and writing any source of truth

**Status: v2.0, approved by the founder on 2026-11-10** (D-7: "approved. Withdrawing a change is not necessary for
V1 (undo not required)"; D-8: the permit signing key in Key Vault; D-9: signed conformance reports later), amended the
same day before any release (D-14, D-15, D-24: see "Change notes"). Written on
2026-11-10 for BET-2026-11-write-back, item WB-10 (feature plan FEAT-2026-11-10-write-back, Phase A); its five design
choices were decided before (D-4, DEC-0071). Built behind switches that are off by default: the connector kit and
its conformance suite, Knovas Link (`LINK_PROTOCOL_V2`), the first connector (`SYNC_PROTOCOL_V2`); the Brain's side
is being built (Phase B). After the first company runs a v2 connector, a change is a new minor version with additions
only.

The machine-readable contract is in `KnovasComponents/KnovasLink/contracts/v2/`, pinned by its own
`contracts.lock`, with valid and invalid examples under `examples/` and the contract test
`KnovasLink/tests/test_contracts_v2.py`. The lock still reads version `2.0.0-draft` and status `draft` although this
text is v2.0 as approved: it names what is released, and nothing of v2 is released yet; it becomes `2.0.0` with the
first release (the programme's coordinator, 2026-11-10). Version 1.x (`connector-protocol-v1.md`, `KnovasLink/contracts/`,
`1.2.0`) is unchanged and keeps working.

## In plain words

1. Every system a company keeps its knowledge in (a file share, a code host, a ticket system, a document library) is
   reached through one **connector** at the company's site, behind its Knovas Link. Version 2 is one contract for all
   of them, for reading and for writing. Adding a system means adding a connector that passes the shared tests; the
   Brain, Knovas Link, the runner and the Platform do not change (SPEC-write-back-13).
2. A connector **declares** what it can do: which kind of source it serves (a name nobody else interprets), what it
   reads, and which **actions** it can carry out. Knovas offers only what was declared.
3. A change is never a raw edit. It is an **action** with parameters ("set these fields of this item", "move this item
   to the state closed"). Before anyone approves it, the connector computes a **preview** at the site, without
   writing: exactly what each action will change, and the version of the item it read.
4. When a person approves, the Brain signs one **permit** per action: single use, short-lived, bound to this tenant,
   this site, this source, this action, this item, a hash of the parameters and the version the preview read.
5. Knovas Link checks the permit before the connector sees the job. The connector writes, either **directly** or into
   the source's **own review step** if the source has one, reads the item again and answers with a **receipt**: what
   the source now holds, and every difference from the preview.
6. If the item changed after the preview, nothing is written: it is a **conflict**, and the approver sees what
   changed. If the same permit arrives twice, the second answer is the first receipt; nothing is written twice.
7. The keys to the company's systems stay at the site. A permit, a job, a result and a log line carry none.
8. The Brain's own facts still change only when the next read of the source sees the change (GI-CONN-04).

## What this version decides

| Choice (D-4, decided 2026-11-10) | How v2 does it |
|---|---|
| 1. The protocol names no source kind | `source_kind` is an opaque token; no message, no rule of the Brain and no rule of Link depends on its value. The contract test searches the schemas, the codes, the examples and this text (outside "Examples (informative)") for source names, operations and fields (SPEC-write-back-16, GI-CONN-08) |
| 2. Staging is declared by the connector | Each action declares `staging: [direct, native_review]`; the Brain and Link treat both through the same jobs |
| 3. Job kinds | `preview`, `act`, `reread`, `review_outcome`, plus `unstage` (see "Differences from the plan's §1.1"), next to 1.1's `probe` and `fetch` and the read streams |
| 4. Permits | Ed25519 signatures with a key id (a JWS compact token, permit format 1, the same the Brain's side builds: plan §5.B2.1), pinned by Link from the Brain; bound to tenant, site, source, action, a hash of target and parameters, expected version, staging and expiry; used once |
| 5. One record per action, 1.x keeps working | A step names one `target`; several steps in one job only where the connector declared `grouping: atomic` (any items of the source) or `grouping: item` (one item; D-24). A 1.x Link never receives a v2 job |

## Principles

Version 1.x's principles hold unchanged: outbound only, the tenant comes from the certificate, the workspace model is
the only record, reports carry codes and counts, nothing is written to a tenant without a shown dry run and a person's
approval, and a credential of a source stays at the company. Version 2 adds:

- **Declared, not assumed.** What a connector can do is what it declared and what its package passed in the conformance
  suite. A capability without its conformance properties is not offered (SPEC-write-back-14).
- **Approve what you saw.** An action is approved only on an exact preview, and written only while its item is still
  at the version that preview read (GI-CONN-09, GI-CONN-10).
- **A write is under a permit, once.** Link carries out a write only under a valid permit, and a permit at most once
  (GI-CONN-05).
- **A receipt is a re-read.** The answer to a write is what the source holds afterwards, read again, never a copy of
  the preview (GI-CONN-06).
- **Generic, both ways.** Everything specific to a source lives in its connector (GI-CONN-08).

## The messages

| Message | Schema | Direction |
|---|---|---|
| Connector declaration | `KnovasLink/contracts/v2/declaration.schema.json` | connector → Link (registration), inside the site declaration |
| Site declaration | `KnovasLink/contracts/v2/site.schema.json` | Link → Brain, `PUT /secured/connector/v2/site`; the same declarations reach the Platform in Link's heartbeat |
| Permit keys | `KnovasLink/contracts/v2/permit-keys.schema.json` | Brain → Link, `GET /secured/connector/v2/permit-keys` |
| Permit | `KnovasLink/contracts/v2/permit.schema.json` (decoded; it travels as a compact token) | Brain → Link, beside the `args` of an `act` job |
| Job | `KnovasLink/contracts/v2/job.schema.json` | Brain → Link → connector, on the work channel |
| Result | `KnovasLink/contracts/v2/result.schema.json` | connector → Link → Brain |
| Stream message | `KnovasLink/contracts/v2/stream-message.schema.json` | connector, while reading |
| Codes | `KnovasLink/contracts/v2/codes.json` | the codes v2 adds; 1.x's `codes.json` stays valid |

## Declaring a connector

A connector registers with Knovas Link (local API, as in 1.x) and hands over its **declaration**
(`declaration.schema.json`):

- `protocol` (`2.x`), `connector {name, version, package_sha256}`;
- `source_kind`: an opaque token. It is matched only by equality with the kind of the sources a person maps to this
  connector in the Builder. No rule reads its value;
- `streams`: the stream message types it produces when it reads (`document`, `record`, `tombstone`, `generation`,
  `state`; the permission types stay reserved);
- `fetch`: whether it answers `fetch` jobs;
- `actions`: per action its `name`, the `target_kind` it changes, its `params` (name, kind, required; an `enum`
  lists its values), `preview` (`exact` or `none`), `staging` (`direct`, `native_review` or both), `grouping`
  (`atomic`, `item` or `none`; see "Grouping: all or none") and `inverse` (the action that undoes it from a receipt's
  before-values, or `null`);
- `conformance {suite, passed, report_sha256}`: the properties its package passed in the conformance suite of the
  connector kit (WB-11).

**What the declaration decides.** The Builder offers a source for reading only when its connector passed
`replay_changes_nothing`, `deletion_guard` and `no_credential_leaves_site`; for writing only the declared actions, and
only when it passed `preview_equals_receipt`, `exactly_once`, `permit_refusals` and `no_credential_leaves_site`;
`native_review` staging also needs `review_outcome`. An action with `preview: none` can be offered, but never approved
(SPEC-write-back-06). A connector that fails `exactly_once` may still enrol to read (SPEC-write-back-14).

**Where the declaration goes.** Link sends the declarations of all connectors behind it, with the source keys each
serves, as one **site declaration** (`site.schema.json`) to the Brain with the site certificate:
`PUT /secured/connector/v2/site {site, protocol, link_version, connectors: [{declaration, sources}]}`, at start and
whenever a connector registers or leaves. `site_id` is Link's component id from its enrolment with the Platform, so the
Builder can show the site. The Brain binds the declaration to the certificate that sent it (tenant and serial from the
certificate, never from the body) and queues v2 jobs only for a certificate whose site declared protocol 2. Link's
heartbeat carries the same declarations to the Platform, so the Builder offers exactly what was declared
(SPEC-write-back-12).

**The ontology maps to the declaration.** The tenant's ontology declares its action types (WB-02: node type,
parameters, preconditions, facts changed, inverse, risk class) and, per source kind, which connector action carries
each out and how its parameters map. The protocol carries only the connector's action and its parameters; the
ontology's action type stays in the Brain.

## Reading

Reading works as in 1.1: the connector reads its source and produces a stream (`stream-message.schema.json`); runs and
dry runs are commands on the heartbeat; uploads and graph writes go through Link's relay; deletions only through a
`tombstone` or a complete `generation`, under the deletion guard (GI-CONN-01, GI-CONN-02). Version 2 defines one type
that 1.1 reserved:

- **`record`**: an item that is a set of fields rather than a document: `{type: record, source, external_id, version,
  payload {record_kind, fields, computed?, links?}}`. `record_kind` is the connector's `target_kind`; `fields` holds
  strings, integers, booleans, null or lists of them (decimals as strings); `computed` names the fields the source
  computes, which are never writable and never previewed as exact; `links` names other items by `external_id` and an
  opaque relation. A 1.1 receiver still refuses `record` with `unsupported_type`, so a connector sends records only to
  a v2 receiver.

`version` is the source's own version of the item, an opaque string: what a preview reads and a permit's
`expected_version` names. Each connector says in its own documentation what it uses.

## Jobs

Knovas asks a site for work on 1.1's work channel: Link long-polls `GET /secured/connector/jobs?source=…&wait=25`,
posts parts and results to `POST /secured/connector/jobs/<id>/part?n=` and `…/result`, with the lease in
`X-Knovas-Lease`, as in 1.1. A v2 job (`job.schema.json`) carries `protocol: "2.x"`; every write-path job is addressed
to one site certificate by `target_serial` (the decimal serial, as 1.1's probes are), and an `act` job carries its
permits beside `args`, one token per step in the same order, so Link checks them before it reads `args`. The schema
keeps `permits` loose on purpose (a list of strings): a missing, extra or unreadable permit is answered by Link's
permit checks below (`permit_missing`, `permit_mismatch`, `permit_bad_signature`), never as `invalid_job`.

| Kind | Args | What the connector does |
|---|---|---|
| `probe` | `{}` | nothing; as in 1.1 |
| `fetch` | `{external_id, version?, max_bytes}` | reads the original bytes and posts them in parts, as in 1.1 |
| `preview` | `{steps: [{action, target, params}], staging, at_version?}` | computes, without writing, exactly what the steps would change, in the source's own terms, each change naming its step, and the version of each target it read; answers `preview` |
| `act` | `{steps: [{action, target, params, expected_version}], staging}`, with `permits: [token, …]` beside `args` | after Link's permit checks: writes the steps (directly, or into the source's own review step), reads the targets again and answers with one receipt per step |
| `reread` | `{targets, fields?, permit_ids?}` | reads the targets again and answers what they hold and their versions; with `permit_ids`, the receipt of those permits' earlier write. Writes nothing |
| `review_outcome` | `{stage_ref, permit_ids}` | reports the state of a staged change in the source's own review: `pending`, `accepted` (with the receipts of a re-read), `declined` or `withdrawn` |
| `unstage` | `{stage_ref, permit_ids}` | optional, not required in V1: withdraws a staged change from the source's review (the change set was withdrawn or refused in the Brain); a connector that does not offer it answers `unsupported` |

- **Not jobs.** `run`, `pause`, `check` and the other commands stay on the heartbeat. The 1.x `write` job is not a v2
  kind; it stays a 1.x job (see "Compatibility with 1.x").
- **Only the named site claims.** The Brain hands a write-path job only to the certificate whose serial is the job's
  `target_serial` (closes finding F5 for v2), and Link itself refuses a permit naming another serial: both checks stay,
  because each one alone is the only guard when the other fails (SPEC-write-back-23). The site a permit names is the
  one whose connector computed the approved preview, which proves that site holds the source's credential.
- **Deadlines.** `preview` 30 seconds, `act` the permit's expiry, `reread`, `review_outcome` and `unstage` 60 seconds.
  Silent past the deadline: `unreachable`, as in 1.1.
- **When the Brain asks for a review outcome.** While a change is staged, every 5 minutes and when a person asks in the
  Builder. A connector never calls in by itself (outbound only).
- **Every change names its step** (D-14). A preview's `changes`, a receipt's `values` and `differences`, and a
  `conflict` with its `changes` each carry `step`: the 0-based index of the step they belong to in the job's
  `args.steps`. For a preview that is the `preview` job's step; for a receipt, the step of its permit in the `act` job
  that carried it, also when the receipt comes with a `reread` or `review_outcome` result, so a connector keeps the
  step with its marker of the write. Two actions on one item (an owner and a due date of one record) are told apart
  by their step, never by the target. The Brain attributes every change to its action through it.

## The write path, step by step

```mermaid
sequenceDiagram
  autonumber
  participant A as Proposer (person or agent)
  participant B as Brain
  actor P as Approver (Builder)
  participant L as Knovas Link (site)
  participant C as Connector (site)
  participant S as Source
  A->>B: propose a change set of typed actions (with evidence)
  B->>B: action types declared, parameters of their kinds, preconditions hold
  B->>L: job preview {steps, staging}
  L->>C: the job (action declared? staging declared?)
  C->>S: read the targets (no write)
  C-->>B: preview {exact, read_versions, changes by step, grouping}
  P->>B: approve (only an exact preview)
  B->>B: one permit per action, signed
  B->>L: job act {steps with permits, staging}
  L->>L: verify permits, record them in the write log, used before? then the first result
  L->>C: the job
  C->>S: still at expected_version? write (direct) or stage (native_review)
  C->>S: read again
  C-->>L: receipts
  L->>L: keep the result under each permit id
  L-->>B: the result
  B->>B: change set applied, partly applied, differing, conflict or staged; no Brain fact changes
  Note over S,B: The next read of the source changes the Brain's facts (GI-CONN-04)
```

## Staging: direct and native_review

A connector declares per action how a write can reach the source:

- **`direct`**: the connector writes to the item after the Brain's approval, only while the item is still at the
  permit's `expected_version`; otherwise the result is `conflict` and nothing is written. The Brain's change set is
  the review. The receipt's outcome is `written`, `partly_written` or `not_written`.
- **`native_review`**: the connector stages the change in the source's own review step and answers `staged` with a
  `stage_ref`, an address it alone interprets. The Brain asks for the outcome with `review_outcome` jobs, applies the
  change set when the source accepts it (the receipt comes from the re-read at acceptance) and refuses it when the
  source declines it (SPEC-write-back-35). Withdrawing the change set in the Brain may send `unstage`, which a
connector need not offer in V1 (the founder, 2026-11-10, D-7: "Withdrawing a change is not necessary for V1 (undo not
required)"); then the staged change stays in the source's review until someone there closes it.

Which mode a source uses is set per source in the Builder, from the modes its connector declared; both modes run
through the same jobs and fields. The Brain and Link never ask what a staged change looks like in the source.

**The approval is the review in `direct` mode.** Until RBAC and verified identity land (WB-40), an approval is bound to
the tenant certificate and a declared actor only. The founder decided (D-3, 2026-11-10; GI-CONN-04's new wording) that
`direct` is the default for the Knovas tenant's own sources, with only the founder approving writes until WB-40.

## Permits

The Brain signs one permit per approved action (`permit.schema.json`, SPEC-write-back-21). This is **permit format 1**,
the same the Brain's side builds (`knovas-software/app/src/services/write_back_permit_format.py` in KnowledgeBase, plan
§5.B2.1); Phase A adopted it, with the two additions marked below. Decoded, a permit is:

```json
{"header":  {"alg": "EdDSA", "kid": "wbp-0123456789abcdef", "typ": "knovas-permit+jws"},
 "payload": {"v": 1, "permit_id": "…", "tenant": "…", "site": "731948205517", "source": "…",
             "action_id": "…", "change_set_id": "…", "action": "…", "params_hash": "sha256:…",
             "expected_version": "…", "staging": "direct", "iat": 1794405600, "exp": 1794409200}}
```

- **Token.** It travels as a JWS compact token (RFC 7515): `base64url(header) "." base64url(payload) "."
  base64url(signature)`, without padding and in the one spelling of each part's bytes (the unused bits of a part's
  last character are zero). Header and payload are each the canonical JSON (RFC 8785) of their object; a verifier
  refuses a part that is not in that form, so one permit has exactly one encoding. A token a verifier cannot read
  (another spelling, a time no calendar date holds, nesting deeper than its parser goes) is `permit_bad_signature`,
  never an error. Parameters hold no
  floating-point numbers, and times are whole seconds since 1970 (UTC).
- **Signature.** Ed25519 (RFC 8032) over the ASCII of `header "." payload` as they appear in the token.
- **Keys.** `kid` is `wbp-` and the first 16 hex digits of SHA-256 over the raw 32-byte public key, so it depends on
  the key alone and keys can rotate. The Brain answers `GET /secured/connector/v2/permit-keys`
  (`permit-keys.schema.json`) over Link's mTLS channel: up to four keys, each with `kid`, the public key, `not_before`
  and `not_after`. Link pins them and accepts a new key only from that route, never from the Platform or a job. The
  Brain signs with the newest key and keeps the old one valid until every permit it signed has expired. A key's
  window is checked at the permit's `iat` (see "What Knovas Link checks", step 2). The private key
  stays in the Brain (where exactly is an open question below).
- **Site.** `site` is the serial of the site certificate of the Link whose connector computed the approved preview:
  that preview proves the site holds the source's credential. It is written in decimal, 1 to 49 digits without a
  leading zero, because an X.509 serial may have up to 20 octets (Knovas's certificates use random serials of up to
  159 bits); `target_serial` on a job has the same form.
- **Action.** `action` is the connector's action name from its declaration, which the ontology's action type maps to
  for this source's kind *(addition: the Brain's draft named the ontology's key; Link and the connector know only the
  connector's names, and `action_id` links the permit to the ontology's action in the Brain)*.
- **Parameter hash.** `params_hash` is `sha256:` and the hex SHA-256 over the canonical JSON of
  `{"target": <the step's target>, "params": <the step's params>}`. The permit carries neither the item's name nor the
  values: a permit is safe to log by its id.
- **Staging.** `staging` binds how the approved change reaches the source *(addition: a job cannot turn an approved
  review into a direct write, or the reverse, under the same permit)*.
- **Lifetime.** `exp` is after `iat` and at most 10800 seconds later (3 hours, D-15). A first delivery after it is
  refused `permit_expired`; a repeat of a permit written before it still gets its first result (SPEC-write-back-10). An
  unused permit that expired is not signed again: the action fails and a person proposes it again.
- **Approver.** The permit names no person. The approver is the job's declared `actor`, recorded and never trusted for
  a decision until verified identity exists (SPEC-write-back-40). Link's write log keeps a person's id only as a hash.

## What Knovas Link checks before a connector sees an `act`

In this order, for every step and its permit (the order of the Alloy model's `LinkVerifyMechanism`,
`network/write_back_permits.als`); the first that fails answers for the whole job, and nothing is written. Link looks
at nothing else about an `act` before steps 1 to 6, not its deadline, the source's switch or the connector's
declaration, so a repeat of a written permit gets its first result whatever changed at the site since:

1. The step has its permit (as many permits as steps): else `refused permit_missing`.
2. The token is readable and canonical, names `EdDSA` and a pinned key whose validity window holds the permit's `iat`
   (`not_before <= iat < not_after`: checked at the permit's signing time, not at Link's clock, so a repeat that
   arrives after an old key's `not_after` still reaches step 5 and gets its first result), `exp` is after `iat` and at
   most 10800 seconds later, and the signature verifies: else `refused permit_bad_signature`. A permit signed with an
   old key and an old `iat` is still refused at step 6 as expired.
3. `site` is the serial of Link's own certificate: else `refused permit_wrong_site`.
4. `tenant` is the tenant of Link's certificate, and `source`, `action`, `params_hash` (over the step's `target` and
   `params`), `expected_version` and `staging` equal the job's: else `refused permit_mismatch`.
5. The permit id is not in Link's used-permit store: else the stored first result, with `repeat: true` and
   `code: permit_used`; nothing is written again, also after the permit's expiry. A permit whose first delivery is
   still with the connector is never handed on again: the delivery waits for that result and is answered with it
   (`unreachable` past its own deadline). A permit whose delivery ended without a result (Link restarted, or the
   connector stayed silent past the deadline) goes on again before its expiry, and the connector's marker of the write
   answers the earlier receipt ("Idempotency and exactly once"); after the expiry it is refused at step 6.
6. Now is before `exp`: else `refused permit_expired`.
7. The job's deadline has not passed: else `unreachable`; the source's switch allows writing (`access: read_write`):
   else `refused write_disabled` (1.x code); the connector serving the source is enrolled for writing, that is it
   declared actions and its declaration's `conformance.passed` names every conformance property that covers writing
   (`preview_equals_receipt`, `exactly_once`, `permit_refusals`, `no_credential_leaves_site`): else `refused
   conformance_missing` (SS-1194; the same holds for `preview`, `reread`, `review_outcome` and `unstage`, and the
   last two go only to a connector that declared `native_review`, else `refused staging_unsupported`); it declared
   the action with this staging: else `refused action_not_declared` or `refused staging_unsupported`; several steps only when no step's action
   declares `grouping: none`, and only on one item when one of them declares `grouping: item`: else `refused
   grouping_unsupported`.
8. Link reserves each permit in its used-permit store and records it in its write log at the site before it hands
   the job on: else `failed write_log_unavailable`.

After the connector's result Link stores it under every permit id of the job before it passes the result on (the
first result stored is never replaced), and records each delivery in its write log, `{permit_id, job_id, outcome:
accepted | executed | refused | repeated, code, at}`, every refusal included: a permit refused before it verified is
logged under the id it names, unverified, and a delivery that carried no permit as one line without an id. The log and
the Brain's record reconcile by permit id (SPEC-write-back-26, WB-25). The connector checks the expected
version itself; Link cannot, because it does not read the source.

## Receipts

The answer to an `act` carries one **receipt** per step (`result.schema.json`, `$defs/receipt`; SPEC-write-back-07):

- `permit_id`, `outcome` (`written`, `partly_written`, `not_written`, `staged`), `expected_version`, `version_after`
  (null when nothing was written or the change is only staged), `reread_at`;
- `values`: per previewed field, with its `step`, the value before (at `expected_version`) and after (as read again);
- `differences`: every previewed field whose re-read value is not the approved one, with its `step`. Not empty: the
  Brain marks the change set differing and holds that action on that source until a person clears it
  (SPEC-write-back-08);
- `side_effects`: fields the source changed by itself that the preview did not show, by name only;
- `source_ref`: an address of the change in the source, if it has one.

The connector reads the source again in the same job, right after writing, so no other change can fall between the
write and the receipt unnoticed: a re-read that finds a version other than the one its own write produced reports the
values it found, and they appear as differences. A receipt never changes afterwards (GI-CONN-06). For `native_review`
the receipts come with the `review_outcome` result that reports `accepted`.

## Idempotency and exactly once

The **permit id is the idempotency key** of the write, end to end (SPEC-write-back-10, GI-CONN-05):

- **Link** answers every repeat of a permit it already carried out with the stored first result, `repeat: true` and
  `code: permit_used`, also after the permit's expiry, and keeps the store for at least 30 days after the expiry. It
  reserves a permit before the connector sees it, so a second delivery while the first runs never reaches the
  connector (step 5 of "What Knovas Link checks").
- **The connector** makes each write recognisable by its permit id where the source allows it (a marker the source
  keeps with the change), so that a write whose result was lost between the source and Link's store is found on the
  next delivery and answered with a receipt, not written again. A connector that cannot do this does not pass
  `exactly_once` and is offered for reading only.
- **The Brain** never signs a second permit for an action it already sent: a lost result is recovered with `reread`
  and the permit ids, never by a new permit (the Alloy mutant `write_back_permits__brain_reissues_on_retry` is the
  failure this rule prevents).

## Conflicts

When a target is not at the permit's `expected_version`, the connector writes nothing and answers `status: conflict`,
`code: version_changed`, with `conflict {step, target, expected_version, found_version, changes?}`: `step` is the first
step (lowest index) whose target it found at another version, and `changes` the previewed fields' values at the
expected version and now, each with its own step (SPEC-write-back-32). The Brain sets the change set to `conflict`
and shows the approver what changed. A reversal is previewed with `at_version` set to the version its original's
receipt recorded, never at the current one, and is a conflict when the source changed since (SPEC-write-back-33, -34).
A `preview` whose `at_version` the target is no longer at answers the same `conflict`, its `step` the preview job's.

## Undo and reversal: not in V1

The founder decided on 2026-11-10 (D-7) that undo is not required for V1. A declaration's `inverse` may be `null` for
every action, the Brain offers no reversal, and `reread`'s use for a reversal's preview and `preview`'s `at_version`
stay in the contract for later (SPEC-write-back-33, -34; WB-32) without a connector having to support them.

## Grouping: all or none

Each action declares how several of its steps can be written together (the founder's decision D-24 added `item`):

| `grouping` | The connector can | The Brain sends |
|---|---|---|
| `atomic` | write several steps on one source all or none, on any of its items | a change set's steps on that source in one `act` job; the receipts are all `written` or all `not_written` |
| `item` | write several steps on one item all or none, but not several items together | one `act` job per item, each with its own permits and receipts; an item's receipts are all `written` or all `not_written` |
| `none` | write one step at a time | one step per `act` job |

Several steps in one `act` job are allowed only when no step's action declares `none`, and only on one item when one
of them declares `item`; Link refuses any other job `grouping_unsupported` (step 7 of "What Knovas Link checks"), and
so may the connector. An `act` job whose steps span items while one of their actions declares `item` is the Brain's
error, never the connector's to write. The preview's `grouping` names what its steps share (`none` if one says none,
else `item` if one says item, else `atomic`) and tells the approver before approving whether the change set is
written all together, all or none per item, or one step at a time; a change set where some acts or steps were written
and some not is `partly applied` (SPEC-write-back-31).

## Results and codes

The statuses are 1.1's: `ok`, `refused`, `conflict`, `unsupported`, `unreachable`, `failed`. A `code` is one of 1.x's
`codes.json`, one of v2's below, or a connector's own of the same shape, never a sentence.

| Code | Meaning |
|---|---|
| `protocol_unsupported` | The site or connector does not speak the job's protocol version |
| `site_not_declared` | The Brain has no site declaration for this certificate yet |
| `action_not_declared` | The connector did not declare this action |
| `params_invalid` | A parameter is missing, unknown or of the wrong kind |
| `conformance_missing` | The connector did not declare actions and pass every conformance property that covers writing; no write job reaches it |
| `staging_unsupported` | The action did not declare the job's staging |
| `grouping_unsupported` | Several steps for an action declaring `grouping: none`, or steps on more than one item for one declaring `grouping: item` |
| `preview_inexact` | The connector cannot compute the change exactly; not approvable |
| `computed_field` | The change would set a field the source computes |
| `target_not_found` | The target does not exist in the source |
| `version_changed` | The target is no longer at the expected version (status `conflict`) |
| `permit_missing` | An act step without its permit |
| `permit_mismatch` | The permit and the job disagree (tenant, source, action, target and parameters, expected version, staging) |
| `permit_bad_signature` | Unreadable or not canonical, unknown key id, another algorithm, or a signature that does not verify |
| `permit_expired` | First delivery after the expiry |
| `permit_wrong_site` | The permit names another site certificate |
| `permit_used` | A repeat of a permit already carried out: the first result, `repeat: true`, nothing written again |
| `partly_written` | Some steps written, some not (grouping `none`) |
| `not_staged` | `review_outcome` or `unstage` for an unknown stage |
| `write_log_unavailable` | Link could not record the permit in its write log; nothing written |

**What a result may carry.** A v2 result holds the values of the change (a preview, receipts, a conflict, a re-read):
customer data. It travels only on the work channel to the Brain, which keeps it with the change set on cloudscale
(GI-DATA-03). It never enters Link's logs, the Platform's reports, a heartbeat or a metric label (GI-DATA-02,
GI-DATA-04); Link logs job ids, kinds, statuses, codes, counts and durations only, as in 1.x. Previews and receipts are
capped (500 changes, 64 KiB per value, 256 KiB per diff); a larger change is refused by the connector with its own code.

## Compatibility with 1.x

- **Version 1.x stays as it is.** Its paths, contracts (`KnovasLink/contracts/`, `1.2.0`), jobs (`fetch`, `write`,
  `probe`), proposals (`/secured/source-writes`) and codes do not change. A component that speaks 1.x keeps its fetch
  and write jobs next to v2 connectors (SPEC-write-back-15, GI-CONN-08's `v1_components_keep_working`).
- **v2 is negotiated per site.** A Link declares protocol 2 with its site declaration; the Brain queues v2 jobs only
  for such a site, so a 1.x Link never receives a job it would refuse as `invalid_job`. A Link that speaks 2 also
  validates 1.x jobs against 1.x's schemas.
- **Connectors behind one Link may differ.** A v2 Link serves 1.x components (local API 1.x) and v2 connectors side by
  side; it hands each job only to a connector that declared its kind and protocol.
- **Moving a source to v2.** A source's write path moves from 1.x proposals to v2 change sets when its connector
  declares v2 actions and a person switches the source over in the Builder; open 1.x proposals for that source are
  settled first (WB-12 moves the first source kind this way). Reading needs no switch.
- **Within v2 only additions.** A receiver ignores fields it does not know in open objects (job, stream message);
  closed objects (declaration, permit, args, result) change only with a new minor version both sides declare.

## The conformance suite

The connector kit (WB-11) ships the suite every connector package runs before it may declare a property. Each
property is a test against the connector and a fake source the kit provides; the connector's own tests add a real
source where one is available.

| Property | What the suite checks |
|---|---|
| `replay_changes_nothing` | Reading the same source twice yields the same stream; an apply of a replayed stream changes nothing (GI-CONN-01) |
| `deletion_guard` | Absence is reported only through a complete `generation` or a `tombstone`; a cut listing yields neither (GI-CONN-02) |
| `preview_equals_receipt` | For every declared action with `preview: exact` and each staging it declares, the receipt's values equal the preview's changes on an unchanged source (for `native_review`, the receipts of the accepted review), and an item that moved since the preview is a conflict, nothing written or staged; a computed field makes the preview inexact; every change, value, difference and conflict names its step, and two steps on one item each show their own changes (D-14); the preview names the grouping its steps share, several steps of one item in one act (`atomic` or `item`) are written all or none, and an act that spans items while one action declares `item` is refused with nothing written (D-24) |
| `exactly_once` | A repeated `act` with the same permit, also after a simulated loss of the result between the write and Link, writes once and answers with the first receipt; a repeated staging `act` answers the same stage, and the source's review holds that one change |
| `permit_refusals` | Every refusal in "What Knovas Link checks" is produced for its case, and nothing is written (run against the kit's Link); the connector's own check refuses, for each staging it declares, a permit that does not bind its step, its staging or this site |
| `no_credential_leaves_site` | No result, part, stream message, log line or error carries the source's credential (the kit plants a canary credential) |
| `review_outcome` | For `native_review`: staged, then accepted gives receipts, declined gives no write, and `unstage`, where the connector offers it (optional in V1, D-7), withdraws |

The suite's report (`report_sha256`) and the package digest go into the declaration. In this draft the declaration is
the connector's own statement; see the open questions.

## Differences from the plan's §1.1

The decided choices (D-4) name the job kinds `preview`, `act`, `reread` and `review_outcome`. This draft keeps them,
and two details go beyond them; the founder approved both with the full text (D-7, 2026-11-10):

1. **adds `unstage`**, so that withdrawing or refusing a change set in the Brain also withdraws its staged change from
   the source's review, instead of leaving it open there. The founder approved the text on 2026-11-10 (D-7) with
   `unstage` optional: a connector need not offer it in V1;
2. **puts the receipt into `act`'s result**: the connector re-reads in the same job right after writing, which keeps
   the window between the write and the re-read small. `reread` is the separate kind for a lost result, a conflict's
   display and a reversal's preview, as §1.1 says.

## Open questions for the founder

1. **Where the Brain's permit key lives**: decided 2026-11-10 (D-8): in Key Vault, like secure-api's other keys.
2. **The keys route's path** (settled 2026-11-10 by the programme's coordinator): `GET
   /secured/connector/v2/permit-keys`, beside the work channel's routes; the Brain's side adopts it.
3. **Who vouches for a conformance report** (decided 2026-11-10, D-9: signed reports come later): in this draft the connector's declaration states the properties it
   passed. Later a Knovas-signed report per package digest could be required before the Builder offers writing.
4. **Defaults**: permit lifetime 3 hours, the protocol's maximum (decided 2026-11-10, D-15 from B2-Q2: the Brain's
   `WRITE_BACK_PERMIT_TTL_SECONDS = 10800`), review polling every 5 minutes, Link's used-permit store kept 30 days
   after expiry.

## Change notes

- **v2.0, amended 2026-12-02 (SS-1194)** (the founder's decision of 2026-11-30): Link itself checks the class bar
  before it hands a connector a write job. Step 7 refuses `conformance_missing` to a connector that did not declare
  actions and pass every write property, and a `review_outcome` or `unstage` to one without `native_review`. New code
  `conformance_missing` in `codes.json` (Link and the kit, `contracts.lock` updated); the kit's reference gate does the
  same (the conformance suite's own gate does not, since it runs a connector before it has passed).
- **v2.0, text corrected 2026-11-10** after the independent verification of Phase A (KnowledgeBase
  `docs/ModernDocs/steering/reports/verification/2026-11-10-write-back-phase-a.md`); no contract file changed, the
  implementations follow the text: Link answers a repeat before anything else about an `act` and reserves a permit
  before the connector sees it (steps 5, 7, 8; findings M1, M2); every refusal is a line of the site's write log (L2);
  a token is read only in its one canonical spelling and an unreadable one is refused, never an error (L1, L5); the
  conformance properties check each declared staging, so a connector that only stages can pass them (M3); the
  conformance table's `unstage` is optional, as D-7 decided, and the lock's `draft` is explained under the status (L6).
- **v2.0, amended 2026-11-10 (D-24)** (the founder's decision of 2026-11-10, option C; nothing of v2 had been
  released, so this amends v2.0 again; the lock stays `2.0.0-draft` with new digests): a third `grouping`, `item`:
  several steps of one item in one `act` job, all or none; the Brain sends one act per item, each with its own permits
  and receipts. `atomic` stays all or none for every step of one act on a source, `none` one step at a time.
  `declaration.schema.json` and `result.schema.json` (the preview's `grouping`) take `item`; `job.schema.json`'s
  `act` and the code `grouping_unsupported` say so; Link refuses steps on several items for an `item` action
  (step 7); the conformance property `preview_equals_receipt` checks it (examples `declaration.item-grouping`,
  `declaration.grouping-other`).
- **v2.0, amended 2026-11-10** (the founder's decisions of 2026-11-10; nothing of v2 had been released, so this
  amends v2.0 and is not a v2.1; the lock stays `2.0.0-draft` with new digests):
  - **D-14** (from D-B1-3): a preview's `changes`, a receipt's `values` and `differences`, and a `conflict` with its
    `changes` each name their `step`, the 0-based index into the job's `args.steps` (for a receipt, the step of its
    permit in the `act` job). Required wherever one belongs to a step, so two actions on one item can be told apart
    (`result.schema.json`, `$defs/step`; the examples `job.preview-two-actions-one-item`,
    `result.preview-two-actions-one-item`; the conformance property `preview_equals_receipt` checks it).
  - **D-15** (from B2-Q2, "3 hours"): a permit may be valid up to 3 hours. The maximum `exp - iat` is 10800 seconds
    instead of 3600, in the permit schema, in Knovas Link's check (step 2) and in the connector kit's.
- **v2.0, 2026-11-10**: approved by the founder (D-7, D-8, D-9).

## Examples (informative)

These examples name real systems to show how a connector maps its source onto the generic messages. None of it is
part of the protocol: the GitHub, Jira and file-share connectors are WB-12, WB-07 and WB-13.

- **GitHub, `direct`.** A connector for GitHub repositories declares `source_kind: "github"`, streams `document`,
  `tombstone`, `generation`, `state`, and an action `set_front_matter` (target kind `file`, preview exact,
  `staging: [direct, native_review]`, `grouping: atomic`, inverse `set_front_matter`). An item's `external_id` is its
  path, its `version` the git blob sha. `act` in `direct` mode reads the file at the head of the target branch,
  compares the blob sha with `expected_version` (else `conflict`), writes one commit with all steps' files (atomic
  through the Git data API: one tree, one commit, the branch moved only if it still points to the commit read),
  carries the permit ids in commit trailers (`Knovas-Permit: <id>`) so a repeat finds the earlier write, re-reads the
  files and answers receipts whose `version_after` is the new blob sha and `source_ref` the commit's URL. The token
  needs `Contents: write` and must be allowed to push to the target branch.
- **GitHub, `native_review`.** The same action commits to a new branch and opens a pull request; `stage_ref` is the
  pull request's URL; `review_outcome` answers `accepted` when it was merged (with receipts from the target branch),
  `declined` when it was closed without merge; `unstage` closes it and deletes the branch.
- **Jira.** A connector declares `source_kind: "jira"`, streams `record`, `tombstone`, `generation`, `state`, and
  actions such as `set_assignee` and `set_due_date` (`staging: [direct]`, `grouping: item`: one edit of an issue
  writes both, but two issues never together) and `transition_issue` (`grouping: none`). An
  item is an issue (`external_id` its key, `version` its `updated` time or change-log id); a field an automation
  computes is in `computed`, so a preview that would set it is inexact. An assignee and a due date of one issue are
  two steps on one item; each change of the preview, the receipts and a conflict names its step (D-14).
- **A file share.** A connector for a mounted folder declares documents and an action that replaces a file through a
  temporary file and a rename, with the file's hash as its version.

## Not in v2.0

Bulk actions (more than one record per step), schema changes in a source, autonomous (standing) writes (they need a
role-based policy that signs their permit: BET-2026-11-earned-autonomy), credentials typed into the Builder and sealed
to a site (WB-20), local MCP servers behind Link (WB-24), and the permission stream types (SA-05).
