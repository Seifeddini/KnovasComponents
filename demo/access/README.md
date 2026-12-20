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
```

`--api --cert --key --ca` replace the four variables. `apply --resolved quarzfels.resolved.json` applies exactly
what `plan` resolved, without reading the graph again. Every command reads the tenant's current state first, so a
second `apply` sends no write and says so. `undo` only clears objects that carry exactly the plan's groups
(`--force` clears matched objects with other groups too).

The tool is gentle with the Core: one request at a time, at most 6 a second (`--rate`), and 429, 5xx and dropped
connections are tried again with a backoff. The first node write and the first document write are probes: when one
of them fails on every try, that kind of write is not tried again in the run.

## Where the certificates come from

Each demo tenant has its own client certificate, issued by Knovas for that tenant; the same one brain-runner uses to
load the tenant's Brain. The files stay outside this repository. The tool never prints a certificate or a key; it
reads the certificate's subject only to compare the tenant id with the plan's.

No identity is sent: both tenants run with the posture `disabled`, where the Core accepts a group assignment from
the tenant's certificate alone. For a tenant switched to `enforcing`, `--acting-as-admin` names the administrator
group as the caller's. A `brokered` tenant needs a signed note, which this tool does not make.

## Known limit

On a tenant whose Brain is on the graph store, the Core cannot yet change the groups of an existing node: the write
answers `503 brain_cutover_in_progress` on every try. The tool sees that at its first node write, stops the node
writes, still sets the documents, and says what happened. Group creation and document access do not depend on it.

## Tests

```bash
python3 -m pytest demo/access/tests -q
```

The tests run the tool against an in-process stand-in for the Core's routes: no network and no certificate.
