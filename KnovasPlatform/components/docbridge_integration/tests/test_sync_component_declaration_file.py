"""The committed declaration of the sync component's GitHub connector (SS-959):
``sync_component/src/sync_component/declaration.json`` is what it declares for protocol 2.0, so that a reader without
this package (the backend sheet check of the Knovas GmbH Brain folder) sees its streams, fetch, actions and
conformance from a file.

The file leaves out ``connector.package_sha256``, which changes with every edit of the package, and is made with no
writable facts: the running declaration adds one parameter per fact the published mappings let a person change, which
only the site knows. After a change of the declaration, write the file again from
KnovasPlatform/components/docbridge_integration/:
``KNOVAS_WRITE_DECLARATION=1 python -m pytest -q tests/test_sync_component_declaration_file.py``.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

SYNC_SRC = Path(__file__).resolve().parents[2] / "sync_component" / "src"
if str(SYNC_SRC) not in sys.path:
    sys.path.insert(0, str(SYNC_SRC))

from knovas_connector_kit import contracts  # noqa: E402
from sync_component import github_v2  # noqa: E402

FILE = SYNC_SRC / "sync_component" / "declaration.json"


def committed_form(declaration: dict) -> dict:
    """The declaration without the package's digest."""
    out = json.loads(json.dumps(declaration))
    out["connector"].pop("package_sha256", None)
    return out


def running(facts=()) -> dict:
    return github_v2.GitHubConnector(source=lambda key: None, credential=lambda source: None,
                                     compile=lambda source: None, facts=lambda: list(facts),
                                     data_dir=Path(tempfile.mkdtemp(prefix="gh-decl-"))).declaration()


def test_the_committed_declaration_is_the_running_one_without_writable_facts():
    want = committed_form(running())
    if os.environ.get("KNOVAS_WRITE_DECLARATION") == "1":
        FILE.write_text(json.dumps(want, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    got = json.loads(FILE.read_text(encoding="utf-8"))
    assert got == want, "declaration.json is stale: write it again (see this module's docstring)"


def test_writable_facts_only_add_parameters():
    plain, with_facts = running(), running(["owner", "status"])
    assert contracts.valid("declaration.schema.json", with_facts)
    assert [p["name"] for p in with_facts["actions"][0]["params"]] == ["mapping", "owner", "status"]
    with_facts["actions"][0]["params"] = plain["actions"][0]["params"]
    assert committed_form(with_facts) == committed_form(plain)
