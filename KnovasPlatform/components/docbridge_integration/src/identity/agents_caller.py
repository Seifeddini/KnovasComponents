"""Tokens the Platform signs for the Agents service and for the Core's reads in a thread (SS-1243 S4, S13; DEC-0099).

Three token types, all signed with the Platform's broker key (the key Knovas registered for this tenant,
``identity.broker_key``), all ``alg EdDSA`` through ``AssertionSigner._sign``:

``knovas-agents-caller+jws`` (S4)
    One request of a signed-in person to the Agents service (``/agents/v1/*`` on the secured-gateway). Payload
    ``sub`` (account id), ``tid``, ``prs`` (the person's ``PERS-`` key in the Brain), ``aud "agents"``, ``iat``,
    ``exp`` (120 s, at most 300 s), ``jti``. A command (POST, PUT, DELETE) burns its ``jti`` at the Agents service,
    so each command gets a fresh token. A Core principal token is refused there (other ``typ``), and this token is
    refused by the Core (other ``typ``, other audience).

``knovas-agents-service+jws`` (S14)
    The grant job's own calls (``GET /v1/grants/due``, ``PUT /v1/threads/{id}/grant``): no person, ``scope
    "grants"``.

``knovas-delegation+jws`` (S13, the thread grant)
    The Core reads of one thread in the person's name: ``sub``, ``tid``, ``prs``, ``grp``/``rol`` exactly as a
    principal token, ``thr`` (the thread), ``act: {"agent": ...}``, ``aud "core"``, life at most 900 s. The Agents
    service's broker sends it with each Core read of that thread; the Core accepts it while
    ``PRINCIPAL_DELEGATION_ENABLED`` is on. ``act.agent`` is the thread's own agent (``agent_of`` its kind): the
    Agents service stores a grant and the Core honours it only for that agent.

Knovas learns who works at the firm through ``prs`` (Siran, 7 Dec 2026: "Knovas may learn that"): the Brain's
Person key, found by the account's e-mail (``agents_view.people``). Nothing else about the person is sent.
"""
from __future__ import annotations

import secrets
import time
import uuid
from typing import Iterable, Optional

from identity.assertion import AssertionSigner

CALLER_TYPE = "knovas-agents-caller+jws"
SERVICE_TYPE = "knovas-agents-service+jws"
GRANT_TYPE = "knovas-delegation+jws"
AUDIENCE = "agents"
GRANT_AUDIENCE = "core"

CALLER_LIFETIME_SECONDS = 120
MAX_CALLER_LIFETIME_SECONDS = 300
GRANT_LIFETIME_SECONDS = 900
#: The agents a thread runs as (E7, steering/agents.yaml; SS-1239 §0 R6): the orchestrator chat (kind "orch") as
#: ORCHESTRATOR_AGENT, every other thread as THREAD_AGENT. A grant must name the thread's own one, or the Agents
#: service refuses to store it and the Core refuses the read.
THREAD_AGENT = "AGENT-knovas-thread-runtime"
ORCHESTRATOR_AGENT = "AGENT-knovas-orchestrator"
AGENTS = frozenset({THREAD_AGENT, ORCHESTRATOR_AGENT})
SERVICE_SUBJECT = "platform-grant-job"


def agent_of(kind) -> str:
    """The agent a thread of ``kind`` runs as, as the Agents service assigns it (store.py, ``kind == "orch"``)."""
    return ORCHESTRATOR_AGENT if kind == "orch" else THREAD_AGENT


def _tenant(value: str) -> str:
    return str(uuid.UUID(str(value)))


def _person(value: str) -> str:
    if not isinstance(value, str) or not value.startswith("PERS-") or len(value) > 120:
        raise ValueError("a person is named by its PERS- key")
    return value


class AgentsTokens:
    """Signs the three token types for one tenant."""

    def __init__(self, signer: AssertionSigner, *, tenant: str, clock=time.time) -> None:
        self._signer = signer
        self._tenant = _tenant(tenant)
        self._clock = clock

    def _times(self, lifetime: int) -> dict:
        now = int(self._clock())
        return {"iat": now, "exp": now + int(lifetime), "jti": secrets.token_urlsafe(16)}

    def caller(self, *, subject: str, person: str, lifetime_seconds: int = CALLER_LIFETIME_SECONDS,
               admin: bool = False) -> str:
        """``admin`` (SS-1242 E11, Siran 10 Dec 2026: only the Platform's administrators register models and pick
        model and effort) adds ``"adm": true``; the Agents service's admin routes refuse a token without it."""
        if lifetime_seconds > MAX_CALLER_LIFETIME_SECONDS:
            raise ValueError(f"a caller token lives at most {MAX_CALLER_LIFETIME_SECONDS}s")
        if not subject:
            raise ValueError("a caller token names its account")
        claims = {"sub": str(subject), "tid": self._tenant, "prs": _person(person), "aud": AUDIENCE,
                  **self._times(lifetime_seconds)}
        if admin:
            claims["adm"] = True
        return self._signer._sign(CALLER_TYPE, claims)

    def service(self, *, lifetime_seconds: int = CALLER_LIFETIME_SECONDS) -> str:
        if lifetime_seconds > MAX_CALLER_LIFETIME_SECONDS:
            raise ValueError(f"a service token lives at most {MAX_CALLER_LIFETIME_SECONDS}s")
        return self._signer._sign(SERVICE_TYPE, {"sub": SERVICE_SUBJECT, "tid": self._tenant, "aud": AUDIENCE,
                                                 "scope": "grants", **self._times(lifetime_seconds)})

    def grant(self, *, subject: str, person: str, thread_id: str, groups: Iterable[str], roles: Iterable[str] = (),
              agent: str = THREAD_AGENT, lifetime_seconds: int = GRANT_LIFETIME_SECONDS) -> str:
        if lifetime_seconds > GRANT_LIFETIME_SECONDS:
            raise ValueError(f"a thread grant lives at most {GRANT_LIFETIME_SECONDS}s")
        if not subject:
            raise ValueError("a grant names its account")
        if agent not in AGENTS:
            raise ValueError("a grant names one of the thread agents")
        return self._signer._sign(GRANT_TYPE, {
            "sub": str(subject), "tid": self._tenant, "prs": _person(person), "aud": GRANT_AUDIENCE,
            "thr": str(uuid.UUID(str(thread_id))), "act": {"agent": agent},
            "grp": sorted({g for g in groups if g}), "rol": sorted({r for r in roles if r}),
            **self._times(lifetime_seconds)})


def expires_at(token: str) -> Optional[int]:
    """``exp`` of a token this module signed (for tests and the job's log); None when unreadable."""
    import base64
    import json

    try:
        payload = token.split(".")[1]
        return int(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
    except Exception:  # noqa: BLE001
        return None
