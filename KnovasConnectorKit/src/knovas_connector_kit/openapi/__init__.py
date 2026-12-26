"""Write a connector package from an OpenAPI 3 description and a short configuration (SS-1714).

    python -m knovas_connector_kit.openapi --spec <openapi.json|yaml> --config <connector.yaml|json> --out <folder>

The package reads with ``knovas_connector_kit.rest``: the generator only decides its ``connector.json`` (the list
operations, the items, the key, the change field, paging, fields, links, authentication) and writes the files around
it. What it had to guess it says, in ``connector.json``'s ``draft_notes`` and in the package's README: a person checks
those before the first recording. YAML needs PyYAML; JSON needs nothing.
"""
