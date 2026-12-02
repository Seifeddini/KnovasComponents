"""The model and the effort a chat of the Knovas Assistent chooses (PMVP-25 follow-up, plan FEAT-2026-11-19-platform-mvp).

The settings hold the defaults: the model the administrator chose (``assistant.model`` or the catalog's selection,
``assistant.backends``) and the effort (``assistant.effort``, ``medium`` by default). On the ask page a person may
pick, for their own question and chat, another model of the same connection and another effort. The choice is
stored with the chat (``assistant_chats.model``, ``.effort``, migration 0030), so a follow-up keeps it, and it
reaches only the request it was made for (``core.make_service(..., choice=...)``): nothing global changes.

What is offered (``offer``):

    Provider ``anthropic``: the models of the connection the settings call (``backends.calling``), or the built-in
    Claude list (``providers.ANTHROPIC_MODELS``) while the catalog is the built-in one, and always the built-in list
    in the modes <<Brain-Werkzeuge>> and <<Wissensgraph>> (they call the model of ``assistant.model``). The efforts
    are ``providers.ANTHROPIC_EFFORTS``; a model of ``providers.PREVIOUS_GENERATION_MODELS`` takes none.

    Provider ``openai``: the models of the OpenAI connection; no effort (the OpenAI path sends none).

    Provider ``knovas`` (the Core's model), an unknown provider, or the assistant off: nothing (``None``); the page
    shows no picker and the answer is the settings' as before.

The catalog has no rights per model, so everyone who may ask may pick every offered model.

What a form may send (``resolve``): a model that is not offered, or an effort that is not offered, is refused
(``ChoiceRefused``; the route answers 400 and asks nothing). A missing field is not refused: it is the chat's stored
value while that is still offered, else the default. The effort of a model that takes none is dropped.

This module is ASCII-only: umlauts are ``\\u`` escapes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

from assistant import providers

#: How the page names the efforts, lowest first (``providers.ANTHROPIC_EFFORTS``).
EFFORT_LABELS = {"low": "Niedrig", "medium": "Mittel", "high": "Hoch", "xhigh": "Sehr hoch", "max": "Maximal"}
REFUSED_TEXT = "Dieses Modell oder dieser Effort steht nicht zur Wahl. Bitte die Seite neu laden."


class ChoiceRefused(ValueError):
    """A form named a model or an effort that is not offered. The message is for the page and repeats neither."""

    def __init__(self) -> None:
        super().__init__(REFUSED_TEXT)


@dataclass(frozen=True)
class Choice:
    """The model and the effort of one request; empty means "the settings' default"."""

    model: str = ""
    effort: str = ""


@dataclass(frozen=True)
class OfferedModel:
    id: str
    label: str
    effort: bool


@dataclass(frozen=True)
class Offer:
    models: Tuple[OfferedModel, ...]
    model: str
    efforts: Tuple[str, ...]
    effort: str

    def ids(self) -> Tuple[str, ...]:
        return tuple(m.id for m in self.models)

    def takes_effort(self, model_id: str) -> bool:
        return bool(self.efforts) and any(m.id == model_id and m.effort for m in self.models)

    def picker(self, chosen: Optional[Choice] = None) -> dict:
        """What the page's two lists show, preselected with ``chosen`` where it is still offered."""
        model = chosen.model if chosen is not None and chosen.model in self.ids() else self.model
        effort = chosen.effort if chosen is not None and chosen.effort in self.efforts else self.effort
        return {"models": self.models, "model": model,
                "efforts": tuple((e, EFFORT_LABELS.get(e, e)) for e in self.efforts), "effort": effort}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _labels(settings: Any, backend_id: str) -> dict:
    from assistant import backends

    try:
        return {m["id"]: m.get("label") or m["id"] for m in backends.list_models(settings, backend_id)}
    except Exception:  # noqa: BLE001 - a label is decoration; the id stands in
        return {}


def offer(settings: Any) -> Optional[Offer]:
    """What a chat may choose now, or None when there is nothing to choose (see the module's docstring)."""
    from assistant import backends

    if not providers.is_enabled(settings.value(providers.SETTING_ENABLED)):
        return None
    provider = providers.chosen_provider(settings.value(providers.SETTING_PROVIDER))
    raw_mode = settings.value(providers.SETTING_MODE)
    mode = providers.chosen_mode(raw_mode) if raw_mode not in (None, "") else providers.MODE_PASSAGES
    if provider == providers.PROVIDER_ANTHROPIC:
        call = backends.calling(settings, provider) if mode == providers.MODE_PASSAGES else None
        if call is None:
            ids = tuple(providers.ANTHROPIC_MODELS)
            current = _text(settings.value(providers.SETTING_MODEL))
            default = current if current in ids else providers.DEFAULT_ANTHROPIC_MODEL
            labels = _labels(settings, providers.PROVIDER_ANTHROPIC)
        else:
            ids, default, labels = call.models, call.model, _labels(settings, call.backend_id)
        effort = providers.chosen_effort(settings.value(providers.SETTING_EFFORT)) or providers.ANTHROPIC_EFFORT
        efforts = tuple(providers.ANTHROPIC_EFFORTS)
    elif provider == providers.PROVIDER_OPENAI and mode == providers.MODE_PASSAGES:
        call = backends.calling(settings, provider)
        if call is None:
            return None
        ids, default, labels = call.models, call.model, _labels(settings, call.backend_id)
        effort, efforts = "", ()
    else:
        return None
    if not ids:
        return None
    if default not in ids:
        default = ids[0]
    models = tuple(OfferedModel(id=i, label=labels.get(i, i),
                                effort=bool(efforts) and providers.takes_effort(i)) for i in ids)
    return Offer(models=models, model=default, efforts=efforts, effort=effort)


def resolve(found: Optional[Offer], model: Any = None, effort: Any = None,
            stored: Optional[Choice] = None) -> Choice:
    """The choice of one request: the form's ``model`` and ``effort`` (None when the form has no such field), else
    the chat's ``stored`` choice while it is still offered, else the defaults. ``ChoiceRefused`` for a value the
    form sent that is not offered. Nothing to choose (``found`` None): the empty choice, whatever the form says."""
    if found is None:
        return Choice()
    stored = stored or Choice()
    picked_model = _text(model)
    if picked_model:
        if picked_model not in found.ids():
            raise ChoiceRefused()
    else:
        picked_model = stored.model if stored.model in found.ids() else found.model
    picked_effort = _text(effort).lower()
    if picked_effort:
        if picked_effort not in found.efforts:
            raise ChoiceRefused()
    else:
        picked_effort = stored.effort if stored.effort in found.efforts else found.effort
    if not found.takes_effort(picked_model):
        picked_effort = ""
    return Choice(model=picked_model, effort=picked_effort)
