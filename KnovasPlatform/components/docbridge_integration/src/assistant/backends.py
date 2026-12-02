"""Connections to language-model providers the customer already has (DEC-0086).

A backend is not a model the Platform trains or hosts. It is a connection to a provider that already serves
one: Anthropic or OpenAI. Each connection has its own models, which an administrator adds, lists, updates and
removes. The Platform calls the model the customer chose (``assistant.provider`` and, for Anthropic's built-in
list, ``assistant.model``).

The catalog lives in the settings table the provider config already uses (``platform_settings``, tenant ""),
under ``assistant.backends``. It holds ids, kinds, labels and model ids only. Keys stay in that same table's
secret column: the built-in Anthropic connection keeps ``assistant.anthropic_api_key``, the built-in OpenAI
connection keeps ``assistant.openai_api_key``, and any further connection is ``assistant.backend.<id>.api_key``,
sealed with the deployment's key. A key is never written into the catalog, never returned to the browser and
never logged.

Until an administrator changes the catalog, the two built-in connections are implied (Anthropic's models are
``ANTHROPIC_MODELS``). The first saved change stores the whole catalog, so a removed model stays removed.
``calling`` is what ``make_service`` reads. For Anthropic, with no saved catalog, it returns None and the
existing Claude path is unchanged.

OpenAI is one HTTPS call to ``https://api.openai.com/v1/chat/completions`` (chat completions). No other address
is used, including one named in the environment. No retry. A 429 or 503 is busy; a timeout is busy once
``core.in_time`` reads it. The request is the system instruction and the messages, nothing else.

This module is ASCII-only: umlauts are ``\\u`` escapes.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from assistant.errors import CoreBusy, CoreError, CoreFailed
from assistant.providers import (ANTHROPIC_MODELS, PROVIDER_ANTHROPIC, PROVIDER_OPENAI, SETTING_API_KEY,
                                 SETTING_MODEL, SETTING_OPENAI_KEY, SETTING_PROVIDER, chosen_provider)

logger = logging.getLogger(__name__)

CATALOG_KEY = "assistant.backends"
BUILTIN_IDS = (PROVIDER_ANTHROPIC, PROVIDER_OPENAI)
DEFAULT_OPENAI_MODELS = ("gpt-4.1", "gpt-4.1-mini")
KINDS = (PROVIDER_ANTHROPIC, PROVIDER_OPENAI)
MAX_BACKENDS = 12
MAX_MODELS = 30
OPENAI_URL = "https://api.openai.com/v1/chat/completions"
OPENAI_TIMEOUT_SECONDS = 60.0

_BACKEND_ID = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
_INSTALLATION_KEY = re.compile(r"^assistant\.backends$|^assistant\.backend\.[a-z][a-z0-9-]{0,40}\.api_key$")
_MISSING = object()

Value = Union[None, str, Tuple[str, ...], Callable[[], Any]]


class BackendError(Exception):
    """The catalog refuses a change. ``status`` is the HTTP status; the message is for the page."""

    def __init__(self, message: str, status: int = 400) -> None:
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class Call:
    """The connection ``make_service`` should use right now: which backend, which model, which models are allowed."""

    backend_id: str
    model: str
    models: Tuple[str, ...]


def secret_name(backend_id: str) -> str:
    """The settings key of a connection that is not one of the two built-in secrets."""
    if not _BACKEND_ID.match(backend_id):
        raise BackendError("Die Kennung eines Anschlusses ist ung\u00fcltig.")
    return f"assistant.backend.{backend_id}.api_key"


def list_backends(settings: Any) -> List[Dict[str, Any]]:
    """Every connection as the page shows it: no key, only whether one is set, and which model is chosen."""
    catalog = _effective(settings)
    selected = _selected(catalog)
    out = []
    for backend in catalog["backends"]:
        out.append({
            "id": backend["id"],
            "kind": backend["kind"],
            "label": backend["label"],
            "builtin": backend["id"] in BUILTIN_IDS,
            "key_set": bool(_text(key_for(settings, backend["id"]))),
            "models": [_public_model(backend, model, selected) for model in backend["models"]],
        })
    return out


def list_models(settings: Any, backend_id: str) -> List[Dict[str, Any]]:
    """The models of one connection, in the stored order."""
    found = next((b for b in list_backends(settings) if b["id"] == backend_id), None)
    if found is None:
        raise BackendError("Unbekannter Anschluss.", 404)
    return found["models"]


def add_backend(settings: Any, user: Any, *, kind: Any, label: Any = None, backend_id: Any = None,
                api_key: Any = None, roles: Tuple[str, ...] = ()) -> List[Dict[str, Any]]:
    """Add a connection. The two built-in ones already exist. A key, when given, is stored and not returned."""
    kind_name = _kind(kind)
    ident = _backend_ident(backend_id, kind_name)

    def change(catalog: Dict[str, Any]) -> None:
        if any(b["id"] == ident for b in catalog["backends"]):
            raise BackendError("Diesen Anschluss gibt es schon.")
        if len(catalog["backends"]) >= MAX_BACKENDS:
            raise BackendError("Es sind h\u00f6chstens 12 Anschl\u00fcsse m\u00f6glich.")
        catalog["backends"].append({
            "id": ident, "kind": kind_name, "label": _label(label, ident),
            "models": [_model(model_id, model_id) for model_id in _default_models(kind_name)],
        })

    saved = _change(settings, user, change)
    if _text(api_key):
        _store_key(settings, user, ident, _text(api_key), roles=roles)
    return list_backends(settings) if _text(api_key) else saved


def update_backend(settings: Any, user: Any, backend_id: str, *, label: Any = _MISSING, api_key: Any = _MISSING,
                   roles: Tuple[str, ...] = ()) -> List[Dict[str, Any]]:
    """Change a connection's label, replace its key, or clear the key (``api_key`` None or empty)."""
    ident = _existing_id(backend_id)

    def change(catalog: Dict[str, Any]) -> None:
        backend = _require(catalog, ident)
        if label is not _MISSING:
            backend["label"] = _label(label, backend["id"])

    saved = _change(settings, user, change) if label is not _MISSING else list_backends(settings)
    if api_key is not _MISSING:
        _store_key(settings, user, ident, _text(api_key), roles=roles, clear=not _text(api_key))
        saved = list_backends(settings)
    return saved


def remove_backend(settings: Any, user: Any, backend_id: str) -> List[Dict[str, Any]]:
    """Remove a connection the administrator added. The built-in Anthropic and OpenAI connections stay."""
    ident = _existing_id(backend_id)
    if ident in BUILTIN_IDS:
        raise BackendError("Den Anschluss Anthropic oder OpenAI kann man nicht entfernen.")

    def change(catalog: Dict[str, Any]) -> None:
        catalog["backends"] = [b for b in catalog["backends"] if b["id"] != ident]
        if _selected(catalog).get("backend") == ident:
            catalog["selected"] = {}

    saved = _change(settings, user, change)
    _clear_custom_key(settings, user, ident)
    return saved


def add_model(settings: Any, user: Any, backend_id: str, *, model_id: Any, label: Any = None) -> List[Dict[str, Any]]:
    """Add a model id the provider already serves. Nothing is trained or downloaded."""
    ident = _existing_id(backend_id)
    mid = _model_id(model_id)

    def change(catalog: Dict[str, Any]) -> None:
        backend = _require(catalog, ident)
        if any(m["id"] == mid for m in backend["models"]):
            raise BackendError("Dieses Modell gibt es schon.")
        if len(backend["models"]) >= MAX_MODELS:
            raise BackendError("Ein Anschluss hat h\u00f6chstens 30 Modelle.")
        backend["models"].append(_model(mid, _label(label, mid)))

    return _change(settings, user, change)


def update_model(settings: Any, user: Any, backend_id: str, model_id: str, *, label: Any = _MISSING,
                 new_id: Any = _MISSING, roles: Tuple[str, ...] = ()) -> List[Dict[str, Any]]:
    """Rename a model or change the label an administrator sees."""
    ident = _existing_id(backend_id)
    current = _model_id(model_id)
    renamed = _model_id(new_id) if new_id is not _MISSING else current

    def change(catalog: Dict[str, Any]) -> None:
        backend = _require(catalog, ident)
        found = next((m for m in backend["models"] if m["id"] == current), None)
        if found is None:
            raise BackendError("Unbekanntes Modell.", 404)
        if renamed != current and any(m["id"] == renamed for m in backend["models"]):
            raise BackendError("Dieses Modell gibt es schon.")
        found["id"] = renamed
        if label is not _MISSING:
            found["label"] = _label(label, renamed)
        selected = _selected(catalog)
        if selected.get("backend") == ident and selected.get("model") == current:
            catalog["selected"] = {"backend": ident, "model": renamed}

    saved = _change(settings, user, change)
    if renamed != current and ident == PROVIDER_ANTHROPIC and current == _text(settings.value(SETTING_MODEL)):
        if renamed in ANTHROPIC_MODELS:
            _save_choice(settings, user, {SETTING_MODEL: renamed}, roles)
    return saved


def remove_model(settings: Any, user: Any, backend_id: str, model_id: str) -> List[Dict[str, Any]]:
    """Remove a model from a connection. The last model of a connection stays, so a choice remains."""
    ident = _existing_id(backend_id)
    current = _model_id(model_id)

    def change(catalog: Dict[str, Any]) -> None:
        backend = _require(catalog, ident)
        if not any(m["id"] == current for m in backend["models"]):
            raise BackendError("Unbekanntes Modell.", 404)
        if len(backend["models"]) <= 1:
            raise BackendError("Ein Anschluss braucht mindestens ein Modell.")
        backend["models"] = [m for m in backend["models"] if m["id"] != current]
        if _selected(catalog).get("backend") == ident and _selected(catalog).get("model") == current:
            catalog["selected"] = {}

    return _change(settings, user, change)


def select_model(settings: Any, user: Any, backend_id: str, model_id: str, *,
                 roles: Tuple[str, ...] = ()) -> List[Dict[str, Any]]:
    """The customer chooses this model (DEC-0086). Anthropic's built-in ids also update ``assistant.model``."""
    ident = _existing_id(backend_id)
    current = _model_id(model_id)
    backend = _require(_effective(settings), ident)
    if not any(m["id"] == current for m in backend["models"]):
        raise BackendError("Unbekanntes Modell.", 404)
    # The provider is saved first, so a value the installation pins is refused before the catalog changes.
    _save_choice(settings, user, _choice_values(kind_of=backend["kind"], model=current), roles)

    def change(catalog: Dict[str, Any]) -> None:
        found = _require(catalog, ident)
        if not any(m["id"] == current for m in found["models"]):
            raise BackendError("Unbekanntes Modell.", 404)
        catalog["selected"] = {"backend": ident, "model": current}

    return _change(settings, user, change)


def key_for(settings: Any, backend_id: str) -> Optional[str]:
    """The plain key, for the process that calls the provider. Never for a response."""
    if backend_id == PROVIDER_ANTHROPIC:
        return _text(settings.secret(SETTING_API_KEY)) or None
    if backend_id == PROVIDER_OPENAI:
        return _text(settings.secret(SETTING_OPENAI_KEY)) or None
    reader = getattr(settings, "installation_secret", None)
    if not callable(reader):
        return None
    try:
        return _text(reader(secret_name(backend_id))) or None
    except Exception as exc:  # noqa: BLE001 - an unreadable key is no key
        logger.warning("Knovas Assistent: a provider key is not readable (%s)", type(exc).__name__)
        return None


def calling(settings: Any, kind: str) -> Optional[Call]:
    """The connection to call for ``kind``, or None when Anthropic should keep its built-in path.

    OpenAI always has a call (the built-in connection, until an administrator changes it). Anthropic returns
    None while the catalog has not been saved, and while a saved catalog still offers exactly
    ``ANTHROPIC_MODELS`` and the chosen model is ``assistant.model``.
    """
    provider = chosen_provider(settings.value(SETTING_PROVIDER)) if _has(settings, "value") else None
    if provider != kind or kind not in KINDS:
        return None
    stored = _stored(settings)
    if kind == PROVIDER_ANTHROPIC and stored is None:
        return None
    catalog = stored if stored is not None else _defaults()
    selected = _selected(catalog)
    backend = None
    if selected.get("backend"):
        backend = next((b for b in catalog["backends"]
                        if b["id"] == selected["backend"] and b["kind"] == kind), None)
    if backend is None:
        backend = next((b for b in catalog["backends"] if b["id"] == kind and b["kind"] == kind), None)
    if backend is None:
        backend = next((b for b in catalog["backends"] if b["kind"] == kind), None)
    if backend is None:
        return None
    models = tuple(m["id"] for m in backend["models"])
    model = ""
    if selected.get("backend") == backend["id"] and selected.get("model") in models:
        model = str(selected["model"])
    elif kind == PROVIDER_ANTHROPIC:
        current = _text(settings.value(SETTING_MODEL))
        model = current if current in models else ""
    elif models:
        model = models[0]
    # The built-in Claude list, with the model the settings page already stores: the existing path.
    if (kind == PROVIDER_ANTHROPIC and backend["id"] == PROVIDER_ANTHROPIC
            and models == tuple(ANTHROPIC_MODELS)):
        current = _text(settings.value(SETTING_MODEL))
        if model == current or not model:
            return None
    return Call(backend_id=backend["id"], model=model, models=models)


def make_openai_generate(*, api_key: Value, model: Value, allowed: Value = None,
                         transport: Optional[Callable[..., Any]] = None,
                         time_left: Optional[Callable[[], float]] = None):
    """``generate(*, system_instruction, messages, max_tokens) -> str`` through OpenAI chat completions.

    ``transport(payload, *, api_key, timeout)`` replaces the HTTPS call (tests). The default posts once to
    ``OPENAI_URL`` and does not follow a redirect, so the key is not sent anywhere else.
    """

    def generate(*, system_instruction: str, messages: List[Dict[str, str]], max_tokens: int) -> str:
        key = _text(_read(api_key))
        if not key:
            logger.warning("Knovas Assistent: provider openai has no API key")
            raise CoreFailed("openai_key_missing")
        name = _text(_read(model)) or DEFAULT_OPENAI_MODELS[0]
        offered = _read(allowed) if allowed is not None else DEFAULT_OPENAI_MODELS
        if isinstance(offered, str):
            offered = (offered,)
        if name not in tuple(offered or ()):
            logger.warning("Knovas Assistent: the OpenAI model is not one of this connection")
            raise CoreFailed("openai_model_unknown")
        payload = {
            "model": name,
            "max_completion_tokens": max(1, int(max_tokens)),
            "messages": [{"role": "system", "content": system_instruction}] + [
                {"role": item["role"], "content": item["content"]}
                for item in messages
                if item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str)
            ],
        }
        post = transport or _openai_post
        started = _now()
        data: Any = None
        failure: Optional[CoreError] = None
        try:
            if time_left is None:
                data = post(payload, api_key=key, timeout=OPENAI_TIMEOUT_SECONDS)
            else:
                from assistant.core import call_within

                timeout = max(1.0, min(OPENAI_TIMEOUT_SECONDS, float(time_left())))
                data = call_within(timeout, lambda: post(payload, api_key=key, timeout=timeout), name="openai")
        except CoreError as exc:
            failure = exc
            logger.warning("Knovas Assistent: openai call failed (%s) model=%s", exc.reason, name)
        except Exception as exc:  # noqa: BLE001 - OutOfTime, or a transport that raised; no text (it may quote the key)
            from assistant.core import OutOfTime

            failure = CoreFailed("openai_timeout" if isinstance(exc, OutOfTime) else "openai_error")
            logger.warning("Knovas Assistent: openai call failed (%s) model=%s", type(exc).__name__, name)
        if failure is not None:
            raise failure
        usage = data.get("usage") if isinstance(data, dict) else None
        logger.info("Knovas Assistent: openai model=%s input_tokens=%s output_tokens=%s ms=%d", name,
                    _count(usage, "prompt_tokens"), _count(usage, "completion_tokens"), _ms(started))
        return _openai_text(data)

    return generate


def openai_connection_test(api_key: Optional[str], model: Any, *, transport: Optional[Callable[..., Any]] = None,
                           allowed: Any = None) -> Dict[str, Any]:
    """One invented question. Never a customer's text, and the key is never in the result."""
    name = _text(model) or DEFAULT_OPENAI_MODELS[0]
    if not _text(api_key):
        logger.info("Knovas Assistent: openai connection test no_key")
        return {"ok": False, "error": "kein Schl\u00fcssel gesetzt", "outcome": "no_key"}
    generate = make_openai_generate(api_key=api_key, model=name, allowed=allowed or (name,), transport=transport)
    outcome = "ok"
    try:
        generate(system_instruction="Antworte mit ok.",
                 messages=[{"role": "user", "content": "Verbindungstest"}], max_tokens=16)
    except CoreBusy:
        outcome = "busy"
    except CoreFailed as exc:
        outcome = {"openai_key_refused": "key_refused", "openai_model_unknown": "model_unknown",
                   "openai_timeout": "no_connection", "openai_connection": "no_connection"}.get(exc.reason, "error")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Knovas Assistent: openai connection test raised %s", type(exc).__name__)
        outcome = "error"
    logger.info("Knovas Assistent: openai connection test %s", outcome)
    texts = {"ok": "funktioniert", "busy": "ausgelastet, bitte gleich noch einmal versuchen",
             "key_refused": "Schl\u00fcssel abgelehnt", "model_unknown": "dieses Modell wird nicht angeboten",
             "no_connection": "keine Verbindung", "error": "Fehler der OpenAI API"}
    if outcome == "ok":
        return {"ok": True, "message": texts["ok"], "model": name}
    return {"ok": False, "error": texts[outcome], "outcome": outcome}


def test_backend(settings: Any, backend_id: str, api_key: Optional[str] = None, *, model: Any = None,
                 transport: Optional[Callable[..., Any]] = None, client_factory: Optional[Callable[..., Any]] = None
                 ) -> Dict[str, Any]:
    """Test one connection with an invented question. ``api_key`` is a key typed but not yet saved."""
    ident = _existing_id(backend_id)
    catalog = _effective(settings)
    backend = _require(catalog, ident)
    models = tuple(m["id"] for m in backend["models"])
    chosen = _text(model) if _text(model) in models else ""
    if not chosen:
        selected = _selected(catalog)
        if selected.get("backend") == ident and selected.get("model") in models:
            chosen = str(selected["model"])
        else:
            chosen = models[0]
    key = _text(api_key) or key_for(settings, ident)
    if backend["kind"] == PROVIDER_OPENAI:
        return openai_connection_test(key, chosen, transport=transport, allowed=models)
    from assistant.providers import connection_test

    return connection_test(key, chosen, client_factory=client_factory, allowed=models)


# --- the catalog ------------------------------------------------------------------------------------------


def _defaults() -> Dict[str, Any]:
    return {
        "v": 1,
        "selected": {},
        "backends": [
            {"id": PROVIDER_ANTHROPIC, "kind": PROVIDER_ANTHROPIC, "label": "Anthropic",
             "models": [_model(model_id, model_id) for model_id in ANTHROPIC_MODELS]},
            {"id": PROVIDER_OPENAI, "kind": PROVIDER_OPENAI, "label": "OpenAI",
             "models": [_model(model_id, model_id) for model_id in DEFAULT_OPENAI_MODELS]},
        ],
    }


def _effective(settings: Any) -> Dict[str, Any]:
    stored = _stored(settings)
    return _copy(stored if stored is not None else _defaults())


def _stored(settings: Any) -> Optional[Dict[str, Any]]:
    reader = getattr(settings, "installation_value", None)
    if not callable(reader):
        return None
    try:
        raw = reader(CATALOG_KEY)
    except Exception as exc:  # noqa: BLE001 - an unreadable catalog is the built-in one
        logger.warning("Knovas Assistent: the provider catalog is not readable (%s)", type(exc).__name__)
        return None
    if raw is None:
        return None
    parsed = _parse(raw)
    if parsed is None:
        logger.warning("Knovas Assistent: the provider catalog is not in the stored shape")
    return parsed


def _parse(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict) or raw.get("v") != 1 or not isinstance(raw.get("backends"), list):
        return None
    try:
        return _clean(raw)
    except (BackendError, KeyError, TypeError):
        return None


def _clean(raw: Dict[str, Any]) -> Dict[str, Any]:
    backends: List[Dict[str, Any]] = []
    seen = set()
    for item in raw["backends"]:
        if not isinstance(item, dict):
            raise BackendError("Der Anschluss ist ung\u00fcltig.")
        ident = _backend_ident(item.get("id"), _kind(item.get("kind")))
        if ident in seen:
            raise BackendError("Diesen Anschluss gibt es schon.")
        seen.add(ident)
        models = []
        model_ids = set()
        for model in item.get("models") or []:
            if not isinstance(model, dict):
                raise BackendError("Das Modell ist ung\u00fcltig.")
            mid = _model_id(model.get("id"))
            if mid in model_ids:
                continue
            model_ids.add(mid)
            models.append(_model(mid, _label(model.get("label"), mid)))
        if not models:
            raise BackendError("Ein Anschluss braucht mindestens ein Modell.")
        backends.append({"id": ident, "kind": _kind(item.get("kind")), "label": _label(item.get("label"), ident),
                         "models": models})
    selected = raw.get("selected") if isinstance(raw.get("selected"), dict) else {}
    clean_selected: Dict[str, str] = {}
    if selected.get("backend") and selected.get("model"):
        clean_selected = {"backend": str(selected["backend"]), "model": str(selected["model"])}
    return {"v": 1, "selected": clean_selected, "backends": backends}


def _copy(catalog: Dict[str, Any]) -> Dict[str, Any]:
    return _clean(catalog)


def _change(settings: Any, user: Any, change: Callable[[Dict[str, Any]], None]) -> List[Dict[str, Any]]:
    catalog = _effective(settings)
    change(catalog)
    _write(settings, user, CATALOG_KEY, _clean(catalog))
    return list_backends(settings)


def _write(settings: Any, user: Any, key: str, value: Any = None, *, secret: Optional[str] = None,
           clear: bool = False) -> None:
    if not _INSTALLATION_KEY.match(key):
        raise BackendError("Der Anschluss ist ung\u00fcltig.")
    settings.write_installation(user, key, value, secret=secret, clear=clear)


def _store_key(settings: Any, user: Any, backend_id: str, api_key: str, *, roles: Tuple[str, ...],
               clear: bool = False) -> None:
    if backend_id in (PROVIDER_ANTHROPIC, PROVIDER_OPENAI):
        setting = SETTING_API_KEY if backend_id == PROVIDER_ANTHROPIC else SETTING_OPENAI_KEY
        _save_choice(settings, user, {setting: None if clear else api_key}, roles)
        return
    if clear:
        _clear_custom_key(settings, user, backend_id)
        return
    _check_secret(api_key)
    _write(settings, user, secret_name(backend_id), secret=api_key)


def _clear_custom_key(settings: Any, user: Any, backend_id: str) -> None:
    if backend_id in BUILTIN_IDS:
        return
    try:
        _write(settings, user, secret_name(backend_id), clear=True)
    except Exception as exc:  # noqa: BLE001 - the connection is already gone; the sealed row is unused
        logger.warning("Knovas Assistent: a provider key was not removed (%s)", type(exc).__name__)


def _save_choice(settings: Any, user: Any, values: Dict[str, Any], roles: Tuple[str, ...]) -> None:
    if not values:
        return
    settings.save(user, values, roles=roles)


def _choice_values(*, kind_of: str, model: str) -> Dict[str, Any]:
    values: Dict[str, Any] = {SETTING_PROVIDER: kind_of}
    if kind_of == PROVIDER_ANTHROPIC and model in ANTHROPIC_MODELS:
        values[SETTING_MODEL] = model
    return values


def _public_model(backend: Dict[str, Any], model: Dict[str, str], selected: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": model["id"], "label": model["label"],
            "selected": selected.get("backend") == backend["id"] and selected.get("model") == model["id"]}


def _selected(catalog: Dict[str, Any]) -> Dict[str, Any]:
    selected = catalog.get("selected")
    return selected if isinstance(selected, dict) else {}


def _require(catalog: Dict[str, Any], backend_id: str) -> Dict[str, Any]:
    found = next((b for b in catalog["backends"] if b["id"] == backend_id), None)
    if found is None:
        raise BackendError("Unbekannter Anschluss.", 404)
    return found


def _existing_id(backend_id: Any) -> str:
    text = str(backend_id or "").strip().lower()
    if not _BACKEND_ID.match(text):
        raise BackendError("Unbekannter Anschluss.", 404)
    return text


def _backend_ident(raw: Any, kind: str) -> str:
    text = str(raw or "").strip().lower() or kind
    if not _BACKEND_ID.match(text):
        raise BackendError(
            "Die Kennung eines Anschlusses ist ein kurzer Name aus Kleinbuchstaben, Ziffern und Bindestrichen.")
    return text


def _kind(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text not in KINDS:
        raise BackendError("Ein Anschluss ist anthropic oder openai.")
    return text


def _model_id(raw: Any) -> str:
    text = str(raw or "").strip()
    if not _MODEL_ID.match(text):
        raise BackendError("Die Modellbezeichnung ist ung\u00fcltig.")
    return text


def _model(model_id: str, label: str) -> Dict[str, str]:
    return {"id": model_id, "label": label}


def _default_models(kind: str) -> Tuple[str, ...]:
    return tuple(ANTHROPIC_MODELS) if kind == PROVIDER_ANTHROPIC else DEFAULT_OPENAI_MODELS


def _label(raw: Any, fallback: str) -> str:
    text = " ".join(str(raw or "").replace("\x00", "").split()) or fallback
    if len(text) > 80:
        raise BackendError("Die Bezeichnung ist h\u00f6chstens 80 Zeichen.")
    return text


def _check_secret(text: str) -> None:
    if not text or re.search(r"\s", text) or len(text) > 500:
        raise BackendError("Der Schl\u00fcssel enth\u00e4lt Leerzeichen oder ist leer oder zu lang.")


def _has(settings: Any, name: str) -> bool:
    return callable(getattr(settings, name, None))


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _read(value: Value) -> Any:
    return value() if callable(value) else value


def _now() -> float:
    import time
    return time.monotonic()


def _ms(started: float) -> int:
    import time
    return int((time.monotonic() - started) * 1000)


def _count(usage: Any, name: str) -> Any:
    if not isinstance(usage, dict):
        return None
    value = usage.get(name)
    return value if isinstance(value, int) else None


def _openai_post(payload: Dict[str, Any], *, api_key: str, timeout: float) -> Dict[str, Any]:
    import requests

    failure: Optional[CoreError] = None
    response: Any = None
    try:
        response = requests.post(
            OPENAI_URL,
            headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
            json=payload,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.Timeout:
        failure = CoreFailed("openai_timeout")
    except requests.RequestException as exc:
        logger.warning("Knovas Assistent: openai transport failed (%s)", type(exc).__name__)
        failure = CoreFailed("openai_connection")
    if failure is not None:
        raise failure
    status = getattr(response, "status_code", None)
    if status in (429, 503):
        raise CoreBusy("openai_busy", status=status)
    if status in (401, 403):
        raise CoreFailed("openai_key_refused", status=status)
    if not isinstance(status, int) or status >= 400:
        raise CoreFailed("openai_http", status=status if isinstance(status, int) else None)
    try:
        data = response.json()
    except ValueError:
        raise CoreFailed("openai_response") from None
    if not isinstance(data, dict):
        raise CoreFailed("openai_response")
    return data


def _openai_text(data: Any) -> str:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise CoreFailed("openai_response")
    message = choices[0].get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content
                       if isinstance(part, dict) and isinstance(part.get("text"), str))
    raise CoreFailed("openai_response")
