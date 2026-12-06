"""Platform users and roles reach the Brain when they change: the hook (DEC-0094, workstream WS6).

After a change of a role, of a role's people or agents, of a person (created, deactivated, active again) or of an
agent account commits, the Platform asks GitHub to start the Brain's sync: one ``repository_dispatch`` of type
``platform-people-changed`` to the repository ``PLATFORM_PEOPLE_DISPATCH_REPO`` (``OWNER/NAME``), with the token
``PLATFORM_PEOPLE_DISPATCH_TOKEN``. The sync then reads the Platform's export (``identity.people_export``). The Knovas
tenant's decision record is KnowledgeBase ``docs/ModernDocs/client-zero/ontology/decisions/DEC-0094-…``; the plan's
workstream WS6.

Load-bearing properties:

    The audit row is the event. Every such change writes its audit row in the change's own transaction
    (``audit.record_or_raise``, ``agents._audit``; RB-3/RB-4 rule 4). Those writers call ``note`` with the row's action,
    on the change's connection; only the actions in ``ACTIONS`` count. So a change that reaches the Brain is exactly a
    change the audit log holds, and a path that forgets its row forgets its event too.

    After commit only. ``note`` runs inside the change's transaction, before it commits. It reads the transaction's id
    there (``pg_current_xact_id()``, in a savepoint, so a failure cannot take the change with it); outside a
    transaction the row is committed already and needs none. Before sending, the background worker asks PostgreSQL, on
    a connection of its own, whether that transaction committed (``pg_xact_status``): a rolled-back change sends
    nothing, one still running is asked again a moment later (at most ``WAIT_LIMIT_SECONDS``).

    Never fails or slows the request. ``note`` never raises; it costs one savepoint and one query on the request's
    connection. Everything else (the status query, the HTTP call with its ``TIMEOUT_SECONDS``, the retries) runs on a
    daemon timer thread. A failure is logged at WARNING with the HTTP status or the exception's class.

    Coalesced. The first change arms a timer of ``DELAY_SECONDS``; every change until it fires joins it, so a burst
    (a role deleted with its members, the people page's form) sends one event. A change during a send arms the next.
    Each gunicorn worker coalesces its own changes; the workflow's concurrency group queues the rest.

    Off when unset. Without both variables (or with a repository that is not ``OWNER/NAME``) ``from_env`` gives None,
    nothing is installed and ``note`` returns at once: no query, no thread, no call.

    Nothing personal leaves. The event carries ``{"changes": <count>}`` only. Log lines carry counts, HTTP statuses
    and the names of exception classes; never the token, a person, a role or an id.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any, Callable, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

EVENT_TYPE = "platform-people-changed"
REPO_ENV = "PLATFORM_PEOPLE_DISPATCH_REPO"
TOKEN_ENV = "PLATFORM_PEOPLE_DISPATCH_TOKEN"

#: The audit actions whose change the Platform's export shows: roles, their people and agents, people's accounts,
#: agent accounts. Not a role's Core group, its data, a person's direct access groups, password or sessions.
ACTIONS = frozenset({
    "role.created", "role.renamed", "role.functions_changed", "role.deleted",
    "role.member_added", "role.member_removed",
    "user.created", "user.disabled", "user.enabled", "user.roles_changed", "bootstrap.admin_created",
    "agent.created", "agent.revoked", "agent.role_added", "agent.role_removed",
})

#: How long the first change of a burst waits for the others.
DELAY_SECONDS = 3.0
#: One call to GitHub may take this long (each of connect and read).
TIMEOUT_SECONDS = 5.0
#: Pauses before the second and third attempt, after a 5xx, a 429 or no answer. A 4xx other than 429 is not retried.
RETRY_SECONDS: Tuple[float, ...] = (10.0, 60.0)
#: A transaction still running after this long is given up (logged): its change waits for the next event.
WAIT_LIMIT_SECONDS = 600.0

GITHUB_API = "https://api.github.com"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

#: What ``note`` records for a row written outside a transaction: committed already.
COMMITTED = "committed"


def _transaction_id(conn: Any) -> Optional[str]:
    """``COMMITTED`` when ``conn`` has no transaction open (the row is committed), the open transaction's id when it
    has one, None when its transaction already failed (the row and the change roll back: no event).

    The id is read in a savepoint: should the query fail, the savepoint rolls back and the change's transaction goes on.
    """
    from psycopg.pq import TransactionStatus

    status = conn.info.transaction_status
    if status == TransactionStatus.IDLE:
        return COMMITTED
    if status != TransactionStatus.INTRANS:
        return None
    with conn.transaction():
        row = conn.execute("SELECT pg_current_xact_id()::text").fetchone()
    return str(row[0]) if row and row[0] is not None else None


class PeopleDispatcher:
    """Sends ``platform-people-changed`` once a burst of changes committed. See the module's docstring.

    Args:
        repo: ``OWNER/NAME`` of the repository whose workflow listens.
        token: a GitHub token that may create a repository dispatch there (fine-grained: Contents read and write).
        connect: opens a connection of the worker's own (autocommit), to ask whether a transaction committed.
        post: ``requests.post`` or a stand-in with its signature (tests).
        delay, timeout, retries, wait_limit: as the constants above.
        timer: ``threading.Timer`` or a stand-in (tests).
    """

    def __init__(self, *, repo: str, token: str, connect: Callable[[], Any], post: Optional[Callable] = None,
                 delay: float = DELAY_SECONDS, timeout: float = TIMEOUT_SECONDS,
                 retries: Tuple[float, ...] = RETRY_SECONDS, wait_limit: float = WAIT_LIMIT_SECONDS,
                 api: str = GITHUB_API, timer: Callable[..., Any] = threading.Timer,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> None:
        if not _REPO.match(repo or ""):
            raise ValueError("repo is OWNER/NAME")
        if not token:
            raise ValueError("a token is needed")
        self.repo = repo
        self._token = token
        self._connect = connect
        self._post = post
        self._delay, self._timeout, self._retries, self._wait_limit = delay, timeout, tuple(retries), wait_limit
        self._url = f"{api.rstrip('/')}/repos/{repo}/dispatches"
        self._timer_factory, self._sleep, self._clock = timer, sleep, clock
        self._lock = threading.Lock()
        self._pending: List[Tuple[str, float]] = []      # (transaction id or COMMITTED, when noted)
        self._timer: Any = None

    def __repr__(self) -> str:                           # never the token
        return f"PeopleDispatcher(repo={self.repo!r})"

    # -- the request's side ------------------------------------------------------------------------------------------

    def note(self, conn: Any) -> None:
        """A change of people or roles was written on ``conn``: send the event once it committed. Never raises."""
        try:
            txid = _transaction_id(conn)
        except Exception as exc:  # noqa: BLE001 - the request never fails on the hook
            logger.warning("Platform people: a change could not be noted for the Brain (%s); it reaches the Brain "
                           "with the next change", type(exc).__name__)
            return
        if txid is None:
            return
        try:
            with self._lock:
                self._pending.append((txid, self._clock()))
                self._arm()
        except Exception as exc:  # noqa: BLE001 - e.g. no thread could be started: the request goes on
            logger.warning("Platform people: the event could not be scheduled (%s)", type(exc).__name__)

    def _arm(self) -> None:
        """Under the lock: a timer, unless one is armed already (the burst joins it)."""
        if self._timer is not None:
            return
        timer = self._timer_factory(self._delay, self._fire)
        timer.daemon = True
        self._timer = timer
        timer.start()

    # -- the worker's side ----------------------------------------------------------------------------------------

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
            pending, self._pending = self._pending, []
        committed, waiting = self._settle(pending)
        if waiting:
            with self._lock:
                self._pending = waiting + self._pending
                self._arm()
        if committed:
            self._send(committed)

    def _settle(self, pending: List[Tuple[str, float]]) -> Tuple[int, List[Tuple[str, float]]]:
        """(how many changes committed, those still running). A rolled-back change is dropped."""
        committed = sum(1 for txid, _ in pending if txid == COMMITTED)
        asked = sorted({txid for txid, _ in pending if txid != COMMITTED})
        if not asked:
            return committed, []
        try:
            status = self._statuses(asked)
        except Exception as exc:  # noqa: BLE001 - not readable now: asked again, up to the wait limit
            logger.warning("Platform people: the database did not say whether a change committed (%s)",
                           type(exc).__name__)
            status = {}
        waiting: List[Tuple[str, float]] = []
        now = self._clock()
        given_up = 0
        for txid, noted in pending:
            if txid == COMMITTED:
                continue
            state = status.get(txid, "in progress")
            if state == "committed" or state is None:    # None: too old to know, long finished: send to be sure
                committed += 1
            elif state == "in progress":
                if now - noted < self._wait_limit:
                    waiting.append((txid, noted))
                else:
                    given_up += 1
            # "aborted": rolled back, nothing to send
        if given_up:
            logger.warning("Platform people: %d change(s) still not committed after %.0f s; not waited for",
                           given_up, self._wait_limit)
        return committed, waiting

    def _statuses(self, txids: List[str]) -> Mapping[str, Optional[str]]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT x, pg_xact_status(x::xid8) FROM unnest(%s::text[]) AS x",
                                (txids,)).fetchall()
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
        return {str(x): s for x, s in rows}

    def _send(self, changes: int) -> bool:
        post = self._post
        if post is None:
            import requests

            post = requests.post
        body = {"event_type": EVENT_TYPE, "client_payload": {"changes": int(changes)}}
        headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {self._token}",
                   "X-GitHub-Api-Version": "2022-11-28"}
        for attempt, pause in enumerate((0.0,) + self._retries, start=1):
            if pause:
                self._sleep(pause)
            try:
                answer = post(self._url, json=body, headers=headers, timeout=self._timeout)
            except Exception as exc:  # noqa: BLE001 - no answer: tried again
                logger.warning("Platform people: GitHub not reached (attempt %d, %s)", attempt, type(exc).__name__)
                continue
            code = int(getattr(answer, "status_code", 0) or 0)
            if 200 <= code < 300:
                logger.info("Platform people: the Brain's sync was asked for (%d change(s))", changes)
                return True
            if code < 500 and code != 429:
                logger.warning("Platform people: GitHub refused the event (HTTP %d); check %s and %s",
                               code, REPO_ENV, TOKEN_ENV)
                return False
            logger.warning("Platform people: GitHub answered HTTP %d (attempt %d)", code, attempt)
        logger.warning("Platform people: the event was not sent; the change reaches the Brain with the next one")
        return False

    def flush(self) -> None:
        """Fire now what is pending (tests and shutdown): the same path as the timer."""
        with self._lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._fire()


def from_env(environ: Optional[Mapping[str, str]] = None, *, connect: Callable[[], Any],
             **kwargs: Any) -> Optional[PeopleDispatcher]:
    """A dispatcher when both variables are set and the repository is ``OWNER/NAME``; else None (the hook is off)."""
    env = os.environ if environ is None else environ
    repo = str(env.get(REPO_ENV) or "").strip()
    token = str(env.get(TOKEN_ENV) or "").strip()
    if not repo and not token:
        return None
    if not repo or not token:
        logger.warning("Platform people: %s and %s are set together; with one of them the hook is off",
                       REPO_ENV, TOKEN_ENV)
        return None
    if not _REPO.match(repo):
        logger.warning("Platform people: %s is not OWNER/NAME; the hook is off", REPO_ENV)
        return None
    return PeopleDispatcher(repo=repo, token=token, connect=connect, **kwargs)


# -- the one dispatcher of this process ------------------------------------------------------------------------------

_installed: Optional[PeopleDispatcher] = None


def install(dispatcher: Optional[PeopleDispatcher]) -> None:
    """This process's dispatcher (create_app), or None: off."""
    global _installed
    _installed = dispatcher


def installed() -> Optional[PeopleDispatcher]:
    return _installed


def note(conn: Any, action: str, outcome: str = "ok") -> None:
    """Called by the audit writers after a row is written on ``conn``. Never raises; off, it does nothing at all."""
    dispatcher = _installed
    if dispatcher is None or outcome != "ok" or action not in ACTIONS:
        return
    dispatcher.note(conn)
