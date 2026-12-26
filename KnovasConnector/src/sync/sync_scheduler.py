"""Sync scheduler state machine with window and ingest gating."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from config import doc_fields_enabled, fields_reupload_per_cycle, get_config, reextract_per_cycle
from sync.ingest_rate_limit import configure as configure_ingest
from sync.rate_metrics import IngestRateMetrics
from sync.sync_config import load_sync_config
from sync.default_sync_body import build_default_sync_body
from sync.extraction_stamp import current_extraction_stamp
from sync.sync_executor import DocFieldsCycle, SyncRunResult, run_sync_work
from sync.knovas_uploader import SemantixUploader
from sync.window import is_in_any_window

logger = logging.getLogger(__name__)

_scheduler_lock = threading.Lock()
_stop_event = threading.Event()
_worker_thread: Optional[threading.Thread] = None
_current_status = "awaiting_initial_sync_body"
_last_run_at: Optional[str] = None
_files_processed = 0
_last_document_sync: Optional[dict[str, Any]] = None
_last_worker_error: Optional[str] = None
_idle_scan_multiplier: int = 1
# Knovas document fields of the last finished cycle (codes, counts and keys
# only) and the documents re-queued since that cycle's scan.
_last_doc_fields: Optional[DocFieldsCycle] = None
_last_fields_changed: Optional[int] = None
_fields_requeued_since_scan = 0
# The server's answer in the latest cycle that got one (``accepted`` /
# ``not_accepted``): an idle cycle sends nothing and must not make it unknown.
_last_fields_answer: Optional[str] = None
# Requeue candidates the last cycle's scan reached; the requeue endpoint
# queues only these (None until a cycle ran: then it is not scoped). In
# memory only, never reported.
_requeue_reachable: Optional[frozenset] = None
_doc_fields_lock = threading.Lock()

#: What this Knovas Connector understands in a sync body, read by the
#: Platform from GET /sync/status before it saves or pushes a profile that
#: uses them (an older RC answers 400 to the new keys). Advertised while
#: RC_DOC_FIELDS is off too: the keys are understood, and ``doc_fields.enabled``
#: says that nothing is sent.
RC_CAPABILITIES = (
    "source_fields_v1",
    "field_templates_v1",
    "metadata_fields_v1",
    "fields_requeue_v1",
    # The file-property items ``keywords`` and ``document_status`` (spec L1).
    "metadata_fields_v2",
    # Several time windows in the sync config (``windows``, SS-1718).
    "sync_windows_v1",
)
# Set when a new folder list is stored, so the worker stops waiting and looks
# now. Without it, saving a profile took effect at the top of the next cycle --
# and the idle backoff below stretches that to an hour, during which the
# console says the sync is running and nothing at all happens.
_wake_event = threading.Event()
#: Serialises writes of ``.rc-sync-last-request.json`` (spec E6). POST /sync,
#: /sync/body and /sync/start all store the body, and gunicorn's gthread
#: worker runs them at once: each write is an atomic rename; the lock keeps
#: two renames onto one file from racing (on Windows the loser fails with
#: PermissionError) and makes "the last request wins" an order.
_body_file_lock = threading.Lock()
#: Serialises POST /sync/start, /sync/stop and the start of a one-time run
#: (spec E6). A start that slipped in after a stopped worker released
#: ``_scheduler_lock`` had its "running" overwritten by the stop's
#: "not_running" while its own worker ran. A stop holds it while it joins the
#: worker or waits for a one-time run to end (up to 120 s); a one-time run
#: holds it only to start, so a stop can still interrupt the run.
_control_lock = threading.Lock()
#: Told when a continuous cycle ended: (started, result). Set behind Knovas Link (platform_link.knovas_link).
_cycle_listener: Optional[Callable[[datetime, SyncRunResult], None]] = None


@dataclass
class SyncRunContext:
    sync_body: dict[str, Any]
    sync_config: dict[str, Any]
    # When set, only these documents are sent: what a dry run listed (platform_link.operations).
    only_paths: Optional[frozenset[str]] = None


def _timezone() -> ZoneInfo:
    cfg = get_config()
    if cfg.rc_timezone:
        return ZoneInfo(cfg.rc_timezone)
    return datetime.now().astimezone().tzinfo or ZoneInfo("UTC")


def _last_sync_body_path() -> Path:
    """Writable path next to RC_SYNC_STATE_PATH (e.g. /var/rc-state/)."""
    state_path = Path(get_config().rc_sync_state_path)
    parent = state_path.parent if state_path.name else Path(".")
    return parent / ".rc-sync-last-request.json"


def save_last_sync_body(body: dict[str, Any]) -> None:
    p = _last_sync_body_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with _body_file_lock:
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(body, f)
            os.replace(tmp, p)
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def load_last_sync_body() -> Optional[dict[str, Any]]:
    p = _last_sync_body_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None


def _synced_paths_in_state() -> int:
    """Paths recorded after successful upload (persists across restarts)."""
    from sync.sync_state import SyncStateStore

    store = SyncStateStore()
    try:
        return store.count_tracked_paths()
    finally:
        store.close()


def get_scheduler_status() -> dict[str, Any]:
    from sync.sync_config import config_snapshot_hash

    cfg = load_sync_config()
    synced_local = _synced_paths_in_state()
    # A one-time run (POST /sync with a one_time config) syncs in its request
    # thread, not in _worker_thread, and gunicorn's gthread worker answers
    # this status meanwhile (spec E6). Both hold _scheduler_lock while they
    # sync, so "stop, then wait until worker_alive is false" covers both.
    worker_alive = (_worker_thread is not None and _worker_thread.is_alive()) or _scheduler_lock.locked()
    state = _current_status
    if state == "running" and not worker_alive:
        state = "worker_stopped"
    status: dict[str, Any] = {
        "scheduler_state": state,
        "last_run_at": _last_run_at,
        "current_status": state,
        # Incremented only when a full scheduler cycle (_run_once) finishes.
        "files_processed": _files_processed,
        # Live count from .rc-sync-state.json — use this while a long cycle is running.
        "files_synced_local": synced_local,
        "document_sync": _last_document_sync,
        "config_snapshot_hash": config_snapshot_hash(cfg),
        "worker_alive": worker_alive,
    }
    if _last_worker_error:
        status["last_worker_error"] = _last_worker_error
    return status


def _set_status(status: str) -> None:
    global _current_status
    _current_status = status


def _cycle_answer(cycle: Optional[DocFieldsCycle]) -> Optional[str]:
    """What the server's answers in one cycle say, None without answers. A
    refusal comes from the server's fields path, so it shows the feature is
    on; only an answer without an echo is ``not_accepted``."""
    if cycle is None:
        return None
    seen_on = (
        cycle.outcomes.get("staged", 0) + cycle.outcomes.get("cleared", 0) + sum(cycle.refused.values())
    )
    if seen_on:
        return "accepted"
    if cycle.outcomes.get("not_accepted", 0):
        return "not_accepted"
    return None


def _server_accepts_fields(
    last: Optional[DocFieldsCycle], counts: dict[str, int], latest_answer: Optional[str] = None
) -> str:
    """``accepted`` / ``not_accepted`` / ``unknown`` (spec 2.3): the last
    cycle's answers first, then the latest cycle that got answers, then the
    stored outcomes (H7: an answer without an echo is never reported as
    stored). A ``not_accepted`` row already queued for re-sending is an old
    answer and does not contradict rows the server accepted."""
    answer = _cycle_answer(last) or latest_answer
    if answer is not None:
        return answer
    accepted = counts.get("accepted", 0) + counts.get("refused", 0)
    not_accepted = counts.get("not_accepted", 0)
    if accepted:
        not_accepted -= counts.get("not_accepted_requeued", 0)
    if accepted and not not_accepted:
        return "accepted"
    if not_accepted and not accepted:
        return "not_accepted"
    return "unknown"


def doc_fields_status() -> dict[str, Any]:
    """The ``doc_fields`` block of GET /sync/status: keys, codes and counts.

    ``warnings`` lists ``{"code", "key", "count"}`` of the last cycle, the
    most frequent first (spec F4); the POST /sync summary keeps
    ``{code: count}``.

    ``pending_reupload`` is an estimate for the Platform's ETA: what the last
    scan found ``fields_changed`` and the cycle did not finish, plus the rows
    re-queued since. Only before the first cycle (after a restart) do the
    stored re-queued rows stand in for it: a row the scan never reaches again
    must not be promised a re-send forever.
    """
    from sync.sync_state import SyncStateStore

    # Read-only, short lock wait: GET /sync/status must answer while a cycle writes (20 Dec 2026).
    store = SyncStateStore(read_only=True)
    try:
        counts = store.fields_counts()
    except sqlite3.OperationalError:
        counts = {}
    finally:
        store.close()
    with _doc_fields_lock:
        last = _last_doc_fields
        changed = _last_fields_changed
        requeued_since = _fields_requeued_since_scan
        latest_answer = _last_fields_answer
    if last is not None and changed is not None:
        pending = max(0, changed - last.reuploads_done) + requeued_since
    else:
        pending = max(requeued_since, counts.get("requeued", 0))
    empty = DocFieldsCycle()
    cycle = last or empty
    return {
        "enabled": doc_fields_enabled(),
        "server": _server_accepts_fields(last, counts, latest_answer),
        "per_cycle": fields_reupload_per_cycle(),
        "documents": {
            "with_fields": counts.get("with_fields", 0),
            "pending_reupload": pending,
            "refused": counts.get("refused", 0),
            "not_accepted": counts.get("not_accepted", 0),
            "reupload_failed": counts.get("reupload_failed", 0),
        },
        "last_cycle": cycle.last_cycle(),
        "warnings": cycle.warning_entries(),
        "dropped": dict(sorted(cycle.dropped.items())),
        "unknown_keys": list(cycle.unknown_keys),
        "suggest": {key: list(values) for key, values in sorted(cycle.suggest.items())},
        "template_errors": {"field_template_invalid": cycle.template_errors},
    }


def requeue_doc_fields(outcome: str) -> int:
    """POST /sync/doc-fields/requeue: queue documents whose stored fields
    outcome matches for a re-upload within the per-cycle bound."""
    global _fields_requeued_since_scan
    from sync.sync_state import SyncStateStore

    with _doc_fields_lock:
        reachable = _requeue_reachable
    store = SyncStateStore()
    try:
        count = store.requeue_fields(outcome, reachable)
    finally:
        store.close()
    with _doc_fields_lock:
        _fields_requeued_since_scan += count
    logger.info("doc_fields requeued=%d outcome=%s", count, outcome)
    return count


def reextract_status() -> dict[str, int]:
    """The re-extraction counts of GET /sync/status (spec L6), merged into
    its ``extraction`` block: ``outdated`` (tracked documents an older
    extraction produced -- another stamp, or none), ``queued`` (waiting for
    re-extraction), ``kept`` (re-extracted, but not sent because the result
    missed more OCR pages than the text Knovas holds, which stays) and
    ``per_cycle`` (RC_REEXTRACT_PER_CYCLE). Counts only."""
    from sync.sync_state import SyncStateStore

    store = SyncStateStore(read_only=True)
    try:
        outdated = store.count_extraction_outdated(current_extraction_stamp())
        queued = store.count_reextract_queued()
        kept = store.count_reextract_kept()
    except sqlite3.OperationalError:
        outdated = queued = kept = 0
    finally:
        store.close()
    return {"outdated": outdated, "queued": queued, "kept": kept,
            "per_cycle": reextract_per_cycle()}


def requeue_reextract() -> int:
    """POST /sync/reextract/requeue: queue every tracked document an older
    extraction produced; returns how many were newly queued. The next
    cycles re-extract them within RC_REEXTRACT_PER_CYCLE (spec L6)."""
    from sync.sync_state import SyncStateStore

    store = SyncStateStore()
    try:
        count = store.requeue_reextract(current_extraction_stamp())
    finally:
        store.close()
    logger.info("reextract requeued=%d", count)
    return count


def _run_once(ctx: SyncRunContext) -> SyncRunResult:
    global _last_run_at, _files_processed, _last_document_sync, _last_worker_error
    cfg_doc = ctx.sync_config
    if not cfg_doc.get("enabled", True):
        _set_status("disabled")
        return SyncRunResult()

    tz = _timezone()
    rl = cfg_doc.get("rate_limit") or {}
    configure_ingest(
        int(rl.get("max_ingestion_requests_per_minute", 30)),
        int(rl.get("burst", 5)),
        max_chars_per_minute=rl.get("max_ingestion_chars_per_minute"),
        burst_chars=rl.get("burst_chars"),
    )

    now = datetime.now(timezone.utc)
    if not is_in_any_window(now, cfg_doc, tz):
        _set_status("paused_outside_window")
        return SyncRunResult(paused_reason="outside_window")

    _set_status("running")
    subfolder = (ctx.sync_body.get("sources") or [{}])[0].get("path", "")
    if cfg_doc.get("sequential_subfolders"):
        logger.info(
            "Sync cycle starting (mode=%s, sequential_subfolders=true, root=%s)",
            ctx.sync_body.get("mode", "incremental"),
            subfolder,
        )
    else:
        logger.info("Sync cycle starting (mode=%s)", ctx.sync_body.get("mode", "incremental"))

    from sync.sync_executor import _default_max_sync_duration_minutes

    max_duration = _default_max_sync_duration_minutes(cfg_doc)
    deadline = (
        time.monotonic() + float(max_duration) * 60 if max_duration else None
    )
    cycle_timed_out = False

    def should_stop() -> bool:
        nonlocal cycle_timed_out
        if _stop_event.is_set():
            return True
        if deadline and time.monotonic() >= deadline:
            cycle_timed_out = True
            return True
        return False

    def in_window() -> bool:
        return is_in_any_window(datetime.now(timezone.utc), cfg_doc, tz)

    uploader = SemantixUploader(rate_metrics=IngestRateMetrics())
    logger.info(
        "Sync cycle scanning corpus and uploading (chars/min=%s, requests/min=%s, max_duration_min=%s)",
        rl.get("max_ingestion_chars_per_minute", "off"),
        rl.get("max_ingestion_requests_per_minute", 30),
        max_duration,
    )
    try:
        extra = {} if ctx.only_paths is None else {"only_paths": ctx.only_paths}
        result = run_sync_work(
            ctx.sync_body,
            uploader,
            should_stop=should_stop,
            is_in_sync_window=in_window,
            sync_config=ctx.sync_config,
            **extra,
        )
    except Exception as exc:
        _last_worker_error = str(exc)
        logger.exception("Sync cycle failed")
        _last_run_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        _set_status("error")
        return SyncRunResult(errors=[{"path": "", "error": str(exc)}])

    if cycle_timed_out and not result.paused_reason:
        result.paused_reason = "cycle_time_limit"

    _last_run_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    _last_worker_error = None
    _files_processed += result.files_uploaded
    logger.info(
        "Sync cycle finished uploaded=%d scanned=%d errors=%d paused=%s",
        result.files_uploaded,
        result.files_scanned,
        len(result.errors),
        result.paused_reason,
    )
    if result.document_sync is not None:
        _last_document_sync = result.document_sync.as_dict()
        # Documents still to send, as the uniform knovas_component_backlog_items (SS-1718 IX2).
        from sync import component_metrics

        component_metrics.RECORDER.set_backlog(
            int(_last_document_sync.get("pending") or 0) + int(_last_document_sync.get("modified") or 0))
    _remember_doc_fields(result)
    if result.subfolder_progress is not None:
        if _last_document_sync is None:
            _last_document_sync = {}
        _last_document_sync = {**_last_document_sync, "subfolder_progress": result.subfolder_progress}

    if result.paused_reason:
        _set_status(result.paused_reason if result.paused_reason != "outside_window" else "paused_outside_window")
    elif cfg_doc.get("mode") == "continuous":
        sp = result.subfolder_progress or {}
        pending_work = _pending_work(result)
        if sp.get("completed"):
            _set_status("subfolders_complete")
        elif pending_work > 0:
            _set_status("backlog_pending")
        else:
            # Continuous mode: a finished cycle is not "done" — worker sleeps then rescans.
            _set_status("idle_between_cycles")
    else:
        _set_status("completed")
    return result


def _remember_doc_fields(result: SyncRunResult) -> None:
    global _last_doc_fields, _last_fields_changed, _fields_requeued_since_scan
    global _last_fields_answer, _requeue_reachable
    if result.doc_fields is None:
        return
    with _doc_fields_lock:
        _last_doc_fields = result.doc_fields
        _last_fields_changed = (
            result.document_sync.fields_changed if result.document_sync is not None else None
        )
        # Rows re-queued during the cycle came after its scan.
        _fields_requeued_since_scan = result.doc_fields.requeued
        _last_fields_answer = _cycle_answer(result.doc_fields) or _last_fields_answer
        if result.requeue_reachable is not None:
            _requeue_reachable = result.requeue_reachable


def _pending_work(result: SyncRunResult) -> int:
    """New, modified and fields-changed documents the last scan found, and
    the queued re-extractions it reached (spec L6)."""
    ds = result.document_sync
    if ds is None:
        return result.reextract_reached
    return ds.pending + ds.modified + ds.fields_changed + result.reextract_reached


def run_one_time(ctx: SyncRunContext) -> tuple[str, SyncRunResult]:
    with _control_lock:
        if not _scheduler_lock.acquire(blocking=False):
            return "already_running", SyncRunResult()
        _stop_event.clear()
    try:
        result = _run_once(ctx)
        return _current_status, result
    finally:
        _scheduler_lock.release()


def _effective_scan_interval_seconds(cfg_doc: dict[str, Any], result: SyncRunResult) -> int:
    global _idle_scan_multiplier
    base = max(5, int(cfg_doc.get("scan_interval_seconds", 60)))
    idle_max = int(cfg_doc.get("scan_interval_idle_max_seconds", 3600))
    idle_max = max(base, idle_max)
    pending_work = _pending_work(result)
    if result.files_uploaded == 0 and pending_work == 0 and result.files_scanned > 0:
        cap = max(1, idle_max // base)
        _idle_scan_multiplier = min(_idle_scan_multiplier * 2, cap)
    else:
        _idle_scan_multiplier = 1
    return min(base * _idle_scan_multiplier, idle_max)


def _reloaded_context(ctx: SyncRunContext) -> SyncRunContext:
    """The context for the next cycle, re-read from disk.

    A worker used to loop for ever on the context it was started with, so a
    folder list or schedule saved while it ran -- by an employee POSTing
    /sync, or by the Platform console pushing a profile -- did not take
    effect until somebody stopped and restarted the worker. Per-source
    access groups are part of that body, so a wall an administrator added
    did not exist either. Re-read both at the top of every cycle; when
    either is missing, keep what we have rather than run on half a context.
    """
    try:
        cfg_doc = load_sync_config()
        body = load_last_sync_body()
    except Exception as exc:  # noqa: BLE001 - an unreadable file is not a reason to stop
        logger.warning("Keeping the running sync context; reload failed: %s", exc)
        return ctx
    if not cfg_doc or not body:
        return ctx
    return SyncRunContext(sync_body=body, sync_config=cfg_doc)


def set_cycle_listener(listener: Optional[Callable[[datetime, SyncRunResult], None]]) -> None:
    global _cycle_listener
    _cycle_listener = listener


def _tell_listener(started: datetime, result: SyncRunResult) -> None:
    if _cycle_listener is None:
        return
    try:
        _cycle_listener(started, result)
    except Exception as exc:  # noqa: BLE001 - a report never stops the sync; an exception's text may name a file
        logger.warning("Cycle report failed (%s)", type(exc).__name__)


def _continuous_worker(ctx: SyncRunContext) -> None:
    while not _stop_event.is_set():
        ctx = _reloaded_context(ctx)
        started = datetime.now(timezone.utc)
        result = _run_once(ctx)
        _tell_listener(started, result)
        if (ctx.sync_config or {}).get("mode") != "continuous":
            # A one_time config arrived (the console's "manual" preset, or an
            # employee edit): this cycle was the run; do not keep looping on it.
            logger.info("Sync config mode is not continuous; worker stops after this cycle")
            break
        interval = _effective_scan_interval_seconds(ctx.sync_config, result)
        _wait_between_cycles(interval)
    _set_status("not_running")


def _wait_between_cycles(interval: int) -> None:
    """Sleep until the next cycle, a stop, or a newly stored folder list.

    The wait used to be ``time.sleep(1)`` in a loop over the interval, which
    nothing could shorten. Combined with the idle backoff that is up to an hour
    of an administrator watching a profile they just saved do nothing -- the
    exact shape of "I started a sync but 0 ingestions so far". A stored body
    also clears the backoff: the reason it grew was that there was nothing to
    do, and a new folder list is a reason to think there might be.
    """
    global _idle_scan_multiplier

    _wake_event.clear()
    remaining = max(0, int(interval))
    while remaining > 0 and not _stop_event.is_set():
        if _wake_event.wait(timeout=1.0):
            logger.info("New folder list stored; starting the next cycle now")
            _idle_scan_multiplier = 1
            return
        remaining -= 1


def worker_alive() -> bool:
    """Whether the continuous sync's worker runs (also while it ends after a stop)."""
    return bool(_worker_thread and _worker_thread.is_alive())


def request_cycle_now() -> None:
    """Ask a running worker to stop waiting and start its next cycle.

    Called when a folder list is stored. Safe when no worker is running: the
    flag is cleared at the start of each wait.
    """
    _wake_event.set()


def start_continuous(ctx: SyncRunContext) -> str:
    global _worker_thread
    with _control_lock:
        if not _scheduler_lock.acquire(blocking=False):
            return "already_running"

        def _worker_wrapper() -> None:
            global _last_worker_error
            try:
                _continuous_worker(ctx)
            except Exception as exc:
                _last_worker_error = str(exc)
                logger.exception("Continuous sync worker crashed")
                _set_status("worker_crashed")
            finally:
                try:
                    _scheduler_lock.release()
                except RuntimeError:
                    pass
                if _current_status == "running":
                    _set_status("not_running")

        _stop_event.clear()
        _worker_thread = threading.Thread(target=_worker_wrapper, daemon=True)
        _worker_thread.start()
        _set_status("running")
        return "running"


def stop_continuous() -> str:
    with _control_lock:
        _stop_event.set()
        deadline = time.monotonic() + 120
        if _worker_thread and _worker_thread.is_alive():
            _worker_thread.join(timeout=120)
        # A one-time run (POST /sync) holds the scheduler in its request
        # thread. Like the worker it ends after its current file; only then
        # is "not_running" both the answer and the state.
        if _scheduler_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            _scheduler_lock.release()
        _set_status("not_running")
        return "not_running"


def maybe_auto_start() -> None:
    cfg = get_config()
    if not cfg.rc_sync_auto_start_continuous:
        return
    sync_cfg = load_sync_config()
    if not sync_cfg.get("enabled") or sync_cfg.get("mode") != "continuous":
        return
    body = load_last_sync_body()
    if not body and not cfg.rc_sync_auto_start_requires_saved_body:
        body = build_default_sync_body(cfg)
    if cfg.rc_sync_auto_start_requires_saved_body and not body:
        _set_status("awaiting_initial_sync_body")
        return
    if body:
        start_continuous(SyncRunContext(sync_body=body, sync_config=sync_cfg))
