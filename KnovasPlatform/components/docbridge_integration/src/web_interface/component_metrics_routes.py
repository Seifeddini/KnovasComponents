"""``GET /metrics/components``: the signed components (BB-01) for the customer's Prometheus (SS-1718).

A machine endpoint, read-only, for one caller: Prometheus at the customer's site.

    Off unless configured. Without ``PLATFORM_METRICS_TOKEN`` the route answers 404; the variable is read on every
    request. ``Authorization: Bearer <token>`` is the only credential (Prometheus ``authorization`` in the scrape
    job), checked in constant time; the session cookie is never read or written. A missing or wrong token is 401.
    Labels are component names and peers (short keys), never a document name or a person. Logs: the outcome only.
"""
from __future__ import annotations

import datetime as dt
import logging
import os

from flask import Blueprint, Response, jsonify

from builder import signed, signed_metrics
from web_interface.people_export_routes import _bearer, _without_session, token_matches

logger = logging.getLogger(__name__)

TOKEN_ENV = "PLATFORM_METRICS_TOKEN"
ENDPOINT = "component_metrics.components"
PATH = "/metrics/components"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def create_component_metrics_blueprint(signed_store, tenant_provider, clock=None) -> Blueprint:
    bp = Blueprint("component_metrics", __name__)
    now = clock or (lambda: dt.datetime.now(dt.timezone.utc))

    @bp.route(PATH, methods=["GET"])
    def components():
        _without_session()
        expected = str(os.environ.get(TOKEN_ENV) or "").strip()
        if not expected:
            return jsonify({"success": False, "error": "Nicht gefunden."}), 404
        if not token_matches(_bearer(), expected):
            logger.info("Component metrics refused: no valid token")
            response = jsonify({"success": False, "error": "Token fehlt oder ist ungültig."})
            response.headers["WWW-Authenticate"] = 'Bearer realm="platform-metrics"'
            return response, 401
        rows = signed.overview(signed_store(), str(tenant_provider() or ""), now()) if signed.enabled() else []
        return Response(signed_metrics.render(rows), headers={"Content-Type": CONTENT_TYPE,
                                                               "Cache-Control": "no-store"})

    return bp


def install_component_metrics(app, gate, signed_store, tenant_provider) -> None:
    """Register the route and let it past the session gate (it checks its own token, or answers 404)."""
    app.register_blueprint(create_component_metrics_blueprint(signed_store, tenant_provider))
    gate.allow_bearer_endpoints([ENDPOINT])
