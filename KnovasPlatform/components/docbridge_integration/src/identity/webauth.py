"""Flask glue between the identity package and the search UI.

Kept out of ``app.py`` on purpose: that module is 2'600 lines and adding a
second authentication system inline would make both harder to read than either
is alone. Everything here is request plumbing — the decisions live in
``users.py`` and ``sessions.py``.

Connection strategy
-------------------
One connection per request, opened lazily the first time identity is touched
and closed at teardown. For this product that is the right trade: a 5–50 lawyer
firm produces a few requests a second at peak, a local PostgreSQL connect costs
single-digit milliseconds, and a search request costs hundreds. A pool
(``psycopg_pool``) is the upgrade path if a deployment ever proves otherwise;
it is not worth the dependency today.

Plan: docs/superpowers/plans/2026-08-14-section-b-buildout.md (KC-B1-6)
"""
from __future__ import annotations

import ipaddress
import logging
import os
from typing import Any, Callable, Iterable

from flask import g, jsonify, redirect, request, session, url_for

from identity import db, sessions as sessions_mod, users as users_mod

logger = logging.getLogger(__name__)

SESSION_KEY = "sid"

#: Endpoints served without a signed-in user. Everything else needs one.
PUBLIC_ENDPOINTS = frozenset(
    {
        "static",
        "favicon",
        "login",
        "logout",
        "stats",
        "api_version",
        "health",
    }
)

#: Reachable while the account still owes a password change. Deliberately tiny:
#: a forced rotation that the user can navigate around is not forced.
PASSWORD_CHANGE_ENDPOINTS = frozenset({"account_password", "logout", "static", "favicon"})


class IdentityGate:
    """Per-request identity for the Flask app."""

    def __init__(self, connect: Callable[[], Any] | None = None) -> None:
        self._connect = connect or _default_connect
        #: Endpoints that authenticate each request themselves with a bearer
        #: token (the experiments machine API for CI). The gate stands aside
        #: for them without reading the session cookie: a CI job has none, and
        #: a browser's cookie must never be what authorises such a call.
        self.bearer_endpoints: frozenset[str] = frozenset()

    def allow_bearer_endpoints(self, names: Iterable[str]) -> None:
        """Exempt ``names`` from the session requirement.

        Only for endpoints that refuse every request without a valid bearer
        token of their own; anything else listed here would be public.
        """
        if isinstance(names, str):
            # A bare string would be read as a set of single characters.
            raise TypeError("allow_bearer_endpoints takes an iterable of endpoint names")
        self.bearer_endpoints = self.bearer_endpoints | frozenset(str(n) for n in names)

    # ── per-request connection ─────────────────────────────────────────────

    def connection(self):
        """This request's connection, opened on first use."""
        conn = getattr(g, "_identity_conn", None)
        if conn is None:
            conn = self._connect()
            g._identity_conn = conn
        return conn

    def open_connection(self):
        """A new connection, not bound to the request: the caller closes it (platform settings)."""
        return self._connect()

    def close(self, _exc: BaseException | None = None) -> None:
        conn = getattr(g, "_identity_conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                logger.debug("Identity connection close failed", exc_info=True)
            g._identity_conn = None

    def users(self) -> users_mod.UserRepository:
        return users_mod.UserRepository(self.connection())

    def sessions(self) -> sessions_mod.SessionStore:
        return sessions_mod.SessionStore(self.connection(), self.users())

    # ── the gate ───────────────────────────────────────────────────────────

    def current_session(self):
        """Resolve this request's session, once per request."""
        if "identity_session" in g:
            return g.identity_session
        resolved = self.sessions().resolve(session.get(SESSION_KEY))
        g.identity_session = resolved
        return resolved

    def current_user(self):
        found = self.current_session()
        return None if found is None else found.user

    def authenticate(self, email: str, password: str):
        """The account when its password is right and this visitor may sign in to it, else None. Where the visitor
        comes from is what :meth:`sign_in` records."""
        return self.users().authenticate(email, password, address=client_ip())

    def sign_in(self, user) -> None:
        """Start a session and hand the browser its id.

        ``session.clear()`` first: a fresh cookie for a fresh session is what
        stops a pre-authentication cookie from being reused afterwards.
        """
        opened = self.sessions().open(
            user, ip=client_ip(), user_agent=request.headers.get("User-Agent")
        )
        session.clear()
        session.permanent = True
        session[SESSION_KEY] = str(opened.id)
        g.identity_session = opened

    def sign_out(self) -> None:
        current = session.get(SESSION_KEY)
        if current:
            self.sessions().revoke(current)
        session.clear()
        g.identity_session = None

    def guard(self):
        """``before_request`` handler: require a signed-in user.

        Returns 401 for API paths and a redirect for pages, because a browser
        following a redirect into an XHR is worse than an honest status code.
        """
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        if request.endpoint is not None and request.endpoint in self.bearer_endpoints:
            return None

        current = self.current_session()
        if current is None:
            if request.path.startswith("/api/"):
                return jsonify({"success": False, "error": "Anmeldung erforderlich"}), 401
            return redirect(url_for("login", next=request.full_path or "/"))

        if current.user.must_change_password and request.endpoint not in PASSWORD_CHANGE_ENDPOINTS:
            if request.path.startswith("/api/"):
                return jsonify(
                    {"success": False, "error": "Passwort muss geändert werden"}
                ), 403
            return redirect(url_for("account_password"))

        return None


def _default_connect():
    """Open a connection from the environment.

    ``PLATFORM_DB_DSN`` short-circuits the individual settings. It exists for
    tests, which need to pin a schema, and is documented rather than hidden so
    an operator debugging a connection has one obvious lever.
    """
    import psycopg

    dsn = (os.environ.get("PLATFORM_DB_DSN") or "").strip()
    if dsn:
        return psycopg.connect(dsn, autocommit=True)
    return db.connect()


#: How many reverse proxies in front of the app each append the address they
#: saw to X-Forwarded-For. 1 is the bundled container nginx on its own; 2 when
#: the host nginx of deploy/host-nginx sits in front of it as well; 0 when the
#: app is reached directly and the header must be ignored.
TRUSTED_PROXY_HOPS_ENV = "PLATFORM_TRUSTED_PROXY_HOPS"
DEFAULT_TRUSTED_PROXY_HOPS = 1


def trusted_proxy_hops() -> int:
    """PLATFORM_TRUSTED_PROXY_HOPS, read on each call; a missing or unreadable
    value is the default, a negative one is 0."""
    raw = (os.environ.get(TRUSTED_PROXY_HOPS_ENV) or "").strip()
    if not raw:
        return DEFAULT_TRUSTED_PROXY_HOPS
    try:
        return max(0, int(raw))
    except ValueError:
        logger.warning("%s=%r is not a whole number; using %d.", TRUSTED_PROXY_HOPS_ENV,
                       raw, DEFAULT_TRUSTED_PROXY_HOPS)
        return DEFAULT_TRUSTED_PROXY_HOPS


def _as_ip(value: str | None) -> str | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return None


def client_ip() -> str | None:
    """The caller's address, as the session list and the audit log record it.

    Each trusted proxy *appends* the address it saw to X-Forwarded-For
    (nginx's ``$proxy_add_x_forwarded_for``), so everything to the left of
    the entries they added is whatever the client chose to send. The caller
    is therefore the entry ``trusted_proxy_hops()`` positions from the
    right -- never the first one, which the client controls. The same rule
    as werkzeug's ProxyFix: with fewer entries than trusted hops, or with a
    value that is not an address, the header is ignored and the connection's
    own address is used. None when neither is an IP address (the columns
    are INET).
    """
    hops = trusted_proxy_hops()
    if hops > 0:
        forwarded = ",".join(request.headers.getlist("X-Forwarded-For"))
        entries = [entry.strip() for entry in forwarded.split(",") if entry.strip()]
        if len(entries) >= hops:
            found = _as_ip(entries[-hops])
            if found is not None:
                return found
    return _as_ip(request.remote_addr)
