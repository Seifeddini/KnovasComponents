"""The conformance harness of the hubspot-crm connector over its recording (``recordings/main.json``), offline:

    python -m knovas_connector_kit.conformance harness:make_harness > ../src/knovas_connector_hubspot_crm/conformance-report.json

(from tests/, with ``src`` and this folder on the path). The suite deletes an item behind the connector, cuts the
listing to one page (a stream of the recording needs two pages) and makes a call fail with the credential in its text.
"""
from __future__ import annotations

from pathlib import Path

from knovas_connector_kit.rest import replay

from knovas_connector_hubspot_crm.connector import SPEC, Connector

RECORDING = Path(__file__).resolve().parent / "recordings" / "main.json"


def make_harness() -> replay.ReplayHarness:
    return replay.ReplayHarness(SPEC, Connector, replay.load(RECORDING))
