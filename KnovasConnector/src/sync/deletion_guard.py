"""The deletion guard of the Knovas Connector (SS-1184, GI-CONN-02).

A document leaves Knovas only when a complete scan no longer finds it, and only under this guard. The guard holds every
removal of a cycle when

* the removals are more than ``RC_DELETE_GUARD_MAX_SHARE`` of the tracked documents (default 0.2) and at least
  ``RC_DELETE_GUARD_MIN`` of them (default 3) -- the same rule and defaults as brain-runner's guard
  (``scripts/brain_runner/guard.py``), so a folder moved or emptied by mistake does not empty the index; or
* a source came back empty although it was read completely (no folder in it unreadable) -- an unmounted share shows an
  empty, readable mount point, and while another source still has files the "every source is empty" stop does not
  apply. Paths are relative to their source, so the removals cannot be told apart by source: all of them wait.

A held removal waits for a person: in standalone mode ``POST /sync/removals/approve`` with the count it shows; when
the Platform runs the connector, its ``approve_plan`` (``platform_link``). An approval is for exactly the set that was
held: if the set changed, it is held again with its new count. Only counts and a digest are kept, never a path.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

log = logging.getLogger(__name__)

DEFAULT_MAX_SHARE = 0.2
DEFAULT_MIN = 3
MAX_SHARE_RANGE = (0.0, 1.0)
MIN_RANGE = (1, 1_000_000)

REASON_SHARE = "share"
REASON_EMPTY_SOURCE = "empty_source"


def config_problems() -> list[str]:
    """Refuse an unreadable guard setting at boot rather than guess at it (as the other RC_* bounds)."""
    problems: list[str] = []
    raw = (os.environ.get("RC_DELETE_GUARD_MAX_SHARE") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            problems.append("RC_DELETE_GUARD_MAX_SHARE must be a number")
        else:
            if not MAX_SHARE_RANGE[0] <= value <= MAX_SHARE_RANGE[1]:
                problems.append("RC_DELETE_GUARD_MAX_SHARE must be between 0 and 1")
    raw = (os.environ.get("RC_DELETE_GUARD_MIN") or "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            problems.append("RC_DELETE_GUARD_MIN must be an integer")
        else:
            if not MIN_RANGE[0] <= value <= MIN_RANGE[1]:
                problems.append(f"RC_DELETE_GUARD_MIN must be between {MIN_RANGE[0]} and {MIN_RANGE[1]}")
    return problems


def limits() -> tuple[float, int]:
    """(max share, minimum) from the environment; the defaults when unset (an invalid value stops the boot)."""
    share = (os.environ.get("RC_DELETE_GUARD_MAX_SHARE") or "").strip()
    least = (os.environ.get("RC_DELETE_GUARD_MIN") or "").strip()
    try:
        max_share = float(share) if share else DEFAULT_MAX_SHARE
    except ValueError:
        max_share = DEFAULT_MAX_SHARE
    try:
        min_remove = int(least) if least else DEFAULT_MIN
    except ValueError:
        min_remove = DEFAULT_MIN
    return max_share, min_remove


@dataclass
class Verdict:
    tracked: int
    removals: int
    share: float
    max_share: float
    min_remove: int
    empty_sources: int
    reasons: list[str] = field(default_factory=list)

    @property
    def tripped(self) -> bool:
        return bool(self.reasons)

    def as_dict(self) -> dict:
        out = asdict(self)
        out["tripped"] = self.tripped
        return out


def check(*, tracked: int, removals: int, empty_sources: int = 0,
          max_share: Optional[float] = None, min_remove: Optional[int] = None) -> Verdict:
    """Whether this cycle's removals must wait for a person. Nothing to remove never trips."""
    env_share, env_min = limits()
    max_share = env_share if max_share is None else max_share
    min_remove = env_min if min_remove is None else min_remove
    share = (removals / tracked) if tracked else (1.0 if removals else 0.0)
    reasons: list[str] = []
    if removals >= min_remove and share > max_share:
        reasons.append(REASON_SHARE)
    if removals and empty_sources:
        reasons.append(REASON_EMPTY_SOURCE)
    return Verdict(tracked=tracked, removals=removals, share=round(share, 3), max_share=max_share,
                   min_remove=min_remove, empty_sources=empty_sources, reasons=reasons)


def digest(paths: Iterable[str]) -> str:
    """What an approval is bound to: the exact set of removals, as a digest (no path is stored)."""
    return hashlib.sha256("\n".join(sorted(set(paths))).encode("utf-8")).hexdigest()


class HeldRemovals:
    """The removals the guard holds, and a person's approval of them, on the state volume (readable by the connector's
    own user only). Counts, reasons and a digest; never a path."""

    def __init__(self, path: Optional[Path] = None):
        if path is None:
            from config import get_config

            state = Path(get_config().rc_sync_state_path)
            path = state.with_name(state.name + ".removals-held.json")
        self.path = path

    def read(self) -> Optional[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("digest") else None

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def hold(self, paths: Iterable[str], verdict: Verdict) -> dict:
        """Record a held set; an approval of another set does not carry over."""
        d = digest(paths)
        before = self.read() or {}
        data = {"digest": d, "count": verdict.removals, "tracked": verdict.tracked, "share": verdict.share,
                "reasons": list(verdict.reasons),
                "held_at": before.get("held_at") if before.get("digest") == d else
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "approved": bool(before.get("approved")) and before.get("digest") == d}
        self._write(data)
        return data

    def approved_for(self, paths: Iterable[str]) -> bool:
        data = self.read()
        return bool(data and data.get("approved") and data.get("digest") == digest(paths))

    def approve(self, count: int) -> bool:
        """A person approves the held set by the count it shows; False when nothing is held or the count differs."""
        data = self.read()
        if not data or int(data.get("count") or -1) != int(count):
            return False
        data["approved"] = True
        self._write(data)
        log.warning("Deletion guard: a person approved the removal of %d held document(s)", data["count"])
        return True

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def status(self) -> Optional[dict]:
        data = self.read()
        if not data:
            return None
        return {k: data.get(k) for k in ("count", "tracked", "share", "reasons", "held_at", "approved")}
