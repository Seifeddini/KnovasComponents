"""The one check before every action on an agent document (plan 2026-12-02-agent-documents: D2, D3, I-1).

Every route that lists, reads, downloads, creates, edits, restores or deletes an agent document calls
``require_pass`` before it touches a file or a row, and does nothing when it raises. A test enumerates the routes
and fails on any that does not (tests/test_agent_documents.py).

The design (D2 to D5): Knovas holds every rule; the Platform asks Knovas for a pass signed by Knovas, valid for
10 minutes, for exactly this person or agent, this document and this action, and refuses on any failure.

**Today the check is off** (founders' decision D11, 2026-12-02): the Knovas side (signing passes, holding the
rights, the record of passes) is not built yet; it is the Jira epic SS-1224. Until it is, every signed-in,
active person gets every action, an agent gets ``create`` and ``edit`` only, and every pass says it was not checked
(``Pass.checked`` is False, and the audit row of the action says ``"pass": "unchecked"``).

There is deliberately no setting for this. Turning the check on means replacing the body of ``require_pass`` with
the call to Knovas (plan, invariants I-2 and I-3), in a change of its own that management approves; no flag,
environment variable or administrator override can turn it on or off in between.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

#: Every action on an agent document (the contract's list).
ACTIONS = ("list", "read", "download", "create", "edit", "restore", "delete")
#: What an agent may do (plan: agents create and edit; deleting and restoring are for people).
AGENT_ACTIONS = ("create", "edit")
#: How long a pass lasts (D3).
PASS_SECONDS = 600
#: Whether Knovas checks the pass. A constant, not a setting (D11); see the module's docstring.
CHECKED_BY_KNOVAS = False


class PassRefused(Exception):
    """No pass: the action must not run. The message is for the page and names nothing about the document."""

    status = 403

    def __init__(self, message: str = "Diese Aktion ist nicht erlaubt.") -> None:
        super().__init__(message)


@dataclass(frozen=True)
class Subject:
    """Who acts: a person, an agent acting for a person (both set), or an agent on its own (``agent`` only)."""

    user: Any = None
    agent: Optional[str] = None


@dataclass(frozen=True)
class Pass:
    subject: Subject
    target: str
    action: str
    checked: bool
    expires_at: datetime

    @property
    def audit_detail(self) -> dict:
        """What the audit row of the action records about the pass."""
        detail = {"pass": "checked" if self.checked else "unchecked"}
        if self.subject.agent:
            detail["agent"] = self.subject.agent
        return detail


def require_pass(subject: Subject, target: str, action: str) -> Pass:
    """The pass for ``subject`` to do ``action`` on ``target`` (a document id, a folder key or ``"*"`` for the
    list), or ``PassRefused``.

    While ``CHECKED_BY_KNOVAS`` is False (D11) it refuses only what no rule could allow: nobody acting, a person who
    is not active, an agent asking for anything but ``create`` or ``edit``.
    """
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if not isinstance(target, str) or not target:
        raise ValueError("target is a document id, a folder key or '*'")
    user = subject.user
    if user is None and not subject.agent:
        raise PassRefused("Nicht angemeldet.")
    if user is not None and not getattr(user, "is_active", False):
        raise PassRefused()
    if subject.agent and action not in AGENT_ACTIONS:
        raise PassRefused()
    return Pass(subject=subject, target=target, action=action, checked=CHECKED_BY_KNOVAS,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=PASS_SECONDS))
