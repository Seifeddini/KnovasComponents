"""``GET /api/platform-people/v1/stream``: the Platform's people and roles for the Brain's sync (DEC-0094 WS6).

A machine endpoint, read-only, for one caller: the Brain's sync (KnowledgeBase ``scripts/client_zero/platform_people.py``
in the ``brain-sync`` workflow). It answers the record stream of ``identity.people_export`` as JSON Lines.

    Off unless configured. Without ``PLATFORM_PEOPLE_EXPORT_TOKEN`` the route answers 404, as if it did not exist; the
    variable is read on every request.
    One token, checked in constant time. ``Authorization: Bearer <token>`` is the only credential: the session cookie
    is never read or written (the identity gate stands aside for this endpoint, ``allow_bearer_endpoints``, and the
    request runs with Flask's null session), so a browser's sign-in can never be what opens it. A missing or wrong
    token is 401. Both tokens are hashed before the comparison, so their lengths are not compared either.
    ``?source=<key>`` names the workspace source key the messages carry (default ``platform-people``); any other shape
    is 400.
    Logs: counts and the outcome, never the token, a person or a role.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Optional

from flask import Blueprint, Response, jsonify, request

from identity import people_export

logger = logging.getLogger(__name__)

TOKEN_ENV = "PLATFORM_PEOPLE_EXPORT_TOKEN"
ENDPOINT = "people_export.stream"
PATH = "/api/platform-people/v1/stream"


def _expected_token() -> str:
    return str(os.environ.get(TOKEN_ENV) or "").strip()


def _bearer() -> Optional[str]:
    scheme, _, credentials = str(request.headers.get("Authorization", "") or "").strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return credentials.strip() or None


def token_matches(given: Optional[str], expected: str) -> bool:
    """Constant time: both sides hashed, then ``hmac.compare_digest``. No expected token: nothing matches."""
    if not expected or not given:
        return False
    return hmac.compare_digest(hashlib.sha256(given.encode("utf-8")).digest(),
                               hashlib.sha256(expected.encode("utf-8")).digest())


def _without_session() -> None:
    """Flask's null session for this request: the cookie is neither read nor sent back (as the experiments API)."""
    from flask import current_app
    from flask.globals import request_ctx

    request_ctx.session = current_app.session_interface.make_null_session(current_app)


def create_people_export_blueprint(gate) -> Blueprint:
    bp = Blueprint("people_export", __name__)

    @bp.route(PATH, methods=["GET"])
    def stream():
        _without_session()
        expected = _expected_token()
        if not expected:
            return jsonify({"success": False, "error": "Nicht gefunden."}), 404
        if not token_matches(_bearer(), expected):
            logger.info("Platform people export refused: no valid token")
            response = jsonify({"success": False, "error": "Token fehlt oder ist ungültig."})
            response.headers["WWW-Authenticate"] = 'Bearer realm="platform-people"'
            response.headers["Cache-Control"] = "no-store"
            return response, 401
        source = str(request.args.get("source", people_export.DEFAULT_SOURCE) or "")
        if not people_export.SOURCE_KEY.match(source):
            return jsonify({"success": False, "error": "Ungültiger Quellschlüssel."}), 400
        messages = people_export.read_stream(gate.connection(), source)
        logger.info("Platform people export served: %d records", len(messages) - 2)
        return Response(people_export.as_json_lines(messages), mimetype="application/x-ndjson",
                        headers={"Cache-Control": "no-store"})

    return bp


def install_people_export(app, gate) -> None:
    """Register the route and let it past the session gate (it checks its own token, or answers 404)."""
    app.register_blueprint(create_people_export_blueprint(gate))
    gate.allow_bearer_endpoints([ENDPOINT])
