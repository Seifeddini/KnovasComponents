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


@sync_control_bp.route("/sync/reconcile", methods=["POST"])
@_apply_decorators
def sync_reconcile():
    """Re-send the synced documents Knovas does not hold (SS-875).

    ``{"since": "2026-10-29", "until": "2026-11-05"}`` (both optional, on the
    upload time) is a dry run: it walks Knovas's document inventory and
    answers ``{"tracked", "in_window", "held_by_knovas", "missing", "pages"}``.
    Repeat it with ``"count": <missing>`` to apply: those documents are
    forgotten in the sync state, the worker wakes and sends them again
    (each a billed upload). 409 ``count_mismatch`` when the count changed
    (run the dry run again), 409 ``no_sync_body`` before the first sync,
    502 ``inventory_unreadable`` when a page of the inventory failed; in
    each case nothing changes. Counts only, never a path.
    """
    from sync.knovas_uploader import SemantixUploader
    from sync.reconcile import ReconcileError, parse_instant, reconcile

    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict):
        return jsonify({"error": "body must be a JSON object", "status": "error"}), 400
    try:
        since = parse_instant(body.get("since"))
        until = parse_instant(body.get("until"))
    except ValueError:
        return jsonify({"error": "since and until must be ISO 8601 instants", "status": "error"}), 400
    if since is not None and until is not None and since >= until:
        return jsonify({"error": "since must be before until", "status": "error"}), 400
    count = body.get("count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count < 0):
        return jsonify({"error": "count must be the dry run's missing count", "status": "error"}), 400
    sync_body = load_last_sync_body()
    if not sync_body:
        return jsonify({"error": "no_sync_body", "status": "error"}), 409
    prefix = (sync_body.get("ingestion") or {}).get("identifier_prefix", "rc-sync")
    store = SyncStateStore()
    try:
        summary = reconcile(store, SemantixUploader(), prefix, since=since, until=until,
                            apply_count=count)
    except ReconcileError as exc:
        status = 409 if exc.code == "count_mismatch" else 502
        return jsonify({"error": exc.code, "status": "error"}), status
    finally:
        store.close()
    if summary.get("requeued"):
        request_cycle_now()
    return jsonify(summary), 200
