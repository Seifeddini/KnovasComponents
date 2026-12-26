"""Signed components: a company's own code that shows itself in «Datenflüsse» (BB-01).

Behind ``BUILDER_SIGNED_COMPONENTS`` (off by default). The way of one component:

1. A person (Builder) or their agent (MCP server) names it. It gets a public identifier, ``knv_sig_...``, and a
   one-time token (24 h).
2. The SDK makes an Ed25519 key pair where the component runs and registers the public half with the token. The
   private half never leaves that machine; the token is used up.
3. Each call the SDK wraps is reported, signed. The first one puts the component into the flow graph.

Contract, under /api/connectors/v1:

  POST /signed/components   Authorization: Bearer <MCP key>   {name, purpose, layer?, flow?}
       -> 201 {id, name, signature, token, expires_at}
  POST /signed/register     signed with the new key           {token, public_key}
  POST /signed/calls        signed with the registered key    {source?, target?, bytes, duration_ms, ok}

A signed request carries X-Knovas-Component (the knv_sig_...), X-Knovas-Timestamp (whole seconds since 1970),
X-Knovas-Nonce and X-Knovas-Signature: Ed25519, base64url without padding, over the UTF-8 of

  knovas-component-v1 LF component LF method LF path LF timestamp LF nonce LF sha256-hex(body)

``path`` is the path below the Platform's address, whatever prefix a proxy adds. A report is refused when its time is
more than MAX_SKEW_SECONDS away or its nonce was used before.

What this proves and what not: that the report comes from the holder of the component's key, once and unchanged.
``source``, ``target``, ``bytes`` and ``duration_ms`` are the component's own statement; the Platform does not see the
data itself. Reports hold short keys and counts, never content or document names (GI-DATA-02/04).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import re
import secrets
from typing import Any, Mapping, Optional

from builder import components as C
from builder.protocol import ProtocolError

VERSION_LINE = "knovas-component-v1"
BASE_PATH = "/api/connectors/v1"
REGISTER_PATH = BASE_PATH + "/signed/register"
CALLS_PATH = BASE_PATH + "/signed/calls"
TOKEN_HOURS = 24
MCP_KEY_DAYS = 90
MAX_SKEW_SECONDS = 300
MAX_BODY = 16 * 1024
#: Peers one component may name: a component that puts changing values there would grow without end.
MAX_PEERS = 50
MAX_BYTES = 10 ** 12
MAX_DURATION_MS = 24 * 3600 * 1000
#: «live» while a call came in within this time.
LIVE_MINUTES = 15
#: The name of a component or of what it talks to: a short key, so no path, sentence or file name with spaces.
KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,60}")
SIGNATURE_ID = re.compile(r"knv_sig_[0-9A-F]{4}(-[0-9A-F]{4}){3}")
_NONCE = re.compile(r"[A-Za-z0-9_-]{16,64}")
_TIMESTAMP = re.compile(r"[0-9]{10}")
#: A part people see, or one that runs behind. And whether it feeds Knovas or reads from it, until its traffic shows.
LAYERS = ("frontend", "backend")
FLOWS = ("in", "out")
STATES = {"pending": "wartet auf ihren Schlüssel", "registered": "registriert, noch kein Traffic", "live": "live",
          "quiet": "zurzeit kein Traffic", "revoked": "widerrufen"}


def enabled(environ: Mapping[str, str] = os.environ) -> bool:
    return str(environ.get("BUILDER_SIGNED_COMPONENTS") or "").strip().lower() in ("1", "true", "yes", "on")


# ------------------------------------------------------------------ the signature

def _unb64(text: Any, length: int) -> Optional[bytes]:
    """Bytes of unpadded base64url in its one spelling and of exactly ``length``; else None."""
    if not isinstance(text, str):
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        return None
    if len(raw) != length or base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != text:
        return None
    return raw


def signing_input(component: str, method: str, path: str, timestamp: str, nonce: str, body: bytes) -> bytes:
    return "\n".join((VERSION_LINE, component, method, path, timestamp, nonce,
                      hashlib.sha256(body).hexdigest())).encode("utf-8")


def _signed(public_key: Optional[str], headers: Mapping[str, str], path: str, body: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = _unb64(public_key, 32)
    signature = _unb64(headers.get("X-Knovas-Signature"), 64)
    if key is None or signature is None:
        return False
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(signature, signing_input(
            headers.get("X-Knovas-Component", ""), "POST", path, headers.get("X-Knovas-Timestamp", ""),
            headers.get("X-Knovas-Nonce", ""), body))
    except (InvalidSignature, ValueError):
        return False
    return True


def _refuse_signature() -> ProtocolError:
    # One answer for an unknown, pending or revoked component and a wrong signature: it tells a stranger nothing.
    return ProtocolError(401, "bad_signature", "unknown component or a signature that does not verify")


def _envelope(headers: Mapping[str, str], body: bytes, now: dt.datetime) -> tuple[str, str]:
    """(component identifier, nonce) of a signed request whose form and time are right."""
    if len(body) > MAX_BODY:
        raise ProtocolError(413, "too_large", "body too large")
    component = headers.get("X-Knovas-Component", "")
    nonce = headers.get("X-Knovas-Nonce", "")
    timestamp = headers.get("X-Knovas-Timestamp", "")
    if not SIGNATURE_ID.fullmatch(component) or not _NONCE.fullmatch(nonce) or not _TIMESTAMP.fullmatch(timestamp):
        raise ProtocolError(401, "not_signed", "X-Knovas-Component, -Timestamp, -Nonce and -Signature are needed")
    if abs(now.timestamp() - int(timestamp)) > MAX_SKEW_SECONDS:
        raise ProtocolError(401, "clock", "the request's time is too far from the Platform's: check the clock")
    return component, nonce


def _object(body: bytes) -> dict:
    try:
        found = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise ProtocolError(400, "not_json", "a JSON object")
    return found


# ------------------------------------------------------------------ a person's side

def new_signature_id() -> str:
    raw = secrets.token_hex(8).upper()
    return "knv_sig_" + "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def create(store: Any, tenant: str, *, name: Any, purpose: Any, channel: str, actor_id: Any, now: dt.datetime,
           layer: Any = None, flow: Any = None) -> dict:
    """A component waiting for its key, and its one-time token (shown once)."""
    name, purpose = str(name or "").strip(), str(purpose or "").strip()
    if not KEY.fullmatch(name):
        raise ProtocolError(400, "name", "Name: 1 bis 61 Zeichen, Kleinbuchstaben, Ziffern, Punkt, Binde- und "
                                         "Unterstrich, zum Beispiel bexio-invoice-sync.")
    if len(purpose) > 500:
        raise ProtocolError(400, "purpose", "Beschreibung: höchstens 500 Zeichen.")
    layer, flow = layer or "backend", flow or "in"
    if layer not in LAYERS:
        raise ProtocolError(400, "layer", "Art: frontend oder backend.")
    if flow not in FLOWS:
        raise ProtocolError(400, "flow", "Richtung: in oder out.")
    token, digest = C.new_token("kcs")
    expires = (now + dt.timedelta(hours=TOKEN_HOURS)).isoformat()
    signature = new_signature_id()
    made = store.create(tenant, signature=signature, name=name, purpose=purpose, channel=channel, layer=layer,
                        flow=flow, actor_id=actor_id, token_hash=digest, token_expires_at=expires)
    if made is None:
        raise ProtocolError(409, "name_taken", f"Eine signierte Komponente «{name}» gibt es schon.")
    return {"id": made, "name": name, "signature": signature, "token": token, "expires_at": expires}


def renew(store: Any, tenant: str, component_id: str, now: dt.datetime) -> dict:
    """A new one-time token. The key registered before stops working at once: the component registers a new one."""
    found = store.get(tenant, component_id)
    if found is None or found["state"] == "revoked":
        raise ProtocolError(404, "unknown", "Diese Komponente gibt es nicht.")
    token, digest = C.new_token("kcs")
    expires = (now + dt.timedelta(hours=TOKEN_HOURS)).isoformat()
    if not store.renew(tenant, component_id, token_hash=digest, token_expires_at=expires):
        raise ProtocolError(404, "unknown", "Diese Komponente gibt es nicht.")
    return {"id": component_id, "name": found["name"], "signature": found["signature"], "token": token,
            "expires_at": expires}


def issue_mcp_key(store: Any, tenant: str, user_id: Any, now: dt.datetime) -> dict:
    """The person's key for the MCP server (shown once). An earlier one of theirs stops working."""
    key, digest = C.new_token("kcm")
    expires = (now + dt.timedelta(days=MCP_KEY_DAYS)).isoformat()
    store.replace_mcp_key(tenant, user_id, key_hash=digest, expires_at=expires)
    return {"key": key, "expires_at": expires}


# ------------------------------------------------------------------ the component's side

def register(store: Any, tenant: str, headers: Mapping[str, str], body: bytes, now: dt.datetime) -> dict:
    """Take the component's public key, once, against its token. The request is signed with that key, which proves the
    component holds the private half. The same key again answers the same (an answer that got lost)."""
    component, _ = _envelope(headers, body, now)
    said = _object(body)
    public_key = said.get("public_key")
    if not _signed(public_key, headers, REGISTER_PATH, body):
        raise _refuse_signature()
    found = store.by_signature(tenant, component)
    if found is None:
        raise ProtocolError(401, "bad_token", "unknown or used token")
    if found["state"] == "active" and found["public_key"] == public_key:
        return {"name": found["name"], "signature": component}
    if found["state"] != "pending" or not C.token_matches(str(said.get("token") or ""), found.get("token_hash")):
        raise ProtocolError(401, "bad_token", "unknown or used token")
    expires = C._moment(found.get("token_expires_at"))
    if expires is None or expires < now:
        raise ProtocolError(401, "token_expired", "the token has expired; ask for a new one")
    if not store.activate(found["id"], token_hash=found["token_hash"], public_key=public_key, at=now.isoformat()):
        raise ProtocolError(401, "bad_token", "unknown or used token")
    return {"name": found["name"], "signature": component}


def _number(value: Any, name: str, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
        raise ProtocolError(400, "bad_field", f"{name}: a whole number from 0 to {maximum}")
    return value


def _peer(value: Any, name: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ProtocolError(400, "bad_field", f"{name}: a short key such as ingest-worker")
    return value


def record_call(store: Any, tenant: str, headers: Mapping[str, str], body: bytes, now: dt.datetime) -> None:
    component, nonce = _envelope(headers, body, now)
    found = store.by_signature(tenant, component)
    if found is None or found["state"] != "active" or not _signed(found["public_key"], headers, CALLS_PATH, body):
        raise _refuse_signature()
    said = _object(body)
    source, target = _peer(said.get("source"), "source"), _peer(said.get("target"), "target")
    if source is None and target is None:
        raise ProtocolError(400, "bad_field", "source or target is needed")
    if not isinstance(said.get("ok"), bool):
        raise ProtocolError(400, "bad_field", "ok: true or false")
    outcome = store.add_call(found["id"], nonce=nonce, at=now.isoformat(), source=source, target=target,
                             size=_number(said.get("bytes"), "bytes", MAX_BYTES),
                             duration_ms=_number(said.get("duration_ms"), "duration_ms", MAX_DURATION_MS),
                             ok=said["ok"], max_peers=MAX_PEERS)
    if outcome == "repeat":
        raise ProtocolError(409, "repeated", "this report was already taken")
    if outcome == "peers":
        raise ProtocolError(409, "too_many_peers", f"at most {MAX_PEERS} different sources and targets")
    if outcome != "ok":
        raise _refuse_signature()


# ------------------------------------------------------------------ what «Datenflüsse» shows

def state_of(component: Mapping[str, Any], now: dt.datetime) -> str:
    if component["state"] != "active":
        return component["state"]
    seen = C._moment(component.get("last_seen_at"))
    if seen is None:
        return "registered"
    return "live" if now - seen <= dt.timedelta(minutes=LIVE_MINUTES) else "quiet"


def overview(store: Any, tenant: str, now: dt.datetime) -> list[dict]:
    shown = ("id", "name", "signature", "purpose", "channel", "layer", "flow", "created_at", "registered_at",
             "first_seen_at", "last_seen_at", "requests", "errors", "bytes", "hops", "calls")
    out = []
    for c in store.list(tenant):
        state = state_of(c, now)
        out.append({**{k: c.get(k) for k in shown}, "state": state, "state_label": STATES[state]})
    return out
