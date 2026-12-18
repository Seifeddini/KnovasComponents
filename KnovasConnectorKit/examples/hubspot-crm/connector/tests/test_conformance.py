"""The connector kit's conformance suite on the hubspot-crm connector over its recording: the read properties pass, the
write properties do not apply (it declares no action), and the declaration names exactly the committed report, made
for this package (connector.json and the Python files). Write the report again after any change:

    cd tests && PYTHONPATH=../src:. python -m knovas_connector_kit.conformance harness:make_harness \
        > ../src/knovas_connector_hubspot_crm/conformance-report.json
"""
from __future__ import annotations

import json

from knovas_connector_kit import contracts
from knovas_connector_kit.conformance import READ_PROPERTIES, run
from knovas_connector_kit.conformance.stamp import ZERO
from knovas_connector_kit.rest.connector import package_sha256

from harness import make_harness
from knovas_connector_hubspot_crm.connector import PACKAGE_DIR


def test_the_read_properties_pass_and_no_write_property_applies():
    report = run(make_harness)
    assert report["failed"] == {}
    assert sorted(report["passed"]) == sorted(READ_PROPERTIES)
    assert sorted(report["not_applicable"]) == ["exactly_once", "permit_refusals", "preview_equals_receipt",
                                                "review_outcome"]


def test_the_committed_report_is_a_fresh_run_on_this_package():
    committed = json.loads((PACKAGE_DIR / "conformance-report.json").read_text(encoding="utf-8"))
    assert committed == run(make_harness), "conformance-report.json is stale: write it again"
    assert committed["connector"]["package_sha256"] == package_sha256(PACKAGE_DIR)


def test_the_declaration_names_the_report_and_the_package():
    declaration = make_harness().connector.declaration()
    assert contracts.valid("declaration.schema.json", declaration)
    assert declaration["actions"] == [] and declaration["fetch"] is False
    assert declaration["conformance"]["report_sha256"] == run(make_harness)["report_sha256"] != ZERO
    assert sorted(declaration["conformance"]["passed"]) == sorted(READ_PROPERTIES)
