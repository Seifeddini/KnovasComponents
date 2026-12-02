"""The tenant's sync overview (SS-1220, DEC-0094 option C).

One list, read when the page is read, of every component the Platform already
stores, plus two local rows and no others:

- «nicht angemeldet» for the Knovas Connector when this process already holds
  the local connector client and no ``knovas_connector`` row exists;
- the same for the Platform's own GitHub sync (``brain_sync``) when that
  extension exists and no ``github_runner`` row exists.

Anything else that has not enrolled stays missing. The flags are booleans the
process already knows. This module never calls a component, a site or the
Brain. ``state_of`` is used as it is; its thresholds are not changed here.

A red or yellow state carries one German sentence saying what to do next.
Protocol 2.0's declaration, when a component sent one, is summarised for its
page: kinds, actions, which conformance properties passed, the two hashes, and
whether reading, fetching or writing back is offered.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Mapping, Optional

from builder import components as C
from builder import protocol_v2 as V2

#: The flag name a caller passes, and the component kind a stored row of it suppresses the local row.
#: A kind not listed here is never invented (DEC-0094).
LOCAL_ROWS = (
    {"flag": "knovas_connector", "kind": "knovas_connector", "name": "Knovas Connector"},
    {"flag": "brain_sync", "kind": "github_runner", "name": "Sync von GitHub"},
)
#: Event codes that are not an error to show next to a degraded component.
_QUIET_EVENTS = frozenset({
    "enrol.token_issued", "enrolled", "token.rotated", "state.online", "state.degraded", "state.offline",
    "run.requested", "run.started", "run.finished", "command.delivered", "command.done", "paused", "resumed",
    "schedule.changed", "config.changed", "check.requested", "auto_apply.on", "auto_apply.off",
    "plan.approved", "plan.rejected",
})
PROPERTY_LABELS = {
    "replay_changes_nothing": "Wiederholen ändert nichts",
    "deletion_guard": "Löschschutz",
    "preview_equals_receipt": "Vorschau entspricht der Quittung",
    "exactly_once": "Genau einmal",
    "permit_refusals": "Abgewiesene Freigaben",
    "no_credential_leaves_site": "Kein Zugang verlässt den Standort",
    "review_outcome": "Prüfung in der Quelle",
}
_SEVERITY = {"online": "good", "degraded": "warning", "paused": "warning", "pending": "warning",
             "unenrolled": "warning", "offline": "critical", "revoked": "critical"}


def _entry(code: str) -> dict:
    from builder import codes

    return codes.describe(code)


def _failing_checks(component: Mapping[str, Any]) -> list[str]:
    out = []
    for item in (component.get("source_checks") or {}).values():
        code = item.get("code") if isinstance(item, Mapping) else None
        if code and code != "source.ok" and code not in out:
            out.append(str(code))
    return out


def _error_codes(events: Iterable[Mapping[str, Any]]) -> list[str]:
    out = []
    for event in events or []:
        code = str(event.get("code") or "")
        if code and code not in _QUIET_EVENTS and code not in out:
            out.append(code)
        if len(out) == 5:
            break
    return out


def _since(events: Iterable[Mapping[str, Any]], code: str) -> Optional[str]:
    for event in events or []:
        if event.get("code") == code and event.get("at"):
            return str(event["at"])
    return None


def reason(component: Mapping[str, Any], now: dt.datetime, limits: Mapping[str, Any], *,
           events: Optional[Iterable[Mapping[str, Any]]] = None) -> dict:
    """Why the component is in its state, and the one German sentence of what to do when it is not healthy.

    The state comes from ``state_of`` unchanged. ``events`` are the component's own, newest first, codes only."""
    state = C.state_of(component, now, limits)
    name = component.get("name") or "Die Komponente"
    seen = C._moment(component.get("last_heartbeat_at"))
    found = _entry(_code_for(component, state))
    text, fix = _cause(component, state, now, limits, events or [], name, seen)
    return {"state": state, "state_label": C.STATES[state], "code": found["code"], "title": found["title"],
            "text": text, "fix": fix, "severity": _SEVERITY[state]}


def _code_for(component: Mapping[str, Any], state: str) -> str:
    if state == "offline" and component.get("transport") == "link" \
            and (component.get("telemetry") or {}).get("state") == "offline":
        return "component_unreachable"
    if state == "degraded" and C.is_link(component):
        return "link_probe_stale"
    if state == "degraded" and (int(component.get("open_errors") or 0) > 0 or _failing_checks(component)):
        return "component_degraded"
    return {
        "online": "component_online", "offline": "component_offline", "degraded": "component_degraded_unnamed",
        "paused": "component_paused", "pending": "component_pending", "revoked": "component_revoked",
    }[state]


def _cause(component: Mapping[str, Any], state: str, now: dt.datetime, limits: Mapping[str, Any],
           events: Iterable[Mapping[str, Any]], name: str, seen: Optional[dt.datetime]) -> tuple[str, str]:
    if state == "online":
        return (f"{name} meldet sich, ohne offene Fehler.", "")
    if state == "paused":
        return (f"{name} ist pausiert.",
                "«Fortsetzen» auf der Seite der Komponente, wenn sie wieder laufen soll.")
    if state == "pending":
        return (f"{name} wartet auf die Anmeldung.",
                "Die Komponente mit dem Einmal-Token anmelden. Ist es weg oder abgelaufen, «Neues Einmal-Token» erzeugen.")
    if state == "revoked":
        return (f"{name} ist widerrufen.",
                "Die Zeile löschen oder die Komponente neu anmelden. Das alte Zertifikat gilt nicht mehr.")
    if state == "offline" and component.get("transport") == "link" \
            and (component.get("telemetry") or {}).get("state") == "offline":
        return (f"Knovas Link erreicht {name} am Standort nicht.",
                "Am Standort «docker compose ps» der Komponente prüfen und sie neu starten.")
    if state == "offline":
        if seen is None:
            text = f"{name} hat sich noch nie gemeldet."
        else:
            minutes = int((now - seen).total_seconds() // 60)
            text = f"{name} ist offline: kein Herzschlag seit {C._duration(minutes)}."
        return (text, "Am Standort «docker compose ps» und «docker compose logs» prüfen, und ob der Rechner die "
                      "Plattform erreicht. Sonst die Komponente neu anmelden.")
    if state == "degraded" and C.is_link(component):
        minutes = int(limits.get("link_probe_minutes", 10))
        probed = C.probe_ok_at(component)
        if probed is None:
            text = f"{name} meldet sich, eine gelungene Probe fehlt aber."
        else:
            age = int((now - probed).total_seconds() // 60)
            text = (f"{name} meldet sich, die letzte gelungene Probe ist {C._duration(age)} her "
                    f"(erlaubt sind {minutes} Minuten).")
        return (text, "Auf der Seite des Standorts «Jetzt prüfen». Bleibt es gelb, die ausgehende Verbindung des "
                      "Standorts zu Knovas prüfen.")
    errors = int(component.get("open_errors") or 0)
    codes = _failing_checks(component) or _error_codes(events)
    since_at = C._moment(_since(events, "state.degraded")) or seen
    if since_at is None:
        when = ""
    else:
        minutes = int((now - since_at).total_seconds() // 60)
        when = f" Seit {C._duration(minutes)}." if minutes else " Seit dem letzten Herzschlag."
    if errors or codes:
        listed = ", ".join(codes) if codes else "ohne Fehlercode"
        text = f"{name} ist eingeschränkt: {errors} offene Fehler ({listed}).{when}"
        first = C.CHECK_TEXTS.get(codes[0]) if codes else None
        fix = first or ("Die Codes auf der Seite der Komponente ansehen und den dort genannten Schritt ausführen, "
                        "danach «Verbindung prüfen».")
        return (text, fix)
    return (f"{name} meldet den Zustand eingeschränkt, ohne einen Fehlercode.{when}",
            "«docker compose logs» der Komponente am Standort ansehen und sie neu starten, wenn sie nicht weiterkommt.")


def unenrolled_reason(name: str) -> dict:
    """The local row DEC-0094 adds. Not a ``state_of`` state: there is no stored component."""
    found = _entry("component_unenrolled")
    return {"state": "unenrolled", "state_label": "nicht angemeldet", "code": found["code"], "title": found["title"],
            "text": f"{name} ist nicht angemeldet. Der Dienst ist auf dieser Plattform da, ohne eine Zeile in der Registrierung.",
            "fix": "«Anmelden» vergibt das Einmal-Token von heute. Die Komponente meldet sich damit selbst an.",
            "severity": "warning"}


def _hash(value: Any) -> Optional[str]:
    if isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value):
        return value
    return None


def declaration_panel(component: Optional[Mapping[str, Any]]) -> dict:
    """What the component page shows of a protocol 2.0 declaration. Hashes, codes and booleans only.

    Offers are computed by ``protocol_v2`` and only while ``BUILDER_PROTOCOL_V2`` is on. A declaration the schema
    refused is named by its field and offers nothing."""
    refused = ((component or {}).get("telemetry") or {}).get("declaration_refused")
    found = V2.declaration_of(component)
    if found is None:
        why = (f"Die Anmeldung entspricht dem Protokoll nicht ({refused})." if refused
               else "Die Komponente hat sich nicht mit Protokoll 2 angemeldet.")
        return {"declared": False, "refused": refused or None, "text": why, "properties": [], "actions": [],
                "offers": [], "package_sha256": None, "report_sha256": None, "source_kind": None, "streams": []}
    kind = found.get("source_kind")
    passed = list((found.get("conformance") or {}).get("passed") or [])
    properties = [{"name": name, "label": PROPERTY_LABELS.get(name, name), "passed": name in passed}
                  for name in V2.PROPERTIES]
    offers = _offers(kind, component)
    return {"declared": True, "refused": None, "text": "", "source_kind": kind,
            "streams": list(found.get("streams") or []),
            "package_sha256": _hash(found.get("package_sha256")),
            "report_sha256": _hash((found.get("conformance") or {}).get("report_sha256")),
            "suite": (found.get("conformance") or {}).get("suite"),
            "properties": properties, "actions": V2.actions_of(kind, component) if V2.enabled() else [],
            "offers": offers}


def _offers(kind: Any, component: Mapping[str, Any]) -> list[dict]:
    if not V2.enabled():
        why = "Protokoll 2 ist auf dieser Plattform aus: die Anmeldung wird nicht fürs Lesen oder Schreiben verwendet."
        return [{"name": name, "offered": False, "why": why} for name in ("Lesen", "Abrufen", "Zurückschreiben")]
    pairs = (("Lesen", V2.read_reason(kind, component)),
             ("Abrufen", V2.fetch_reason(kind, component)),
             ("Zurückschreiben", V2.write_reason(kind, component)))
    return [{"name": name, "offered": why is None, "why": why or ""} for name, why in pairs]


def read_lines(sources: Iterable[Mapping[str, Any]], now: dt.datetime) -> list[dict]:
    """Per source: when it was last read successfully, against its mappings' freshness window."""
    out = []
    for source in sources or []:
        last = C._moment(source.get("last_read_ok_at"))
        window = source.get("freshness")
        limit = C._window(window)
        stale = bool(limit is not None and (last is None or now - last > limit))
        if last is None:
            when = "noch nie gelesen"
        else:
            when = f"zuletzt gelesen vor {C._duration(int((now - last).total_seconds() // 60))}"
        text = f"{when}, erlaubt sind {window}" if window else when
        out.append({"name": source.get("name") or source.get("key"), "key": source.get("key"),
                    "last_read_ok_at": source.get("last_read_ok_at"), "window": window, "stale": stale, "text": text,
                    "mappings": source.get("mappings") or 0})
    return out


def held_removal_alerts(components: Iterable[Mapping[str, Any]], held: Mapping[str, list]) -> list[dict]:
    """Every plan the deletion guard still holds, at once, as an alert with approve and reject.

    Counts and the mapping's key only. A plan held for less than a day is included; the older warning from
    ``components.alerts`` stays as it is."""
    names = {str(c.get("id")): c.get("name") for c in components}
    out = []
    for cid, plans in (held or {}).items():
        for plan in plans or []:
            if plan.get("state") != "held":
                continue
            retire = plan.get("retire") or {}
            count = sum(int(n) for n in retire.values() if isinstance(n, int) and not isinstance(n, bool))
            name = names.get(str(cid)) or "Komponente"
            mapping = plan.get("mapping") or "–"
            found = _entry("held_removal")
            out.append({"component": str(cid), "name": name, "code": "held_removal", "severity": "warning",
                        "title": found["title"], "fix": found["fix"], "plan_id": plan.get("id"), "mapping": mapping,
                        "count": count,
                        "text": f"{name}: {count} Entfernungen der Zuordnung {mapping} warten auf Freigabe."})
    return out


def _local_rows(components: Iterable[Mapping[str, Any]], local: Mapping[str, Any]) -> list[dict]:
    present = {str(c.get("kind")) for c in components}
    rows = []
    for spec in LOCAL_ROWS:
        if not local.get(spec["flag"]) or spec["kind"] in present:
            continue
        why = unenrolled_reason(spec["name"])
        rows.append({"id": None, "name": spec["name"], "kind": spec["kind"],
                     "kind_label": C.KINDS.get(spec["kind"], {}).get("short", spec["kind"]),
                     "site": "diese Plattform", "version": None, "digest": None, "state": "unenrolled",
                     "state_label": why["state_label"], "reason": why, "last_heartbeat_at": None, "last_run": None,
                     "held": 0, "reads": [], "enrol": {"kind": spec["kind"]}, "local": True, "open_errors": 0})
    return rows


def _digest(component: Mapping[str, Any]) -> Optional[str]:
    return _hash((V2.declaration_of(component) or {}).get("package_sha256"))


def build(components: Iterable[Mapping[str, Any]], *, runs: Mapping[str, list], held: Mapping[str, list],
          events: Mapping[str, list], sources: Mapping[str, list], local: Optional[Mapping[str, Any]],
          now: dt.datetime, limits: Mapping[str, Any], proposals: Optional[Iterable[Mapping[str, Any]]] = None,
          proposals_url: Optional[str] = None) -> dict:
    """The overview. ``components`` are already observed rows (heartbeats and adapter results the caller has).

    ``local`` is ``{"knovas_connector": bool, "brain_sync": bool}``. Missing or false adds no row."""
    components = list(components)
    local = local or {}
    rows = []
    freshness = []
    for component in components:
        cid = str(component.get("id"))
        why = reason(component, now, limits, events=events.get(cid) or [])
        mine = list(sources.get(cid) or [])
        reads = read_lines(mine, now)
        for source in mine:
            if source.get("freshness"):
                freshness.append({"component": cid, "name": source.get("name") or source.get("key"),
                                  "last_ok_at": source.get("last_read_ok_at"), "window": source.get("freshness")})
        base = C.row(component, list(runs.get(cid) or []), list(held.get(cid) or []), now, limits)
        rows.append({**base, "reason": why, "reads": reads, "digest": _digest(component), "enrol": None, "local": False,
                     "state_label": why["state_label"]})
    rows.extend(_local_rows(components, local))
    alerts = held_removal_alerts(components, held) + C.alerts(
        components, runs, held, now, limits, proposals=proposals, freshness=freshness, proposals_url=proposals_url)
    alerts = sorted(alerts, key=lambda a: ({"critical": 0, "warning": 1}[a["severity"]], str(a["name"])))
    order = {"critical": 0, "warning": 1, "good": 2}
    rows.sort(key=lambda r: (order[r["reason"]["severity"]], str(r["name"]).lower()))
    return {"rows": rows, "alerts": alerts, "limits": dict(limits)}
