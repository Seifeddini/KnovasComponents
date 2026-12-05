# Backend sheet check (SS-959)

A backend sheet describes one kind of source a company connects to its Brain: how it gets there, what is read,
fetched and written, the credential, the setup and the gaps. The sheets live in the Knovas GmbH Brain folder, not
here. This tool checks them against this repository's code and renders their generated fields. Its card is
[`L2-backend-sheets`](../../docs/components/L2-backend-sheets.card.yaml).

```bash
python scripts/backend_sheets/backend_sheets.py check  --sheets <folder>/sources/software/backends \
  --settings <folder>/sources/software/backends/check.yaml --repo .
python scripts/backend_sheets/backend_sheets.py render --sheets ... --settings ... --repo . \
  --out <folder>/reports/generated/backends [--check]
```

The settings file (format 1) sits beside the sheets and tells the tool where this repository keeps what it reads:

- `connectors`: per kind of source, the committed declaration and conformance report of its protocol 2.0
  connector (`declaration.json` and `conformance-report.json`; a test beside each connector keeps the first equal
  to the running declaration).
- `registries`: module-level dicts whose keys name kinds. `means: read` for a dict keyed by kind, or a mapping
  from the first element of a `(job, kind)` key to `fetch` or `write`.
- `cards`: the folder of the component cards.
- `external`: the components, switches and files a sheet may name that live in another repository.

The check runs in the Brain folder's CI against this repository's `main`, so the sheets stay private. The tool's
own tests run in this repository's CI (job `backend-sheets`). It needs PyYAML only.
