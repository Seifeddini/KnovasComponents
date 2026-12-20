"""SS-1718: «Indexierung» in the Builder. The admin Ingestion tab's write path as JSON, without a second-person
confirmation (Siran, 20 Dec 2026), for admin and ingestion_manager only; reads that turn the connector's status into
run, coverage, reasons, throughput, verdict and checks; a file lookup that never logs what was asked."""
from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

flask = pytest.importorskip("flask")

from identity.ingestion_compiler import IngestionProfile, SourceFolder
from identity.ingestion_profiles import ProfileVersion
from web_interface import admin_ingestion, builder_indexing


class FakeRepo:
    rows: list = []

    def __init__(self, conn) -> None:
        pass

    def current(self, name="default"):
        return next((v for v in FakeRepo.rows if v.is_current), None)

    def versions(self, name="default"):
        return sorted(FakeRepo.rows, key=lambda v: -v.version)

    def save_new_version(self, profile, *, name="default", by, approved_by=None):
        FakeRepo.rows = [replace(v, is_current=False) for v in FakeRepo.rows]
        row = ProfileVersion(id=uuid.uuid4(), name=name, version=len(FakeRepo.rows) + 1, profile=profile,
                             is_current=True, created_at=datetime.now(timezone.utc), created_by=by.id,
                             approved_by=approved_by, pushed_at=None)
        FakeRepo.rows.append(row)
        return row

    def mark_pushed(self, vid):
        FakeRepo.rows = [replace(v, pushed_at=datetime.now(timezone.utc)) if v.id == vid else v for v in FakeRepo.rows]


class FakeConnector:
    def __init__(self) -> None:
        self.calls: list = []
        self.pushed: list = []
        self.answer = {
            "scheduler_state": "running", "worker_alive": True, "last_run_at": "2026-12-20T09:00:00+00:00",
            "document_sync": {"total": 1000, "synced": 900, "pending": 60, "modified": 40, "excluded_max_age": 5,
                              "sources": [{"index": 0, "total": 1000, "synced": 900, "pending": 60, "modified": 40}]},
            "not_indexed": {"retrying": 3, "partial": 2, "unconvertible": 1, "skipped_other": 0},
            "extraction": {"outdated": 0},
            "capabilities": ["source_fields_v1", "field_templates_v1", "metadata_fields_v1", "metadata_fields_v2"],
            "removals_held": None,
            "throughput": {"per_minute": 20.0, "buckets": [], "today": {"sent": 400, "failed": 6, "bytes": 1},
                           "last_success_at": datetime.now(timezone.utc).isoformat()},
        }

    def status(self):
        self.calls.append("status")
        return self.answer

    def push(self, compiled):
        self.calls.append("push")
        self.pushed.append(compiled)
        return {"applied": "started"}

    def capabilities(self):
        return frozenset(self.answer.get("capabilities") or ())

    def start(self):
        self.calls.append("start")
        return {}

    def stop(self):
        self.calls.append("stop")
        return {}

    def requeue_reextract(self):
        self.calls.append("requeue_reextract")
        return {"requeued": 7}

    def approve_removals(self, count):
        from knovas_connector_client import KnovasConnectorError
        held = (self.answer.get("removals_held") or {}).get("count")
        if count != held:
            raise KnovasConnectorError("nothing held with this count", status=409)
        self.calls.append(("approve_removals", count))
        return {"approved": count}

    def find_document(self, text):
        self.calls.append("find_document")
        return {"documents": [{"path": "Muster AG/Vertrag.pdf", "partial": False, "retry_count": 0}], "limited": False}


class Gate:
    def __init__(self, user) -> None:
        self.user = user

    def current_user(self):
        return self.user

    def connection(self):
        return object()

    def users(self):
        return SimpleNamespace(get=lambda uid: SimpleNamespace(display_name="Siran", email="s@example.ch"))


@pytest.fixture
def world(monkeypatch):
    FakeRepo.rows = []
    audited: list = []
    monkeypatch.setattr(builder_indexing, "IngestionProfileRepository", FakeRepo)
    monkeypatch.setattr(admin_ingestion, "IngestionProfileRepository", FakeRepo)
    record = lambda conn, **kw: audited.append(kw)                      # noqa: E731
    monkeypatch.setattr(builder_indexing.audit, "record", record)
    monkeypatch.setattr(builder_indexing.audit, "recent",
                        lambda conn, action=None, limit=50: [r for r in audited if r["action"] == action][:limit] and [
                            {"occurred_at": "2026-12-20T10:00:00", "actor_email": "s@example.ch", "action": action,
                             "target_id": "sync", "outcome": "success", "detail": {}}])
    rc = FakeConnector()
    user = SimpleNamespace(id=uuid.uuid4(), roles=("ingestion_manager",), email="s@example.ch")
    gate = Gate(user)
    app = flask.Flask(__name__)
    app.register_blueprint(builder_indexing.create_indexing_blueprint(gate, rc_client_factory=lambda: rc))
    return SimpleNamespace(client=app.test_client(), rc=rc, gate=gate, audited=audited, user=user)


def _seed(profile=None):
    FakeRepo(None).save_new_version(profile or IngestionProfile(
        identifier_prefix="kanzlei", sources=[SourceFolder(path="/data/Mandate", access_groups=("g1",),
                                                           fields=(("matter", "x"),))]),
        by=SimpleNamespace(id=uuid.uuid4()))
    FakeRepo.rows = [replace(v, pushed_at=datetime.now(timezone.utc)) for v in FakeRepo.rows]


def test_only_admin_and_ingestion_manager(world):
    world.gate.user = replace_roles(world.user, ("reader",))
    assert world.client.get("/builder/api/indexing/state").status_code == 403
    world.gate.user = None
    assert world.client.get("/builder/api/indexing/state").status_code == 401
    world.gate.user = replace_roles(world.user, ("admin",))
    assert world.client.get("/builder/api/indexing/state").status_code == 200


def replace_roles(user, roles):
    return SimpleNamespace(**{**vars(user), "roles": roles})


def test_state_speaks_the_tabs(world):
    _seed()
    body = world.client.get("/builder/api/indexing/state").get_json()
    assert body["version"] == 1 and body["profile"]["schedule"] == "nightly"
    assert body["run"]["label"] == "läuft" and body["run"]["waiting"] == 100 and body["run"]["minutes_left"] == 5
    assert body["coverage"]["share"] == 0.9
    assert body["coverage"]["sources"] == [{"index": 0, "total": 1000, "synced": 900, "waiting": 100}]
    assert [r["key"] for r in body["reasons"]] == ["retrying", "partial", "unconvertible", "too_old"]
    assert body["throughput"]["limit_per_minute"] == 30
    assert body["verdict"]["level"] == "warn"
    assert {c["name"] for c in body["checks"]} >= {"Erreichbar", "Arbeitet", "Profil übertragen"}
    assert [p["key"] for p in body["presets"]["throughput"]] == ["gentle", "normal", "fast"]


def test_a_broken_worker_is_bad_and_no_connector_says_so(world):
    world.rc.answer = dict(world.rc.answer, scheduler_state="worker_stopped", last_worker_error="boom")
    assert world.client.get("/builder/api/indexing/state").get_json()["verdict"]["level"] == "bad"
    out = builder_indexing.summarize(None, None, connector=False, error=None, pushed=False)
    assert out["verdict"]["level"] == "bad"


def test_saving_pushes_at_once_without_an_approval_and_keeps_folder_fields(world):
    _seed()
    r = world.client.post("/builder/api/indexing/profile", json={
        "throughput": "fast", "schedule": "continuous",
        "folders": [{"path": "/data/Mandate"}, {"path": "/data/Allgemein", "recursive": False, "access_groups": ["g2"]}]})
    assert r.status_code == 200, r.get_json()
    assert world.rc.calls.count("push") == 1
    now = FakeRepo(None).current()
    assert now.version == 2 and now.pushed_at is not None and now.approved_by is None
    kept, new = now.profile.sources
    assert kept.fields == (("matter", "x"),) and kept.access_groups == ("g1",), "a kept folder keeps fields and groups"
    assert new.recursive is False and new.access_groups == ("g2",)
    assert now.profile.throughput == "fast" and now.profile.schedule == "continuous"
    assert any(a["action"] == "ingestion.profile_pushed" for a in world.audited)


def test_unknown_presets_and_empty_paths_are_refused(world):
    _seed()
    assert world.client.post("/builder/api/indexing/profile", json={"throughput": "warp"}).status_code == 400
    assert world.client.post("/builder/api/indexing/profile", json={"folders": [{"path": " "}]}).status_code == 400
    assert world.rc.calls.count("push") == 0


def test_start_stop_and_restore_are_audited(world):
    _seed()
    world.client.post("/builder/api/indexing/profile", json={"throughput": "gentle"})
    assert world.client.post("/builder/api/indexing/start").status_code == 200
    assert world.client.post("/builder/api/indexing/stop").status_code == 200
    actions = [a["action"] for a in world.audited]
    assert "ingestion.started" in actions and "ingestion.stopped" in actions
    r = world.client.post("/builder/api/indexing/restore/1")
    assert r.status_code == 200 and FakeRepo(None).current().profile.throughput == "normal"
    assert FakeRepo(None).current().profile.sources[0].fields == (("matter", "x"),)
    assert world.client.post("/builder/api/indexing/restore/9").status_code == 404
    assert world.client.get("/builder/api/indexing/log").get_json()["entries"]


def test_the_lookup_logs_and_audits_no_path(world, caplog):
    caplog.set_level(logging.DEBUG)
    r = world.client.get("/builder/api/indexing/document?q=Muster")
    assert r.status_code == 200 and r.get_json()["documents"][0]["path"] == "Muster AG/Vertrag.pdf"
    assert "Muster" not in caplog.text and "Muster" not in str(world.audited)
    assert world.client.get("/builder/api/indexing/document?q=M").status_code == 400


def test_the_support_bundle_carries_no_path(world):
    _seed()
    world.rc.answer["document_sync"]["subfolder_progress"] = {"current": "/data/Mandate/Muster"}
    text = world.client.get("/builder/api/indexing/support").get_data(as_text=True)
    assert "/data" not in text and "Muster" not in text and "folder_count" in text


def test_components_are_written_into_the_brain(world, monkeypatch):
    """«Ins Brain schreiben»: signed components and the connector, through builder.component_brain; audited."""
    import sys
    import os
    sys.path.insert(0, os.path.dirname(__file__))
    from test_component_brain import FakeBrain

    brain = FakeBrain()
    monkeypatch.setenv("BUILDER_SIGNED_COMPONENTS", "true")
    rows = [{"name": "bexio-invoice-sync", "state": "active", "flow": "in", "requests": 3, "errors": 0, "bytes": 9,
             "last_seen_at": datetime.now(timezone.utc).isoformat(), "hops": [
                 {"direction": "in", "peer": "bexio", "requests": 3, "bytes": 9, "last_seen_at": None}], "calls": []}]
    store = SimpleNamespace(list=lambda tenant: rows)
    app = flask.Flask(__name__)
    app.register_blueprint(builder_indexing.create_indexing_blueprint(
        world.gate, rc_client_factory=lambda: world.rc, brain_client_factory=lambda: brain,
        signed_store=lambda: store, tenant_provider=lambda: "tenant-1"))
    client = app.test_client()
    r = client.post("/builder/api/indexing/brain")
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["components"] == 2
    assert world.audited[-1]["action"] == "components.brain_written"
    assert client.get("/builder/api/indexing/brain").get_json()["names"] == ["Knovas Connector", "bexio-invoice-sync"]
    assert "900 von 1000" in brain.latest(brain.by_name("Ordner 1 → Knovas Connector"))["notes"]


def test_without_a_brain_the_write_says_so(world):
    r = world.client.post("/builder/api/indexing/brain")
    assert r.status_code == 409
    assert world.client.get("/builder/api/indexing/brain").get_json()["brain"] is False


def test_several_time_windows_reach_the_connector(world):
    """Siran, 20 Dec 2026: more than one time window; the connector must advertise sync_windows_v1."""
    _seed()
    windows = [{"start_local": "07:00", "end_local": "08:00"}, {"start_local": "19:00", "end_local": "06:00"}]
    r = world.client.post("/builder/api/indexing/profile", json={"schedule": "continuous", "windows": windows})
    assert r.status_code == 409 and "zu alt" in r.get_json()["error"]
    world.rc.answer["capabilities"].append("sync_windows_v1")
    r = world.client.post("/builder/api/indexing/profile", json={"schedule": "continuous", "windows": windows})
    assert r.status_code == 200, r.get_json()
    config = world.rc.pushed[-1].sync_config
    assert config["windows"] == windows and config["window"] == windows[0]
    state = world.client.get("/builder/api/indexing/state").get_json()
    assert state["profile"]["windows"] == [["07:00", "08:00"], ["19:00", "06:00"]]
    # Back to a preset: no own windows any more, and the stored profile looks as before.
    r = world.client.post("/builder/api/indexing/profile", json={"schedule": "nightly", "windows": []})
    assert r.status_code == 200 and "windows" not in world.rc.pushed[-1].sync_config
    assert "windows" not in world.client.get("/builder/api/indexing/state").get_json()["profile"]


def test_bad_windows_are_refused(world):
    _seed()
    for bad in ([{"start_local": "07:00", "end_local": "07:00"}], [{"start_local": "7h", "end_local": "08:00"}],
                [{"start_local": "01:00", "end_local": "02:00"}] * 7):
        assert world.client.post("/builder/api/indexing/profile",
                                 json={"schedule": "continuous", "windows": bad}).status_code == 400
    assert world.client.post("/builder/api/indexing/profile", json={
        "schedule": "manual", "windows": [{"start_local": "01:00", "end_local": "02:00"}]}).status_code == 400


def test_a_429_after_saves_is_busy_not_down(world):
    """20 Dec 2026: three saves in a row spent the connector's request budget; the next status read was a 429 and
    the step said «antwortet nicht». It shows the last answer, or says the connector is limiting requests."""
    from knovas_connector_client import KnovasConnectorError

    _seed()
    assert world.client.get("/builder/api/indexing/state").get_json()["run"]["label"]
    calls = {"n": 0}

    def limited():
        calls["n"] += 1
        raise KnovasConnectorError("Rate limit exceeded", status=429)

    world.rc.status = limited
    r = world.client.post("/builder/api/indexing/profile", json={"throughput": "gentle"})
    state = world.client.get("/builder/api/indexing/state").get_json()
    assert r.status_code == 200, r.get_json()
    assert state.get("run"), state
    assert state["verdict"]["text"] != "Der Knovas Connector antwortet nicht."
    # Nothing to fall back on: busy, not down.
    app = flask.Flask(__name__)
    app.register_blueprint(builder_indexing.create_indexing_blueprint(world.gate, rc_client_factory=lambda: world.rc))
    fresh = app.test_client().get("/builder/api/indexing/state").get_json()
    assert fresh["verdict"]["text"] == builder_indexing.BUSY and fresh["verdict"]["level"] == "warn"


def test_held_removals_are_approved_from_the_run(world):
    """20 Dec 2026: 9308 removals held after the corpus moved; the step lets a person release exactly that count."""
    _seed()
    world.rc.answer["removals_held"] = {"count": 9308, "approved": False}
    state = world.client.get("/builder/api/indexing/state").get_json()
    held = [x for x in state["reasons"] if x["key"] == "removals_held"]
    assert held and held[0]["count"] == 9308 and "Lauf" in held[0]["action"]
    assert world.client.post("/builder/api/indexing/removals/approve", json={"count": 9000}).status_code == 409
    assert world.client.post("/builder/api/indexing/removals/approve", json={}).status_code == 400
    r = world.client.post("/builder/api/indexing/removals/approve", json={"count": 9308})
    assert r.status_code == 200, r.get_json()
    assert ("approve_removals", 9308) in world.rc.calls


def test_outdated_documents_are_requeued_from_the_step(world):
    _seed()
    r = world.client.post("/builder/api/indexing/reextract", json={})
    assert r.status_code == 200 and "7 Dokumente" in r.get_json()["text"]
    assert "requeue_reextract" in world.rc.calls
