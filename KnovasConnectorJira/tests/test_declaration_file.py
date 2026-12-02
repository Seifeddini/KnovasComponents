"""The committed declaration (SS-959): ``src/knovas_connector_jira/declaration.json`` is what the connector declares,
so that a reader without this package (the backend sheet check of the Knovas GmbH Brain folder) sees its streams,
fetch, actions and conformance from a file.

The file leaves out ``connector.package_sha256``, which changes with every edit of the package; everything else is the
running declaration. After a change of the declaration, write the file again from KnovasConnectorJira/:
``KNOVAS_WRITE_DECLARATION=1 python -m pytest -q tests/test_declaration_file.py``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from knovas_connector_jira.connector import JiraConnector
from knovas_connector_kit import contracts

FILE = Path(__file__).resolve().parents[1] / "src" / "knovas_connector_jira" / "declaration.json"


def committed_form(declaration: dict) -> dict:
    """The declaration without the package's digest."""
    out = json.loads(json.dumps(declaration))
    out["connector"].pop("package_sha256", None)
    return out


def running() -> dict:
    return JiraConnector(source=lambda key: None, credential=lambda source: None).declaration()


def test_the_committed_declaration_is_the_running_one():
    want = committed_form(running())
    if os.environ.get("KNOVAS_WRITE_DECLARATION") == "1":
        FILE.write_text(json.dumps(want, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    got = json.loads(FILE.read_text(encoding="utf-8"))
    assert got == want, "declaration.json is stale: write it again (see this module's docstring)"


def test_the_running_declaration_is_valid_and_the_file_only_drops_the_package_digest():
    decl = running()
    assert contracts.valid("declaration.schema.json", decl)
    assert set(decl["connector"]) - set(committed_form(decl)["connector"]) == {"package_sha256"}
