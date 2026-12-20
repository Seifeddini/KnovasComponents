"""SS-1718 IX2: what the Builder's «Indexierung» reads from the Knovas Connector -- six hours of throughput and the
reasons documents are not in Knovas in ``GET /sync/status``, and ``GET /sync/document`` («Datei finden»). Counts in
the status, never a path; the lookup answers the person who asked and logs nothing of what was asked."""
from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from sync.sync_state import SyncStateStore

TS = "2026-10-01T00:00:00Z"
REL = "Muster AG/GJ 2024/Rechnung_17.pdf"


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


def _seed(state_path) -> None:
    store = SyncStateStore(str(state_path))
    try:
        store.record_upload(REL, TS, 10, "tk")
        store.record_skip("Muster AG/scan.tif", TS, 5, reason="unconvertible")
        store.record_partial("Muster AG/Vertrag.pdf", TS, 7, "tk2", {"reason": "ocr_pages_skipped"})
        store.increment_retry_count("Andere GmbH/kaputt.docx", error="boom")
    finally:
        store.close()


def test_the_lookup_is_gated_like_the_status(rc_client):
    assert rc_client.get("/sync/document?q=Muster").status_code in (401, 403, 429)


def test_status_carries_throughput_and_reasons_without_a_path(employee, auth_headers, state_path):
    _seed(state_path)
    body = employee.get("/sync/status", headers=auth_headers).get_json()
    assert body["not_indexed"] == {"retrying": 1, "partial": 1, "unconvertible": 1, "skipped_other": 0}
    tp = body["throughput"]
    assert tp["component"] == "knovas-connector" and tp["bucket_minutes"] == 5
    assert len(tp["buckets"]) >= 72
    text = str(body)
    assert "Muster" not in text and "kaputt" not in text


def test_lookup_finds_by_part_of_the_path_and_says_what_is_known(employee, auth_headers, state_path, caplog):
    caplog.set_level(logging.DEBUG)
    _seed(state_path)
    found = employee.get("/sync/document?q=muster ag", headers=auth_headers).get_json()["documents"]
    by_path = {d["path"]: d for d in found}
    assert set(by_path) == {REL, "Muster AG/scan.tif", "Muster AG/Vertrag.pdf"}
    assert by_path["Muster AG/scan.tif"]["transmission_key_id"] == "skip:unconvertible"
    assert by_path["Muster AG/Vertrag.pdf"]["partial"] is True
    waiting = employee.get("/sync/document?q=kaputt", headers=auth_headers).get_json()["documents"]
    assert waiting == [dict(waiting[0], path="Andere GmbH/kaputt.docx", retry_count=1, last_uploaded_at=None)]
    assert "Muster" not in caplog.text and "kaputt" not in caplog.text


def test_lookup_wants_two_characters_and_treats_wildcards_as_text(employee, auth_headers, state_path):
    _seed(state_path)
    assert employee.get("/sync/document?q=a", headers=auth_headers).status_code == 400
    assert employee.get("/sync/document?q=%25%25", headers=auth_headers).get_json()["documents"] == []


def test_status_answers_at_once_while_a_cycle_writes(employee, auth_headers, state_path):
    """20 Dec 2026: right after a push the Builder said «antwortet nicht»: the status opened the state file as a
    writer and queued behind the cycle's write (30 s against the Platform's 5 s). It reads read-only now."""
    import sqlite3
    import time

    from sync.sync_state_db import json_state_path_to_db

    _seed(state_path)
    writer = sqlite3.connect(str(json_state_path_to_db(state_path)), timeout=1)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("UPDATE documents SET size_bytes = size_bytes")
    try:
        started = time.monotonic()
        r = employee.get("/sync/status", headers=auth_headers)
        assert r.status_code == 200
        assert time.monotonic() - started < 4
        assert r.get_json()["not_indexed"]["partial"] == 1     # WAL: the reader sees the last committed state
        assert employee.get("/sync/document?q=Muster", headers=auth_headers).status_code == 200
    finally:
        writer.rollback()
        writer.close()
