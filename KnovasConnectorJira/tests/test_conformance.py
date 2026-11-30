"""J-1, J-2: the connector kit's conformance suite against the Jira connector over a fake Jira. The read properties
(replay_changes_nothing, deletion_guard, no_credential_leaves_site) and the write properties (preview_equals_receipt,
exactly_once, permit_refusals) pass; review_outcome is not applicable (no native_review). The declaration names
exactly what passed (SPEC-write-back-12, -14; GI-CONN-08)."""
from __future__ import annotations

from harness import make_harness
from knovas_connector_jira.connector import CONFORMANCE_PASSED
from knovas_connector_kit import contracts
from knovas_connector_kit.conformance import READ_PROPERTIES, WRITE_PROPERTIES, run


def test_the_suite_passes_every_read_and_write_property():
    report = run(make_harness)
    assert report["failed"] == {}
    assert set(READ_PROPERTIES) | set(WRITE_PROPERTIES) <= set(report["passed"])
    assert report["not_applicable"] == ["review_outcome"]


def test_the_declaration_names_exactly_what_passed():
    report = run(make_harness)
    declaration = make_harness().connector.declaration()
    assert contracts.valid("declaration.schema.json", declaration)
    assert sorted(declaration["conformance"]["passed"]) == sorted(report["passed"]) == sorted(CONFORMANCE_PASSED)


def test_the_report_is_reproducible():
    assert run(make_harness)["report_sha256"] == run(make_harness)["report_sha256"]


# ------------------------------------------------------------------ the report the declaration names (SS-1185)

def test_the_committed_report_is_a_fresh_run_on_this_package():
    """Regenerate after a change of the package (connector.conformance_stamp says how); a stale report fails here
    and stops the image build."""
    from pathlib import Path
    import json
    import knovas_connector_jira.connector as c
    committed = json.loads((Path(c.__file__).parent / "conformance-report.json").read_text(encoding="utf-8"))
    assert committed == run(make_harness), "conformance-report.json is stale: regenerate it"
    assert committed["connector"]["package_sha256"] == c.package_sha256()


def test_the_running_declaration_names_the_report_and_the_package_never_a_zero_hash():
    from knovas_connector_jira.connector import package_sha256
    from knovas_connector_kit.conformance.stamp import ZERO
    declaration = make_harness().connector.declaration()
    assert declaration["conformance"]["report_sha256"] == run(make_harness)["report_sha256"] != ZERO
    assert declaration["connector"]["package_sha256"] == package_sha256() != ZERO


def test_a_report_made_for_another_package_backs_no_property(tmp_path):
    import json
    from knovas_connector_kit.conformance.stamp import ZERO, read, write
    report = run(make_harness)
    write(report, tmp_path / "r.json")
    assert read(tmp_path / "r.json", package_sha256=report["connector"]["package_sha256"]).report_sha256 != ZERO
    other = read(tmp_path / "r.json", package_sha256="1" * 64)
    assert (other.passed, other.report_sha256, other.problem) == ([], ZERO, "report_of_another_package")
    altered = dict(report, passed=report["passed"] + ["review_outcome"])
    (tmp_path / "a.json").write_text(json.dumps(altered), encoding="utf-8")
    assert read(tmp_path / "a.json", package_sha256=report["connector"]["package_sha256"]).problem == "report_altered"
    assert read(tmp_path / "missing.json", package_sha256="1" * 64).problem == "report_missing"
