"""``POST /sync/reconcile`` (SS-875): gated like the other sync controls, a
dry run then an apply that names the dry run's count, counts only."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from sync.sync_state import SyncStateStore

TS = "2026-10-01T00:00:00Z"  # the file's mtime


@pytest.fixture
def state_path(tmp_path, monkeypatch):
    from config import load_config, reset_config

    path = tmp_path / "state" / ".rc-sync-state.json"
    monkeypatch.setenv("RC_SYNC_STATE_PATH", str(path))
    reset_config()
    load_config(validate=False, force_reload=True)
    return path


@pytest.fixture
def employee(rc_client, state_path, monkeypatch):
    from config import load_config, reset_config

    monkeypatch.setenv("RC_INTERNAL_LOCAL_BYPASS", "false")
    reset_config()
    load_config(validate=False, force_reload=True)
    with patch("auth.knovas_verify_client.get_verify_client") as client:
        client.return_value.verify_operator.return_value = (True, "c", None)
        yield rc_client


def _seed(state_path, *rels):
    store = SyncStateStore(str(state_path))
    try:
        for rel in rels:
            store.record_upload(rel, TS, 1, "tk")
    finally:
        store.close()


class _Uploader:
    def __init__(self, held, fail=False):
        self._held, self._fail = held, fail

    def list_documents_page(self, after=None):
        if self._fail:
            raise RuntimeError("503")
        return list(self._held), None


def _post(client, headers, body, uploader):
    with patch("sync.knovas_uploader.SemantixUploader", return_value=uploader), \
            patch("routes.sync_control.load_last_sync_body",
                  return_value={"ingestion": {"identifier_prefix": "kanzlei"}}), \
            patch("routes.sync_control.request_cycle_now") as wake:
        resp = client.post("/sync/reconcile", json=body, headers=headers)
    return resp, wake


def test_the_route_is_gated(rc_client):
    assert rc_client.post("/sync/reconcile", json={}).status_code in (401, 403, 429)


def test_dry_run_then_apply_with_its_count(employee, auth_headers, state_path):
    _seed(state_path, "a.pdf", "b.pdf", "c.pdf")
    uploader = _Uploader(["kanzlei/a.pdf"])
    # record_upload stamps "now": the outage's window holds none of them
    window, _ = _post(employee, auth_headers, {"since": "2026-10-29", "until": "2026-11-05"}, uploader)
    assert window.get_json()["in_window"] == 0 and window.get_json()["missing"] == 0
    dry, wake = _post(employee, auth_headers, {}, uploader)
    assert dry.status_code == 200
    assert dry.get_json() == {"tracked": 3, "in_window": 3, "held_by_knovas": 1, "missing": 2, "pages": 1}
    assert wake.call_count == 0
    assert "b.pdf" not in dry.get_data(as_text=True)

    wrong, _ = _post(employee, auth_headers, {"count": 5}, uploader)
    assert wrong.status_code == 409 and wrong.get_json()["error"] == "count_mismatch"

    applied, wake = _post(employee, auth_headers, {"count": 2}, uploader)
    assert applied.status_code == 200 and applied.get_json()["requeued"] == 2
    assert wake.call_count == 1
    store = SyncStateStore(str(state_path))
    try:
        assert store.list_tracked_paths() == ["a.pdf"]
    finally:
        store.close()


def test_an_unreadable_inventory_changes_nothing(employee, auth_headers, state_path):
    _seed(state_path, "a.pdf")
    resp, _ = _post(employee, auth_headers, {"count": 1}, _Uploader([], fail=True))
    assert resp.status_code == 502 and resp.get_json()["error"] == "inventory_unreadable"
    store = SyncStateStore(str(state_path))
    try:
        assert store.list_tracked_paths() == ["a.pdf"]
    finally:
        store.close()


@pytest.mark.parametrize("body", [
    {"since": "yesterday"},
    {"since": "2026-11-05", "until": "2026-10-29"},
    {"count": -1},
    {"count": True},
])
def test_bad_bodies_are_refused(employee, auth_headers, state_path, body):
    resp, _ = _post(employee, auth_headers, body, _Uploader([]))
    assert resp.status_code == 400
