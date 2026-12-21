"""The thread grants' renewal job (SS-1243 S13; DEC-0099).

Every ``AGENTS_GRANT_RENEW_SECONDS`` (300) one gunicorn worker (the holder of the advisory lock ``LEADER_LOCK`` on
its job connection) asks the Agents service which threads need a grant soon (``GET /v1/grants/due``, a service
token) and puts a fresh one for each (``PUT /v1/threads/{id}/grant``): signed for the thread's person, with the
groups and functions the account that started the thread holds *now*. So a grant lives at most 900 s and follows
the account.

The due list is never trusted alone (review fix, 7 Dec 2026): the job signs only for a thread this Platform started
itself, for exactly the account and Person it recorded at that start (``agents_view.starts``, table
``agent_thread_starts``). A thread id, account or person the Agents service names otherwise gets nothing, so a
compromised Agents service cannot make the Platform sign for anybody. The start and answer routes sign one at once
(``sign_and_put``), so a new or answered thread need not wait for the next round.

Each grant names the thread's own agent in ``act.agent`` (the orchestrator chat runs as another agent than a task
thread): the Agents service stores a grant and the Core honours it only for that agent. ``sign_and_put`` learns the
thread's kind from its row, read back as the person, never from the due list or a caller's word.

- a thread the Platform did not start, or whose account or person differs from the recorded pair, gets no grant;

- an account that is disabled or gone gets no grant. Its threads' reads stop within 15 minutes (the broker answers
  ``no_grant`` and the thread waits);
- a person with more than 32 groups gets none either (``TooManyGroupsError``, as for a principal token).

Children (SS-1239 O13, DEC-0102 D10, behind ``PLATFORM_ORCH_GRANTS_ENABLED``): a thread the orchestrator started, or
an orchestrator handed over, was not started here. The job signs for it only when the thread row, read back over the
person's own caller route (``GET /v1/threads/{id}``, never the due list's word), names in ``started_by`` (or
``handed_from``) a thread that *is* in ``agent_thread_starts`` for the same account and person. Depth one: the
parent must have been started here itself, so a child's child gets nothing.

Logged: counts, statuses and exception classes. Never a token, a person key, an e-mail address or a group.
"""
from __future__ import annotations

import logging
import os
import threading
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

from agents_view.client import AgentsClient, thread_path
from identity.agents_caller import agent_of

logger = logging.getLogger(__name__)

RENEW_ENV = "AGENTS_GRANT_RENEW_SECONDS"
CHILD_GRANTS_ENV = "PLATFORM_ORCH_GRANTS_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})
DEFAULT_RENEW_SECONDS = 300.0
LEADER_LOCK = "knovas.agents.thread_grants.job"


def renew_seconds(environ=None) -> float:
    env = os.environ if environ is None else environ
    try:
        value = float(env.get(RENEW_ENV, DEFAULT_RENEW_SECONDS))
    except (TypeError, ValueError):
        value = DEFAULT_RENEW_SECONDS
    return min(max(value, 30.0), 600.0)      # a grant lives 900 s: renewing past 600 s would leave gaps


def child_grants_enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(CHILD_GRANTS_ENV, "")).strip().lower() in ON_VALUES


def _norm(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def linked_parent(*, agents: AgentsClient, tokens: Any, thread_id: str, account: str, person: str,
                  started: Callable[[str], Optional[Tuple[str, str]]]) -> Optional[str]:
    """DEC-0102 D10: the thread this child (or handed-over orchestrator) hangs on, when the Platform started that one
    itself for exactly ``(account, person)``; else None. The link is read back as the person, never taken from the
    caller's word."""
    tid = _norm(thread_id)
    if tid is None or not account or not person:
        return None
    status, payload, _ = agents.call("GET", thread_path(tid), token=tokens.caller(subject=str(account), person=person),
                                     template="/threads/{id}")
    if status != 200 or not isinstance(payload, dict) or _norm(payload.get("id")) != tid:
        return None
    parent = _norm(payload.get("started_by")) or _norm(payload.get("handed_from"))
    if parent is None or parent == tid:
        return None
    return parent if started(parent) == (str(account), str(person)) else None


def sign_and_put(*, agents: AgentsClient, tokens: Any, repo: Any, user: Any, person: str, thread_id: str) -> str:
    """Sign a grant for ``user`` acting as ``person`` on ``thread_id`` and put it: "sent", "skipped" or "failed".
    The caller has checked that the Platform started this thread for this account and person. The grant names the
    thread's own agent, taken from the thread's row read back as the person: an unreadable row is "failed", no PUT."""
    if user is None or not getattr(user, "is_active", False):
        return "skipped"
    groups = repo.access_groups_of(user.id)
    from identity.roles import MAX_CLAIM_GROUPS

    if len(groups) > MAX_CLAIM_GROUPS:
        return "skipped"
    tid = _norm(thread_id)
    status, row, _ = agents.call("GET", thread_path(thread_id), template="/threads/{id}",
                                 token=tokens.caller(subject=str(user.id), person=person))
    if tid is None or status != 200 or not isinstance(row, dict) or _norm(row.get("id")) != tid:
        return "failed"                                     # no row, no kind: never guess the agent
    grant = tokens.grant(subject=str(user.id), person=person, thread_id=thread_id, groups=groups,
                         roles=sorted(getattr(user, "roles", ()) or ()), agent=agent_of(row.get("kind")))
    put_status, _, _ = agents.call("PUT", thread_path(thread_id, "/grant"), token=tokens.service(),
                                   body={"grant": grant}, template="/threads/{id}/grant")
    return "sent" if put_status in (200, 204) else "failed"


def renew_once(*, agents: AgentsClient, tokens: Any, users: Callable[[], Any],
               started: Callable[[str], Optional[Tuple[str, str]]], children: bool = False) -> Dict[str, int]:
    """One round: ``{"due", "sent", "skipped", "failed"}``. ``started(thread_id)`` is the recorded
    ``(account id, person key)`` of a thread this Platform started, or None."""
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
            recorded = started(thread_id) if isinstance(thread_id, str) else None
            if recorded is None and children and isinstance(thread_id, str) and linked_parent(
                    agents=agents, tokens=tokens, thread_id=thread_id, account=account, person=person,
                    started=started):
                recorded = (account, person)                # a child of a thread started here (DEC-0102 D10)
            if recorded is None or recorded != (account, person):
                counts["skipped"] += 1                      # not started here, or not for this account and person
                continue
            outcome = sign_and_put(agents=agents, tokens=tokens, repo=repo, user=repo.get(account), person=person,
                                   thread_id=thread_id)
        except Exception as exc:  # noqa: BLE001 - one thread's failure never stops the round
            logger.warning("Thread grants: not signed (%s)", type(exc).__name__)
            counts["failed"] += 1
            continue
        counts[outcome] += 1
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
