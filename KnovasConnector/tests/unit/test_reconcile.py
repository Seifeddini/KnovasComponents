"""The reconcile with Knovas (SS-875): re-send only the synced documents
Knovas does not hold, after the uploads it lost between 29 October and
4 November 2026 were recorded as synced."""
from __future__ import annotations

import logging

import pytest

from sync.reconcile import (
    ReconcileError,
    parse_instant,
    plan_reconcile,
    reconcile,
    walk_inventory,
)
from sync.sync_state import SyncStateStore

PREFIX = "rc-sync"


class _Uploader:
    """list_documents_page over fixed pages; ``fail_at`` raises on that page."""

    def __init__(self, pages, fail_at=None):
        self._pages = pages
        self._fail_at = fail_at
        self.calls = []

    def list_documents_page(self, after=None):
        index = 0 if after is None else int(after)
        self.calls.append(after)
        if index == self._fail_at:
            raise RuntimeError("HTTP 503")
        nxt = str(index + 1) if index + 1 < len(self._pages) else None
        return list(self._pages[index]), nxt


@pytest.fixture
def store(tmp_path):
    s = SyncStateStore(str(tmp_path / ".rc-sync-state.json"))
    yield s
    s.close()


def _seed(store, rows):
    db = store._db
    conn = db._connect()
    for rel, at, key in rows:
        conn.execute(
            "INSERT INTO documents (relative_path, mtime_iso, size_bytes, last_uploaded_at, transmission_key_id) "
            "VALUES (?, '2026-10-01T00:00:00Z', 1, ?, ?)", (rel, at, key))
    conn.commit()


ROWS = [
    ("Mandant A/held.pdf", "2026-10-30T08:00:00Z", "tk-1"),      # in the window, Knovas has it
    ("Mandant A/lost.pdf", "2026-10-31T09:00:00Z", "tk-2"),      # in the window, lost
    ("Mandant B\\lost2.docx", "2026-11-03T12:00:00Z", "tk-3"),   # in the window, lost (backslash path)
    ("Mandant B/old.pdf", "2026-10-01T00:00:00Z", "tk-4"),       # before the window, missing too
    ("scan.pdf", "2026-10-30T10:00:00Z", "skip:unconvertible"),  # never uploaded
]
HELD = [[f"{PREFIX}/Mandant A/held.pdf", "other/x.pdf"], [], [f"{PREFIX}/elsewhere.md"]]
SINCE, UNTIL = parse_instant("2026-10-29"), parse_instant("2026-11-05")


def test_the_walk_follows_the_cursor_through_short_and_empty_pages():
    held, pages = walk_inventory(_Uploader(HELD).list_documents_page)
    assert pages == 3
    assert f"{PREFIX}/Mandant A/held.pdf" in held and f"{PREFIX}/elsewhere.md" in held


def test_a_failed_page_refuses_rather_than_reads_as_empty():
    with pytest.raises(ReconcileError) as exc:
        walk_inventory(_Uploader(HELD, fail_at=1).list_documents_page)
    assert exc.value.code == "inventory_unreadable"


def test_a_walk_past_its_page_cap_is_refused():
    with pytest.raises(ReconcileError) as exc:
        walk_inventory(_Uploader(HELD).list_documents_page, max_pages=2)
    assert exc.value.code == "inventory_too_long"


def test_the_window_counts_only_uploads_inside_it_and_skips_never_uploaded():
    held, _ = walk_inventory(_Uploader(HELD).list_documents_page)
    plan = plan_reconcile(ROWS, held, PREFIX, since=SINCE, until=UNTIL)
    assert plan.tracked == 5 and plan.in_window == 3 and plan.held == 1
    assert plan.missing == ["Mandant A/lost.pdf", "Mandant B\\lost2.docx"]
    whole = plan_reconcile(ROWS, held, PREFIX)
    assert whole.missing == ["Mandant A/lost.pdf", "Mandant B\\lost2.docx", "Mandant B/old.pdf"]


def test_a_dry_run_changes_nothing_and_logs_counts_only(store, caplog):
    caplog.set_level(logging.INFO)
    _seed(store, ROWS)
    summary = reconcile(store, _Uploader(HELD), PREFIX, since=SINCE, until=UNTIL)
    assert summary == {"tracked": 5, "in_window": 3, "held_by_knovas": 1, "missing": 2, "pages": 3}
    assert store.count_tracked_paths() == 5
    assert "Mandant" not in caplog.text and "lost" not in caplog.text


def test_an_apply_needs_the_dry_runs_count(store):
    _seed(store, ROWS)
    with pytest.raises(ReconcileError) as exc:
        reconcile(store, _Uploader(HELD), PREFIX, since=SINCE, until=UNTIL, apply_count=3)
    assert exc.value.code == "count_mismatch"
    assert store.count_tracked_paths() == 5


def test_an_apply_forgets_exactly_the_missing_uploads(store):
    _seed(store, ROWS)
    summary = reconcile(store, _Uploader(HELD), PREFIX, since=SINCE, until=UNTIL, apply_count=2)
    assert summary["requeued"] == 2
    left = sorted(store.list_tracked_paths())
    assert left == ["Mandant A/held.pdf", "Mandant B/old.pdf", "scan.pdf"]
    # a second dry run finds nothing missing in the window any more
    again = reconcile(store, _Uploader(HELD), PREFIX, since=SINCE, until=UNTIL)
    assert again["missing"] == 0


def test_a_failed_walk_applies_nothing(store):
    _seed(store, ROWS)
    with pytest.raises(ReconcileError):
        reconcile(store, _Uploader(HELD, fail_at=2), PREFIX, apply_count=0)
    assert store.count_tracked_paths() == 5


@pytest.mark.parametrize("value", ["", "yesterday", 5])
def test_an_instant_must_be_iso(value):
    with pytest.raises((ValueError, TypeError)):
        parse_instant(value)
