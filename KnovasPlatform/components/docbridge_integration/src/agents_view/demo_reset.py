"""«Demo zurücksetzen» for the demo installs (BET-2026-12-ai-center, AIC-E11, SS-1242; the founder, 21 Dec 2026).

A demo is shown by one person, who then wants to show it again: the screen as in the morning and a fresh morning
brief with the same tasks. The Agents service deletes nothing, so a reset hides instead: it stops the person's open
threads, stores the moment of the reset and, from then on, the chat's lists leave out every thread and artifact
created before it. Only the signed-in person's own view changes; nothing is deleted and the Brain is not touched.

Switched by ``PLATFORM_DEMO_RESET_ENABLED`` (off by default: no route, no control on the page). The moment is one
row in the Platform's ``settings`` table, ``demo_reset:<account id>`` = ``{"at": "<UTC ISO time>"}``.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# the SQL lives with the identity tables (agents_view writes none: test_the_view_stores_nothing)
from identity.demo_reset_time import mark_reset, parse_time, reset_time  # noqa: F401

logger = logging.getLogger(__name__)

SWITCH_ENV = "PLATFORM_DEMO_RESET_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})      # as agents_view.grants.CHILD_GRANTS_ENV
ENDED = frozenset({"done", "failed", "stopped"})


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV, "")).strip().lower() in ON_VALUES


def visible(rows: Iterable[Any], since: Optional[datetime]) -> List[Any]:
    """The rows created at or after ``since``. A row without a readable ``created_at`` stays: hiding what cannot be
    dated would hide too much."""
    rows = list(rows or [])
    if since is None:
        return rows
    out = []
    for row in rows:
        created = parse_time(row.get("created_at")) if isinstance(row, dict) else None
        if created is None or created >= since:
            out.append(row)
    return out


def stamp(since: datetime) -> str:
    """The reset time as a short token for the list validators (whole microseconds since the epoch)."""
    return str(int(since.timestamp() * 1_000_000))


def mark_etag(etag: Optional[str], token: str) -> Optional[str]:
    """The validator the browser gets: the Agents service's ETag with the reset's token inside, so an ETag held
    from before the reset never matches again."""
    if not etag:
        return etag
    if etag.endswith('"'):
        return f'{etag[:-1]}-r{token}"'
    return f"{etag}-r{token}"


def unmark_etag(sent: Optional[str], token: str) -> Optional[str]:
    """The ETag to pass on to the Agents service: the browser's own, without the token, only when it carries the
    current reset's token. Anything else (from before the reset, or from another one) is not passed on."""
    if not sent:
        return None
    for suffix in (f'-r{token}"', f"-r{token}"):
        if sent.endswith(suffix):
            return sent[: -len(suffix)] + ('"' if suffix.endswith('"') else "")
    return None


def stop_unfinished(threads: Iterable[Any], stop: Callable[[str], int]) -> Dict[str, int]:
    """Send the stop for every listed thread that has not ended. ``stop(thread id)`` returns the HTTP status; a
    refusal or an error is counted and the rest go on. Returns ``{"stopped", "failed", "open"}``."""
    stopped = failed = n_open = 0
    seen = set()
    for t in threads or []:
        if not isinstance(t, dict) or not t.get("id") or str(t.get("state") or "") in ENDED or str(t["id"]) in seen:
            continue
        seen.add(str(t["id"]))                 # read per state, a thread that moved on can be listed twice
        n_open += 1
        try:
            status = int(stop(str(t["id"])))
        except Exception as exc:  # noqa: BLE001 - one thread that does not stop does not stop the reset
            logger.warning("Demo reset: a stop failed (%s)", type(exc).__name__)
            status = 599
        if 200 <= status < 300:
            stopped += 1
        else:
            failed += 1
    return {"stopped": stopped, "failed": failed, "open": n_open}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


__all__: Tuple[str, ...] = ("enabled", "reset_time", "mark_reset", "visible", "stop_unfinished", "mark_etag",
                            "unmark_etag", "stamp", "parse_time", "now_utc")
