"""The Platform's people and roles as a record stream, for the Brain's sync (DEC-0094, workstream WS6).

``read_stream(conn, source)`` reads the roles, the people's accounts, the agents and who is in which role, and gives
them as the messages of a record stream in the format the Brain's runner reads (connector protocol 2.0: ``record``,
then one complete ``generation``, then ``state``; KnowledgeBase ``scripts/brain_runner/sources/records.py``). The
route that serves it is ``web_interface.people_export_routes``; the hook that tells the Brain to read it is
``identity.people_dispatch``.

Records, sorted by their key (``external_id``); every ``version`` is a time in UTC (ISO 8601):

    role:<id>                          record_kind ``role``: name, description, kind (administration, mitglied,
                                       custom), functions (keys); version ``updated_at``
    user:<id>                          record_kind ``user``: email (lower-cased, trimmed), status (active or
                                       disabled; a locked account is active: a lock is a failed sign-in, not a change
                                       of the organisation); version ``updated_at``
    agent:<id>                         record_kind ``agent``: kind (assistant or external), status (active or revoked);
                                       version ``revoked_at``, else ``created_at`` (an agent has no ``updated_at``)
    membership:<role id>:user:<id>     record_kind ``membership``: role and member (their record keys), links
    membership:<role id>:agent:<id>    ``role`` and ``member`` to them; version ``added_at``

Load-bearing properties:

    Only what the Brain's mapping needs. A person's account carries its e-mail address, because the Brain matches a
    Platform account to its Person by e-mail (the founder's decision, 2026-12-05, DEC-0094 WS6); nothing else of the
    person: no name, password state, session, access group, Core group or claim. An agent has no e-mail address and
    its name is left out (agents are not matched to Persons).

    One snapshot. The four reads run in one read-only transaction at REPEATABLE READ: a role and its members are read
    as of the same moment, and nothing is written.

    The same read gives the same messages. The generation's id is a hash of the keys and versions; the state names the
    generation, never a clock. A complete listing: what it does not list may retire in the Brain, under the runner's
    deletion guard.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List

#: The workspace source key the messages carry when the caller names none.
DEFAULT_SOURCE = "platform-people"
#: A workspace source key as the Brain's configuration writes them.
SOURCE_KEY = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")

KINDS = ("role", "user", "agent", "membership")


def email_key(value: Any) -> str:
    """An account's e-mail address as the Brain matches it: trimmed and lower-cased (the column is case-insensitive)."""
    return str(value or "").strip().lower()


def _when(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    return str(value)


def _record(source: str, kind: str, key: str, version: Any, fields: Dict[str, Any], links=()) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"record_kind": kind, "fields": fields}
    if links:
        payload["links"] = [{"relation": r, "external_id": e} for r, e in links]
    return {"type": "record", "source": source, "external_id": key, "version": _when(version), "payload": payload}


def read_stream(conn: Any, source: str = DEFAULT_SOURCE) -> List[Dict[str, Any]]:
    """The record stream of this installation's people and roles, as of one snapshot. See the module's docstring."""
    if not SOURCE_KEY.match(source or ""):
        raise ValueError("not a workspace source key")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        roles = conn.execute(
            "SELECT r.id, r.name::text, r.description, r.kind, r.updated_at, "
            "ARRAY(SELECT f.function FROM tenant_role_functions f WHERE f.role_id = r.id ORDER BY f.function) "
            "FROM tenant_roles r").fetchall()
        users = conn.execute("SELECT id, email::text, status, updated_at FROM users").fetchall()
        agents = conn.execute("SELECT id, kind, created_at, revoked_at FROM agents").fetchall()
        members = conn.execute(
            "SELECT role_id, 'user', user_id, added_at FROM tenant_role_members "
            "UNION ALL SELECT role_id, 'agent', agent_id, added_at FROM tenant_role_agents").fetchall()

    records: List[Dict[str, Any]] = []
    for ident, name, description, kind, updated_at, functions in roles:
        records.append(_record(source, "role", f"role:{ident}", updated_at,
                               {"name": name, "description": description or "", "kind": kind,
                                "functions": [str(f) for f in functions or ()]}))
    for ident, email, status, updated_at in users:
        records.append(_record(source, "user", f"user:{ident}", updated_at,
                               {"email": email_key(email), "status": "disabled" if status == "disabled" else "active"}))
    for ident, kind, created_at, revoked_at in agents:
        records.append(_record(source, "agent", f"agent:{ident}", revoked_at or created_at,
                               {"kind": kind, "status": "revoked" if revoked_at else "active"}))
    for role_id, member_kind, member_id, added_at in members:
        role_key, member_key = f"role:{role_id}", f"{member_kind}:{member_id}"
        records.append(_record(source, "membership", f"membership:{role_id}:{member_key}", added_at,
                               {"role": role_key, "member": member_key},
                               links=(("role", role_key), ("member", member_key))))
    records.sort(key=lambda m: m["external_id"])

    counts = {kind: sum(1 for m in records if m["payload"]["record_kind"] == kind) for kind in KINDS}
    listing = json.dumps([source, [(m["external_id"], m["version"]) for m in records]], separators=(",", ":"))
    generation = hashlib.sha256(listing.encode("utf-8")).hexdigest()[:32]
    return records + [
        {"type": "generation", "source": source, "payload": {"id": generation, "complete": True, "counts": counts}},
        {"type": "state", "source": source, "state": {"generation": generation}},
    ]


def as_json_lines(messages: List[Dict[str, Any]]) -> str:
    """One message per line (JSON Lines), as the runner's ``--stream FILE`` reads it."""
    return "".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) + "\n" for m in messages)
