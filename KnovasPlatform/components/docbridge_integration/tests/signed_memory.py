"""``builder.signed_store.SignedComponentStore`` in memory; test_signed_components.py holds both to the same behaviour."""
import copy
import datetime as dt
import uuid


class MemorySignedStore:
    def __init__(self):
        self.rows, self.keys = [], []

    def _find(self, tenant, **by):
        return next((r for r in self.rows if r["tenant"] == tenant and all(r[k] == v for k, v in by.items())), None)

    def create(self, tenant, *, signature, name, purpose, channel, layer, flow, actor_id, token_hash,
               token_expires_at):
        if self._find(tenant, name=name):
            return None
        self.rows.append({"id": str(uuid.uuid4()), "tenant": tenant, "signature": signature, "name": name,
                          "purpose": purpose, "channel": channel, "layer": layer, "flow": flow,
                          "state": "pending", "token_hash": token_hash,
                          "token_expires_at": token_expires_at, "public_key": None, "registered_at": None,
                          "created_at": dt.datetime.now(dt.timezone.utc).isoformat(), "first_seen_at": None,
                          "last_seen_at": None, "requests": 0, "errors": 0, "bytes": 0, "hops": [], "calls": [],
                          "nonces": set()})
        return self.rows[-1]["id"]

    def get(self, tenant, component_id):
        return copy.deepcopy(self._find(tenant, id=component_id))

    def by_signature(self, tenant, signature):
        return copy.deepcopy(self._find(tenant, signature=signature))

    def renew(self, tenant, component_id, *, token_hash, token_expires_at):
        row = self._find(tenant, id=component_id)
        if row is None or row["state"] == "revoked":
            return False
        row.update(state="pending", public_key=None, registered_at=None, token_hash=token_hash,
                   token_expires_at=token_expires_at)
        return True

    def activate(self, component_id, *, token_hash, public_key, at):
        row = next(r for r in self.rows if r["id"] == component_id)
        if row["state"] != "pending" or row["token_hash"] != token_hash:
            return False
        row.update(state="active", public_key=public_key, registered_at=at, token_hash=None, token_expires_at=None)
        return True

    def revoke(self, tenant, component_id, at):
        row = self._find(tenant, id=component_id)
        if row is None or row["state"] == "revoked":
            return False
        row.update(state="revoked", public_key=None, token_hash=None, token_expires_at=None)
        return True

    def delete(self, tenant, component_id):
        row = self._find(tenant, id=component_id)
        if row is None or row["state"] == "active":
            return False
        self.rows.remove(row)
        return True

    def add_call(self, component_id, *, nonce, at, source, target, size, duration_ms, ok, max_peers):
        row = next(r for r in self.rows if r["id"] == component_id)
        if row["state"] != "active":
            return "gone"
        if nonce in row["nonces"]:
            return "repeat"
        hops = copy.deepcopy(row["hops"])
        for direction, peer in (("in", source), ("out", target)):
            if peer is None:
                continue
            hop = next((h for h in hops if (h["direction"], h["peer"]) == (direction, peer)), None)
            if hop is None:
                hop = {"direction": direction, "peer": peer, "requests": 0, "bytes": 0}
                hops.append(hop)
            hop.update(requests=hop["requests"] + 1, bytes=hop["bytes"] + size, last_seen_at=at)
        if len(hops) > max_peers:
            return "peers"
        row["nonces"].add(nonce)
        row["hops"] = sorted(hops, key=lambda h: (h["direction"], h["peer"]))
        row.update(first_seen_at=row["first_seen_at"] or at, last_seen_at=at, requests=row["requests"] + 1,
                   errors=row["errors"] + (not ok), bytes=row["bytes"] + size)
        row["calls"] = [{"at": at, "source": source, "target": target, "bytes": size, "duration_ms": duration_ms,
                         "ok": ok}, *row["calls"]][:20]
        return "ok"

    def list(self, tenant):
        return [copy.deepcopy(r) for r in sorted(self.rows, key=lambda r: r["name"]) if r["tenant"] == tenant]

    def replace_mcp_key(self, tenant, user_id, *, key_hash, expires_at):
        self.revoke_mcp_key(tenant, user_id)
        self.keys.append({"tenant": tenant, "user": str(user_id), "hash": key_hash, "expires_at": expires_at})

    def revoke_mcp_key(self, tenant, user_id):
        before = len(self.keys)
        self.keys = [k for k in self.keys if (k["tenant"], k["user"]) != (tenant, str(user_id))]
        return len(self.keys) < before

    def mcp_key_owner(self, tenant, key_hash):
        now = dt.datetime.now(dt.timezone.utc)
        return next((k["user"] for k in self.keys if (k["tenant"], k["hash"]) == (tenant, key_hash)
                     and dt.datetime.fromisoformat(k["expires_at"]) > now), None)
