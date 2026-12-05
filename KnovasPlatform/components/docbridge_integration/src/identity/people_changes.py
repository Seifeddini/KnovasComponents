"""The Brain follows the Platform's people and roles: ``platform-people-changed`` after a committed change.

DEC-0094 point 4 (workstream WS6 of the plan of 5 December 2026): the Knovas tenant's syncs start on source events,
a Platform user, role or membership change among them. After a transaction that changes a person, an agent, a role
or a membership commits, the Platform sends one ``repository_dispatch`` of type ``platform-people-changed`` to the
knowledge base's repository (contract C1); the workflow there reads the people export (``identity.people_export``,
contract C2) and runs the mapping ``platform-people``.

**Where the hook sits.** Every such change writes its audit row in the same transaction, and a row that cannot be
written undoes the change (L2-platform-roles, rule 4; RB-1-2, RB-3-4, RB-6-7; the people page's create, deactivate
and activate since WS6). Every audit row is inserted by ``identity.audit._insert``, the one INSERT into ``audit_log``:
it hands the new row's id to ``noted``. So a change is caught exactly when its row exists, whatever page, store or
job made it.

**Only after the commit.** ``noted`` keeps the id and returns at once; it never raises and never waits. The
dispatcher sends nothing for an id until the row is visible from a connection of its own: a row becomes visible only
when its transaction commits, and a rolled-back change takes its row with it, so it never sends. An id not visible
after ``PENDING_SECONDS`` belonged to a transaction that was undone and is dropped.

**Bursts.** The first id wakes the dispatcher's thread; it waits ``WINDOW_SECONDS`` (5) for more and then sends at most
one dispatch for all of them: a role created with twelve people is one run, not thirteen. Each gunicorn worker has its
own dispatcher, so two workers may each send one in the same window; the receiving workflow queues runs.

**The payload** is C1's: ``{"reason": <the newest change's audit action>, "at": <its time, ISO-8601 UTC>}``. Ids and
action keys only: never a name, an address, a group id or a role name. The receiving run reads the whole export.

**Off while unset.** Without both settings -- ``brain_sync.dispatch_token`` (``BRAIN_SYNC_DISPATCH_TOKEN``) and
``brain_sync.dispatch_repository`` (``BRAIN_SYNC_DISPATCH_REPO``; no product default, V1-G4) -- nothing is sent and
nothing is read; noted ids are dropped. Read through the settings' Resolver on every round, so a change applies
without a restart.

**Failures** (no connection, a refusal by GitHub, an unreadable database) are logged at WARNING with the HTTP status
or the exception's class, never its text, and never raised: the admin action stands either way. A failed send is
tried again in the next rounds, at most ``SEND_ATTEMPTS`` times in all. Log lines carry counts and action keys only;
the token is never logged.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The audit actions that change a user, a role or a membership: what the export (C2) carries, and a role's name.
PEOPLE_ACTIONS = frozenset({
    # people (web_interface/admin.py; identity/bootstrap.py)
    "user.created", "user.disabled", "user.enabled", "user.roles_changed", "bootstrap.admin_created",
    # roles and their people (web_interface/admin_roles.py, admin_role_data.py)
    "role.created", "role.renamed", "role.functions_changed", "role.member_added", "role.member_removed",
    "role.deleted", "role.core_group_linked", "role.core_group_adopted", "role.direct_grants_moved",
    # agents' accounts and their roles (identity/agents.py, RB-6, RB-7)
    "agent.created", "agent.revoked", "agent.role_added", "agent.role_removed",
})

#: The repository_dispatch event type (contract C1).
EVENT_TYPE = "platform-people-changed"
#: Where the app keeps its dispatcher (``app.extensions``).
EXTENSION = "people_changes"
#: The settings (platform_settings.REGISTRY) and the variables that pin them.
SETTING_TOKEN = "brain_sync.dispatch_token"
SETTING_REPOSITORY = "brain_sync.dispatch_repository"

#: How long the first change of a burst waits for the rest before one dispatch goes out.
WINDOW_SECONDS = 5.0
#: How long an id is waited for: longer than any transaction of the admin pages; after it the change was undone.
PENDING_SECONDS = 60.0
#: Sends of one change in all, the first included.
SEND_ATTEMPTS = 3
#: Each call to GitHub may take this long.
TIMEOUT_SECONDS = 10.0
GITHUB_API = "https://api.github.com"
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def noted(action: str, outcome: str, row_id: Optional[int]) -> None:
    """An audit row was inserted (``identity.audit._insert``): keep its id if it is a people change. Never raises.

    Only inside a Flask app context with a dispatcher installed (the web app; ``install_people_changes``); a store
    used on its own, a test or the bootstrap has none, and nothing happens.
    """
    try:
        if outcome != "ok" or action not in PEOPLE_ACTIONS or row_id is None:
            return
        from flask import current_app, has_app_context

        if not has_app_context():
            return
        dispatcher = current_app.extensions.get(EXTENSION)
        if dispatcher is not None:
            dispatcher.note(row_id)
    except Exception as exc:  # noqa: BLE001 - the change stands; at worst the Brain waits for the next event
        logger.warning("Brain sync: a change of people or roles was not noted (%s)", type(exc).__name__)


@dataclass(frozen=True)
class Target:
    """Where the dispatch goes and with what. The token never shows in a repr or a log."""

    repository: str
    token: str = field(repr=False)


def settings_target(settings: Any) -> Callable[[], Optional[Target]]:
    """The target as the settings give it now, or None (off): both the token and a repository <owner>/<name>.

    ``settings`` is the Resolver or a callable returning it.
    """
    def read() -> Optional[Target]:
        resolver = settings() if callable(settings) else settings
        token = str(resolver.secret(SETTING_TOKEN) or "").strip()
        repository = str(resolver.value(SETTING_REPOSITORY) or "").strip()
        if not token or not _REPOSITORY.match(repository):
            return None
        return Target(repository, token)

    return read


def _utc(value: Any) -> str:
    """A timestamp as ISO-8601 UTC with a Z; a naive one counts as UTC."""
    if isinstance(value, datetime):
        stamp = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PeopleDispatcher:
    """Collects the ids of people changes and sends one ``platform-people-changed`` per burst, after the commit.

    Args:
        target: gives the Target now, or None while switched off (``settings_target``).
        connect: opens a connection of its own to the Platform's database (the gate's ``open_connection``); it is
            closed after each round.
        post: ``requests.post`` or a stand-in with its signature (tests).
        window: seconds the first change of a burst waits for the rest.
        background: False runs no thread: ``flush`` is then called by hand (tests).
    """

    def __init__(self, *, target: Callable[[], Optional[Target]], connect: Callable[[], Any],
                 post: Optional[Callable[..., Any]] = None, window: float = WINDOW_SECONDS,
                 pending_seconds: float = PENDING_SECONDS, clock: Callable[[], float] = time.monotonic,
                 background: bool = True) -> None:
        self._target = target
        self._connect = connect
        self._post = post
        self.window = float(window)
        self.pending_seconds = float(pending_seconds)
        self._clock = clock
        self._background = background
        self._lock = threading.Lock()
        self._pending: Dict[int, float] = {}          # audit row id -> when it was noted
        self._retry: Optional[Tuple[str, str, int, int]] = None   # (reason, at, changes, attempts so far)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- noting ---------------------------------------------------------------------------------------------------

    def note(self, row_id: int) -> None:
        """Keep one audit row's id; wake the thread. O(1), no I/O, never raises."""
        try:
            with self._lock:
                self._pending.setdefault(int(row_id), self._clock())
                self._ensure_thread()
            self._wake.set()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Brain sync: a change was not kept (%s)", type(exc).__name__)

    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    # -- the thread -------------------------------------------------------------------------------------------------

    def _ensure_thread(self) -> None:
        """Start the thread on the first change (also again in a forked worker, where it does not run)."""
        if not self._background or self._stop.is_set():
            return
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="brain-people-dispatch", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            if self._stop.is_set():
                break
            self._wake.clear()
            if self._stop.wait(self.window):           # the burst's window
                break
            try:
                self.flush()
            except Exception as exc:  # noqa: BLE001 - flush handles its own failures; this is a last guard
                logger.warning("Brain sync: a round failed (%s)", type(exc).__name__)
            with self._lock:
                more = bool(self._pending) or self._retry is not None
            if more:                                   # ids still in an open transaction, or a send to retry
                self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    # -- one round ---------------------------------------------------------------------------------------------------

    def flush(self) -> str:
        """One round: send at most one dispatch for the committed changes noted so far.

        Returns ``idle`` (nothing noted), ``off`` (switched off: the ids are dropped), ``waiting`` (nothing visible
        yet, or the database could not be read), ``sent`` or ``failed``.
        """
        with self._lock:
            taken = dict(self._pending)
            retry = self._retry
        if not taken and retry is None:
            return "idle"
        try:
            target = self._target()
        except Exception as exc:  # noqa: BLE001 - unreadable settings count as off for this round
            logger.warning("Brain sync: the dispatch settings are not readable (%s)", type(exc).__name__)
            target = None
        if target is None:
            with self._lock:
                for row_id in taken:
                    self._pending.pop(row_id, None)
                self._retry = None
            logger.debug("Brain sync: dispatch is off; %d change(s) not sent", len(taken))
            return "off"
        committed: List[Tuple[int, str, Any]] = []
        if taken:
            try:
                committed = self._visible(sorted(taken))
            except Exception as exc:  # noqa: BLE001 - try again next round, within the waiting time
                logger.warning("Brain sync: committed changes not readable (%s)", type(exc).__name__)
                self._expire(taken, set())
                return "waiting"
        seen = {row_id for row_id, _action, _at in committed}
        self._expire(taken, seen)
        if committed:
            row_id, action, at = max(committed, key=lambda row: (_utc(row[2]), row[0]))
            event = (action, _utc(at), len(committed) + (retry[2] if retry else 0), 0)
        elif retry is not None:
            event = retry
        else:
            return "waiting"
        reason, when, changes, attempts = event
        if self._send(target, reason, when, changes):
            with self._lock:
                self._retry = None
            return "sent"
        with self._lock:
            self._retry = (reason, when, changes, attempts + 1) if attempts + 1 < SEND_ATTEMPTS else None
        if attempts + 1 >= SEND_ATTEMPTS:
            logger.warning("Brain sync: %d change(s) not sent after %d attempts; the next change or the nightly run "
                           "brings them", changes, SEND_ATTEMPTS)
        return "failed"

    def _expire(self, taken: Dict[int, float], seen: set) -> None:
        """Drop the ids seen committed, and those waited for longer than ``pending_seconds`` (undone)."""
        now = self._clock()
        gone = 0
        with self._lock:
            for row_id, since in taken.items():
                if row_id in seen:
                    self._pending.pop(row_id, None)
                elif now - since > self.pending_seconds:
                    self._pending.pop(row_id, None)
                    gone += 1
        if gone:
            logger.info("Brain sync: %d change(s) never committed (rolled back); nothing sent for them", gone)

    def _visible(self, ids: List[int]) -> List[Tuple[int, str, Any]]:
        """The rows among ``ids`` that a connection of its own sees: those whose transaction committed."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, action, occurred_at FROM audit_log WHERE id = ANY(%s) AND outcome = 'ok'",
                (list(ids),)).fetchall()
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                logger.debug("Brain sync: connection close failed")
        return [(int(r[0]), str(r[1]), r[2]) for r in rows if str(r[1]) in PEOPLE_ACTIONS]

    def _send(self, target: Target, reason: str, at: str, changes: int) -> bool:
        """POST /repos/<owner>/<name>/dispatches; True on GitHub's 204 (any 2xx)."""
        post = self._post
        if post is None:
            import requests

            post = requests.post
        try:
            response = post(
                f"{GITHUB_API}/repos/{target.repository}/dispatches",
                json={"event_type": EVENT_TYPE, "client_payload": {"reason": reason, "at": at}},
                headers={"Authorization": f"Bearer {target.token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "knovas-platform"},
                timeout=TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 - no connection, a timeout: logged by class, tried again
            logger.warning("Brain sync: %s not sent (%s)", EVENT_TYPE, type(exc).__name__)
            return False
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 200 <= status < 300:
            logger.info("Brain sync: %s sent for %d change(s) (%s)", EVENT_TYPE, changes, reason)
            return True
        logger.warning("Brain sync: %s refused (HTTP %s)", EVENT_TYPE, status if status is not None else "-")
        return False


def install_people_changes(app: Any, *, gate: Any, settings: Any, **kwargs: Any) -> PeopleDispatcher:
    """The app's dispatcher (``app.extensions["people_changes"]``): settings from the Resolver, a connection of its own
    from the identity gate. Its thread starts with the first change, never at start."""
    dispatcher = PeopleDispatcher(target=settings_target(settings), connect=gate.open_connection, **kwargs)
    app.extensions[EXTENSION] = dispatcher
    return dispatcher


__all__ = ("EVENT_TYPE", "PEOPLE_ACTIONS", "PeopleDispatcher", "SETTING_REPOSITORY", "SETTING_TOKEN", "Target",
           "install_people_changes", "noted", "settings_target")
