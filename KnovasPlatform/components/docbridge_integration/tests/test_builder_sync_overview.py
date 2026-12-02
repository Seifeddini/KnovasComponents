"""The sync overview (SS-1220, DEC-0094 option C).

One list under «Betrieb › Synchronisation». States and their German next step come from what is stored.
A local «nicht angemeldet» row appears only for the connector client or the GitHub sync this process already
holds, and only while no row of that kind exists. Nothing here calls a component.
"""
import datetime as dt

import pytest

from builder import components as C
from builder import overview as O
from builder import protocol as P
from builder import protocol_v2 as V2
from builder_harness import MemorySecrets, MemoryWorkspaceStore, StandInUser, make_app

TENANT = "t-sync"
NOW = dt.datetime(2026, 12, 2, 12, tzinfo=dt.timezone.utc)
LIMITS = dict(C.LIMITS)
ZERO = "0" * 64


def _component(**over):
    base = {"id": "c1", "name": "Sync", "kind": "sync_component", "transport": "v1", "state": "enrolled",
            "last_heartbeat_at": NOW.isoformat(), "open_errors": 0, "reported_state": "online", "telemetry": {}}
    base.update(over)
    return base


def _ago(**delta):
    return (NOW - dt.timedelta(**delta)).isoformat()


class TestEachState:
    def test_online_names_no_next_step(self):
        found = O.reason(_component(), NOW, LIMITS)
        assert found["state"] == "online" and found["fix"] == ""
        assert "ohne offene Fehler" in found["text"]

    def test_offline_says_how_long_and_what_to_do(self):
        found = O.reason(_component(last_heartbeat_at=_ago(hours=2)), NOW, LIMITS)
        assert found["state"] == "offline" and "seit 2 Stunden" in found["text"]
        assert "docker compose ps" in found["fix"]

    def test_offline_when_link_cannot_reach_the_component(self):
        found = O.reason(_component(transport="link", telemetry={"state": "offline"}), NOW, LIMITS)
        assert found["code"] == "component_unreachable"
        assert "neu starten" in found["fix"]

    def test_degraded_names_the_errors_and_since_when(self):
        found = O.reason(_component(open_errors=2, reported_state="degraded",
                                    source_checks={"w/akten": {"code": "fetch.http_401"}}), NOW, LIMITS,
                        events=[{"code": "state.degraded", "at": _ago(minutes=40)}])
        assert found["state"] == "degraded" and "2 offene Fehler" in found["text"] and "fetch.http_401" in found["text"]
        assert "40 Minuten" in found["text"] and "Token" in found["fix"]

    def test_degraded_without_a_code_still_says_what_to_do(self):
        found = O.reason(_component(reported_state="degraded"), NOW, LIMITS)
        assert found["code"] == "component_degraded_unnamed"
        assert "ohne einen Fehlercode" in found["text"] and "docker compose logs" in found["fix"]

    def test_a_link_with_a_stale_probe_says_to_check_now(self):
        found = O.reason(_component(kind="knovas_link", name="Link",
                                    telemetry={"probe": {"ok": True, "last_at": _ago(minutes=30)}}), NOW, LIMITS)
        assert found["code"] == "link_probe_stale" and "30 Minuten" in found["text"]
        assert "Jetzt prüfen" in found["fix"]

    def test_paused_says_to_resume(self):
        found = O.reason(_component(paused=True), NOW, LIMITS)
        assert found["state"] == "paused" and "Fortsetzen" in found["fix"]

    def test_pending_says_to_enrol(self):
        found = O.reason(_component(state="pending"), NOW, LIMITS)
        assert found["state"] == "pending" and "Einmal-Token" in found["fix"]

    def test_revoked_says_to_delete_or_enrol_again(self):
        found = O.reason(_component(state="revoked"), NOW, LIMITS)
        assert found["state"] == "revoked" and "neu anmelden" in found["fix"]

    def test_state_of_thresholds_are_unchanged(self):
        assert C.LIMITS["link_probe_minutes"] == 10 and C.LIMITS["offline_after_minutes"] == 30
        fresh = _component(kind="knovas_link", telemetry={"probe": {"ok": True, "last_at": NOW.isoformat()}})
        assert C.state_of(fresh, NOW, LIMITS) == "online"
        stale_beat = _component(kind="knovas_link", last_heartbeat_at=_ago(minutes=11),
                                telemetry={"probe": {"ok": True, "last_at": NOW.isoformat()}})
        assert C.state_of(stale_beat, NOW, LIMITS) == "offline"


def _declaration(passed, *, fetch=True):
    return {"protocol": "2.0", "connector": {"name": "jira", "version": "0.1.0", "package_sha256": "ab" * 32},
            "source_kind": "jira", "streams": ["record"], "fetch": fetch,
            "actions": [{"name": "set_status", "target_kind": "issue",
                         "params": [{"name": "status", "kind": "string", "required": True}],
                         "preview": "exact", "staging": ["direct"], "grouping": "none", "inverse": None}],
            "conformance": {"suite": "2.0.0", "passed": list(passed), "report_sha256": "cd" * 32}}


class TestTheDeclaration:
    def test_the_hashes_are_kept_and_a_document_name_in_one_is_refused(self):
        kept = V2.check_declaration(_declaration(V2.PROPERTIES))
        assert kept["package_sha256"] == "ab" * 32 and kept["conformance"]["report_sha256"] == "cd" * 32
        assert "connector" not in kept
        bad = _declaration(V2.PROPERTIES)
        bad["connector"]["package_sha256"] = "Mandat Müller.pdf"
        with pytest.raises(ValueError):
            V2.check_declaration(bad)
        site = P.check_site({"components": [{"name": "jira", "kind": "sync_component", "version": "1",
                                             "state": "online", "capabilities": [], "declaration": bad}]})
        assert "declaration" not in site["components"][0]
        assert site["components"][0]["declaration_refused"].startswith("declaration")

    @pytest.mark.parametrize("passed,read,write", [
        (V2.PROPERTIES, True, True),
        (V2.READ_PROPERTIES, True, False),
        ([], False, False),
    ])
    def test_the_panel_for_all_some_and_none(self, monkeypatch, passed, read, write):
        monkeypatch.setenv("BUILDER_PROTOCOL_V2", "true")
        panel = O.declaration_panel({"telemetry": {"declaration": V2.check_declaration(_declaration(passed))}})
        assert panel["declared"] and panel["source_kind"] == "jira"
        assert panel["package_sha256"] == "ab" * 32 and panel["report_sha256"] == "cd" * 32
        assert [p["passed"] for p in panel["properties"]].count(True) == len(passed)
        offers = {o["name"]: o["offered"] for o in panel["offers"]}
        assert offers["Lesen"] is read and offers["Zurückschreiben"] is write
        assert offers["Abrufen"] is True

    def test_a_telemetry_field_with_a_document_name_is_refused(self):
        with pytest.raises(P.ProtocolError) as caught:
            P.check_site({"components": [{"name": "Mandat Müller.pdf", "kind": "sync_component", "version": "1",
                                          "state": "online", "capabilities": []}]})
        assert caught.value.code == "bad_field"


def _world(local=None):
    admin = StandInUser({"admin"}, "Ada Admin")
    store = MemoryWorkspaceStore({str(admin.id): admin.display_name})
    secrets = MemorySecrets()
    app = make_app(admin, store, tenant=TENANT, component_secrets=secrets, local_services=local)
    return {"http": app.test_client(), "store": store, "gate": app.extensions["builder_gate"], "secrets": secrets}


def _enrol(world, kind="knovas_connector", name="Ablage"):
    answer = world["http"].post("/builder/api/components/enrol", json={"kind": kind, "name": name, "site": "Büro"})
    assert answer.status_code == 201, answer.get_json()
    return answer.get_json()


class TestThePage:
    def test_a_person_without_the_site_role_is_refused(self):
        world = _world()
        world["gate"].user = StandInUser({"builder_viewer"}, "Leser")
        answer = world["http"].get("/builder/betrieb/synchronisation")
        assert answer.status_code == 403 and "Zugänge verwalten" in answer.get_data(as_text=True)

    def test_the_local_rows_and_no_call_in(self):
        calls = []

        def flags():
            calls.append("flags")
            return {"knovas_connector": True, "brain_sync": True}

        def adapter(component):
            calls.append("call")
            raise AssertionError(component)

        admin = StandInUser({"admin"})
        store = MemoryWorkspaceStore({str(admin.id): admin.display_name})
        app = make_app(admin, store, tenant=TENANT, component_secrets=MemorySecrets(), local_services=flags,
                       adapters=adapter)
        page = app.test_client().get("/builder/betrieb/synchronisation").get_data(as_text=True)
        assert calls == ["flags"]
        assert page.count('data-sync-state="unenrolled"') == 2
        assert 'data-enrol-kind="knovas_connector"' in page and 'data-enrol-kind="github_runner"' in page
        assert "Einmal-Token" in page

    def test_an_existing_row_suppresses_only_its_own_local_row(self):
        world = _world(lambda: {"knovas_connector": True, "brain_sync": True})
        _enrol(world, "knovas_connector", "Ablage")
        page = world["http"].get("/builder/betrieb/synchronisation").get_data(as_text=True)
        assert page.count('data-sync-kind="knovas_connector"') == 1
        assert 'data-sync-state="pending"' in page
        assert 'data-enrol-kind="github_runner"' in page
        assert 'data-enrol-kind="knovas_connector"' not in page

    def test_a_held_removal_is_an_alert_with_approve_and_reject(self):
        world = _world()
        made = _enrol(world, "sync_component", "Sync")
        world["store"].update_component(made["id"], state="enrolled", last_heartbeat_at=dt.datetime.now(dt.timezone.utc).isoformat())
        world["store"].add_held(made["id"], mapping="akten", retire={"Akte": 4}, share=0.4)
        page = world["http"].get("/builder/betrieb/synchronisation").get_data(as_text=True)
        assert 'data-alert="held_removal"' in page and "4 Entfernungen" in page
        assert "Freigeben" in page and "Ablehnen" in page

    def test_a_stale_source_is_visible_against_its_window(self):
        lines = O.read_lines([{"name": "Akten", "key": "akten", "last_read_ok_at": _ago(days=9),
                               "freshness": "7 d", "mappings": 1}], NOW)
        assert lines[0]["stale"] and "9 Tagen" in lines[0]["text"] and "7 d" in lines[0]["text"]
        fresh = O.read_lines([{"name": "Akten", "key": "akten", "last_read_ok_at": _ago(hours=2),
                               "freshness": "7 d", "mappings": 1}], NOW)
        assert fresh[0]["stale"] is False

    def test_the_declaration_panel_on_the_component_page(self, monkeypatch):
        monkeypatch.setenv("BUILDER_PROTOCOL_V2", "true")
        world = _world()
        made = _enrol(world, "sync_component", "Jira")
        world["store"].update_component(
            made["id"], state="enrolled", last_heartbeat_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            telemetry={"declaration": V2.check_declaration(_declaration([]))})
        page = world["http"].get(made["url"]).get_data(as_text=True)
        assert "data-declaration-kind>jira" in page
        assert 'data-property="deletion_guard" data-passed="no"' in page
        assert 'data-offer="Lesen" data-offered="no"' in page
        assert "ab" * 32 in page and "cd" * 32 in page
