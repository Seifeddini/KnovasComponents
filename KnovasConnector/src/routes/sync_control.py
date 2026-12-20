import logging
import sqlite3

from flask import Blueprint, jsonify, request

from auth.knovas_verify_client import require_operator_or_tenant_admin, require_same_origin
from auth.rc_rate_limit import require_rc_handled_rate_limit, require_rc_ip_rate_limit
from sync import extract_metrics
from sync.sync_config import load_sync_config
from sync.sync_state import SyncStateStore
from sync.sync_state_db import REQUEUE_OUTCOMES
from sync.sync_scheduler import (
    RC_CAPABILITIES,
    SyncRunContext,
    doc_fields_status,
    get_scheduler_status,
    load_last_sync_body,
    reextract_status,
    request_cycle_now,
    requeue_doc_fields,
    requeue_reextract,
    save_last_sync_body,
    start_continuous,
    stop_continuous,
)
from util.schema import validate, validate_sync_request

logger = logging.getLogger(__name__)
sync_control_bp = Blueprint("sync_control", __name__)

_RC_DECORATORS = (
    require_rc_ip_rate_limit,
    require_same_origin,
    require_operator_or_tenant_admin,
    require_rc_handled_rate_limit,
)


def _apply_decorators(func):
    for dec in reversed(_RC_DECORATORS):
        func = dec(func)
    return func


@sync_control_bp.route("/sync/start", methods=["POST"])
@_apply_decorators
def sync_start():
    body = request.get_json(silent=True) if request.is_json else None
    stored = not body
    if stored:
        # No body, or an empty {} -- the Platform console starts with what it
        # stored via POST /sync/body; an employee may do the same after POST /sync.
        body = load_last_sync_body()
    if not body:
        return jsonify({"error": "No sync body available", "status": "error"}), 400

    # A body sent with the request must have templates that compile. A body
    # stored before this check still starts: a bad template skips only its
    # own source per cycle (reported in /sync/status), never all of them.
    errors = validate(body, "sync_request.schema.json") if stored else validate_sync_request(body)
    if errors:
        return jsonify({"error": errors[0], "status": "error"}), 400

    save_last_sync_body(body)
    sync_cfg = load_sync_config()
    status = start_continuous(SyncRunContext(sync_body=body, sync_config=sync_cfg))
    return jsonify({"scheduler_status": status, "status": status}), 200


@sync_control_bp.route("/sync/stop", methods=["POST"])
@_apply_decorators
def sync_stop():
    status = stop_continuous()
    return jsonify({"scheduler_status": status, "status": status}), 200


@sync_control_bp.route("/sync/status", methods=["GET"])
@_apply_decorators
def sync_status():
    status = get_scheduler_status()
    # What this Knovas Connector understands in a sync body (the Platform
    # refuses to push profile keys an older RC would answer 400 to), and the
    # Knovas document-fields state: keys, codes and counts, never values.
    status["capabilities"] = list(RC_CAPABILITIES)
    status["doc_fields"] = doc_fields_status()
    # The extractor and its settings (versions and setting names only): the
    # Platform's System tab compares the version with its own.
    status["extraction"] = extract_metrics.extraction_info()
    # Re-extraction (spec L6): documents an older extraction produced, those
    # queued, and the per-cycle bound -- counts only.
    status["extraction"].update(reextract_status())
    # Removals the deletion guard holds (SS-1184): counts, share, reasons and
    # whether a person approved them; never a path.
    from sync.deletion_guard import HeldRemovals

    status["removals_held"] = HeldRemovals().status()
    # The Builder's «Indexierung» (SS-1718 IX2): six hours of throughput and why documents are not in Knovas.
    # Counts and durations only, never a path.
    from sync import component_metrics

    status["throughput"] = component_metrics.snapshot(_stored_uploads())
    # Read-only and with a short lock wait: a cycle that is writing never makes the status wait (20 Dec 2026: the
    # Builder saw «antwortet nicht» right after a push, while the new cycle held the state file).
    reasons_store = SyncStateStore(read_only=True)
    try:
        status["not_indexed"] = reasons_store.not_indexed_counts()
    except sqlite3.OperationalError as exc:
        logger.info("Sync status: reasons not readable now (%s)", type(exc).__name__)
        status["not_indexed"] = None
    finally:
        reasons_store.close()
    if request.args.get("live") == "1":
        body = load_last_sync_body()
        if body:
            if request.args.get("deep_scan") == "1":
                from sync.sync_executor import scan_document_inventory, _max_scan_entries_per_cycle

                from m365.source import M365Error

                sync_cfg = load_sync_config()
                max_scan = _max_scan_entries_per_cycle(sync_cfg) or 5000
                try:
                    status["document_sync"] = scan_document_inventory(
                        body, sync_config=sync_cfg, max_scan_entries=max_scan
                    ).as_dict()
                except M365Error as exc:
                    status["document_sync_error"] = str(exc)
                else:
                    if max_scan > 0:
                        status["document_sync"]["scan_capped_at"] = max_scan
            else:
                store = SyncStateStore()
                try:
                    tracked = store.count_tracked_paths()
                finally:
                    store.close()
                last = status.get("document_sync") or {}
                status["document_sync"] = {
                    "total": last.get("total"),
                    "synced": tracked,
                    "pending": last.get("pending"),
                    "modified": last.get("modified"),
                    "excluded_max_age": last.get("excluded_max_age"),
                    "fields_changed": last.get("fields_changed"),
                    "live_tracked_paths": tracked,
                    "deep_scan_required_for_full_inventory": True,
                }
    return jsonify(status), 200


@sync_control_bp.route("/sync/document", methods=["GET"])
@_apply_decorators
def sync_document():
    """Find a file (SS-1718 IX2, «Datei finden»): tracked documents whose path contains ``q``, at most 20, with what
    the sync state knows about each. For the asking administrator only: the text and the paths are never logged."""
    text = str(request.args.get("q") or "").strip()
    if len(text) < 2:
        return jsonify({"error": "Mindestens zwei Zeichen.", "status": "error"}), 400
    store = SyncStateStore(read_only=True)
    try:
        found = store.find_documents(text[:200], limit=20)
    except sqlite3.OperationalError:
        return jsonify({"error": "Die Liste ist gerade nicht lesbar, ein Lauf schreibt. Gleich noch einmal.",
                        "status": "busy"}), 503
    finally:
        store.close()
    return jsonify({"documents": found, "limited": len(found) >= 20}), 200


def _stored_uploads():
    """The uploads of today and the last six hours from the state file, so «Tempo» survives a restart; None when
    the file is busy or missing (memory alone then)."""
    from datetime import datetime, timedelta, timezone

    from sync.component_metrics import WINDOW_MINUTES

    now = datetime.now(timezone.utc)
    since = min(now - timedelta(minutes=WINDOW_MINUTES), now.replace(hour=0, minute=0, second=0, microsecond=0))
    try:
        store = SyncStateStore(read_only=True)
    except sqlite3.OperationalError:
        return None
    try:
        return store.uploads_by_minute(since.isoformat().replace("+00:00", "Z"))
    except sqlite3.OperationalError:
        return None
    finally:
        store.close()


@sync_control_bp.route("/sync/removals/approve", methods=["POST"])
@_apply_decorators
def sync_removals_approve():
    """A person approves the removals the deletion guard holds (SS-1184, GI-CONN-02).

    ``{"count": n}``: n must equal the held count that ``GET /sync/status``
    shows under ``removals_held``, so the approval is for what the person saw.
    The next cycle removes exactly that set; a set that changed meanwhile is
    held again with its new count. Answers ``{"approved": n}``, or 409 when
    nothing is held or the count differs.
    """
    from sync.deletion_guard import HeldRemovals

    body = request.get_json(silent=True) if request.is_json else None
    count = body.get("count") if isinstance(body, dict) else None
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        return jsonify({"error": "count must be the held count, a positive integer", "status": "error"}), 400
    held = HeldRemovals()
    if not held.approve(count):
        return jsonify({"error": "nothing held with this count", "status": "error",
                        "removals_held": held.status()}), 409
    request_cycle_now()
    return jsonify({"approved": count}), 200


@sync_control_bp.route("/sync/doc-fields/requeue", methods=["POST"])
@_apply_decorators
def sync_doc_fields_requeue():
    """Re-send documents whose fields the server did not take.

    ``{"outcome": "not_accepted" | "refused" | "reupload_failed" | "all"}``:
    their stored digest is cleared, so the next cycles find them
    ``fields_changed`` and re-upload them within RC_FIELDS_REUPLOAD_PER_CYCLE.
    Answers ``{"requeued": n}``. Each re-upload is a full, billed upload.
    """
    body = request.get_json(silent=True) if request.is_json else None
    outcome = body.get("outcome") if isinstance(body, dict) else None
    if outcome not in REQUEUE_OUTCOMES:
        return jsonify({
            "error": "outcome must be one of: " + ", ".join(REQUEUE_OUTCOMES),
            "status": "error",
        }), 400
    requeued = requeue_doc_fields(outcome)
    if requeued:
        # A running worker picks them up now rather than after its idle wait.
        request_cycle_now()
    return jsonify({"requeued": requeued}), 200


@sync_control_bp.route("/sync/reextract/requeue", methods=["POST"])
@_apply_decorators
def sync_reextract_requeue():
    """Re-extract the documents an older extraction produced (spec L6).

    Queues every tracked document whose extraction stamp is not the current
    one (``resend_reason`` = ``reextract``); the next cycles re-extract them
    within RC_REEXTRACT_PER_CYCLE and upload those whose text, parts or
    fields changed -- each such upload is billed. No body is read. Answers
    ``{"requeued": n}``: newly queued, never counted twice.
    """
    requeued = requeue_reextract()
    if requeued:
        # A running worker picks them up now rather than after its idle wait.
        request_cycle_now()
    return jsonify({"requeued": requeued}), 200
