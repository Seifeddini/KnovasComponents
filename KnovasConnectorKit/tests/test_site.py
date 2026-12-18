"""SS-1714: a connector made with the kit runs at a site as its own component behind Knovas Link
(``knovas_connector_kit.site``): it registers with its declaration, reports per source whether it can read it, answers
a probe, refuses ``run`` and every job it does not declare. Link is an in-process fake (``fake_link.py``)."""
from __future__ import annotations

import functools

from fake_link import TOKEN, URL, FakeLink
from test_rest import BASE, HOST, SECRET, config, two_pages

from knovas_connector_kit import contracts
from knovas_connector_kit import site as S
from knovas_connector_kit.rest import replay as R
from knovas_connector_kit.rest import spec as spec_module
from knovas_connector_kit.rest.client import credential_from_environment
from knovas_connector_kit.rest.connector import RestRecordsConnector

SPEC = spec_module.load(config())
ENV = {"SYNC_CREDENTIAL_SRC": SECRET, "SYNC_CREDENTIAL_SRC_HOST": HOST}
SOURCES = [{"workspace": "ws-1", "key": "src", "kind": "made_up_records", "access": "read", "settings": {}},
           {"workspace": "ws-1", "key": "nocred", "kind": "made_up_records", "access": "read", "settings": {}}]


def site(link: FakeLink) -> S.Site:
    client = S.LinkClient(URL, "records-connector", TOKEN, kind=SPEC.source_kind, version=SPEC.version, session=link)
    make = functools.partial(RestRecordsConnector, SPEC, session=R.Replay(two_pages()))
    return S.Site(client, make, credential=lambda s: credential_from_environment(s, SPEC.source_kind, ENV))


def test_it_registers_with_its_declaration_and_only_the_probe():
    link = FakeLink(SOURCES)
    site(link).register()
    sent = link.registered[0]
    assert sent["kind"] == "made_up_records" and sent["job_kinds"] == ["probe"]
    assert contracts.valid("declaration.schema.json", sent["declaration"])
    assert sent["declaration"]["actions"] == [] and sent["declaration"]["streams"][0] == "record"


def test_a_heartbeat_reports_per_source_whether_it_can_be_read_and_refuses_run():
    link = FakeLink(SOURCES)
    s = site(link)
    link.commands = [{"id": "c1", "command": "run", "args": {"kind": "dry_run"}}]
    s.tick()
    assert link.done == {"c1": "refused"}
    assert {c["source"]: c["code"] for c in link.checks[-1]} == {"src": "source.ok",
                                                                 "nocred": "made_up_records.no_credential"}
    assert link.beats[-1]["open_errors"] == 0 and s.open_errors == 1
    s.tick()
    assert len(link.checks) == 1                                      # unchanged sources are not checked again
    link.commands = [{"id": "c2", "command": "check"}]
    s.tick()
    assert len(link.checks) == 2 and link.done["c2"] == "ok"
    assert SECRET not in repr(link.checks) + repr(link.beats) + repr(link.registered)


def test_a_probe_is_answered_and_a_write_job_is_unsupported():
    link = FakeLink(SOURCES)
    s = site(link)
    link.jobs = [{"id": "j1", "kind": "probe", "args": {}}, {"id": "j2", "kind": "preview", "args": {}}]
    assert s.poll_once(0) and s.poll_once(0) and not s.poll_once(0)
    assert link.results["j1"]["status"] == "ok"
    assert link.results["j2"]["status"] == "unsupported"


def test_without_its_address_or_token_it_does_not_start(tmp_path):
    assert S.serve(RestRecordsConnector, name="x", kind="y", version="0.1.0", credential=lambda s: None,
                   environ={}) == 2
    assert S.serve(RestRecordsConnector, name="x", kind="y", version="0.1.0", credential=lambda s: None,
                   environ={"SYNC_LINK_URL": URL, "SYNC_LINK_TOKEN_FILE": str(tmp_path / "missing")}) == 2
    assert BASE.startswith("https://")
