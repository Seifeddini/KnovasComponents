from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sync.window import is_in_window


def test_inside_window():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 5, 18, 12, 0, tzinfo=timezone.utc)
    assert is_in_window(now, "08:00", "20:00", tz)


def test_outside_window():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 5, 18, 3, 0, tzinfo=timezone.utc)
    assert not is_in_window(now, "08:00", "20:00", tz)


def test_overnight_inside_late():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 5, 18, 23, 0, tzinfo=timezone.utc)
    assert is_in_window(now, "22:00", "06:00", tz)


def test_overnight_outside_midday():
    tz = ZoneInfo("UTC")
    now = datetime(2026, 5, 18, 12, 0, tzinfo=timezone.utc)
    assert not is_in_window(now, "22:00", "06:00", tz)


def test_any_of_several_windows_opens_the_sync():
    """SS-1718: ``windows`` (several) wins over ``window``; any open one counts."""
    from sync.window import is_in_any_window

    tz = ZoneInfo("Europe/Zurich")
    cfg = {"window": {"start_local": "07:00", "end_local": "08:00"},
           "windows": [{"start_local": "07:00", "end_local": "08:00"}, {"start_local": "19:00", "end_local": "06:00"}]}
    at = lambda h: datetime(2026, 12, 20, h, 30, tzinfo=tz)  # noqa: E731
    assert is_in_any_window(at(7), cfg, tz)
    assert is_in_any_window(at(23), cfg, tz) and is_in_any_window(at(3), cfg, tz)
    assert not is_in_any_window(at(12), cfg, tz)
    assert not is_in_any_window(at(23), {"window": cfg["window"]}, tz)   # one window, as before
