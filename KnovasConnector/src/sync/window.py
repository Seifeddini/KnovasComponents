"""Sync window evaluation with overnight support."""
from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    return time(int(parts[0]), int(parts[1]))


def is_in_window(
    now: datetime,
    start: str,
    end: str,
    tz: ZoneInfo,
) -> bool:
    local = now.astimezone(tz)
    start_t = _parse_hhmm(start)
    end_t = _parse_hhmm(end)
    current = local.time().replace(second=0, microsecond=0)

    if start_t <= end_t:
        return start_t <= current < end_t
    return current >= start_t or current < end_t


def windows_of(cfg_doc: dict) -> list[dict]:
    """The sync config's windows: ``windows`` when set (SS-1718, several), else the one ``window``."""
    many = cfg_doc.get("windows")
    if isinstance(many, list) and many:
        return [w for w in many if isinstance(w, dict)]
    return [cfg_doc.get("window") or {}]


def is_in_any_window(now: datetime, cfg_doc: dict, tz: ZoneInfo) -> bool:
    """Whether any of the config's windows is open now."""
    return any(
        is_in_window(now, w.get("start_local", "08:00"), w.get("end_local", "20:00"), tz)
        for w in windows_of(cfg_doc)
    )
