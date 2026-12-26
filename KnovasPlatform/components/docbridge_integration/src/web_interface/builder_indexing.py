"""«Indexierung» in the Builder (SS-1718, BET-2026-11-brain-builder): manage document indexing and see its speed and
health from the one shell.

Siran, 20 Dec 2026: "manage indexing from the builder in the platform and also observe its speed and health from
there"; no second-person confirmation for changes, start or stop. So this is the admin Ingestion tab's write path
(``apply_profile``, ``execute_stop``) without ``run_guarded``: the role check stays (admin or ingestion_manager) and
every write is audited as before.

JSON under /builder/api/indexing, read by shell.js's «Indexierung» step:

    GET  /state             profile, versions, presets, run state, coverage, reasons, throughput, verdict, checks
    POST /profile           schedule, throughput, paused, folders (path, recursive, access groups)
    POST /start, /stop      the sync
    POST /restore/<v>       an earlier version becomes the current one
    GET  /folders?root=     one level of folders below root (the connector's /discover)
    GET  /document?q=       «Datei finden»: what the connector knows about files whose path contains q
    GET  /log               who changed, started or stopped what (the audit log)
    GET  /support           a support bundle: profile without values, run state and counts

Document names stay out of logs (GI-DATA-02): a path is answered to the person who asked and never logged.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional

from flask import Blueprint, current_app, jsonify, request

from identity import audit
from identity import ingestion_presets as presets
from identity.ingestion_compiler import (IngestionProfile, ProfileError, SourceFolder, check_windows, compile_profile,
                                         redact_for_support)
from identity.ingestion_profiles import IngestionProfileRepository, profile_to_json
from knovas_connector_client import KnovasConnectorError, advertised_capabilities
from web_interface.admin_ingestion import apply_profile, child_folders, execute_stop

logger = logging.getLogger(__name__)

ROLES = frozenset({"admin", "ingestion_manager"})

#: What a Knovas Connector advertises when it reads several time windows (``windows`` in the sync config).
WINDOWS_CAPABILITY = "sync_windows_v1"
SCHEDULE_LABELS = {"continuous": "Immer", "nightly": "Nachts (19–06 Uhr)", "manual": "Nur von Hand"}
THROUGHPUT_LABELS = {"gentle": "Schonend", "normal": "Normal", "fast": "Schnell"}

STATE_LABELS = {
    "running": "läuft", "idle": "bereit", "not_running": "angehalten", "stopped": "angehalten",
    "paused_outside_window": "wartet aufs Zeitfenster", "rate_limited": "gebremst", "worker_stopped": "gestört",
    "disabled": "pausiert", "completed": "fertig", "error": "gestört",
}

REASONS = (   # key in the connector's not_indexed, label, what to do
    ("retrying", "Text nicht lesbar, wird erneut versucht", "Wird beim nächsten Lauf wiederholt."),
    ("partial", "Nur teilweise erkannt (Scan-Seiten fehlen)", "Wird nachgeholt, sobald Texterkennung frei ist."),
    ("unconvertible", "Dateiformat nicht lesbar", "Datei prüfen oder als PDF ablegen."),
    ("skipped_other", "Übersprungen", "Im Support-Paket nachsehen."),
)


def _iso(value: Any) -> Optional[str]:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat(timespec="seconds")
    return str(value) if value else None


def _age_seconds(text: Any) -> Optional[float]:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - value).total_seconds()


def presets_view() -> dict:
    return {
        "schedule": [{"key": k, "label": SCHEDULE_LABELS[k], "window": v.get("window")}
                     for k, v in presets.SCHEDULE_PRESETS.items()],
        "throughput": [{"key": k, "label": THROUGHPUT_LABELS[k],
                        "per_minute": v["max_ingestion_requests_per_minute"],
                        "per_hour": v["max_ingestion_requests_per_minute"] * 60}
                       for k, v in presets.THROUGHPUT_PRESETS.items()],
    }


#: The connector limits a person's requests (10 at once, one more every 5 s; GI-RC-02). A few saves in a row spend that,
#: and the next read is a 429: not «antwortet nicht» (20 Dec 2026).
BUSY = "Der Knovas Connector bremst gerade Anfragen (viele in kurzer Zeit). In ein paar Sekunden «Neu lesen»."
#: How long a status answer is reused for the reads of the step, so a click does not spend the connector's budget.
STATUS_REUSE_SECONDS = 10.0
#: How old a reused answer may be when the connector says 429.
STATUS_STALE_SECONDS = 120.0


def summarize(status: Optional[Mapping[str, Any]], profile: Optional[IngestionProfile], *,
              connector: bool, error: Optional[str], pushed: bool) -> dict:
    """The connector's status in the words of the tabs: run, coverage, reasons, throughput, verdict, checks."""
    out: dict[str, Any] = {"connector": connector, "status_error": error}
    if not connector:
        out["verdict"] = {"level": "bad", "text": "An dieser Plattform ist kein Knovas Connector angeschlossen."}
        out["checks"] = []
        return out
    if status is None and error == BUSY:
        out["verdict"] = {"level": "warn", "text": BUSY}
        out["checks"] = [{"name": "Erreichbar", "ok": True, "text": "bremst gerade Anfragen"}]
        return out
    if status is None:
        out["verdict"] = {"level": "bad", "text": "Der Knovas Connector antwortet nicht."}
        out["checks"] = [{"name": "Erreichbar", "ok": False, "text": error or "keine Antwort"}]
        return out
    state = str(status.get("scheduler_state") or status.get("current_status") or "not_running")
    ds = status.get("document_sync") or {}
    total = int(ds.get("total") or 0)
    synced = int(ds.get("synced") or 0)
    waiting = int(ds.get("pending") or 0) + int(ds.get("modified") or 0)
    tp = dict(status.get("throughput") or {})
    if profile is not None:
        preset = presets.THROUGHPUT_PRESETS.get(profile.throughput) or {}
        tp["limit_per_minute"] = preset.get("max_ingestion_requests_per_minute")
    per_minute = tp.get("per_minute")
    out["run"] = {
        "state": state, "label": STATE_LABELS.get(state, state),
        "worker_alive": bool(status.get("worker_alive")),
        "last_run_at": status.get("last_run_at"),
        "last_error": status.get("last_worker_error"),
        "total": total, "done": synced, "waiting": waiting,
        "minutes_left": (round(waiting / per_minute) if per_minute and waiting else None),
        "subfolders": (ds.get("subfolder_progress") or None),
    }
    out["coverage"] = {
        "total": total, "synced": synced, "pending": int(ds.get("pending") or 0),
        "modified": int(ds.get("modified") or 0), "excluded_max_age": int(ds.get("excluded_max_age") or 0),
        "share": round(synced / total, 4) if total else None,
        # Per folder, by the profile's order (the connector reports the sync body's source index); None from an older
        # connector or before a first full pass.
        "sources": ([{"index": int(r.get("index") or 0), "total": int(r.get("total") or 0),
                      "synced": int(r.get("synced") or 0),
                      "waiting": int(r.get("pending") or 0) + int(r.get("modified") or 0)}
                     for r in ds.get("sources") or [] if isinstance(r, Mapping)] or None),
    }
    counts = dict(status.get("not_indexed") or {})
    reasons = [{"key": k, "label": label, "count": int(counts.get(k) or 0), "action": action}
               for k, label, action in REASONS if counts.get(k)]
    if out["coverage"]["excluded_max_age"]:
        reasons.append({"key": "too_old", "label": "Älter als die eingestellte Grenze",
                        "count": out["coverage"]["excluded_max_age"], "action": "Grenze unter «Quellen» anpassen."})
    held = status.get("removals_held") or {}
    if int(held.get("count") or 0) and not held.get("approved"):
        reasons.append({"key": "removals_held", "label": "Entfernen wartet auf Freigabe",
                        "count": int(held.get("count") or 0),
                        "action": "Unter «Lauf» freigeben."})
    out["reasons"] = reasons
    out["reasons_reported"] = "not_indexed" in status
    out["throughput"] = tp or None
    extraction = status.get("extraction") or {}
    outdated = int(extraction.get("outdated") or 0)
    last_success_age = _age_seconds(tp.get("last_success_at"))
    checks = [
        {"name": "Erreichbar", "ok": True, "text": "antwortet"},
        {"name": "Arbeitet", "ok": state != "worker_stopped" and not status.get("last_worker_error"),
         "text": "ja" if state != "worker_stopped" and not status.get("last_worker_error") else "Fehler im Ablauf"},
        {"name": "Profil übertragen", "ok": pushed, "text": "aktuell" if pushed else "noch nicht beim Connector"},
        {"name": "Extraktor aktuell", "ok": outdated == 0,
         "text": "ja" if outdated == 0 else f"{outdated} Dokumente mit älterer Extraktion"},
    ]
    if "throughput" in status:
        checks.append({"name": "Zuletzt erfolgreich",
                       "ok": last_success_age is not None and last_success_age < 24 * 3600 or not waiting,
                       "text": tp.get("last_success_at") or "seit dem Neustart nichts gesendet"})
    out["checks"] = checks
    failing = [c for c in checks if not c["ok"]]
    if any(c["name"] == "Arbeitet" for c in failing):
        verdict = {"level": "bad", "text": "Die Indexierung ist gestört."}
    elif failing or sum(r["count"] for r in reasons if r["key"] in ("retrying", "unconvertible")):
        verdict = {"level": "warn", "text": "Läuft, aber etwas braucht Aufmerksamkeit."}
    elif state in ("paused_outside_window", "disabled", "not_running", "stopped"):
        verdict = {"level": "ok", "text": "Alles in Ordnung. Läuft gerade nicht (" + STATE_LABELS.get(state, state) + ")."}
    else:
        verdict = {"level": "ok", "text": "Alles in Ordnung."}
    out["verdict"] = verdict
    return out


def merge_profile(current: Optional[IngestionProfile], body: Mapping[str, Any]) -> IngestionProfile:
    """The current profile with what the Builder changes: schedule, throughput, paused, the folders (path, recursive,
    access groups). A folder kept keeps its document fields, so nothing is re-sent."""
    base = current or IngestionProfile(identifier_prefix=str(body.get("identifier_prefix") or "dokumente"), sources=[])
    schedule = str(body.get("schedule") or base.schedule)
    throughput = str(body.get("throughput") or base.throughput)
    if schedule not in presets.SCHEDULE_PRESETS:
        raise ProfileError("Unbekanntes Zeitfenster.")
    if throughput not in presets.THROUGHPUT_PRESETS:
        raise ProfileError("Unbekanntes Tempo.")
    sources = list(base.sources)
    if "folders" in body:
        before = {s.path: s for s in base.sources}
        sources = []
        for f in body.get("folders") or []:
            if not isinstance(f, Mapping):
                raise ProfileError("Ein Ordner fehlt.")
            path = str(f.get("path") or "").strip()
            if not path:
                raise ProfileError("Ein Ordner hat keinen Pfad.")
            old = before.get(path)
            groups = tuple(str(g) for g in (f.get("access_groups") if "access_groups" in f
                                             else (old.access_groups if old else ())) or ())
            recursive = bool(f.get("recursive", old.recursive if old else True))
            if old is not None:
                sources.append(SourceFolder(path=path, recursive=recursive, access_groups=groups, fields=old.fields,
                                            field_templates=old.field_templates, metadata_fields=old.metadata_fields))
            else:
                sources.append(SourceFolder(path=path, recursive=recursive, access_groups=groups))
    windows = base.windows
    if "windows" in body:
        given = body.get("windows") or []
        windows = tuple((w["start_local"], w["end_local"]) for w in check_windows(given)) if given else ()
    if windows and presets.SCHEDULE_PRESETS[schedule]["mode"] != "continuous":
        raise ProfileError("Eigene Zeitfenster gibt es nur für einen laufenden Zeitplan, nicht für «Nur von Hand».")
    data = {k: getattr(base, k) for k in base.__dataclass_fields__}
    data.update(schedule=schedule, throughput=throughput, sources=sources, windows=windows,
                paused=bool(body.get("paused", base.paused)))
    return IngestionProfile(**data)


def create_indexing_blueprint(gate, *, rc_client_factory: Optional[Callable[[], Any]],
                              brain_client_factory: Optional[Callable[[], Any]] = None,
                              signed_store: Optional[Callable[[], Any]] = None,
                              tenant_provider: Optional[Callable[[], Any]] = None):
    bp = Blueprint("builder_indexing", __name__, url_prefix="/builder/api/indexing")

    def _refuse(text: str, status: int):
        return jsonify({"success": False, "error": text}), status

    @bp.before_request
    def _gate():
        user = gate.current_user()
        if user is None:
            return _refuse("Nicht angemeldet.", 401)
        if not (ROLES & set(getattr(user, "roles", ()) or ())):
            return _refuse("Die Indexierung verwalten Administratoren und Ingestion-Verantwortliche.", 403)
        return None

    def _rc():
        return rc_client_factory() if rc_client_factory is not None else None

    last_status: dict = {"at": 0.0, "value": None, "stale": False}

    def _status(rc, *, fresh: bool = False):
        """The connector's status, reused for STATUS_REUSE_SECONDS. A 429 gives the last answer (up to
        STATUS_STALE_SECONDS old) or raises with BUSY: the connector is there, it only limits requests."""
        now = time.monotonic()
        if (not fresh and not last_status["stale"] and last_status["value"] is not None
                and now - last_status["at"] < STATUS_REUSE_SECONDS):
            return last_status["value"]
        try:
            value = rc.status()
        except KnovasConnectorError as exc:
            if getattr(exc, "status", None) == 429:
                if last_status["value"] is not None and now - last_status["at"] < STATUS_STALE_SECONDS:
                    return last_status["value"]
                raise KnovasConnectorError(BUSY, status=429) from None
            raise
        last_status.update(at=now, value=value, stale=False)
        return value

    def _no_connector():
        return _refuse("An dieser Plattform ist kein Knovas Connector angeschlossen.", 409)

    def _versions(repo) -> list:
        directory = gate.users()
        names: dict = {}
        out = []
        for v in repo.versions()[:20]:
            who = v.created_by
            if who is not None and who not in names:
                u = directory.get(who) if hasattr(directory, "get") else None
                names[who] = (getattr(u, "display_name", "") or getattr(u, "email", "")) if u else ""
            out.append({"version": v.version, "current": v.is_current, "created_at": _iso(v.created_at),
                        "by": names.get(who, ""), "pushed": v.pushed_at is not None,
                        "schedule": v.profile.schedule, "throughput": v.profile.throughput,
                        "folders": len(v.profile.sources), "paused": v.profile.paused})
        return out

    @bp.route("/state")
    def state():
        repo = IngestionProfileRepository(gate.connection())
        current = repo.current()
        rc = _rc()
        status, error = None, None
        if rc is not None:
            try:
                status = _status(rc, fresh=request.args.get("fresh") == "1")
            except (KnovasConnectorError, PermissionError) as exc:
                error = str(exc)
        out = {
            "success": True,
            "profile": profile_to_json(current.profile) if current else None,
            "version": current.version if current else None,
            "versions": _versions(repo),
            "presets": presets_view(),
            **summarize(status, current.profile if current else None, connector=rc is not None, error=error,
                        pushed=bool(current and current.pushed_at is not None)),
        }
        return current_app.response_class(json.dumps(out, default=str), mimetype="application/json")

    def _apply(profile: IngestionProfile, what: str):
        rc = _rc()
        if rc is None:
            return _no_connector()
        try:
            compiled = compile_profile(profile)
            if compiled.sync_config.get("windows") and WINDOWS_CAPABILITY not in (advertised_capabilities(rc) or ()):
                return _refuse("Der Knovas Connector ist zu alt für mehrere Zeitfenster: zuerst ihn aktualisieren.", 409)
            result = apply_profile({"profile": profile_to_json(profile)}, gate.current_user(),
                                   conn=gate.connection(), rc_client=rc)
        except ProfileError as exc:
            return _refuse(str(exc), 400)
        except (KnovasConnectorError, PermissionError) as exc:
            return _refuse(f"Der Knovas Connector hat das Profil nicht übernommen: {exc}", 502)
        last_status["stale"] = True      # the next read asks again (a 429 then shows the last answer, not an error)
        return jsonify({"success": True, "text": f"{what} (Version {result['version']}).", **result})

    @bp.route("/profile", methods=["POST"])
    def save_profile():
        body = request.get_json(silent=True) or {}
        current = IngestionProfileRepository(gate.connection()).current()
        try:
            profile = merge_profile(current.profile if current else None, body)
        except ProfileError as exc:
            return _refuse(str(exc), 400)
        except (TypeError, ValueError):
            return _refuse("Die Angaben sind unvollständig.", 400)
        return _apply(profile, "Gespeichert und übertragen")

    @bp.route("/restore/<int:version>", methods=["POST"])
    def restore(version: int):
        repo = IngestionProfileRepository(gate.connection())
        old = next((v for v in repo.versions() if v.version == version), None)
        if old is None:
            return _refuse(f"Version {version} gibt es nicht.", 404)
        current = repo.current()
        try:
            # Document fields stay as they are now: a restore from here never re-sends a folder.
            profile = merge_profile(current.profile if current else None, {
                "schedule": old.profile.schedule, "throughput": old.profile.throughput, "paused": old.profile.paused,
                "folders": [{"path": s.path, "recursive": s.recursive, "access_groups": list(s.access_groups)}
                            for s in old.profile.sources]})
        except ProfileError as exc:
            return _refuse(str(exc), 400)
        return _apply(profile, f"Version {version} wiederhergestellt")

    @bp.route("/start", methods=["POST"])
    def start():
        rc = _rc()
        if rc is None:
            return _no_connector()
        try:
            rc.start()
        except (KnovasConnectorError, PermissionError) as exc:
            return _refuse(f"Start fehlgeschlagen: {exc}", 502)
        audit.record(gate.connection(), action="ingestion.started", actor=gate.current_user(),
                     target_type="knovas_connector", target_id="sync", detail={"via": "builder"})
        last_status["stale"] = True
        return jsonify({"success": True, "text": "Indexierung gestartet."})

    @bp.route("/removals/approve", methods=["POST"])
    def approve_removals():
        """Release what the deletion guard holds (SS-1718): the count must be the one the page showed."""
        rc = _rc()
        if rc is None:
            return _no_connector()
        body = request.get_json(silent=True) or {}
        count = body.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            return _refuse("Anzahl fehlt.", 400)
        try:
            rc.approve_removals(count)
        except KnovasConnectorError as exc:
            if exc.status == 409:
                last_status["stale"] = True
                return _refuse("Die Zahl hat sich inzwischen geändert. «Neu lesen» und noch einmal.", 409)
            return _refuse(f"Freigabe fehlgeschlagen: {exc}", 502)
        except PermissionError as exc:
            return _refuse(f"Freigabe fehlgeschlagen: {exc}", 502)
        audit.record(gate.connection(), action="ingestion.removals_approved", actor=gate.current_user(),
                     target_type="knovas_connector", target_id="sync", detail={"count": count, "via": "builder"})
        last_status["stale"] = True
        return jsonify({"success": True, "text": f"{count} Dokumente freigegeben. Der nächste Durchgang entfernt sie."})

    @bp.route("/reextract", methods=["POST"])
    def reextract():
        """Re-extract the documents an older extractor read (SS-1718): the Connector queues them, a few per cycle."""
        rc = _rc()
        if rc is None:
            return _no_connector()
        try:
            answer = rc.requeue_reextract()
        except (KnovasConnectorError, PermissionError) as exc:
            return _refuse(f"Nicht vorgemerkt: {exc}", 502)
        count = int((answer or {}).get("requeued") or 0)
        audit.record(gate.connection(), action="ingestion.reextract_requeued", actor=gate.current_user(),
                     target_type="knovas_connector", target_id="sync", detail={"requeued": count, "via": "builder"})
        last_status["stale"] = True
        return jsonify({"success": True, "text": f"{count} Dokumente zum Neu-Extrahieren vorgemerkt. Der Knovas Connector "
                                                 "arbeitet sie in den nächsten Durchgängen ab."})

    @bp.route("/stop", methods=["POST"])
    def stop():
        rc = _rc()
        if rc is None:
            return _no_connector()
        try:
            execute_stop(gate.current_user(), conn=gate.connection(), rc_client=rc)
        except (KnovasConnectorError, PermissionError) as exc:
            return _refuse(f"Anhalten fehlgeschlagen: {exc}", 502)
        last_status["stale"] = True
        return jsonify({"success": True, "text": "Indexierung angehalten."})

    # -- the components into the Brain (Brain first, Siran 17 Dec 2026; builder/component_brain.py) ----------------

    def _brain():
        return brain_client_factory() if brain_client_factory is not None else None

    @bp.route("/brain")
    def brain_state():
        """The Services the Platform wrote into the Brain, for «Im Brain»; ``brain: false`` without a Brain."""
        from builder.component_brain import brain_names

        client = _brain()
        if client is None:
            return jsonify({"success": True, "brain": False, "names": []})
        try:
            names = brain_names(client)
        except Exception as exc:  # noqa: BLE001 - one plain line on the page, no content
            logger.warning("indexing: Brain not readable (%s)", type(exc).__name__)
            return _refuse("Das Brain konnte nicht gelesen werden.", 502)
        return jsonify({"success": True, "brain": True, "names": names})

    @bp.route("/brain", methods=["POST"])
    def brain_write():
        """Write every signed component and the connector into the Brain: a Service each, one DataFlow per source
        or target, health on them. Repeating it writes only what changed."""
        from builder import signed
        from builder.component_brain import BrainWriteRefused, write_components

        client = _brain()
        if client is None:
            return _refuse("An dieser Plattform ist kein Brain angeschlossen.", 409)
        now = datetime.now(timezone.utc)
        rows = []
        if signed_store is not None and signed.enabled():
            rows = signed.overview(signed_store(), str((tenant_provider or (lambda: ""))() or ""), now)
        connector = None
        rc = _rc()
        if rc is not None:
            try:
                connector = summarize(_status(rc), None, connector=True, error=None, pushed=True)
            except (KnovasConnectorError, PermissionError):
                connector = None
        try:
            done = write_components(client, rows, connector=connector, today=now.date().isoformat())
        except BrainWriteRefused as exc:
            logger.warning("indexing: Brain write refused (%s)", exc)
            return _refuse("Das Brain hat das Schreiben abgelehnt (" + str(exc) + ").", 502)
        except Exception as exc:  # noqa: BLE001
            logger.warning("indexing: Brain write failed (%s)", type(exc).__name__)
            return _refuse("Das Brain hat nicht geantwortet.", 502)
        audit.record(gate.connection(), action="components.brain_written", actor=gate.current_user(),
                     target_type="brain", target_id="components", detail=done)
        return jsonify({"success": True, **done,
                        "text": f"{done['components']} Komponenten im Brain: {done['created']} Knoten neu, "
                                f"{done['facts']} Werte und {done['edges']} Verbindungen geschrieben."})

    @bp.route("/folders")
    def folders():
        rc = _rc()
        if rc is None:
            return _no_connector()
        root = str(request.args.get("root") or "").strip() or None
        try:
            return jsonify({"success": True, **child_folders(rc, root)})
        except (KnovasConnectorError, PermissionError) as exc:
            return _refuse(str(exc), 502)

    @bp.route("/document")
    def document():
        rc = _rc()
        if rc is None:
            return _no_connector()
        text = str(request.args.get("q") or "").strip()
        if len(text) < 2:
            return _refuse("Mindestens zwei Zeichen.", 400)
        try:
            found = rc.find_document(text)
        except KnovasConnectorError as exc:
            if exc.status == 404:
                return _refuse("Dieser Knovas Connector kennt «Datei finden» noch nicht (Update nötig).", 409)
            return _refuse(str(exc), 502)
        except PermissionError as exc:
            return _refuse(str(exc), 502)
        audit.record(gate.connection(), action="ingestion.document_lookup", actor=gate.current_user(),
                     target_type="knovas_connector", target_id="sync",
                     detail={"found": len(found.get("documents") or [])})   # a count, never the text asked
        return jsonify({"success": True, **found})

    @bp.route("/log")
    def log():
        rows = []
        conn = gate.connection()
        for action in ("ingestion.profile_pushed", "ingestion.started", "ingestion.stopped", "components.brain_written"):
            rows.extend(audit.recent(conn, action=action, limit=30))
        rows.sort(key=lambda r: str(r.get("occurred_at")), reverse=True)
        out = [{"at": _iso(r.get("occurred_at")), "who": r.get("actor_email") or "", "action": r.get("action"),
                "target": r.get("target_id"), "outcome": r.get("outcome"), "detail": r.get("detail") or {}}
               for r in rows[:50]]
        return current_app.response_class(json.dumps({"success": True, "entries": out}, default=str),
                                          mimetype="application/json")

    @bp.route("/support")
    def support():
        current = IngestionProfileRepository(gate.connection()).current()
        rc = _rc()
        status = None
        if rc is not None:
            try:
                status = _status(rc)
            except (KnovasConnectorError, PermissionError) as exc:
                status = {"error": type(exc).__name__}
        keep = ("scheduler_state", "worker_alive", "last_run_at", "document_sync", "not_indexed", "extraction",
                "removals_held", "capabilities", "config_snapshot_hash", "error")
        bundle = {
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "profile_version": current.version if current else None,
            "profile": json.loads(redact_for_support(current.profile)) if current else None,
            # Folder names stay out: subfolder_progress names folders.
            "connector": {k: ({kk: vv for kk, vv in v.items() if kk != "subfolder_progress"}
                              if k == "document_sync" and isinstance(v, Mapping) else v)
                          for k, v in (status or {}).items() if k in keep},
            "throughput_today": ((status or {}).get("throughput") or {}).get("today"),
        }
        return current_app.response_class(json.dumps(bundle, default=str, indent=2), mimetype="application/json")

    return bp
