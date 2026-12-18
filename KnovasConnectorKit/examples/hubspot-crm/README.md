# Example: a HubSpot CRM connector from its API description (SS-1714)

- `openapi.json`: an excerpt of HubSpot's CRM v3 objects API, written by hand: the companies and deals list
  operations, their parameters (`limit`, `after`, `properties`, `associations`, `archived`), their answers and a
  bearer scheme for a private app's token. Not HubSpot's file.
- `connector.config.json`: the short configuration (record kinds, keys, `updatedAt` as the change field, the fields a
  mapping reads, the deal's link to its companies, a page size of 2 so the recording has two pages per stream).
- `connector/`: the package exactly as the generator writes it, plus what a person adds: the recording
  `tests/recordings/main.json` (made-up companies and deals on `.example` domains, no call to HubSpot), the expected
  stream and the conformance report.

Write the package again after changing either input (the kit's `tests/test_openapi.py` fails until you do), from
`KnovasConnectorKit/`:

```bash
PYTHONPATH=src python -m knovas_connector_kit.openapi --spec examples/hubspot-crm/openapi.json \
    --config examples/hubspot-crm/connector.config.json --out examples/hubspot-crm/connector \
    --context-path KnovasConnectorKit/examples/hubspot-crm/connector --force
```

The steps around it are the kit's README, "Build a custom connector in two days".
