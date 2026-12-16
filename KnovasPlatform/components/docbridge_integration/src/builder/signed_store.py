"""The signed components in PostgreSQL (migration 0031; the rules are in builder.signed). ``conn`` is the request's
connection, in autocommit: what must hold together runs in its own transaction here."""
from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, Optional

_COLUMNS = ("id", "name", "signature", "purpose", "channel", "layer", "flow", "state", "token_hash",
            "token_expires_at", "public_key", "created_at", "registered_at", "first_seen_at", "last_seen_at", "requests", "errors", "bytes")
_SELECT = f"SELECT {', '.join(_COLUMNS)} FROM builder_signed_component"
#: How long single calls are kept: well beyond the time a signed report is valid, so a nonce never counts twice.
KEEP_CALLS = dt.timedelta(days=1)
LATEST_CALLS = 20


def _plain(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.isoformat()
    return str(value) if isinstance(value, uuid.UUID) else value


def _row(row) -> dict:
    return {name: _plain(value) for name, value in zip(_COLUMNS, row)}


def _is_id(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


class _TooManyPeers(Exception):
    pass


class SignedComponentStore:
    def __init__(self, conn: Any):
        self.conn = conn

    def create(self, tenant: str, *, signature: str, name: str, purpose: str, channel: str, layer: str,
               flow: str, actor_id: Any, token_hash: str, token_expires_at: str) -> Optional[str]:
        row = self.conn.execute(
            """INSERT INTO builder_signed_component (tenant, signature, name, purpose, channel, layer, flow, created_by,
                                                     token_hash, token_expires_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant, name) DO NOTHING RETURNING id""",
            (tenant, signature, name, purpose, channel, layer, flow, actor_id, token_hash, token_expires_at)).fetchone()
        return str(row[0]) if row else None

    def get(self, tenant: str, component_id: str) -> Optional[dict]:
        if not _is_id(component_id):
            return None
        row = self.conn.execute(_SELECT + " WHERE tenant = %s AND id = %s", (tenant, component_id)).fetchone()
        return _row(row) if row else None

    def by_signature(self, tenant: str, signature: str) -> Optional[dict]:
        row = self.conn.execute(_SELECT + " WHERE tenant = %s AND signature = %s", (tenant, signature)).fetchone()
        return _row(row) if row else None

    def renew(self, tenant: str, component_id: str, *, token_hash: str, token_expires_at: str) -> bool:
        done = self.conn.execute(
            """UPDATE builder_signed_component SET state = 'pending', public_key = NULL, registered_at = NULL,
                      token_hash = %s, token_expires_at = %s WHERE tenant = %s AND id = %s AND state <> 'revoked'""",
            (token_hash, token_expires_at, tenant, component_id))
        return done.rowcount > 0

    def activate(self, component_id: str, *, token_hash: str, public_key: str, at: str) -> bool:
        """The key, only while the token it came with still waits: of two at once, one gets it."""
        done = self.conn.execute(
            """UPDATE builder_signed_component SET state = 'active', public_key = %s, registered_at = %s,
                      token_hash = NULL, token_expires_at = NULL
                WHERE id = %s AND state = 'pending' AND token_hash = %s""", (public_key, at, component_id, token_hash))
        return done.rowcount > 0

    def revoke(self, tenant: str, component_id: str, at: str) -> bool:
        if not _is_id(component_id):
            return False
        done = self.conn.execute(
            """UPDATE builder_signed_component SET state = 'revoked', public_key = NULL, token_hash = NULL,
                      token_expires_at = NULL, revoked_at = %s WHERE tenant = %s AND id = %s AND state <> 'revoked'""",
            (at, tenant, component_id))
        return done.rowcount > 0

    def delete(self, tenant: str, component_id: str) -> bool:
        """One that has no key: pending or revoked. Its hops and calls go with it."""
        if not _is_id(component_id):
            return False
        done = self.conn.execute(
            "DELETE FROM builder_signed_component WHERE tenant = %s AND id = %s AND state IN ('pending', 'revoked')",
            (tenant, component_id))
        return done.rowcount > 0

    def add_call(self, component_id: str, *, nonce: str, at: str, source: Optional[str], target: Optional[str],
                 size: int, duration_ms: int, ok: bool, max_peers: int) -> str:
        """«ok», «gone» (no longer active), «repeat» (its nonce was used) or «peers» (too many); only ok counts."""
        hops = [(d, p) for d, p in (("in", source), ("out", target)) if p is not None]
        try:
            with self.conn.transaction():
                # First the component's row: it also makes reports of one component wait for each other.
                row = self.conn.execute(
                    """UPDATE builder_signed_component
                          SET first_seen_at = COALESCE(first_seen_at, %s), last_seen_at = %s, requests = requests + 1,
                              errors = errors + %s, bytes = bytes + %s
                        WHERE id = %s AND state = 'active' RETURNING id""",
                    (at, at, 0 if ok else 1, size, component_id)).fetchone()
                if row is None:
                    return "gone"
                new = self.conn.execute(
                    """INSERT INTO builder_signed_call (component, nonce, at, source, target, bytes, duration_ms, ok)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING nonce""",
                    (component_id, nonce, at, source, target, size, duration_ms, ok)).fetchone()
                if new is None:
                    raise LookupError
                for direction, peer in hops:
                    self.conn.execute(
                        """INSERT INTO builder_signed_hop AS h (component, direction, peer, requests, bytes,
                                                                first_seen_at, last_seen_at)
                           VALUES (%s, %s, %s, 1, %s, %s, %s)
                           ON CONFLICT (component, direction, peer) DO UPDATE
                              SET requests = h.requests + 1, bytes = h.bytes + EXCLUDED.bytes,
                                  last_seen_at = EXCLUDED.last_seen_at""",
                        (component_id, direction, peer, size, at, at))
                count = self.conn.execute("SELECT count(*) FROM builder_signed_hop WHERE component = %s",
                                          (component_id,)).fetchone()[0]
                if count > max_peers:
                    raise _TooManyPeers
                self.conn.execute("DELETE FROM builder_signed_call WHERE component = %s AND at < %s",
                                  (component_id, dt.datetime.fromisoformat(at) - KEEP_CALLS))
        except LookupError:
            return "repeat"
        except _TooManyPeers:
            return "peers"
        return "ok"

    def list(self, tenant: str) -> list[dict]:
        rows = [_row(r) for r in self.conn.execute(_SELECT + " WHERE tenant = %s ORDER BY name", (tenant,)).fetchall()]
        by_id = {r["id"]: {**r, "hops": [], "calls": []} for r in rows}
        for r in self.conn.execute(
                """SELECT h.component, h.direction, h.peer, h.requests, h.bytes, h.last_seen_at
                     FROM builder_signed_hop h JOIN builder_signed_component c ON c.id = h.component
                    WHERE c.tenant = %s ORDER BY h.direction, h.peer""", (tenant,)).fetchall():
            by_id[str(r[0])]["hops"].append({"direction": r[1], "peer": r[2], "requests": r[3], "bytes": r[4],
                                             "last_seen_at": _plain(r[5])})
        for r in self.conn.execute(
                """SELECT c.id, k.at, k.source, k.target, k.bytes, k.duration_ms, k.ok
                     FROM builder_signed_component c
                    CROSS JOIN LATERAL (SELECT * FROM builder_signed_call WHERE component = c.id
                                         ORDER BY at DESC LIMIT %s) k
                    WHERE c.tenant = %s ORDER BY k.at DESC""", (LATEST_CALLS, tenant)).fetchall():
            by_id[str(r[0])]["calls"].append({"at": _plain(r[1]), "source": r[2], "target": r[3], "bytes": r[4],
                                              "duration_ms": r[5], "ok": r[6]})
        return list(by_id.values())

    # ------------------------------------------------------------------ the MCP key of a person

    def replace_mcp_key(self, tenant: str, user_id: Any, *, key_hash: str, expires_at: str) -> None:
        with self.conn.transaction():
            self.revoke_mcp_key(tenant, user_id)
            self.conn.execute("INSERT INTO builder_signed_mcp_key (tenant, user_id, key_hash, expires_at) "
                              "VALUES (%s, %s, %s, %s)", (tenant, user_id, key_hash, expires_at))

    def revoke_mcp_key(self, tenant: str, user_id: Any) -> bool:
        done = self.conn.execute("UPDATE builder_signed_mcp_key SET revoked_at = now() "
                                 "WHERE tenant = %s AND user_id = %s AND revoked_at IS NULL", (tenant, user_id))
        return done.rowcount > 0

    def mcp_key_owner(self, tenant: str, key_hash: str) -> Optional[str]:
        row = self.conn.execute("SELECT user_id FROM builder_signed_mcp_key WHERE tenant = %s AND key_hash = %s "
                                "AND revoked_at IS NULL AND expires_at > now()", (tenant, key_hash)).fetchone()
        return str(row[0]) if row else None
