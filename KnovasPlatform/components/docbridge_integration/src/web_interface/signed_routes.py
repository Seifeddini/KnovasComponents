"""Signed components over HTTP (BB-01; builder.signed has the rules and the contract).

``add_component_routes`` hangs the machines' calls on the connector protocol's blueprint: no session, each request
carries its own credential. ``add_builder_routes`` hangs a person's on the Builder's blueprint, whose gate asks for
«manage» and whose writes carry the CSRF token. With BUILDER_SIGNED_COMPONENTS off every one answers 404.
"""
from __future__ import annotations

import datetime as dt
import functools
import logging
from typing import Any, Callable, Optional

from flask import Blueprint, jsonify, request

from builder import components, signed
from builder.protocol import ProtocolError

logger = logging.getLogger(__name__)
#: The machines' endpoints, for the identity gate (each checks its own credential).
ENDPOINTS = ("connector_protocol.signed_create", "connector_protocol.signed_register", "connector_protocol.signed_call")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _answers(view):
    """404 while the feature is off; a refusal as its code and text; nothing is cached (tokens are shown once)."""
    @functools.wraps(view)
    def run(*args, **kwargs):
        try:
            if not signed.enabled():
                raise ProtocolError(404, "unknown", "Signierte Komponenten sind auf dieser Plattform ausgeschaltet.")
            body, status = view(*args, **kwargs)
            response = jsonify(body)
        except ProtocolError as exc:
            logger.info("Signed components: %s refused (%s)", (request.endpoint or "").rpartition(".")[2], exc.code)
            response, status = jsonify({"success": False, "code": exc.code, "error": exc.message}), exc.status
        response.headers["Cache-Control"] = "no-store"
        return response, status
    return run


def _known(tenant: Optional[str]) -> str:
    if not tenant:
        raise ProtocolError(503, "no_tenant", "Diese Plattform kennt ihren Mandanten nicht.")
    return str(tenant)


def _raw_body() -> bytes:
    if (request.content_length or 0) > signed.MAX_BODY:
        raise ProtocolError(413, "too_large", "body too large")
    return request.get_data(cache=True)


def add_component_routes(bp: Blueprint, *, store: Callable[[], Any], tenant: Callable[[], Optional[str]],
                         may_manage: Callable[[str], bool]) -> None:
    """``may_manage(user_id)``: whether that person may manage components now (an MCP key acts with their rights)."""

    @bp.route("/signed/components", methods=["POST"])
    @_answers
    def signed_create():
        scheme, _, key = request.headers.get("Authorization", "").partition(" ")
        keeper, mine = store(), _known(tenant())
        owner = keeper.mcp_key_owner(mine, components.token_hash(key.strip())) \
            if scheme.lower() == "bearer" and key.strip() else None
        if owner is None or not may_manage(owner):
            raise ProtocolError(401, "bad_key", "unknown, expired or revoked MCP key, or its owner may not do this")
        _raw_body()
        said = request.get_json(silent=True)
        said = said if isinstance(said, dict) else {}
        made = signed.create(keeper, mine, name=said.get("name"), purpose=said.get("purpose"), channel="mcp",
                             actor_id=owner, now=_now(), layer=said.get("layer"), flow=said.get("flow"))
        logger.info("Signed component %s created over MCP", made["id"])
        return made, 201

    @bp.route("/signed/register", methods=["POST"])
    @_answers
    def signed_register():
        return signed.register(store(), _known(tenant()), request.headers, _raw_body(), _now()), 200

    @bp.route("/signed/calls", methods=["POST"])
    @_answers
    def signed_call():
        signed.record_call(store(), _known(tenant()), request.headers, _raw_body(), _now())
        return {"ok": True}, 201


def add_builder_routes(bp: Blueprint, gate: Any, *, store: Callable[[], Any],
                       tenant: Callable[[], Optional[str]]) -> None:

    @bp.route("/api/signed-components")
    @_answers
    def signed_list():
        return {"components": signed.overview(store(), _known(tenant()), _now())}, 200

    @bp.route("/api/signed-components", methods=["POST"])
    @_answers
    def signed_new():
        said = request.get_json(silent=True)
        said = said if isinstance(said, dict) else {}
        made = signed.create(store(), _known(tenant()), name=said.get("name"), purpose=said.get("purpose"),
                             channel="builder", actor_id=gate.current_user().id, now=_now(),
                             layer=said.get("layer"), flow=said.get("flow"))
        logger.info("Signed component %s created in the Builder", made["id"])
        return {"success": True, **made}, 201

    @bp.route("/api/signed-components/<component_id>/renew", methods=["POST"])
    @_answers
    def signed_renew(component_id: str):
        return {"success": True, **signed.renew(store(), _known(tenant()), component_id, _now())}, 200

    @bp.route("/api/signed-components/<component_id>/revoke", methods=["POST"])
    @_answers
    def signed_revoke(component_id: str):
        if not store().revoke(_known(tenant()), component_id, _now().isoformat()):
            raise ProtocolError(404, "unknown", "Diese Komponente gibt es nicht.")
        return {"success": True}, 200

    @bp.route("/api/signed-components/<component_id>/delete", methods=["POST"])
    @_answers
    def signed_delete(component_id: str):
        if not store().delete(_known(tenant()), component_id):
            raise ProtocolError(409, "active", "Nur eine wartende oder widerrufene Komponente lässt sich entfernen.")
        return {"success": True}, 200

    @bp.route("/api/signed-components/mcp-key", methods=["POST"])
    @_answers
    def signed_mcp_key():
        return {"success": True, **signed.issue_mcp_key(store(), _known(tenant()), gate.current_user().id, _now())}, 201

    @bp.route("/api/signed-components/mcp-key/revoke", methods=["POST"])
    @_answers
    def signed_mcp_key_revoke():
        return {"success": True, "revoked": store().revoke_mcp_key(_known(tenant()), gate.current_user().id)}, 200
