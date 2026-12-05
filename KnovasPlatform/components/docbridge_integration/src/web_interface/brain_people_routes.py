"""``GET /internal/brain/people-export``: the people export for the Brain's sync run (contract C2, DEC-0094, WS6).

The knowledge base's ``brain-sync`` workflow reads it (secrets ``PLATFORM_BASE_URL``, ``PLATFORM_PEOPLE_EXPORT_TOKEN``)
after ``platform-people-changed`` and plans the mapping ``platform-people`` from it. The body is
``identity.people_export``'s record stream (JSON Lines); it holds ids, kinds, function keys and Core group ids, never a
name or an address.

- **Off while unset:** without the setting ``brain_sync.people_export_token`` (``BRAIN_PEOPLE_EXPORT_TOKEN``, or the
  settings page) the route answers 404, as an unknown address does.
- **One credential:** ``Authorization: Bearer <token>``, compared in constant time (``hmac.compare_digest``). Missing
  or wrong: 401 with ``WWW-Authenticate``, nothing read. No session: the identity gate stands aside for this endpoint
  (``allow_bearer_endpoints``) and the request's session is Flask's null session, so a browser cookie neither
  authorises the call nor is renewed by it.
- **Read-only:** GET (and HEAD) only; it reads in one read-only snapshot and writes nothing, no audit row either.
- **Logs:** the count of records, or the exception's class; never a token, an id or a field.
"""
from __future__ import annotations

import hmac
import logging
from typing import Any, Optional

from flask import Blueprint, Response, abort, request

from identity import people_export

logger = logging.getLogger(__name__)

#: The setting that holds the export's token (platform_settings.REGISTRY; BRAIN_PEOPLE_EXPORT_TOKEN pins it).
SETTING = "brain_sync.people_export_token"
#: The endpoint names the identity gate lets through without a session (each checks its own credential).
ENDPOINTS = ("brain_people.people_export",)
MEDIA_TYPE = "application/x-ndjson"


def _bearer() -> Optional[str]:
    """The token of ``Authorization: Bearer <token>`` (scheme case-insensitive), or None. Nothing else is read."""
    scheme, _, credentials = (request.headers.get("Authorization", "") or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return credentials.strip() or None


def _without_session() -> None:
    """This request's session becomes Flask's null session: the cookie is neither read nor written back."""
    from flask import current_app
    from flask.globals import request_ctx

    null = current_app.session_interface.make_null_session(current_app)
    ctx = request_ctx._get_current_object()
    try:
        ctx.session = null
    except AttributeError:  # Flask 3.1 keeps it behind a read-only property
        ctx._session = null


def create_brain_people_blueprint(gate: Any, *, settings: Any) -> Blueprint:
    """``gate`` gives the request's connection; ``settings`` is the Resolver (or a callable returning it)."""
    bp = Blueprint("brain_people", __name__, url_prefix="/internal/brain")

    def _expected() -> str:
        resolver = settings() if callable(settings) else settings
        try:
            return str(resolver.secret(SETTING) or "").strip()
        except Exception as exc:  # noqa: BLE001 - an unreadable setting is no token: the route stays off
            logger.warning("People export: its token is not readable (%s)", type(exc).__name__)
            return ""

    @bp.route("/people-export", methods=["GET"], endpoint="people_export")
    def people_export_route():
        _without_session()
        expected = _expected()
        if not expected:
            abort(404)
        given = _bearer()
        if given is None or not hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8")):
            response = Response("Unauthorized\n", status=401, mimetype="text/plain")
            response.headers["WWW-Authenticate"] = 'Bearer realm="brain-people"'
            response.headers["Cache-Control"] = "no-store"
            return response
        try:
            messages = people_export.stream(gate.connection())
        except Exception as exc:  # noqa: BLE001 - never a traceback: a database error quotes rows
            logger.error("People export failed (%s)", type(exc).__name__)
            return Response("Service Unavailable\n", status=503, mimetype="text/plain")
        count = sum(1 for m in messages if m.get("type") == "record")
        logger.info("People export: %d records", count)
        response = Response(people_export.lines(messages), status=200, mimetype=MEDIA_TYPE)
        response.headers["Cache-Control"] = "no-store"
        return response

    return bp


__all__ = ("ENDPOINTS", "SETTING", "create_brain_people_blueprint")
