"""Append-only record of who did what.

Small on purpose. B4 — per-user attributable audit — is out of this plan's
scope; this module writes only the events B1, B2, B3 and B5 generate, and is
the substrate B4 will build on rather than a first attempt at it.

One decision worth reading: the actor's e-mail is written into the row, not
only their id. An audit entry has to stay legible after the account is deleted,
and a dangling uuid is not an answer to "who did this?". The id is kept too, so
a live account can still be joined.

A written row of a change of people or roles (``people_dispatch.ACTIONS``) is also handed to
``people_dispatch.note``: once its transaction commits, the Brain's sync is asked for (DEC-0094 WS6). Off unless
configured; it never raises and never changes what is written here.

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
        conn.execute(
            "INSERT INTO audit_log (actor_user_id, actor_email_snapshot, action, "
            "target_type, target_id, outcome, request_id, ip, user_agent, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                str(actor.id) if actor is not None else None,
                actor.email if actor is not None else None,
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
    except Exception as exc:  # noqa: BLE001
        logger.error("AUDIT WRITE FAILED action=%s target_type=%s %s",
                     action, target_type, _error_code(exc))
        return
    _people_changed(conn, action, outcome)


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
    conn.execute(
        "INSERT INTO audit_log (actor_user_id, actor_email_snapshot, action, "
        "target_type, target_id, outcome, detail) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            str(actor.id) if actor is not None else None,
            actor.email if actor is not None else None,
            action,
            target_type,
            target_id,
            outcome,
            json.dumps(dict(detail or {})),
        ),
    )
    _people_changed(conn, action, outcome)


def _people_changed(conn: Any, action: str, outcome: str) -> None:
    """The row is written: a change of people or roles reaches the Brain once its transaction commits (DEC-0094
    WS6, ``identity.people_dispatch``; off unless configured, and it never raises)."""
    from identity import people_dispatch

    people_dispatch.note(conn, action, outcome)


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
