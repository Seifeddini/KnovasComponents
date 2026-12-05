"""The Platform's people, agents, roles and memberships as a record stream: what the Brain reads (contract C2).

DEC-0094 point 4 (workstream WS6). The knowledge base's sync run (``brain-sync``, started by ``platform-people-changed``,
``identity.people_changes``) reads ``GET /internal/brain/people-export`` (``web_interface.brain_people_routes``) and
plans the mapping ``platform-people`` from it with ``brain-runner plan --source records``. The answer is the format
of the brain-runner's ``records`` source (KnowledgeBase ``scripts/brain_runner/streams.py``, ``sources/records.py``;
connector protocol 2.0, the Jira connector's dump as the model): JSON Lines, one message each, in this order

    record       one per role (``record_kind`` ``platform_role``), then one per person and one per agent
                 (``platform_user``), sorted by id;
    generation   ``{"id": "g-<16 hex>", "complete": true, "counts": {"record": n}}``: the export is always whole;
    state        ``{"seen": {external id: version}}``.

A role: ``external_id`` ``role:<id>``; fields ``id``, ``key`` (``administration`` or ``mitglied`` for the two roles
every installation has, else the id), ``kind`` (``administration``, ``mitglied``, ``custom``), ``core_group_id`` (or
null) and ``functions`` (the function keys, sorted). A person or an agent: ``external_id`` ``user:<id>`` or
``agent:<id>``; fields ``id``, ``kind`` (``human`` or ``agent``) and ``active`` (a person: the account is active; an
agent: not revoked); ``links`` ``{"relation": "member_of", "external_id": "role:<id>"}`` per role, sorted. Every field is
``computed`` (the export is read-only: nothing writes back through it).

``version`` is the row's last change, ISO-8601 UTC (``updated_at``; an agent's ``revoked_at``, else ``created_at``),
then ``#`` and the first 12 hex of the SHA-256 of the record's fields and links: a membership changes no
``updated_at``, and the version must move with every change the record shows.

**Never a name or an address.** No query here reads ``email``, ``display_name``, a role's ``name`` or
``description``, or an agent's ``name``: the Brain matches a person by the Platform id its Person node carries
(``platform_user_id``), never by name (the brain-runner copies no name). Read in one read-only snapshot, so a change
committed half-way is either all in or all out.
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional

#: The workspace source key the messages carry (KnowledgeBase brain-config.yaml, ``sources``; C2).
SOURCE_KEY = "platform-people"
ROLE_KIND = "platform_role"
USER_KIND = "platform_user"
MEMBER_OF = "member_of"
#: The two roles every installation has: their kind is their key (identity.roles).
BUILT_IN = ("administration", "mitglied")


@contextmanager
def _snapshot(conn: Any) -> Iterator[None]:
    """One read-only REPEATABLE READ transaction when the connection is idle; inside a caller's, its reads join it."""
    try:
        from psycopg import pq

        idle = conn.info.transaction_status == pq.TransactionStatus.IDLE
    except Exception:  # noqa: BLE001 - not a psycopg connection: read as it comes
        idle = False
    if not idle:
        yield
        return
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        stamp = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    return "-"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _record(source: str, external_id: str, kind: str, stamp: Any, fields: Dict[str, Any],
            links: List[Dict[str, str]]) -> Dict[str, Any]:
    version = f"{_iso(stamp)}#{_digest({'fields': fields, 'links': links})[:12]}"
    return {"type": "record", "source": source, "external_id": external_id, "version": version,
            "payload": {"record_kind": kind, "fields": fields, "computed": sorted(fields), "links": links}}


def _links(role_ids: Optional[List[Any]]) -> List[Dict[str, str]]:
    return [{"relation": MEMBER_OF, "external_id": f"role:{r}"} for r in sorted(str(x) for x in role_ids or ())]


def records(conn: Any, *, source: str = SOURCE_KEY) -> List[Dict[str, Any]]:
    """The record messages: roles, then people, then agents, each sorted by id."""
    with _snapshot(conn):
        roles = conn.execute(
            "SELECT r.id, r.kind, r.core_group_id, r.updated_at, "
            "ARRAY(SELECT f.function FROM tenant_role_functions f WHERE f.role_id = r.id ORDER BY f.function) "
            "FROM tenant_roles r ORDER BY r.id").fetchall()
        people = conn.execute(
            "SELECT u.id, u.status, u.updated_at, "
            "ARRAY(SELECT m.role_id FROM tenant_role_members m WHERE m.user_id = u.id ORDER BY m.role_id) "
            "FROM users u ORDER BY u.id").fetchall()
        agents = conn.execute(
            "SELECT a.id, a.revoked_at IS NULL, COALESCE(a.revoked_at, a.created_at), "
            "ARRAY(SELECT t.role_id FROM tenant_role_agents t WHERE t.agent_id = a.id ORDER BY t.role_id) "
            "FROM agents a ORDER BY a.id").fetchall()
    out: List[Dict[str, Any]] = []
    for role_id, kind, group, updated, functions in roles:
        rid = str(role_id)
        fields = {"id": rid, "key": kind if kind in BUILT_IN else rid, "kind": str(kind),
                  "core_group_id": group or None, "functions": sorted(str(f) for f in functions or ())}
        out.append(_record(source, f"role:{rid}", ROLE_KIND, updated, fields, []))
    for user_id, status, updated, role_ids in people:
        uid = str(user_id)
        out.append(_record(source, f"user:{uid}", USER_KIND, updated,
                           {"id": uid, "kind": "human", "active": status == "active"}, _links(role_ids)))
    for agent_id, live, stamp, role_ids in agents:
        aid = str(agent_id)
        out.append(_record(source, f"agent:{aid}", USER_KIND, stamp,
                           {"id": aid, "kind": "agent", "active": bool(live)}, _links(role_ids)))
    return out


def stream(conn: Any, *, source: str = SOURCE_KEY) -> List[Dict[str, Any]]:
    """The whole stream: the records, a complete generation and the state."""
    out = records(conn, source=source)
    seen = {m["external_id"]: m["version"] for m in out}
    out.append({"type": "generation", "source": source,
                "payload": {"id": "g-" + _digest(sorted(seen.items()))[:16], "complete": True,
                            "counts": {"record": len(seen)}}})
    out.append({"type": "state", "source": source, "state": {"seen": seen}})
    return out


def lines(messages: List[Dict[str, Any]]) -> str:
    """JSON Lines as the Jira connector's dump writes them: one message per line, keys sorted, compact."""
    return "".join(json.dumps(m, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for m in messages)


__all__ = ("SOURCE_KEY", "lines", "records", "stream")
