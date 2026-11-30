"""The deletion guard in standalone mode (SS-1184, GI-CONN-02; SS-1189's mechanism ``ConnectorStandalone``).

A complete scan that no longer finds documents removes them from Knovas only under the guard: more than
RC_DELETE_GUARD_MAX_SHARE (0.2) of the tracked documents and at least RC_DELETE_GUARD_MIN (3) of them, or any removal
while a source came back empty, wait for a person's approval of exactly that set. Real folders, a real state store, the
uploader's HTTP calls recorded.
"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from sync import deletion_guard
from sync.deletion_guard import HeldRemovals
from sync.knovas_uploader import SemantixUploader
from sync.sync_executor import run_sync_work
from sync.sync_state import SyncStateStore


@pytest.fixture
def state(tmp_path, monkeypatch):
    from config import load_config, reset_config

    monkeypatch.setenv("RC_SYNC_STATE_PATH", str(tmp_path / "state" / "state.json"))
    monkeypatch.delenv("RC_DELETE_GUARD_MAX_SHARE", raising=False)
    monkeypatch.delenv("RC_DELETE_GUARD_MIN", raising=False)
    reset_config()
    load_config(validate=False, force_reload=True)
    return tmp_path / "state" / "state.json"


def _files(folder, names):
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text("x", encoding="utf-8")


def _track(names):
    store = SyncStateStore()
    try:
        for rel in names:
            store.record_upload(rel, "2026-01-01T00:00:00Z", 1, f"key-{rel}")
    finally:
        store.close()


def _cycle(sources):
    """One cycle; (result, deleted pointers, tracked paths after it)."""
    body = {"mode": "incremental", "sources": [{"path": str(s), "recursive": True} for s in sources],
            "filters": {"include_globs": ["**/*.md", "*.md"]}, "ingestion": {"identifier_prefix": "rc"}}
    uploader = SemantixUploader()
    with patch.object(uploader, "_request") as req:
        ok = MagicMock(status_code=200, content=b'{"key": "tx-1"}')
        ok.json.return_value = {"key": "tx-1"}
        req.return_value = ok
        result = run_sync_work(body, uploader)
    deleted = [c.kwargs["json_body"]["pointer"] for c in req.call_args_list if c.args[0] == "DELETE"]
    store = SyncStateStore()
    try:
        remaining = set(store.list_tracked_paths())
    finally:
        store.close()
    return result, deleted, remaining


def _held_errors(result):
    return [e for e in result.errors if e["error"].startswith("deletion guard")]


TEN = [f"doc-{i}.md" for i in range(10)]


def test_a_partly_emptied_folder_removes_nothing_and_waits_for_a_person(state, tmp_watch_root):
    _files(tmp_watch_root, TEN[:4])
    _track(TEN)
    result, deleted, remaining = _cycle([tmp_watch_root])
    assert deleted == []
    assert set(TEN) <= remaining
    assert result.removals_held["count"] == 6 and result.removals_held["reasons"] == ["share"]
    assert result.removals_held["approved"] is False
    assert len(_held_errors(result)) == 1
    raw = HeldRemovals().path.read_text(encoding="utf-8")
    assert "doc-" not in raw, "the held record keeps counts and a digest, never a path"
    assert oct(HeldRemovals().path.stat().st_mode & 0o777) == "0o600"


def test_an_approval_removes_exactly_the_held_set_on_the_next_cycle(state, tmp_watch_root):
    _files(tmp_watch_root, TEN[:4])
    _track(TEN)
    _cycle([tmp_watch_root])
    assert HeldRemovals().approve(6)
    result, deleted, remaining = _cycle([tmp_watch_root])
    assert sorted(deleted) == sorted(f"rc/{n}" for n in TEN[4:])
    assert remaining >= set(TEN[:4]) and not remaining & set(TEN[4:])
    assert result.removals_held is None and HeldRemovals().read() is None


def test_an_approval_does_not_carry_over_to_a_set_that_changed(state, tmp_watch_root):
    _files(tmp_watch_root, TEN[:4])
    _track(TEN)
    _cycle([tmp_watch_root])
    assert not HeldRemovals().approve(5), "the approval names the count the person saw"
    assert HeldRemovals().approve(6)
    (tmp_watch_root / TEN[0]).unlink()                       # one more gone since the approval
    result, deleted, _ = _cycle([tmp_watch_root])
    assert deleted == []
    assert result.removals_held["count"] == 7 and result.removals_held["approved"] is False


def test_one_empty_source_of_two_holds_its_removals_even_below_the_limits(state, tmp_path, tmp_watch_root):
    # An unmounted share is an empty, readable mount point. Two documents are under the minimum of three, so only the
    # empty-source rule holds them; the other source still has files, so "every source empty" does not apply.
    a, b = tmp_watch_root / "a", tmp_watch_root / "b"
    _files(a, [f"a-{i}.md" for i in range(5)])
    b.mkdir()
    _track([f"a-{i}.md" for i in range(5)] + ["b-0.md", "b-1.md"])
    result, deleted, remaining = _cycle([a, b])
    assert deleted == []
    assert {"b-0.md", "b-1.md"} <= remaining
    assert result.removals_held["reasons"] == ["empty_source"]


def test_a_small_removal_under_the_limits_goes_through(state, tmp_watch_root):
    _files(tmp_watch_root, TEN[1:])
    _track(TEN)
    result, deleted, remaining = _cycle([tmp_watch_root])
    assert deleted == ["rc/doc-0.md"] and "doc-0.md" not in remaining
    assert result.removals_held is None and _held_errors(result) == []


def test_the_limits_come_from_the_environment(state, tmp_watch_root, monkeypatch):
    monkeypatch.setenv("RC_DELETE_GUARD_MAX_SHARE", "0.9")
    _files(tmp_watch_root, TEN[:4])
    _track(TEN)
    _, deleted, _ = _cycle([tmp_watch_root])
    assert len(deleted) == 6


@pytest.mark.parametrize("env, problem", [
    ({"RC_DELETE_GUARD_MAX_SHARE": "lots"}, "RC_DELETE_GUARD_MAX_SHARE must be a number"),
    ({"RC_DELETE_GUARD_MAX_SHARE": "1.5"}, "RC_DELETE_GUARD_MAX_SHARE must be between 0 and 1"),
    ({"RC_DELETE_GUARD_MIN": "0"}, "RC_DELETE_GUARD_MIN must be between 1 and 1000000"),
    ({"RC_DELETE_GUARD_MIN": "three"}, "RC_DELETE_GUARD_MIN must be an integer"),
])
def test_an_unreadable_limit_stops_the_boot(monkeypatch, env, problem):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert deletion_guard.config_problems() == [problem]


@pytest.mark.parametrize("tracked, removals, empty, tripped", [
    (10, 2, 0, False),      # 20 %, under the minimum
    (10, 3, 0, True),       # 30 %, the minimum
    (15, 3, 0, False),      # 20 %: not more than the share
    (100, 21, 0, True),
    (100, 1, 1, True),      # an empty source holds any removal
    (100, 0, 1, False),     # nothing to remove never trips
])
def test_the_rule_matches_brain_runners(tracked, removals, empty, tripped):
    assert deletion_guard.check(tracked=tracked, removals=removals, empty_sources=empty,
                                max_share=0.2, min_remove=3).tripped is tripped


# ------------------------------------------------------------------ the route a person uses

@pytest.fixture
def employee(rc_client, state, monkeypatch):
    from config import load_config, reset_config

    monkeypatch.setenv("RC_INTERNAL_LOCAL_BYPASS", "false")
    reset_config()
    load_config(validate=False, force_reload=True)
    with patch("auth.knovas_verify_client.get_verify_client") as client:
        client.return_value.verify_operator.return_value = (True, "c", None)
        yield rc_client


def test_the_approval_route_is_gated_like_the_other_sync_controls(rc_client):
    assert rc_client.post("/sync/removals/approve", json={"count": 1}).status_code in (401, 403, 429)


def test_a_person_approves_the_held_count_shown_in_the_status(employee, auth_headers, tmp_watch_root):
    _files(tmp_watch_root, TEN[:4])
    _track(TEN)
    _cycle([tmp_watch_root])
    shown = employee.get("/sync/status", headers=auth_headers).get_json()["removals_held"]
    assert shown["count"] == 6 and shown["approved"] is False and "doc-" not in json.dumps(shown)
    assert employee.post("/sync/removals/approve", json={"count": 5}, headers=auth_headers).status_code == 409
    assert employee.post("/sync/removals/approve", json={"count": "6"}, headers=auth_headers).status_code == 400
    with patch("routes.sync_control.request_cycle_now") as wake:
        answer = employee.post("/sync/removals/approve", json={"count": 6}, headers=auth_headers)
    assert answer.status_code == 200 and answer.get_json() == {"approved": 6}
    assert wake.call_count == 1
    assert employee.get("/sync/status", headers=auth_headers).get_json()["removals_held"]["approved"] is True


def test_nothing_held_is_a_409(employee, auth_headers):
    assert employee.post("/sync/removals/approve", json={"count": 1}, headers=auth_headers).status_code == 409
