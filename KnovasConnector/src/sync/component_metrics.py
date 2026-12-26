"""One metric set for every Knovas component that moves data (SS-1718 IX2).

Siran, 20 Dec 2026: every component that moves data (the Knovas Connector, the sync component, the Jira connector,
signed components such as Olymp's) reports the same few numbers, so one Prometheus query and one Platform view cover
all of them. Names follow OpenTelemetry's messaging metrics, written the Prometheus way:

    knovas_component_items_total{component, direction, outcome, reason}   documents handed on, by result
    knovas_component_bytes_total{component, direction}                    bytes of the files handed on
    knovas_component_operation_duration_seconds{component, operation}     one document, read to accepted
    knovas_component_backlog_items{component}                             documents still to send
    knovas_component_last_success_timestamp_seconds{component}            when the last document was accepted

Labels carry short keys only, never a document's name or path (GI-DATA-02).

Beside the counters this module keeps six hours of per-minute buckets in memory, for the Builder's «Tempo» tab
(``snapshot()``, served in ``GET /sync/status`` as ``throughput``). They start empty after a restart, and the snapshot
says since when it counts.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from statistics import median
from typing import Any, Optional

from prometheus_client import Counter, Gauge, Histogram

COMPONENT = "knovas-connector"
DIRECTION = "in"            # into the Brain
WINDOW_MINUTES = 360        # six hours
BUCKET_MINUTES = 5          # what the snapshot hands out
FRESH_CHANGE_SECONDS = 24 * 3600   # a change older than this is a backlog import, not a change

ITEMS = Counter("knovas_component_items_total", "Documents a component handed on, by outcome and reason.",
                ["component", "direction", "outcome", "reason"])
BYTES = Counter("knovas_component_bytes", "Bytes of the files a component handed on.", ["component", "direction"])
DURATION = Histogram("knovas_component_operation_duration_seconds", "One document, from read to accepted.",
                     ["component", "operation"], buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300, 900))
BACKLOG = Gauge("knovas_component_backlog_items", "Documents still to send.", ["component"])
LAST_SUCCESS = Gauge("knovas_component_last_success_timestamp_seconds", "When the last document was accepted.",
                     ["component"])

#: record_upload_outcome's outcome -> (metric outcome, reason)
_OUTCOMES = {
    "synced": ("ok", "none"),
    "partial": ("ok", "partial"),
    "skipped": ("failed", "unconvertible"),
    "retry": ("failed", "retry"),
}


def _parse_iso(text: Any) -> Optional[float]:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _iso(ts: Optional[float]) -> Optional[str]:
    return None if ts is None else datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


class Recorder:
    """The six-hour history. One instance per process (``RECORDER``); tests make their own with a clock."""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._minutes: deque = deque()     # [minute, sent, failed, bytes]
        self._delays: deque = deque()      # (accepted_at, seconds from change to accepted)
        self._since = clock()
        self._day = ""
        self._today = {"sent": 0, "failed": 0, "bytes": 0}
        self._last_success: Optional[float] = None

    def record(self, outcome: str, *, size_bytes: int = 0, changed_at: Any = None,
               duration_seconds: Optional[float] = None) -> None:
        """One document's outcome (record_upload_outcome's). ``unchanged`` and ``kept`` sent nothing: not counted."""
        mapped = _OUTCOMES.get(outcome)
        if mapped is None:
            return
        result, reason = mapped
        ITEMS.labels(COMPONENT, DIRECTION, result, reason).inc()
        if duration_seconds is not None and duration_seconds >= 0:
            DURATION.labels(COMPONENT, "send").observe(duration_seconds)
        now = self._clock()
        ok = result == "ok"
        if ok:
            BYTES.labels(COMPONENT, DIRECTION).inc(max(int(size_bytes or 0), 0))
            LAST_SUCCESS.labels(COMPONENT).set(now)
        with self._lock:
            minute = int(now // 60)
            if not self._minutes or self._minutes[-1][0] != minute:
                self._minutes.append([minute, 0, 0, 0])
            row = self._minutes[-1]
            row[1 if ok else 2] += 1
            if ok:
                row[3] += max(int(size_bytes or 0), 0)
                self._last_success = now
                changed = _parse_iso(changed_at)
                if changed is not None and 0 <= now - changed <= FRESH_CHANGE_SECONDS:
                    self._delays.append((now, now - changed))
            day = datetime.fromtimestamp(now, tz=timezone.utc).date().isoformat()
            if day != self._day:
                self._day, self._today = day, {"sent": 0, "failed": 0, "bytes": 0}
            self._today["sent" if ok else "failed"] += 1
            if ok:
                self._today["bytes"] += max(int(size_bytes or 0), 0)
            self._trim(now)

    def set_backlog(self, count: Optional[int]) -> None:
        if count is not None and count >= 0:
            BACKLOG.labels(COMPONENT).set(int(count))

    def _trim(self, now: float) -> None:
        oldest = int(now // 60) - WINDOW_MINUTES
        while self._minutes and self._minutes[0][0] < oldest:
            self._minutes.popleft()
        while self._delays and self._delays[0][0] < now - WINDOW_MINUTES * 60:
            self._delays.popleft()

    def snapshot(self, stored: Optional[list] = None) -> dict[str, Any]:
        """What «Tempo» draws: 5-minute buckets over six hours, the rate of the last 15 minutes, today's totals and
        the time from a change to Knovas accepting it. Counts and durations only.

        ``stored``: the sync state's uploads per minute (``uploads_by_minute``). Memory starts empty after a restart,
        the state file does not (20 Dec 2026: Grafana showed 600 sent, «Tempo» 237 after a redeploy); per minute
        the larger count wins, failures come from memory only."""
        now = self._clock()
        disk: dict[int, tuple[int, int]] = {}
        for m, n, b in stored or ():
            at = _parse_iso(m + ":00Z")
            if at is not None:
                disk[int(at // 60)] = (n, b)
        with self._lock:
            self._trim(now)
            last = int(now // 60)
            first = last - WINDOW_MINUTES + 1
            start = first - first % BUCKET_MINUTES
            buckets = []
            by_minute = {m[0]: list(m) for m in self._minutes}
            for minute, (n, b) in disk.items():
                row = by_minute.setdefault(minute, [minute, 0, 0, 0])
                if n > row[1]:
                    row[1], row[3] = n, max(row[3], b)
            for b in range(start, last + 1, BUCKET_MINUTES):
                rows = [by_minute[m] for m in range(b, b + BUCKET_MINUTES) if m in by_minute]
                buckets.append({"start": _iso(b * 60), "sent": sum(r[1] for r in rows),
                                "failed": sum(r[2] for r in rows), "bytes": sum(r[3] for r in rows)})
            recent = sum(m[1] for m in by_minute.values() if m[0] > last - 15)
            delays = [d for _, d in self._delays if _ > now - 3600]
            day = datetime.fromtimestamp(now, tz=timezone.utc).date().isoformat()
            today = dict(self._today) if day == self._day else {"sent": 0, "failed": 0, "bytes": 0}
            day_start = int(datetime.fromisoformat(day + "T00:00:00+00:00").timestamp() // 60)
            on_disk = [v for k, v in disk.items() if k >= day_start]
            if on_disk and sum(n for n, _ in on_disk) > today["sent"]:
                today["sent"], today["bytes"] = sum(n for n, _ in on_disk), sum(b for _, b in on_disk)
            last_success = self._last_success
            if disk:
                last_success = max(last_success or 0, max(disk) * 60 + 59)
            return {
                "component": COMPONENT,
                "since": _iso(self._since if not disk else min(self._since, start * 60)),
                "bucket_minutes": BUCKET_MINUTES,
                "buckets": buckets,
                "per_minute": round(recent / 15.0, 2),
                "today": today,
                "change_to_accepted_seconds": {"p50": round(median(delays), 1) if delays else None,
                                                "count": len(delays)},
                "last_success_at": _iso(last_success),
            }


RECORDER = Recorder()


def record(outcome: str, **kwargs: Any) -> None:
    RECORDER.record(outcome, **kwargs)


def snapshot(stored: Optional[list] = None) -> dict[str, Any]:
    return RECORDER.snapshot(stored)
