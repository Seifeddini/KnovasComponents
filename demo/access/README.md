# Access restrictions for the demo tenants

Work item: `FEAT-2026-11-19-demo-law-firm` (bet `BET-2026-11-brain-builder`). Everything here is for the two DEMO
tenants and their invented data: Quarzfels Advokatur (law firm) and Arvenhof Treuhand AG (fiduciary). No customer
tenant is touched, and the tool refuses to run when the certificate belongs to another tenant than the plan names.

## What it does

`demo_access.py` reads one plan per tenant (`quarzfels.yaml`, `arvenhof.yaml`) and, through the Core's secure API:

1. creates the plan's access groups under the parent the plan names (a group that exists is reused by name; the
   tenant's administrator and everyone groups are never created, moved, renamed or deleted; other groups in the
   tenant are left alone),
2. sets `required_groups` on the nodes each rule matches: the selected nodes (by type, by `key` fact, or by a
   `where` on a fact) and what hangs on them (`include`, nested for a second hop),
3. sets the access groups of the stored documents behind a rule with `documents: true` (the documents filed on its
   Dokument nodes, and the documents whose pointer is the node's `pfad` fact).

A node or document matched by two rules belongs to the first rule in the plan. Node types are never restricted. A
fact needs no groups of its own: the Core reads facts through their node, and a hidden node hides them.

`people` and `agents` in a plan are not sent to the Core. The tool checks that they name groups of the plan and
copies them, with the group ids, into the result file. `platform_people.py` reads the same plan and that result
(`--groups <result file>`: its top-level `groups` maps every group name, `admin` and `everyone` to the Core's id).

## Run order

```bash
export BRAIN_API_URL=https://...:8443        # the Core's secure API
export BRAIN_CERT=/path/tenant-cert.pem      # the tenant's own client certificate
export BRAIN_KEY=/path/tenant-key.pem
export BRAIN_CA=/path/ca-bundle.pem

python3 demo_access.py plan  --plan quarzfels.yaml     # read only: counts, and quarzfels.resolved.json
python3 demo_access.py apply --plan quarzfels.yaml     # writes; quarzfels.result.json; exit code 1 on any failure
python3 demo_access.py check --plan quarzfels.yaml     # read only: PASS/FAIL lines with counts
python3 demo_access.py undo  --plan quarzfels.yaml     # back to unrestricted; groups stay unless --delete-groups
python3 demo_access.py restore --plan quarzfels.yaml --backup-dir <folder>   # put a backup of re-created nodes back
```

`--api --cert --key --ca` replace the four variables. `apply --resolved quarzfels.resolved.json` applies exactly
what `plan` resolved, without reading the graph again. Every command reads the tenant's current state first, so a
second `apply` sends no write and says so. `undo` only clears objects that carry exactly the plan's groups
(`--force` clears matched objects with other groups too).

The tool is gentle with the Core: one request at a time, at most 6 a second (`--rate`), and 429, 5xx and dropped
connections are tried again with a backoff. The first node write and the first document write are probes: when one
of them fails on every try, that kind of write is not tried again in the run (for nodes on the graph store, see
below).

## Where the certificates come from

Each demo tenant has its own client certificate, issued by Knovas for that tenant; the same one brain-runner uses to
load the tenant's Brain. The files stay outside this repository. The tool never prints a certificate or a key; it
reads the certificate's subject only to compare the tenant id with the plan's.

No identity is sent: both tenants run with the posture `disabled`, where the Core accepts a group assignment from
the tenant's certificate alone. For a tenant switched to `enforcing`, `--acting-as-admin` names the administrator
group as the caller's. A `brokered` tenant needs a signed note, which this tool does not make.

## Nodes on the graph store are created again

On a tenant whose Brain is on the graph store, the Core sets a node's groups only when the node is created. A change
on an existing node answers `503 brain_cutover_in_progress`. Both demo tenants are on the graph store.

So `apply` tries the change once, on the first node. When the Core refuses it that way, the tool creates the nodes
again: it reads everything a node holds, deletes the node, creates it with the planned groups, and puts back its
facts, filings and edges. The new node differs from the old one in its id and its groups, nothing else. brain-runner
finds a node by its type and `key` fact and keeps its bookkeeping as facts, and all of those are copied as they
are, so its next plan shows no change for these nodes. `undo` works the same way, with no groups.

`--recreate` skips the first try. `--no-recreate` forbids the re-creation: the tool then only reports the refusal.

```bash
python3 demo_access.py plan  --plan arvenhof.yaml                        # also: how many nodes, facts, edges, write calls, minutes
python3 demo_access.py apply --plan arvenhof.yaml --limit 1              # try it on one node (or --only-key AUF-1033-Lohn)
python3 demo_access.py apply --plan arvenhof.yaml                        # all of them, then the documents
python3 demo_access.py check --plan arvenhof.yaml
```

What protects the data:

- **Backup first.** Before anything is deleted, every node of the run is written to a backup folder: the node, its
  facts, edges, filings and the Core's raw answers, one JSON file a node, plus `index.json`. Default:
  `run/<tenant>/backup-<time>/` next to the tool (`--backup-dir` names another, empty folder). The folder holds
  tenant content and is not committed.
- **A trial node of its own.** Before the first delete the tool creates and deletes an empty node with the planned
  groups. A Core that refuses that has lost nothing.
- **One node at a time, read back at once.** Each node is deleted, created and filled, then read back and compared
  with its backup: type, name, description, end date, groups, every fact (name, value, validity, status) and every
  filing. If it differs, the run stops there. The nodes after it are untouched, and the output names the backup file.
- **Edges once, at the end of each rule.** An edge is put back when both of its ends are in their final form, with
  the same relation and direction. An edge between two re-created nodes is made once, between the two new ids.
  An edge gets no groups of its own unless it had some. At the end every node's edges are compared with its backup.
- **Nothing is carried half.** A node with identifiers, filters, sections, sort proposals, evidence links on a
  fact, a fact or edge the Core derived, or a fact whose status is neither manual nor rejected is not touched. It is
  reported with the reason, and the exit code is 1.
- **Retired nodes.** The Core lists no edge of a node whose validity has ended, so such an edge cannot be backed
  up. If the tenant has retired nodes, nothing is re-created unless you pass `--allow-retired-neighbours`.

The output ends with `PASS` or `FAIL` and counts. Any `FAIL`, any node left alone and any stop gives exit code 1.

### Resume

Every step is written to `journal.jsonl` in the backup folder before the next one starts. A run that stopped or
died is finished from there:

```bash
python3 demo_access.py apply --plan arvenhof.yaml --resume run/<tenant>/backup-<time>
```

A node that was deleted and not fully restored is completed from its backup file; it is not read from the Core
again. A write whose answer was lost is looked up before it is sent again, so nothing is written twice. A new run
does not start while an earlier one in the same `run/<tenant>/` folder is unfinished. Do not run brain-runner
between a stopped run and its resume: it would create the missing nodes itself, and the resume then stops rather
than make them twice.

### Restore

```bash
python3 demo_access.py restore --plan arvenhof.yaml --backup-dir run/<tenant>/backup-<time>
```

`restore` creates every node of the backup that was deleted or re-created once more, as the backup holds it and
with the groups it had then (none, for these tenants). It is the way back after a run that went wrong. Anything
written to those nodes after the backup is lost, so after a good run prefer `undo`, which reads the nodes again.
`restore` refuses a backup whose nodes a later run has already re-created.

### What changes all the same

- Node ids, fact ids and edge ids are new, and so are the creation times. brain-runner's state file keeps old ids
  only as a cache and finds nodes by key. Anything else that stored a node id (a Platform page, a link) must look
  the node up again.
- Facts that are closed (their `valid_to` has passed) or not valid yet are not listed by the Core. They cannot be
  backed up and are gone with the old node. brain-runner does not read them either.
- A filing made at upload is put back as a manual filing.
- Write rules on edges are not read (one request an edge would list the whole tenant each time); a node's own
  write rule is carried.
- The re-creation sends no identity: it is for tenants with the posture `disabled`.

## Tests

```bash
python3 -m pytest demo/access/tests -q
```

The tests run the tool against an in-process stand-in for the Core's routes: no network and no certificate.
