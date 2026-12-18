"""The hubspot-crm connector: the kit's ``RestRecordsConnector`` over ``connector.json`` beside this file.

Change what it reads in ``connector.json``. Change an item before it becomes a record in ``transform`` (return None to
leave the item out). Both are part of what the conformance report is made for: after a change, record or replay again,
write the expected stream and the report again (README.md, "Day 2").
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from knovas_connector_kit.rest.connector import RestRecordsConnector
from knovas_connector_kit.rest.spec import load_file

PACKAGE_DIR = Path(__file__).resolve().parent
SPEC = load_file(PACKAGE_DIR / "connector.json")


class Connector(RestRecordsConnector):
    def __init__(self, **kwargs: Any):
        super().__init__(SPEC, package_dir=PACKAGE_DIR, **kwargs)

    def transform(self, stream: str, item: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        return item
