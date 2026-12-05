"""Append-only record of who did what.

Small on purpose. B4 — per-user attributable audit — is out of this plan's
scope; this module writes only the events B1, B2, B3 and B5 generate, and is
the substrate B4 will build on rather than a first attempt at it.

One decision worth reading: the actor's e-mail is written into the row, not
only their id. An audit entry has to stay legible after the account is deleted,
and a dangling uuid is not an answer to "who did this?". The id is kept too, so
a live account can still be joined.

Every row is written by ``_insert``, the one place an audit row is inserted (``record``, ``record_or_raise`` and the
agent store's rows go through it). That makes it the place where the Brain learns that people or roles changed
(DEC-0094 point 4, workstream WS6): a row of ``people_changes.PEOPLE_ACTIONS`` with outcome ``ok`` is handed, by its
id, to the app's ``people_changes.PeopleDispatcher``, which sends ``platform-people-changed`` once the row is visible
from a connection of its own -- that is, once the change's transaction committed. Handing it over never raises and
never waits.

Plan: docs/superpowers/plans/2026-08-14-section-b-buildout.md (KC-F2, KC-B5-1)
"""
from __future__ import annotations

import json
import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)


def record(
    conn: Any,
    *,
    action: str,
    actor: Any | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    outcome: str = "ok",
    detail: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Append one entry. Never raises into the caller's path.

    An audit write that fails must not take the action with it — a deletion
    that succeeded and then 500'd on its own logging would leave the operator
    with neither the outcome nor the record. The failure is logged loudly
    instead, where monitoring can see it: at ERROR, with the action, the
    target type and the error's code (``_error_code``), never its message
    and no traceback -- PostgreSQL's DETAIL quotes the row, the actor's
    e-mail with it.
    """
    try:
        _insert(
            conn,
            actor_id=str(actor.id) if actor is not None else None,
            actor_email=actor.email if actor is not None else None,
            action=action,
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,
            detail=detail,
            request_id=request_id,
            ip=ip,
            user_agent=user_agent,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("AUDIT WRITE FAILED action=%s target_type=%s %s",
                     action, target_type, _error_code(exc))


def record_or_raise(
    conn: Any,
    *,
    action: str,
    actor: Any | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    outcome: str = "ok",
    detail: Mapping[str, Any] | None = None,
) -> None:
    """Append one entry, or raise: for a change that must not stand without its row.

    The role builder's rule 4 (RB-3, RB-4; design docs/platform-mvp/design/
    role-builder.md, section 6): a change of a role, its functions or its
    people is written in the same transaction as its row, so a row that
    cannot be written undoes the change. Call it inside that transaction
    (``conn.transaction()``); its error leaves the block and rolls the change
    back. The caller logs the failure, by ``_error_code`` only.

    The row is the one ``record`` writes, ``actor_email_snapshot`` included;
    ``record`` itself stays best effort for every other action.
    """
    _insert(
        conn,
        actor_id=str(actor.id) if actor is not None else None,
        actor_email=actor.email if actor is not None else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome=outcome,
        detail=detail,
    )


def record_by_id_or_raise(
    conn: Any,
    *,
    action: str,
    actor_id: Any | None,
    target_type: str,
    target_id: str,
    detail: Mapping[str, Any] | None = None,
) -> None:
    """``record_or_raise`` for a writer that holds the actor's id only (the agent store, RB-6/RB-7): no e-mail
    snapshot, outcome ``ok``. Call it inside the change's transaction; its error rolls the change back."""
    _insert(
        conn,
        actor_id=str(actor_id) if actor_id is not None else None,
        actor_email=None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        outcome="ok",
        detail=detail,
    )


def _insert(
    conn: Any,
    *,
    actor_id: str | None,
    actor_email: str | None,
    action: str,
    target_type: str | None,
    target_id: str | None,
    outcome: str,
    detail: Mapping[str, Any] | None,
    request_id: str | None = None,
    ip: str | None = None,
    user_agent: str | None = None,
) -> None:
    """Insert one row; its errors are the caller's (``record`` swallows them, the others raise).

    The one INSERT into ``audit_log``. After it, the row's id goes to ``people_changes.noted``, which keeps it only
    for an action of the people set with outcome ``ok`` and never raises: the hook that tells the Brain about a
    committed change of a person, a role or a membership (DEC-0094 point 4).
    """
    cursor = conn.execute(
        "INSERT INTO audit_log (actor_user_id, actor_email_snapshot, action, "
        "target_type, target_id, outcome, request_id, ip, user_agent, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            actor_id,
            actor_email,
            action,
            target_type,
            target_id,
            outcome,
            request_id,
            ip,
            user_agent,
            json.dumps(dict(detail or {})),
        ),
    )
    from identity import people_changes

    people_changes.noted(action, outcome, _returned_id(cursor))


def _returned_id(cursor: Any) -> int | None:
    """The id ``RETURNING id`` gave, or None (a test double's cursor without rows)."""
    try:
        row = cursor.fetchone()
        return int(row[0]) if row else None
    except Exception:  # noqa: BLE001 - only a stand-in connection has no such row
        return None

def _error_code(exc: BaseException) -> str:
    """The exception's type and, from psycopg, the SQLSTATE and the constraint's
    name: identifiers only. Never str(exc): a database error's message and its
    DETAIL line quote the values of the row that failed."""
    sqlstate = constraint = None
    try:
        diag = getattr(exc, "diag", None)
        sqlstate = getattr(diag, "sqlstate", None)
        constraint = getattr(diag, "constraint_name", None)
    except Exception:  # noqa: BLE001 - a code that cannot be read is logged as absent
        pass
    return f"error={type(exc).__name__} sqlstate={sqlstate or '-'} constraint={constraint or '-'}"


def recent(
    conn: Any, *, action: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    """The newest rows, newest first. A read over an append-only table.

    Keys: id, occurred_at, actor_user_id, actor_email, action, target_type,
    target_id, outcome, detail. ``detail`` is the JSONB column as a dict.
    """
    sql = (
        "SELECT id, occurred_at, actor_user_id, actor_email_snapshot, action, "
        "target_type, target_id, outcome, detail FROM audit_log"
    )
    params: tuple[Any, ...] = ()
    if action:
        sql += " WHERE action = %s"
        params = (action,)
    sql += " ORDER BY occurred_at DESC, id DESC LIMIT %s"
    rows = conn.execute(sql, params + (int(limit),)).fetchall()
    keys = ("id", "occurred_at", "actor_user_id", "actor_email", "action",
            "target_type", "target_id", "outcome", "detail")
    return [dict(zip(keys, row)) for row in rows]
