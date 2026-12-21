"""The moment a demo was reset, per account (AIC-E11, SS-1242; read and written by ``agents_view.demo_reset``).

One row in the Platform's ``settings`` table, ``demo_reset:<account id>`` = ``{"at": "<UTC ISO time>"}``, kept the
way ``identity.view_prefs`` keeps a per-account key. It lives here because ``agents_view`` writes no SQL (its
modules hold nothing of a thread; ``test_the_view_stores_nothing``).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional


def parse_time(value: Any) -> Optional[datetime]:
    """An ISO time as the Agents service and this module write it (``Z`` or an offset); None when not readable.
    A time without a zone is taken as UTC."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        at = datetime.fromisoformat(value.strip().replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _key(user_id: Any) -> str:
    return f"demo_reset:{user_id}"


def reset_time(conn: Any, user_id: Any) -> Optional[datetime]:
    """When the account last reset its demo, or None (never, or the row is not readable as a time)."""
    row = conn.execute("SELECT value FROM settings WHERE key = %s", (_key(user_id),)).fetchone()
    value = row[0] if row else None
    if isinstance(value, str):
        try:
            value = json.loads(value or "{}")
        except ValueError:
            return None
    return parse_time((value or {}).get("at")) if isinstance(value, dict) else None


def mark_reset(conn: Any, user_id: Any, when: datetime) -> str:
    """Store ``when`` (made UTC) as the account's reset time and commit; returns the stored ISO text."""
    at = (when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    text = at.isoformat()
    conn.execute(
        "INSERT INTO settings (key, value, updated_at, updated_by) VALUES (%s, %s, now(), %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now(), "
        "updated_by = EXCLUDED.updated_by",
        (_key(user_id), json.dumps({"at": text}), str(user_id)))
    commit = getattr(conn, "commit", None)
    if callable(commit):
        commit()
    return text
