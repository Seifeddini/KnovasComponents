"""The settings page's editable section: read, save and test the registered settings (WP KC-0.1).

Admins only, as the admin console: anyone else gets 403 here and does not see the section. Every
POST passes the app's X-CSRF-Token gate. A secret never appears in a response: the page shows
whether it is set, and a Test proves it works. The Knovas Assistent's key has "Verbindung testen"
(PMVP-25): one call to Claude with an invented passage and question, never a customer's text. Under the answer mode
the page always shows one warning line, and a save that would leave \u00abBrain-Werkzeuge\u00bb (``assistant.mode``
``brain_mcp``) without the provider anthropic, the Claude API key or the gateway key is refused with its own words
(PMVP-20 brain-mcp).
"""
from __future__ import annotations

import functools
import logging
from typing import Any, Callable, Dict, List, Optional

from flask import Blueprint, jsonify, request

import platform_settings as ps
from assistant import providers as assistant_providers

logger = logging.getLogger(__name__)

#: The Platform's built-in roles, when the role table cannot be read.
BUILTIN_ROLES = ("admin", "approver", "ingestion_manager", "member")
BUNDLE_KEY = "views.config_source"
TOKEN_KEY = "views.change_requests.github_token"
ASSISTANT_KEY = "assistant.anthropic_api_key"        # the Knovas Assistent's key: "Verbindung testen"
ASSISTANT_OPENAI_KEY = "assistant.openai_api_key"
ASSISTANT_MODEL = "assistant.model"


def create_settings_blueprint(resolver: ps.Resolver, *, gate: Any,
                              roles: Callable[[], List[str]],
                              profiles: Callable[[], List[Dict[str, Any]]],
                              bundle_github: Callable[[str], Any],
                              repository: Callable[[], str],
                              make_repo: Callable[[str, str], Any],
                              anthropic_client: Optional[Callable[..., Any]] = None,
                              openai_transport: Optional[Callable[..., Any]] = None) -> Blueprint:
    """Build the blueprint.

    Args:
        resolver: the installation's platform_settings.Resolver.
        gate: the IdentityGate, or None when identity is off (read-only then: nothing can be saved).
        roles: the Platform's role keys.
        profiles: the profiles of the tenant's bundle, [{id, audience}], for the role picker.
        bundle_github: repository name -> GitHub client, for testing a github: bundle source.
        repository: the knowledge-base repository the token is for.
        make_repo: (repository, token) -> GitHub client, for testing a token.
        anthropic_client: the Claude client factory for "Verbindung testen" (tests); None: the SDK's.
    """
    bp = Blueprint("platform_settings", __name__)

    def user():
        return gate.current_user() if gate is not None else None

    def is_admin() -> bool:
        if gate is None:
            return True                       # one shared login: the deployment's operator
        u = user()
        return u is not None and "admin" in (getattr(u, "roles", ()) or ())

    def admin_only(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if gate is not None and user() is None:
                return jsonify({"success": False, "error": "Nicht angemeldet."}), 401
            if not is_admin():
                return jsonify({"success": False, "error": "Nur für Administratoren."}), 403
            return view(*args, **kwargs)
        return wrapped

    def body() -> Dict[str, Any]:
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def answer() -> Dict[str, Any]:
        try:
            found = profiles()
            profiles_error = None
        except Exception as exc:  # noqa: BLE001 - the picker falls back to free text
            from graph_views.bundle import BundleError

            # A refused bundle names its reason (no customer data); anything else only its type.
            found, profiles_error = [], str(exc) if isinstance(exc, (ps.SettingError, BundleError)) else type(exc).__name__
        return {"success": True, "settings": resolver.entries(), "can_edit": gate is not None and is_admin(),
                "roles": list(roles()), "profiles": found, "profiles_error": profiles_error,
                "problems": assistant_providers.settings_problems(resolver),
                "warnings": assistant_providers.settings_warnings()}

    @bp.route("/api/settings/platform", methods=["GET"])
    @admin_only
    def read():
        return jsonify(answer())

    @bp.route("/api/settings/platform", methods=["POST"])
    @admin_only
    def save():
        if gate is None:
            return jsonify({"success": False, "error": "Einstellungen speichern braucht Benutzerkonten (identity.enabled)."}), 409
        values = body().get("values")
        if not isinstance(values, dict):
            return jsonify({"success": False, "error": "values fehlt."}), 400
        # \u00abBrain-Werkzeuge\u00bb only with anthropic and both keys (PMVP-20 brain-mcp): the page's own words, nothing saved.
        try:
            refusal = assistant_providers.brain_mcp_refusal(resolver, values)
        except Exception as exc:  # noqa: BLE001 - settings not readable: refuse rather than guess
            logger.warning("platform settings: brain tools check failed (%s)", type(exc).__name__)
            refusal = "Die Einstellungen sind gerade nicht lesbar; nichts gespeichert."
        if refusal:
            return jsonify({"success": False, "error": refusal}), 400
        try:
            changed = resolver.save(user(), values, roles=roles())
        except ps.SettingError as exc:
            return jsonify({"success": False, "error": str(exc)}), exc.status
        return jsonify({**answer(), "changed": changed})

    @bp.route("/api/settings/platform/test/<key>", methods=["POST"])
    @admin_only
    def test(key: str):
        value = body().get("value")
        if key == BUNDLE_KEY:
            spec = str(value).strip() if value not in (None, "") else str(resolver.value(BUNDLE_KEY) or "")
            if not spec:
                return jsonify({"ok": False, "error": "Keine Quelle angegeben."})
            return jsonify(ps.test_bundle_source(spec, bundle_github))
        if key == TOKEN_KEY:
            token = str(value).strip() if value not in (None, "") else resolver.secret(TOKEN_KEY)
            return jsonify(ps.test_repository_access(repository(), token, make_repo))
        if key == ASSISTANT_KEY:
            # A key typed but not yet saved is tested as typed; else the saved one. Never echoed.
            api_key = str(value).strip() if value not in (None, "") else resolver.secret(ASSISTANT_KEY)
            return jsonify(assistant_providers.connection_test(
                api_key, resolver.value(ASSISTANT_MODEL), client_factory=anthropic_client))
        if key == ASSISTANT_OPENAI_KEY:
            from assistant import backends as assistant_backends

            api_key = str(value).strip() if value not in (None, "") else resolver.secret(ASSISTANT_OPENAI_KEY)
            found = assistant_backends.calling(resolver, assistant_providers.PROVIDER_OPENAI)
            model = found.model if found is not None else assistant_backends.DEFAULT_OPENAI_MODELS[0]
            allowed = found.models if found is not None else assistant_backends.DEFAULT_OPENAI_MODELS
            return jsonify(assistant_backends.openai_connection_test(
                api_key, model, transport=openai_transport, allowed=allowed))
        return jsonify({"ok": False, "error": f"Für {key} gibt es keinen Test."}), 404

    def catalog():
        from assistant import backends as assistant_backends
        return assistant_backends

    def accounts_required():
        if gate is None:
            return jsonify({"success": False,
                            "error": "Einstellungen speichern braucht Benutzerkonten (identity.enabled)."}), 409
        return None

    def catalog_call(fn):
        refused = accounts_required()
        if refused is not None:
            return refused
        try:
            found = fn()
        except catalog().BackendError as exc:
            return jsonify({"success": False, "error": str(exc)}), exc.status
        except ps.SettingError as exc:
            return jsonify({"success": False, "error": str(exc)}), exc.status
        return jsonify({"success": True, "backends": found})

    @bp.route("/api/settings/assistant/backends", methods=["GET"])
    @admin_only
    def assistant_backends():
        return jsonify({"success": True, "backends": catalog().list_backends(resolver)})

    @bp.route("/api/settings/assistant/backends", methods=["POST"])
    @admin_only
    def assistant_backend_add():
        data = body()
        return catalog_call(lambda: catalog().add_backend(
            resolver, user(), kind=data.get("kind"), label=data.get("label"), backend_id=data.get("id"),
            api_key=data.get("api_key"), roles=tuple(roles())))

    @bp.route("/api/settings/assistant/backends/<backend_id>", methods=["PATCH"])
    @admin_only
    def assistant_backend_update(backend_id: str):
        data = body()
        kwargs: Dict[str, Any] = {}
        if "label" in data:
            kwargs["label"] = data.get("label")
        if "api_key" in data:
            kwargs["api_key"] = data.get("api_key")
        return catalog_call(lambda: catalog().update_backend(
            resolver, user(), backend_id, roles=tuple(roles()), **kwargs))

    @bp.route("/api/settings/assistant/backends/<backend_id>", methods=["DELETE"])
    @admin_only
    def assistant_backend_remove(backend_id: str):
        return catalog_call(lambda: catalog().remove_backend(resolver, user(), backend_id))

    @bp.route("/api/settings/assistant/backends/<backend_id>/models", methods=["POST"])
    @admin_only
    def assistant_model_add(backend_id: str):
        data = body()
        return catalog_call(lambda: catalog().add_model(
            resolver, user(), backend_id, model_id=data.get("id"), label=data.get("label")))

    @bp.route("/api/settings/assistant/backends/<backend_id>/models/<path:model_id>", methods=["PATCH"])
    @admin_only
    def assistant_model_update(backend_id: str, model_id: str):
        data = body()
        kwargs = {}
        if "label" in data:
            kwargs["label"] = data.get("label")
        if "id" in data:
            kwargs["new_id"] = data.get("id")
        return catalog_call(lambda: catalog().update_model(
            resolver, user(), backend_id, model_id, roles=tuple(roles()), **kwargs))

    @bp.route("/api/settings/assistant/backends/<backend_id>/models/<path:model_id>", methods=["DELETE"])
    @admin_only
    def assistant_model_remove(backend_id: str, model_id: str):
        return catalog_call(lambda: catalog().remove_model(resolver, user(), backend_id, model_id))

    @bp.route("/api/settings/assistant/backends/<backend_id>/models/<path:model_id>/select", methods=["POST"])
    @admin_only
    def assistant_model_select(backend_id: str, model_id: str):
        return catalog_call(lambda: catalog().select_model(
            resolver, user(), backend_id, model_id, roles=tuple(roles())))

    @bp.route("/api/settings/assistant/backends/<backend_id>/test", methods=["POST"])
    @admin_only
    def assistant_backend_test(backend_id: str):
        data = body()
        typed = data.get("api_key")
        api_key = str(typed).strip() if typed not in (None, "") else None
        try:
            result = catalog().test_backend(
                resolver, backend_id, api_key, model=data.get("model"), transport=openai_transport,
                client_factory=anthropic_client)
        except catalog().BackendError as exc:
            return jsonify({"ok": False, "error": str(exc)}), exc.status
        text = jsonify(result).get_data(as_text=True)
        if api_key and api_key in text:
            logger.warning("Knovas Assistent: a connection test echoed a key")
            return jsonify({"ok": False, "error": "Fehler der Verbindung."}), 500
        return jsonify(result)

    return bp
