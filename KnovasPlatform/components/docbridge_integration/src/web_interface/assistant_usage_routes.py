"""The Knovas Assistent's usage and the way back from a pseudonym, on the settings page (PMVP-26).

What ``/settings`` shows of the language model Knovas hosts (provider ``knovas_llm``), and one address:

- the card "Verbrauch des Knovas Assistenten", for the signed-in person: their own requests and tokens of the
  running and of the last calendar month (``identity.assistant_usage.UsageStore.of_person``, with the signed-in
  person only). Drawn while the provider ``knovas_llm`` is chosen, or while one of the two months holds usage.
- the card "Knovas LLM: Verbrauch und Pseudonyme", for administrators only: the installation's sum of the same two
  months (``of_installation``: numbers, never a person; no page lists the usage of each person), and the form
  "Pseudonym aufloesen".
- ``POST /settings/pseudonym`` (``assistant_usage.resolve_pseudonym``): the form's address. An administrator gives a
  pseudonym and reads the person it belongs to, or "nicht gefunden" (``identity.pseudonyms.resolve``). Every call
  writes one row to the audit log, whatever its result: found, not found, refused (not an administrator), aborted
  (not a pseudonym, or the form had expired) and error. When that row cannot be written, nothing is resolved or
  shown. The result is drawn on the settings page itself, never put into an address.

Who sees what is the planner's assumption of PMVP-26 (a person their own usage, an administrator the sum only); it
is kept in ``page_values`` and in the two read methods of the store, so it is one place to change.

The form: a hidden ``csrf_token`` field, checked here before anything is compared; app.py exempts this endpoint from
its header gate for that reason (as the assistant's other forms).

Logs: results and error types only. Never a pseudonym, a person, an id or a count of one person's usage.

This file is ASCII-only: umlauts are backslash-u escapes.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import Blueprint, abort, request

logger = logging.getLogger(__name__)

MONTHS = ("Januar", "Februar", "M\u00e4rz", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember")

UNAVAILABLE_TEXT = "Der Verbrauch kann gerade nicht geladen werden."
EXPIRED_TEXT = "Formular ist abgelaufen. Bitte erneut versuchen."
REFUSED_TEXT = "Nur f\u00fcr Administratoren."
NOT_FOUND_TEXT = "Nicht gefunden: Keine Person dieser Installation hat dieses Pseudonym."
NOT_A_PSEUDONYM_TEXT = "Das ist kein Pseudonym: Erwartet werden 64 Zeichen aus 0 bis 9 und a bis f."
ERROR_TEXT = "Die Aufl\u00f6sung ist gerade nicht m\u00f6glich."
ERROR_REASON_TEXT = {
    "no_settings_key": ("Die Aufl\u00f6sung ist nicht m\u00f6glich: Der Schl\u00fcssel der Installation f\u00fcr Geheimnisse "
                        "(PLATFORM_SETTINGS_KEY) fehlt."),
    "not_readable": ("Die Aufl\u00f6sung ist nicht m\u00f6glich: Das Geheimnis f\u00fcr Pseudonyme l\u00e4sst sich mit dem Schl\u00fcssel "
                     "dieser Installation nicht \u00f6ffnen."),
}
AUDIT_TEXT = ("Die Aufl\u00f6sung wurde nicht ausgef\u00fchrt: Der Eintrag im Audit-Log konnte nicht geschrieben werden. "
              "Bitte sp\u00e4ter erneut versuchen.")

#: The HTTP status of the page for each result of ``identity.pseudonyms.resolve``.
STATUS = {"found": 200, "not_found": 200, "refused": 403, "aborted": 400, "error": 503}


def number(value: int) -> str:
    """A count as people in the firm read it: 12\u2019345."""
    return f"{int(value):,}".replace(",", "\u2019")


def usage_line(usage: Any) -> str:
    """One span's usage in words: requests, tokens in, tokens out."""
    requests_ = "1 Anfrage" if usage.requests == 1 else f"{number(usage.requests)} Anfragen"
    return (f"{requests_} \u00b7 {number(usage.input_tokens)} Tokens hinein \u00b7 "
            f"{number(usage.output_tokens)} Tokens heraus")


def two_months(read: Callable[..., Any], today: date) -> Tuple[List[Dict[str, str]], bool]:
    """``(rows, any usage)``: the running and the last calendar month as the page lists them, read with
    ``read(start=, end=)``."""
    from identity.assistant_usage import month_before, month_of

    rows: List[Dict[str, str]] = []
    used = False
    for (start, end), word in ((month_of(today), "laufender Monat"), (month_before(today), "letzter Monat")):
        usage = read(start=start, end=end)
        used = used or usage.requests > 0
        rows.append({"label": f"{MONTHS[start.month - 1]} {start.year} ({word})", "text": usage_line(usage)})
    return rows, used


def _is_admin(person: Any) -> bool:
    return person is not None and "admin" in (getattr(person, "roles", ()) or ())


def page_values(gate: Any, settings: Any, *, today: Optional[date] = None) -> Dict[str, Any]:
    """The settings page's values for the two cards: ``assistant_usage`` (the signed-in person's; None: no card)
    and ``assistant_usage_admin`` (the installation's sum, administrators only; None: no card). Each is
    ``{"months": [{"label", "text"}], "unavailable": <text or "">}``. Never raises: usage that cannot be read
    says so on its card."""
    from assistant import providers
    from identity.assistant_usage import UsageStore, local_today

    values: Dict[str, Any] = {"assistant_usage": None, "assistant_usage_admin": None}
    if gate is None:
        return values
    try:
        person = gate.current_user()
    except Exception as exc:  # noqa: BLE001 - the page still loads
        logger.warning("Verbrauch: the signed-in person is not readable (%s)", type(exc).__name__)
        return values
    if person is None:
        return values
    try:
        chosen = providers.chosen_provider(settings.value(providers.SETTING_PROVIDER)) if settings else None
    except Exception as exc:  # noqa: BLE001 - an unreadable setting draws no card for it
        logger.warning("Verbrauch: the provider is not readable (%s)", type(exc).__name__)
        chosen = None
    day = today or local_today()
    try:
        store = UsageStore(gate.connection())
        months, used = two_months(lambda **span: store.of_person(person.id, **span), day)
        if used or chosen == providers.PROVIDER_KNOVAS_LLM:
            values["assistant_usage"] = {"months": months, "unavailable": ""}
        if _is_admin(person):
            total, _ = two_months(store.of_installation, day)
            values["assistant_usage_admin"] = {"months": total, "unavailable": ""}
    except Exception as exc:  # noqa: BLE001 - a plain line on the card, never a 500
        logger.warning("Verbrauch: usage is not readable (%s)", type(exc).__name__)
        if chosen == providers.PROVIDER_KNOVAS_LLM:
            values["assistant_usage"] = {"months": [], "unavailable": UNAVAILABLE_TEXT}
        if _is_admin(person):
            values["assistant_usage_admin"] = {"months": [], "unavailable": UNAVAILABLE_TEXT}
    return values


def create_assistant_usage_blueprint(*, gate: Any, settings: Callable[[], Any], csrf_valid: Callable[[str], bool],
                                     render: Callable[..., Any]) -> Blueprint:
    """The blueprint of the form "Pseudonym aufloesen".

    Args:
        gate: the identity gate (the signed-in person and the request's database connection).
        settings: gives the installation's ``platform_settings.Resolver`` (its ``box`` opens the secret).
        csrf_valid: the app's check of a submitted form token.
        render: draws the settings page: ``render(status=..., pseudonym_result={"kind", "text"})``.
    """
    from identity import pseudonyms

    bp = Blueprint("assistant_usage", __name__)

    def shown(kind: str, text: str, status: int):
        return render(status=status, pseudonym_result={"kind": kind, "text": text})

    @bp.route("/settings/pseudonym", methods=["POST"])
    def resolve_pseudonym():
        person = gate.current_user()
        if person is None:  # the identity gate answers before this route does
            abort(401)
        typed = request.form.get("pseudonym", "")
        conn = gate.connection()
        box = getattr(settings(), "box", None)
        try:
            if _is_admin(person) and not csrf_valid(str(request.form.get("csrf_token", "") or "")):
                pseudonyms.record_aborted(conn, actor=person, pseudonym=typed, reason="form_expired")
                return shown("aborted", EXPIRED_TEXT, 400)
            # Anyone else is refused by resolve itself, which writes that row too.
            resolution = pseudonyms.resolve(conn, box, actor=person, pseudonym=typed)
        except pseudonyms.AuditNotWritten:
            return shown("error", AUDIT_TEXT, 503)
        status = STATUS.get(resolution.result, 503)
        if resolution.result == pseudonyms.FOUND and resolution.person is not None:
            who = resolution.person
            name = who.display_name or who.email
            text = (f"Das Pseudonym geh\u00f6rt zu {name} ({who.email})." if who.display_name and who.email
                    else f"Das Pseudonym geh\u00f6rt zu {name}.")
        elif resolution.result == pseudonyms.NOT_FOUND:
            text = NOT_FOUND_TEXT
        elif resolution.result == pseudonyms.REFUSED:
            text = REFUSED_TEXT
        elif resolution.result == pseudonyms.ABORTED:
            text = NOT_A_PSEUDONYM_TEXT
        else:
            text = ERROR_REASON_TEXT.get(resolution.reason, ERROR_TEXT)
        return shown(resolution.result, text, status)

    return bp


__all__ = ("AUDIT_TEXT", "EXPIRED_TEXT", "NOT_A_PSEUDONYM_TEXT", "NOT_FOUND_TEXT", "REFUSED_TEXT",
           "create_assistant_usage_blueprint", "number", "page_values", "two_months", "usage_line")
