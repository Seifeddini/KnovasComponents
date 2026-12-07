"""The threads this Platform started, and for whom (SS-1243 S13; DEC-0099, review fix of 7 Dec 2026).

The grant job signs a thread grant only for a ``(thread, account, person)`` this table holds: the pair the
Platform's own start route recorded when the Agents service answered 201. Ids only (migration
``0029_agent_thread_starts``).
"""
from __future__ import annotations

import uuid
from typing import Any, Callable, Optional, Tuple

KEEP_DAYS = 90


class ThreadStarts:
    """``record`` and ``pair`` over the identity database; each call on its own connection from ``connect``."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    def record(self, thread_id: str, account_id: str, person_key: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO agent_thread_starts (thread_id, account_id, person) VALUES (%s, %s, %s) "
                "ON CONFLICT (thread_id) DO NOTHING",
                (str(uuid.UUID(str(thread_id))), str(account_id), str(person_key)))
            conn.commit()
        finally:
            conn.close()

    def pair(self, thread_id: str) -> Optional[Tuple[str, str]]:
        """``(account id, person key)`` the thread was started for, or None (not started here)."""
        try:
            tid = str(uuid.UUID(str(thread_id)))
        except ValueError:
            return None
        conn = self._connect()
        try:
            row = conn.execute("SELECT account_id, person FROM agent_thread_starts WHERE thread_id = %s",
                               (tid,)).fetchone()
            return None if row is None else (str(row[0]), str(row[1]))
        finally:
            conn.close()

    def forget_old(self) -> int:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM agent_thread_starts WHERE started_at < now() - make_interval(days => %s)",
                               (KEEP_DAYS,))
            conn.commit()
            return int(getattr(cur, "rowcount", 0) or 0)
        finally:
            conn.close()
