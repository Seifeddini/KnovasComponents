"""SS-1718 IX2: the uniform knovas_component_* metrics and the six-hour history «Tempo» draws."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from prometheus_client import generate_latest

from sync import component_metrics
from sync.component_metrics import Recorder


class Clock:
    def __init__(self, start: float) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


START = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc).timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def test_outcomes_land_in_buckets_today_and_the_rate():
    clock = Clock(START)
    r = Recorder(clock)
    for _ in range(30):
        r.record("synced", size_bytes=100, changed_at=_iso(START - 120))
    r.record("partial", size_bytes=50)
    r.record("retry")
    r.record("skipped")
    r.record("unchanged")     # nothing sent: not counted
    r.record("kept")
    clock.now += 60
    snap = r.snapshot()
    assert snap["today"] == {"sent": 31, "failed": 2, "bytes": 3050}
    assert sum(b["sent"] for b in snap["buckets"]) == 31 and sum(b["failed"] for b in snap["buckets"]) == 2
    assert snap["per_minute"] == round(31 / 15, 2)
    assert snap["change_to_accepted_seconds"] == {"p50": 120.0, "count": 30}
    assert snap["last_success_at"].startswith("2026-12-20T09:00")


def test_old_changes_are_a_backlog_not_a_change_and_six_hours_are_kept():
    clock = Clock(START)
    r = Recorder(clock)
    r.record("synced", size_bytes=1, changed_at="2020-01-01T00:00:00Z")
    assert r.snapshot()["change_to_accepted_seconds"]["count"] == 0
    clock.now += timedelta(hours=7).total_seconds()
    snap = r.snapshot()
    assert sum(b["sent"] for b in snap["buckets"]) == 0, "older than six hours is dropped"
    assert snap["per_minute"] == 0


def test_metric_names_and_labels_carry_no_path():
    component_metrics.record("synced", size_bytes=10, changed_at=None, duration_seconds=1.5)
    component_metrics.RECORDER.set_backlog(7)
    text = generate_latest().decode()
    for name in ("knovas_component_items_total", "knovas_component_bytes_total",
                 "knovas_component_operation_duration_seconds_bucket", "knovas_component_backlog_items",
                 "knovas_component_last_success_timestamp_seconds"):
        assert name in text, name
    assert 'knovas_component_items_total{component="knovas-connector",direction="in",outcome="ok",reason="none"}' in text
