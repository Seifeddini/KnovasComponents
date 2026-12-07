"""The thread grants' renewal job (SS-1243 S13; DEC-0099).

Every ``AGENTS_GRANT_RENEW_SECONDS`` (300) one gunicorn worker (the holder of the advisory lock ``LEADER_LOCK`` on
its job connection) asks the Agents service which threads need a grant soon (``GET /v1/grants/due``, a service
token) and puts a fresh one for each (``PUT /v1/threads/{id}/grant``): signed for the thread's person, with the
groups and functions the account that started the thread holds *now* (the Agents service keeps that account's
opaque id, the caller token's ``sub``; the Person was matched by e-mail when the thread was started). So a grant
lives at most 900 s and follows the account:

- an account that is disabled or gone gets no grant. Its threads' reads stop within 15 minutes (the broker answers
  ``no_grant`` and the thread waits);
- a person with more than 32 groups gets none either (``TooManyGroupsError``, as for a principal token).

Logged: counts, statuses and exception classes. Never a token, a person key, an e-mail address or a group.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, Optional

from agents_view.client import AgentsClient, thread_path

logger = logging.getLogger(__name__)

RENEW_ENV = "AGENTS_GRANT_RENEW_SECONDS"
DEFAULT_RENEW_SECONDS = 300.0
LEADER_LOCK = "knovas.agents.thread_grants.job"


def renew_seconds(environ=None) -> float:
    env = os.environ if environ is None else environ
    try:
        value = float(env.get(RENEW_ENV, DEFAULT_RENEW_SECONDS))
    except (TypeError, ValueError):
        value = DEFAULT_RENEW_SECONDS
    return min(max(value, 30.0), 600.0)      # a grant lives 900 s: renewing past 600 s would leave gaps


def renew_once(*, agents: AgentsClient, tokens: Any, users: Callable[[], Any]) -> Dict[str, int]:
    """One round: ``{"due", "sent", "skipped", "failed"}``."""
    counts = {"due": 0, "sent": 0, "skipped": 0, "failed": 0}
    status, payload, _ = agents.call("GET", "/grants/due", token=tokens.service(), template="/grants/due")
    if status != 200 or not isinstance(payload, dict):
        logger.warning("Thread grants: due list unreadable (%s)", status)
        counts["failed"] += 1
        return counts
    repo = users()
    for row in payload.get("threads") or []:
        counts["due"] += 1
        thread_id, person, account = (row or {}).get("id"), (row or {}).get("person"), (row or {}).get("account")
        try:
            user = repo.get(account) if isinstance(account, str) and account and isinstance(person, str) else None
            if user is None or not user.is_active:
                counts["skipped"] += 1
                continue
            groups = repo.access_groups_of(user.id)
            from identity.roles import MAX_CLAIM_GROUPS

            if len(groups) > MAX_CLAIM_GROUPS:
                counts["skipped"] += 1
                continue
            grant = tokens.grant(subject=str(user.id), person=person, thread_id=thread_id, groups=groups,
                                 roles=sorted(getattr(user, "roles", ()) or ()))
        except Exception as exc:  # noqa: BLE001 - one thread's failure never stops the round
            logger.warning("Thread grants: not signed (%s)", type(exc).__name__)
            counts["failed"] += 1
            continue
        put_status, _, _ = agents.call("PUT", thread_path(thread_id, "/grant"), token=tokens.service(),
                                       body={"grant": grant}, template="/threads/{id}/grant")
        counts["sent" if put_status in (200, 204) else "failed"] += 1
    logger.info("Thread grants: %(due)d due, %(sent)d sent, %(skipped)d skipped, %(failed)d failed", counts)
    return counts


class GrantJob:
    """Runs ``renew_once`` every ``interval`` seconds in the worker that holds ``LEADER_LOCK``."""

    def __init__(self, *, connect: Callable[[], Any], round_: Callable[[], Any], interval: float) -> None:
        self._connect, self._round, self._interval = connect, round_, interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="agents-grant-job", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        conn = None
        while not self._stop.wait(self._interval if conn is not None else 5.0):
            try:
                if conn is None:
                    conn = self._connect()
                    row = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                                       (LEADER_LOCK,)).fetchone()
                    if not (row and row[0]):
                        conn.close()
                        conn = None
                        self._stop.wait(self._interval)
                        continue
                self._round()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Thread grants: round failed (%s)", type(exc).__name__)
                try:
                    if conn is not None:
                        conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
