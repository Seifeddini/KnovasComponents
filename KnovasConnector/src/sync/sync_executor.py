"""Orchestrate discover → read → upload with incremental state."""
from __future__ import annotations

import fnmatch
import heapq
import logging
import os
import re
import threading
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import AbstractSet, Any, Callable, Iterator, Mapping, Optional

import requests

from config import (
    doc_fields_enabled,
    fields_reupload_max_attempts,
    fields_reupload_per_cycle,
    reextract_per_cycle,
)
from discover.filesystem import resolve_root
from m365.inventory import RemoteFile
from m365.source import M365Source, active_m365_source, m365_configured, watch_root_subpath
from sync import component_metrics, doc_fields_metrics, ocr_metrics
from sync.doc_fields_payload import (
    EMPTY_SOURCE_SPEC,
    OUTCOME_CLEARED,
    OUTCOME_NONE,
    OUTCOME_NOT_ACCEPTED,
    OUTCOME_STAGED,
    REFUSED_PREFIX,
    REUPLOAD_FAILED_PREFIX,
    FieldsOutcome,
    FieldsRecord,
    SourceSpec,
    TemplateError,
    config_digest,
    record_for,
    reupload_failed_record,
    spec_from_source,
)
from sync.document_text import (
    CONFIG_INVALID_PREFIX,
    DEFAULT_INCLUDE_GLOBS,
    is_syncable_extension,
    is_unconvertible_error,
    ocr_pages_missing,
)
from sync.extraction_stamp import current_extraction_stamp
from sync.knovas_uploader import SemantixUploader, UploadResult
from sync.rate_metrics import IngestRateMetrics
from sync.semantix_cert import ensure_mtls_certificate_freshness
from sync.subfolder_queue import SubfolderProgress, SubfolderQueue
from sync.sync_config import effective_filters
from sync.sync_state import (
    DocumentSyncRecord,
    DocumentSyncStatus,
    DocumentSyncSummary,
    SyncStateStore,
    status_from_fingerprint,
)
from sync.sync_state_db import REQUEUE_DIGEST

logger = logging.getLogger(__name__)

#: One upload-queue entry: (abs_path or RemoteFile, relative_path, mtime_iso,
#: size_bytes, the SourceSpec that governs the document's fields and groups).
UploadItem = tuple[Any, str, str, int, SourceSpec]


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid %s=%r; using default %d", name, raw, default)
        return default


#: Retryable extraction failures (wall-clock kill, killed child, transient
#: error) a file may collect before it is recorded partial for the
#: OCR-disabled backfill pass instead of burning the full timeout every
#: cycle (GI-EXTRACT-02). `RC_EXTRACT_MAX_RETRIES`, read once at import.
MAX_EXTRACT_RETRIES = _env_int("RC_EXTRACT_MAX_RETRIES", 3, minimum=1)

#: The partial note recorded when the retry cap is reached.
RETRIES_EXHAUSTED_NOTE = {"reason": "extract_retries_exhausted"}

#: Failed re-extractions of one queued document before it leaves the queue
#: (spec L6). It stays outdated; the next ``POST /sync/reextract/requeue``
#: queues it again.
REEXTRACT_MAX_ATTEMPTS = 3

UPLOAD_ORDERS = ("small_first", "scan")
DEFAULT_UPLOAD_ORDER = "small_first"


def upload_order() -> str:
    """`RC_UPLOAD_ORDER`: small_first (default) uploads the cycle's queue
    smallest file first, so one 300-page scan does not hold back the
    letters behind it; `scan` keeps the directory order."""
    raw = (os.environ.get("RC_UPLOAD_ORDER") or "").strip().lower()
    if not raw:
        return DEFAULT_UPLOAD_ORDER
    if raw in UPLOAD_ORDERS:
        return raw
    logger.warning("Invalid RC_UPLOAD_ORDER=%r; using %s", raw, DEFAULT_UPLOAD_ORDER)
    return DEFAULT_UPLOAD_ORDER


def _ordered_upload_queue(queue: list[UploadItem], order: str):
    if order == "small_first":
        # Stable: files of equal size keep their scan order.
        return sorted(queue, key=lambda item: int(item[3]))
    return list(queue)


#: Re-extraction order after partial documents (spec L6): PDFs, Word files,
#: e-mails, then everything else.
_REEXTRACT_RANK = {".pdf": 1, ".docx": 2, ".eml": 3, ".msg": 3}
_REEXTRACT_RANK_REST = 4


def _reextract_rank(rel: str, partial: frozenset) -> int:
    """Partial documents first -- a newer extractor most likely completes
    them -- then by extension."""
    if rel in partial:
        return 0
    return _REEXTRACT_RANK.get(os.path.splitext(rel)[1].lower(), _REEXTRACT_RANK_REST)


def _matches_globs(rel_posix: str, patterns: list[str]) -> bool:
    path = Path(rel_posix)
    return any(path.match(g) or fnmatch.fnmatch(rel_posix, g) for g in patterns)


@dataclass
class SyncRunResult:
    files_scanned: int = 0
    files_uploaded: int = 0
    files_skipped: int = 0
    files_partial: int = 0
    files_retry: int = 0
    ingestion_requests_sent: int = 0
    transmissions: list[dict[str, Any]] = field(default_factory=list)
    transmissions_truncated: bool = False
    errors: list[dict[str, str]] = field(default_factory=list)
    paused_reason: Optional[str] = None
    document_sync: Optional[DocumentSyncSummary] = None
    scan_truncated: bool = False
    subfolder_progress: Optional[dict[str, Any]] = None
    rate_limit: Optional[dict[str, Any]] = None
    #: Re-extraction (spec L6), counts only: re-extracted and uploaded,
    #: re-extracted with an unchanged upload (nothing sent), kept (missing
    #: more OCR pages than the text Knovas holds: nothing sent), failed; and
    #: the queued rows this cycle's scan reached, counted before the uploads
    #: like ``fields_changed`` (no idle backoff, no subfolder advance meanwhile).
    reextract_uploaded: int = 0
    reextract_unchanged: int = 0
    reextract_kept: int = 0
    reextract_failed: int = 0
    reextract_reached: int = 0
    #: Knovas document fields of this run (codes and counts); None while
    #: RC_DOC_FIELDS is off.
    doc_fields: Optional["DocFieldsCycle"] = None
    #: Paths the requeue endpoint may queue until the next cycle: requeue
    #: candidates this cycle's scan reached. In memory only -- never part of
    #: a response, a status or a log line. None while RC_DOC_FIELDS is off.
    requeue_reachable: Optional[frozenset] = field(default=None, repr=False)
    #: Removals the deletion guard held this cycle (SS-1184): counts, share,
    #: reasons, whether a person approved; never a path. None when none.
    removals_held: Optional[dict[str, Any]] = None
    #: Documents this cycle removed from Knovas.
    files_removed: int = 0


#: At most this many unknown keys / suggestions are kept per cycle.
MAX_REPORTED_KEYS = 20
#: At most this many ``(code, key)`` warning entries are reported per cycle
#: (spec F4), the most frequent first.
MAX_REPORTED_WARNINGS = 50


@dataclass
class DocFieldsCycle:
    """What one cycle did with Knovas document fields (spec 3.8).

    Outcome names, refusal and warning codes, failure classes and counts --
    plus the registry or configuration KEYS the server did not know or named
    in a warning. Never a value, a capture, a path or a pointer.
    """

    outcomes: Counter = field(default_factory=Counter)
    refused: Counter = field(default_factory=Counter)
    reupload_failed: Counter = field(default_factory=Counter)
    warnings: Counter = field(default_factory=Counter)
    #: ``(code, key)`` per Knovas upload warning (spec F4): the field key,
    #: never the value or the warning's path.
    warning_pairs: Counter = field(default_factory=Counter)
    dropped: Counter = field(default_factory=Counter)
    unknown_keys: list[str] = field(default_factory=list)
    suggest: dict[str, list[str]] = field(default_factory=dict)
    rel_collisions: int = 0
    template_errors: int = 0
    #: ``fields_changed`` re-uploads of this cycle that left the queue.
    reuploads_done: int = 0
    #: Documents re-queued because the server started accepting fields.
    requeued: int = 0

    def note_outcome(self, outcome: str, fields: Optional[FieldsOutcome] = None) -> None:
        if outcome.startswith(REFUSED_PREFIX):
            self.refused[outcome[len(REFUSED_PREFIX):]] += 1
        elif outcome.startswith(REUPLOAD_FAILED_PREFIX):
            self.reupload_failed[outcome[len(REUPLOAD_FAILED_PREFIX):]] += 1
        else:
            self.outcomes[outcome] += 1
        if fields is None:
            return
        self.warnings.update(fields.warning_codes)
        self.warning_pairs.update(fields.warnings)
        for key in fields.unknown_keys:
            if key not in self.unknown_keys and len(self.unknown_keys) < MAX_REPORTED_KEYS:
                self.unknown_keys.append(key)
        for key, candidates in fields.suggest.items():
            if key not in self.suggest and len(self.suggest) < MAX_REPORTED_KEYS:
                self.suggest[key] = list(candidates)

    @property
    def active(self) -> bool:
        """True when the cycle did anything with fields worth reporting."""
        return bool(
            sum(self.outcomes.values())
            or self.refused
            or self.reupload_failed
            or self.dropped
            or self.rel_collisions
            or self.template_errors
            or self.requeued
        )

    def last_cycle(self) -> dict[str, Any]:
        return {
            "staged": self.outcomes.get(OUTCOME_STAGED, 0),
            "not_accepted": self.outcomes.get(OUTCOME_NOT_ACCEPTED, 0),
            "cleared": self.outcomes.get(OUTCOME_CLEARED, 0),
            "none": self.outcomes.get(OUTCOME_NONE, 0),
            "refused": dict(sorted(self.refused.items())),
            "reupload_failed": dict(sorted(self.reupload_failed.items())),
            "rel_collisions": self.rel_collisions,
            "requeued": self.requeued,
        }

    def warning_entries(self) -> list[dict[str, Any]]:
        """``[{"code", "key", "count"}]`` for /sync/status (spec F4): the most
        frequent first (ties by code, then key), at most MAX_REPORTED_WARNINGS.
        Codes and field keys only."""
        ranked = sorted(self.warning_pairs.items(), key=lambda item: (-item[1], item[0]))
        return [
            {"code": code, "key": key, "count": count}
            for (code, key), count in ranked[:MAX_REPORTED_WARNINGS]
        ]

    def as_dict(self) -> dict[str, Any]:
        """The ``doc_fields`` block of the /sync response."""
        return {
            "last_cycle": self.last_cycle(),
            "warnings": dict(sorted(self.warnings.items())),
            "dropped": dict(sorted(self.dropped.items())),
            "template_errors": {"field_template_invalid": self.template_errors},
        }


@dataclass(frozen=True)
class _WalkTarget:
    walk_root: Path
    rel_root: Path
    recursive: bool
    # Knovas RBAC groups for every document from this source. Empty means
    # "unset", which lets the Secure API apply its folder rule instead -- an
    # explicit empty list would mean "deliberately unrestricted" and would
    # override that rule.
    access_groups: tuple[str, ...] = ()
    # The source's Knovas document-fields configuration (and the same
    # access groups), handed to the uploader with each of its files.
    spec: SourceSpec = EMPTY_SOURCE_SPEC
    # Which sync_body["sources"] entry this target walks (SS-1718: coverage per folder in the Builder).
    source_index: int = 0


def is_within_max_document_age(
    mtime_iso: str,
    max_age_seconds: int,
    *,
    now: datetime | None = None,
) -> bool:
    """True if file mtime is at most max_age_seconds old (relative to now)."""
    if max_age_seconds < 1:
        return True
    reference = now or datetime.now(timezone.utc)
    mtime = datetime.fromisoformat(mtime_iso.replace("Z", "+00:00"))
    if mtime.tzinfo is None:
        mtime = mtime.replace(tzinfo=timezone.utc)
    age_seconds = (reference - mtime).total_seconds()
    return age_seconds <= max_age_seconds


def _classify_status(
    stored: Optional[tuple[str, int]],
    mtime_iso: str,
    size_bytes: int,
    *,
    max_age_seconds: int | None,
    now: datetime | None,
    stored_digest: Optional[str] = None,
    digest: Optional[str] = None,
) -> DocumentSyncStatus:
    """``digest`` is the governing fields-config digest (None while
    RC_DOC_FIELDS is off: nothing is ever ``fields_changed``). A stored NULL
    digest equals "", so upgrading re-sends only sources with fields."""
    status = status_from_fingerprint(stored, mtime_iso, size_bytes)
    if status == "synced":
        if digest is not None and (stored_digest or "") != digest:
            return "fields_changed"
        return status
    if max_age_seconds is not None and not is_within_max_document_age(
        mtime_iso, max_age_seconds, now=now
    ):
        return "excluded_max_age"
    return status


def _relative_posix(path: Path, rel_root: Path) -> Optional[str]:
    try:
        return path.relative_to(rel_root).as_posix()
    except ValueError:
        return None


@dataclass
class _WalkBudget:
    """Caps directory visits so archives with few/no syncable files cannot walk forever."""

    max_dir_visits: int = 0
    dir_visits: int = 0
    max_files: int = 0
    files_toward_cap: int = 0
    truncated: bool = False
    stopped: bool = False
    resume_stack: list[Path] = field(default_factory=list)
    # What the walk could not read, relative to its source ("." is the source
    # itself). Nothing is known about these paths or about anything below them.
    unreadable: set[str] = field(default_factory=set)
    # Sources read completely that held no file in scope and nothing unreadable
    # (SS-1184): an unmounted share looks exactly like this.
    empty_sources: int = 0

    def note_unreadable(self, path: Path, rel_root: Path) -> None:
        self.unreadable.add(_relative_posix(path, rel_root) or ".")

    def consume_dir(self) -> bool:
        """Record one directory visit. Returns False when the budget is exhausted."""
        self.dir_visits += 1
        if self.max_dir_visits > 0 and self.dir_visits > self.max_dir_visits:
            self.truncated = True
            return False
        return True

    def note_file(self, counts_toward_cap: bool) -> None:
        """Count a yielded file toward the per-cycle work cap.

        Already up-to-date / skipped files must not count, otherwise a folder
        whose first N files are all synced would never advance past them.
        """
        if counts_toward_cap:
            self.files_toward_cap += 1

    def file_cap_reached(self) -> bool:
        return self.max_files > 0 and self.files_toward_cap >= self.max_files


def _walk_text_files(
    walk_root: Path,
    rel_root: Path,
    *,
    recursive: bool,
    include: list[str],
    exclude: list[str],
    max_bytes: int,
    should_stop: Callable[[], bool],
    budget: Optional[_WalkBudget] = None,
    initial_stack: list[Path] | None = None,
) -> Iterator[tuple[Path, str, str, int]]:
    """Yield (absolute_path, relative_path, mtime_iso, size_bytes) using os.scandir."""
    stack: list[Path] = list(initial_stack) if initial_stack else [walk_root]
    while stack:
        if should_stop():
            if budget is not None:
                budget.resume_stack = list(stack)
                budget.stopped = True
            return
        # File-yield cap is enforced at directory boundaries so the remaining
        # directories can be checkpointed for the next cycle (mirroring the
        # directory-visit budget). Enforcing mid-directory would abandon the
        # generator without a resume point and re-scan the same prefix forever.
        if budget is not None and budget.file_cap_reached():
            budget.resume_stack = list(stack)
            budget.truncated = True
            return
        current = stack.pop()
        if budget is not None and not budget.consume_dir():
            stack.append(current)
            budget.resume_stack = list(stack)
            return
        if budget is not None and budget.dir_visits % 5000 == 0:
            logger.info("Scan progress: %d directories visited under %s", budget.dir_visits, walk_root.name)
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            if budget is not None:
                budget.note_unreadable(current, rel_root)
            continue
        dir_paths: list[Path] = []
        for entry in entries:
            if should_stop():
                if budget is not None:
                    budget.resume_stack = list(stack)
                    budget.stopped = True
                return
            if budget is not None and budget.truncated:
                budget.resume_stack = list(stack)
                return
            try:
                if entry.is_dir(follow_symlinks=False):
                    if recursive:
                        dir_paths.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                if budget is not None:
                    budget.note_unreadable(Path(entry.path), rel_root)
                continue
            path = Path(entry.path)
            if not is_syncable_extension(path.suffix):
                continue
            rel = _relative_posix(path, rel_root)
            if rel is None:
                continue
            if not _matches_globs(rel, include):
                continue
            if exclude and _matches_globs(rel, exclude):
                continue
            try:
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                if budget is not None:
                    budget.note_unreadable(path, rel_root)
                continue
            if stat.st_size > max_bytes:
                continue
            mtime_iso = (
                datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
            yield path, rel, mtime_iso, stat.st_size
        for path in sorted(dir_paths, key=lambda p: p.as_posix()):
            stack.append(path)
    if budget is not None:
        budget.resume_stack = []


def _iter_candidate_files(
    walk_targets: list[_WalkTarget],
    *,
    should_stop: Callable[[], bool],
    filters: dict[str, Any],
    max_scan_entries: int = 0,
    budget: Optional[_WalkBudget] = None,
    initial_stacks: dict[Path, list[Path]] | None = None,
) -> Iterator[UploadItem]:
    """Yield in-scope files with their source's ``SourceSpec``.

    Honours the directory visit budget and the optional file cap. The fifth
    element is the walk target's ``spec`` (access groups and document-fields
    configuration) so the upload queue can hand it to the uploader without a
    second lookup.
    """
    include = filters.get("include_globs") or list(DEFAULT_INCLUDE_GLOBS)
    exclude = filters.get("exclude_globs") or ["**/.git/**"]
    max_bytes = int(filters.get("max_file_bytes", 10_485_760))
    stacks = initial_stacks or {}
    if budget is not None and max_scan_entries > 0 and budget.max_files <= 0:
        budget.max_files = max_scan_entries

    for target in walk_targets:
        if should_stop():
            if budget is not None:
                budget.stopped = True
            break
        if budget is not None and budget.truncated:
            break
        # The file-yield cap now lives inside _walk_text_files (via the budget)
        # so it can checkpoint the remaining directory stack when it trips.
        yielded = 0
        unreadable_before = len(budget.unreadable) if budget is not None else 0
        for item in _walk_text_files(
            target.walk_root,
            target.rel_root,
            recursive=target.recursive,
            include=include,
            exclude=exclude,
            max_bytes=max_bytes,
            should_stop=should_stop,
            budget=budget,
            initial_stack=stacks.get(target.walk_root),
        ):
            yielded += 1
            yield (*item, target.spec)
        if budget is not None and budget.truncated:
            break
        if (budget is not None and not yielded and not budget.stopped
                and len(budget.unreadable) == unreadable_before):
            budget.empty_sources += 1


def _iter_m365_candidates(
    source: M365Source,
    sync_body: dict[str, Any],
    *,
    filters: dict[str, Any],
    should_stop: Callable[[], bool],
    budget: _WalkBudget,
    template_errors: Optional[Counter] = None,
) -> Iterator[UploadItem]:
    """The Microsoft 365 twin of ``_iter_candidate_files``.

    Same filters, same relative paths (relative to each source folder, as a
    filesystem walk computes them), same access groups and fields
    configuration -- only the listing comes from the change-tracked
    inventory instead of ``os.scandir``, and the first element is a
    ``RemoteFile`` that is downloaded at upload time.
    """
    include = filters.get("include_globs") or list(DEFAULT_INCLUDE_GLOBS)
    exclude = filters.get("exclude_globs") or ["**/.git/**"]
    max_bytes = int(filters.get("max_file_bytes", 10_485_760))
    files = source.files()
    ordered = sorted(files)
    fields_on = doc_fields_enabled()
    for index, src in enumerate(sync_body.get("sources") or []):
        sub = watch_root_subpath(str(src.get("path") or ""))
        if sub is None:
            logger.warning("Source %r is outside the Microsoft 365 folder; skipped", src.get("path"))
            continue
        spec = source_spec_or_none(src, index, fields_on=fields_on, template_errors=template_errors)
        if spec is None:
            continue
        recursive = bool(src.get("recursive", True))
        prefix = f"{sub}/" if sub else ""
        for full_rel in ordered:
            if should_stop():
                budget.stopped = True
                return
            if prefix and not full_rel.startswith(prefix):
                continue
            rel = full_rel[len(prefix):]
            if not rel or (not recursive and "/" in rel):
                continue
            remote = files[full_rel]
            if not is_syncable_extension(Path(remote.name).suffix):
                continue
            if not _matches_globs(rel, include):
                continue
            if exclude and _matches_globs(rel, exclude):
                continue
            if remote.size > max_bytes:
                continue
            yield remote, rel, remote.modified_iso, remote.size, spec


def _local_file(item: Any):
    """A readable local path for an upload-queue entry.

    Files on a share are read where they are. Microsoft 365 files are fetched
    into a private temp directory for the duration of the upload only.
    """
    if isinstance(item, RemoteFile):
        source = active_m365_source()
        if source is None:
            raise RuntimeError("Microsoft 365 source is no longer configured")
        return source.local_copy(item)
    return nullcontext(item)


#: setup.sh puts this in the empty folder that stands in for the share when the
#: documents are in Microsoft 365 (KNOVAS_DOCUMENTS_URL).
PLACEHOLDER_MARKER = ".knovas-no-local-documents"


def _refuse_placeholder_root() -> None:
    """Never read the Microsoft 365 stand-in folder as if it were a share.

    It is empty by design, so a cycle over it would find nothing and prune
    every document from Knovas. That happens exactly when the Microsoft 365
    settings did not reach this container (a blanked or misspelt key in
    knovas.env), so stop and say that instead.
    """
    from config import get_config

    for root in get_config().rc_watch_roots:
        if (Path(root) / PLACEHOLDER_MARKER).exists():
            raise RuntimeError(
                f"{root} is the stand-in for a OneDrive/SharePoint folder, not a share, "
                "but M365_FOLDER_URL is empty here. Check KNOVAS_DOCUMENTS_URL in "
                "knovas.env, then ./scripts/setup.sh && ./scripts/start.sh. Nothing "
                "was synced or removed."
            )


def _needs_upload(status: DocumentSyncStatus, mode: str) -> bool:
    if mode != "incremental":
        return status != "excluded_max_age"
    return status in ("pending", "modified", "fields_changed")


def _should_skip_failed_upload(upload: UploadResult, mode: str) -> bool:
    """Skip only definitively unconvertible files in incremental mode.

    Everything else - transient OS/SMB errors (locked file, "Permission
    denied", "being used by another process") and Semantix API failures - must
    stay retryable, so we never fingerprint a valid document as synced and drop
    it forever. Only errors the converter itself flags as unrecoverable skip.
    """
    if mode != "incremental" or upload.status != "error":
        return False
    return is_unconvertible_error(upload.error or "")


def _is_server_side_error(error: str) -> bool:
    """Errors from the Secure API, not from extraction: they never count
    toward the extraction retry cap."""
    lowered = error.lower()
    return (
        lowered.startswith("init failed:")
        or (lowered.startswith("part ") and " failed:" in lowered)
        or "rate limit" in lowered
    )


def _is_configuration_error(error: str) -> bool:
    """The library refused the Connector's own OCR settings (spec E5): no
    file is at fault, so the failure never counts toward the extraction
    retry cap -- after three cycles every PDF would otherwise be recorded
    partial and backfilled without OCR. Fixed by correcting the setting."""
    return error.lower().startswith(CONFIG_INVALID_PREFIX)


# --- Knovas document fields (spec 3.2, 3.6-3.7) --------------------------------


def source_spec_or_none(
    source: Mapping[str, Any],
    index: int,
    *,
    fields_on: bool,
    template_errors: Optional[Counter],
) -> Optional[SourceSpec]:
    """The ``SourceSpec`` of one sync source, or None to skip the source
    this cycle because a template does not compile (``field_template_invalid``).

    While RC_DOC_FIELDS is off nothing is compiled: the spec carries the
    access groups only and the source syncs exactly as before fields.
    """
    if not fields_on:
        return SourceSpec(access_groups=tuple(source.get("access_groups") or ()))
    try:
        return spec_from_source(source)
    except TemplateError as exc:
        if template_errors is not None:
            # Counted (and logged) once per cycle: the second call that only
            # reads the subfolder progress passes no counter.
            template_errors["field_template_invalid"] += 1
            # The source's index and the error code only: neither the
            # template nor the folder path (both may name a client).
            logger.warning(
                "Source #%d skipped this cycle: field_template_invalid (%s)", index + 1, exc.code
            )
        return None


def fields_upload_kwargs(
    spec: SourceSpec, *, fields_on: bool, previous_fields_sent: bool
) -> dict[str, Any]:
    """Keyword arguments of ``SemantixUploader.upload_file`` for one file.

    ``source`` goes along only when it can change the init body: the source
    has a fields configuration, or values staged earlier must be cleared.
    Every other call is the one made before fields existed.
    """
    kwargs: dict[str, Any] = {"access_groups": spec.access_groups}
    if fields_on and (spec.has_fields or previous_fields_sent):
        kwargs["source"] = spec
        kwargs["previous_fields_sent"] = bool(previous_fields_sent)
    return kwargs


_INIT_STATUS_RE = re.compile(r"^init failed: (\d{3})")


def _reupload_failure_class(error: str) -> str:
    """The closed class of a failed fields re-upload (``reupload_failed:<class>``)."""
    match = _INIT_STATUS_RE.match(error.strip().lower())
    if match:
        status = int(match.group(1))
        if status == 401:
            return "init_401"
        if status == 403:
            return "init_403"
        if 400 <= status < 500:
            return "init_4xx"
        if 500 <= status < 600:
            return "init_5xx"
        return "other"
    if _is_server_side_error(error):
        return "other"
    return "extract"


def _note_fields(
    stats: Optional[DocFieldsCycle], outcome: str, fields: Optional[FieldsOutcome] = None
) -> None:
    doc_fields_metrics.record_outcome(outcome)
    if fields is not None:
        doc_fields_metrics.record_warnings(fields.warning_codes)
    if stats is not None:
        stats.note_outcome(outcome, fields)


def _fields_record_for(upload: UploadResult, digest: str) -> FieldsRecord:
    """What the state DB stores for a successful upload (spec 3.7 table).

    The governing digest is the executor's (the uploader computed the same
    one from the same spec). A transient refusal stores ``REQUEUE_DIGEST``
    rather than keeping the old digest: the old one may equal the governing
    digest (a content change under an unchanged configuration) and the
    document would never come back for its fields.
    """
    outcome = upload.fields or FieldsOutcome(OUTCOME_NONE, digest=digest)
    record = record_for(outcome)
    if record.count_attempt:
        return replace(record, digest=REQUEUE_DIGEST)
    if record.digest is not None:
        return replace(record, digest=digest)
    return record


def _count_reupload_failure(
    state: SyncStateStore,
    relative_path: str,
    digest: str,
    failure_class: str,
    stats: Optional[DocFieldsCycle],
    *,
    attempts: Optional[int] = None,
) -> bool:
    """One more failed attempt of a fields re-upload; at
    ``RC_FIELDS_REUPLOAD_MAX_ATTEMPTS`` the digest is stored with
    ``reupload_failed:<class>`` and the document leaves the queue.
    Returns True when it left."""
    if attempts is None:
        attempts = state.increment_fields_attempts(relative_path)
    if attempts < fields_reupload_max_attempts():
        return False
    record = reupload_failed_record(digest, failure_class)
    state.update_fields(relative_path, record)
    _note_fields(stats, record.outcome)
    logger.warning("doc_fields outcome=%s attempts=%d", record.outcome, attempts)
    return True


def record_upload_outcome(
    state: SyncStateStore,
    relative_path: str,
    mtime_iso: str,
    size_bytes: int,
    upload: UploadResult,
    mode: str,
    *,
    digest: Optional[str] = None,
    fields_reupload: bool = False,
    reextract: bool = False,
    stats: Optional[DocFieldsCycle] = None,
) -> str:
    """Record one upload's outcome in the sync state; returns the outcome.

    Alloy: ``mechanisms/client_pipeline.als::RcRecordingMechanism`` (model
    ``data_plane/ocr_budget_failsoft.als``), pinned by
    ``tests/unit/test_sync_executor_partial.py``:

    * ``"partial"`` — the library returned, OCR pages were skipped or failed
      (or no OCR backend was available; ``document_text.partial_note_for``):
      fingerprint stored so the next cycle does not re-upload the file, note
      kept for ``scripts/backfill_partial_ocr.py``;
    * ``"synced"`` — clean upload;
    * ``"skipped"`` — the library flagged the input unconvertible: parked as
      ``skip:unconvertible`` (incremental mode only);
    * ``"retry"`` — anything else: a transient error, the RC's wall-clock
      kill, a killed child, a Secure API failure. Extraction-side failures
      are counted; past ``MAX_EXTRACT_RETRIES`` the file is recorded partial
      with ``{"reason": "extract_retries_exhausted"}`` so the backfill runs
      an OCR-disabled pass and the text pages land instead of looping.

    Full mode records nothing (as before): it re-uploads everything anyway.

    Knovas document fields (spec 3.7): ``digest`` is the governing config
    digest, None while RC_DOC_FIELDS is off (the fields columns are then
    never touched). Every outcome recorded here also stores a
    ``FieldsRecord`` with that digest -- including ``none`` when nothing was
    sent -- so a document never looks changed again; in full mode only the
    fields columns of existing rows are updated. A ``retry`` records
    nothing, but for a ``fields_changed`` re-upload (``fields_reupload``) it
    counts an attempt, and at the cap the document leaves the queue as
    ``reupload_failed:<class>``. Such a re-upload never touches the
    extraction retry counter and is never recorded partial for exhausted
    retries: its text is already complete at Knovas.

    Re-extraction (spec L6): every ``ok`` upload also stores its extraction
    stamp and the hash of what it carried, and the row leaves the
    re-extraction queue; a file found unconvertible takes the current
    stamp -- the current extractor's verdict, not an older extraction.
    ``"unchanged"``: a re-extraction (``reextract``) whose upload would
    carry exactly what Knovas holds -- nothing was sent, the stamp moves on
    and the partial note follows the new extraction. ``"kept"``: a
    re-extraction that would have missed more OCR pages than the text
    Knovas holds -- nothing was sent, the stamp moves on, hash and partial
    note stay, and the row counts as kept. A failed re-extraction
    never records a skip or a partial and never touches the extraction
    retry counter (Knovas holds the last upload): unconvertible takes the
    current stamp and leaves the queue, anything else counts an attempt and
    leaves after ``REEXTRACT_MAX_ATTEMPTS``, still outdated.
    """
    incremental = mode == "incremental"
    fields_on = digest is not None
    if upload.status == "unchanged":
        # A re-extraction whose upload would carry exactly what Knovas
        # holds: nothing was sent, nothing is billed. The stamp moves on and
        # the partial note follows the new extraction.
        state.record_reextract_unchanged(
            relative_path, upload.extraction_stamp or current_extraction_stamp(), upload.partial
        )
        return "unchanged"
    if upload.status == "kept":
        # A re-extraction that would have missed more OCR pages than the
        # text Knovas holds: nothing was sent. Knovas keeps that text; the
        # row keeps its hash and partial note and leaves the queue.
        state.record_reextract_kept(
            relative_path, upload.extraction_stamp or current_extraction_stamp()
        )
        return "kept"
    if upload.status == "ok":
        key = upload.transmission_key_id
        record = _fields_record_for(upload, digest) if fields_on else None
        if upload.partial:
            if incremental:
                state.record_partial(
                    relative_path, mtime_iso, size_bytes, key or "partial", dict(upload.partial),
                    fields=record,
                )
            elif record is not None:
                state.update_fields(relative_path, record)
            ocr_metrics.OCR_PARTIAL.inc()
            outcome = "partial"
        else:
            if incremental and key:
                state.record_upload(relative_path, mtime_iso, size_bytes, key, fields=record)
            elif record is not None and not incremental:
                state.update_fields(relative_path, record)
            outcome = "synced"
        if upload.extraction_stamp is not None:
            # Which extraction produced this upload and what it carried
            # (spec L6); the row leaves the re-extraction queue. Full mode
            # updates rows that exist only, like the fields columns.
            state.set_extraction(relative_path, upload.extraction_stamp, upload.text_sha256)
        if record is not None:
            if upload.fields is not None:
                _note_fields(stats, upload.fields.outcome, upload.fields)
            left = True
            if record.count_attempt:
                stored = state.fields_state(relative_path)
                left = _count_reupload_failure(
                    state, relative_path, digest, "fields_unavailable", stats,
                    attempts=stored.attempts if stored is not None else 0,
                )
            if fields_reupload and left and stats is not None:
                stats.reuploads_done += 1
        return outcome

    error = upload.error or "upload failed"
    if not incremental:
        return "retry"
    if reextract:
        # Knovas holds the document's last upload, so a failed re-extraction
        # is no content failure: no skip, no partial, no extraction retry.
        # Unconvertible is the current extractor's verdict -- the stamp moves
        # on and the row leaves the queue. Anything else is tried again next
        # cycle, at most REEXTRACT_MAX_ATTEMPTS times; the row stays outdated.
        if _should_skip_failed_upload(upload, mode):
            state.set_extraction_stamp(relative_path, current_extraction_stamp())
            return "skipped"
        state.count_reextract_failure(relative_path, REEXTRACT_MAX_ATTEMPTS)
        return "retry"
    if _should_skip_failed_upload(upload, mode):
        state.record_skip(
            relative_path, mtime_iso, size_bytes, reason="unconvertible",
            fields=FieldsRecord(digest, OUTCOME_NONE) if fields_on else None,
        )
        # The current extractor's verdict: not an older extraction (spec L6).
        state.set_extraction_stamp(relative_path, current_extraction_stamp())
        ocr_metrics.SKIP_UNCONVERTIBLE.inc()
        if fields_reupload and stats is not None:
            stats.reuploads_done += 1
        return "skipped"
    if fields_reupload:
        # A ``fields_changed`` re-upload: the fingerprint is unchanged and
        # Knovas already holds the document's text, so a failure here is no
        # content failure. It never counts toward MAX_EXTRACT_RETRIES and
        # never records the file partial (the backfill would re-send an
        # intact document with OCR off, and the document would leave the
        # queue as ``none``): only the fields attempts count, and at the cap
        # the document leaves the queue as ``reupload_failed:<class>``.
        if fields_on:
            if _count_reupload_failure(
                state, relative_path, digest, _reupload_failure_class(error), stats
            ) and stats is not None:
                stats.reuploads_done += 1
        return "retry"
    if _is_server_side_error(error) or _is_configuration_error(error):
        return "retry"
    attempts = state.increment_retry_count(relative_path, error=error)
    ocr_metrics.EXTRACT_RETRIES.inc()
    if attempts > MAX_EXTRACT_RETRIES:
        state.record_partial(
            relative_path,
            mtime_iso,
            size_bytes,
            "partial:extract_retries_exhausted",
            dict(RETRIES_EXHAUSTED_NOTE),
            fields=FieldsRecord(digest, OUTCOME_NONE) if fields_on else None,
        )
        ocr_metrics.OCR_PARTIAL.inc()
        return "partial"
    return "retry"


@dataclass
class _ScanPlan:
    summary: DocumentSyncSummary
    # (abs_path or RemoteFile, relative_path, mtime_iso, size_bytes, SourceSpec):
    # pending and modified files (everything in full mode).
    upload_queue: list[UploadItem]
    scanned_paths: set[str] = field(default_factory=set)
    # Paths the scan could not read (_WalkBudget.unreadable): not being in
    # ``scanned_paths`` says nothing about them or about anything below them.
    unreadable: set[str] = field(default_factory=set)
    scan_truncated: bool = False
    scan_stopped: bool = False
    # Sources read completely that came back empty (_WalkBudget.empty_sources).
    empty_sources: int = 0
    # ``fields_changed`` re-uploads, at most RC_FIELDS_REUPLOAD_PER_CYCLE and
    # only where ``max_files_per_cycle`` leaves room: uploaded after the
    # primary queue, so they never displace new or modified work.
    fields_queue: list[UploadItem] = field(default_factory=list)
    # Governing fields digest and ``fields_sent`` per queued path (fields on).
    fields_digests: dict[str, str] = field(default_factory=dict)
    fields_sent: dict[str, bool] = field(default_factory=dict)
    rel_collisions: int = 0
    template_errors: Counter = field(default_factory=Counter)
    # Re-extractions (spec L6): at most RC_REEXTRACT_PER_CYCLE queued synced
    # rows in ``_reextract_rank`` order, only where the file cap leaves room
    # after the primary and the fields queue; uploaded last.
    reextract_queue: list[UploadItem] = field(default_factory=list)
    # The stored ``text_sha256`` per queued re-extraction (None: uploaded
    # before hashes existed -- such a row is uploaded whatever the text).
    reextract_text_sha: dict[str, Optional[str]] = field(default_factory=dict)
    # Queued rows the scan reached, whether or not they fit this cycle.
    reextract_reached: int = 0

    @property
    def sources_skipped(self) -> int:
        """Sources left out this cycle (a template that does not compile).
        Their files were not scanned: nothing may be pruned, and a
        sequential subfolder may not advance."""
        return int(sum(self.template_errors.values()))


def _pointer_for_relative(identifier_prefix: str, relative_path: str) -> str:
    rel = relative_path.replace("\\", "/")
    return f"{identifier_prefix}/{rel}"


def _delete_on_remove_enabled(sync_body: dict[str, Any]) -> bool:
    ingestion = sync_body.get("ingestion") or {}
    return ingestion.get("delete_on_remove", True) is not False


def _scan_could_not_see(relative_path: str, unreadable: AbstractSet[str]) -> bool:
    """Whether this path, or a folder above it, could not be read this cycle.

    ``parents`` ends in ".", so a source that could not be read covers every
    path: paths are relative to their source and do not say which one they
    came from.
    """
    if not unreadable:
        return False
    path = PurePosixPath(relative_path)
    return relative_path in unreadable or any(str(p) in unreadable for p in path.parents)


def removal_candidates(
    state: SyncStateStore,
    scanned_paths: AbstractSet[str],
    unreadable: AbstractSet[str] = frozenset(),
) -> tuple[list[str], int]:
    """(tracked paths a complete scan no longer found, tracked paths it could not see and keeps)."""
    removals: list[str] = []
    kept = 0
    for tracked in state.list_tracked_paths():
        if tracked in scanned_paths:
            continue
        if _scan_could_not_see(tracked, unreadable):
            kept += 1
            continue
        removals.append(tracked)
    return removals, kept


def remove_documents(
    sync_body: dict[str, Any],
    uploader: SemantixUploader,
    state: SyncStateStore,
    removals: list[str],
    result: SyncRunResult,
) -> int:
    """Remove these tracked documents from Knovas; how many went. Callers pass the guard first.

    ``RC_DELETE_WORKERS`` (default 4) deletes at once (SS-1718: one by one, 9000 approved removals took hours); the
    state file is written here, on the caller's thread, as each answer comes in."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    prefix = (sync_body.get("ingestion") or {}).get("identifier_prefix", "rc-sync")
    try:
        workers = min(16, max(1, int(os.environ.get("RC_DELETE_WORKERS") or 4)))
    except ValueError:
        workers = 4

    def one(tracked: str):
        try:
            return tracked, uploader.delete_by_pointer(_pointer_for_relative(prefix, tracked))
        except Exception as exc:  # noqa: BLE001 - one failed removal is an error line, the rest go on
            return tracked, (False, type(exc).__name__)

    removed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done in as_completed([pool.submit(one, t) for t in removals]):
            tracked, (ok, err) = done.result()
            if ok:
                state.remove_tracked(tracked)
                removed += 1
                logger.info("Pruned removed document from Knovas: %s", _pointer_for_relative(prefix, tracked))
            elif err:
                result.errors.append({"path": tracked, "error": err})
    return removed


def _report_kept(kept: int, result: SyncRunResult) -> None:
    if kept:
        # A dropped share or a changed permission looks exactly like deleted
        # files from here. Removing them is not undone by the folder coming back.
        logger.warning(
            "%d document(s) NOT removed from Knovas: a folder or file above them "
            "could not be read. Check the document source.",
            kept,
        )
        result.errors.append({
            "path": "",
            "error": f"{kept} document(s) kept: their folder or file could not be read",
        })


def _prune_removed_documents(
    sync_body: dict[str, Any],
    uploader: SemantixUploader,
    state: SyncStateStore,
    scanned_paths: set[str],
    result: SyncRunResult,
    unreadable: AbstractSet[str] = frozenset(),
) -> None:
    """Remove what a complete scan no longer found, without the guard (the guard is _guarded_prune's)."""
    removals, kept = removal_candidates(state, scanned_paths, unreadable)
    remove_documents(sync_body, uploader, state, removals, result)
    _report_kept(kept, result)


def _guarded_prune(
    sync_body: dict[str, Any],
    uploader: SemantixUploader,
    state: SyncStateStore,
    plan: "_ScanPlan",
    result: SyncRunResult,
) -> None:
    """Standalone mode's removals (SS-1184, GI-CONN-02): what a complete scan no longer found leaves Knovas only
    under the deletion guard; a held set waits for a person's approval of exactly that set."""
    from sync.deletion_guard import HeldRemovals, check

    removals, kept = removal_candidates(state, plan.scanned_paths, plan.unreadable)
    held = HeldRemovals()
    if not removals:
        held.clear()
        _report_kept(kept, result)
        return
    verdict = check(tracked=state.count_tracked_paths(), removals=len(removals), empty_sources=plan.empty_sources)
    if verdict.tripped and not held.approved_for(removals):
        held.hold(removals, verdict)
        result.removals_held = held.status()
        logger.warning(
            "Deletion guard: %d document(s) NOT removed from Knovas (%s of %d tracked; %s). "
            "A person approves with POST /sync/removals/approve.",
            verdict.removals, verdict.share, verdict.tracked, ", ".join(verdict.reasons),
        )
        result.errors.append({
            "path": "",
            "error": f"deletion guard: {verdict.removals} document(s) not removed from Knovas "
                     f"({', '.join(verdict.reasons)}); waiting for a person's approval",
        })
        _report_kept(kept, result)
        return
    if verdict.tripped:
        logger.warning("Deletion guard: removing %d approved document(s)", verdict.removals)
    held.clear()
    result.files_removed = remove_documents(sync_body, uploader, state, removals, result)
    _report_kept(kept, result)


def _sequential_subfolders_enabled(sync_config: dict[str, Any] | None) -> bool:
    return bool(sync_config and sync_config.get("sequential_subfolders"))


def build_walk_targets(
    sync_body: dict[str, Any],
    sync_config: dict[str, Any] | None,
    queue: SubfolderQueue | None,
    *,
    template_errors: Optional[Counter] = None,
) -> tuple[list[_WalkTarget], Optional[SubfolderProgress]]:
    """Resolve filesystem walk targets for one scheduler cycle.

    Each target carries its source's ``SourceSpec``. A source whose field
    template does not compile is left out and counted in
    ``template_errors`` (``field_template_invalid``); the cycle goes on.
    """
    sources = sync_body.get("sources") or []
    if not sources:
        return [], None
    fields_on = doc_fields_enabled()

    if not _sequential_subfolders_enabled(sync_config):
        targets: list[_WalkTarget] = []
        for index, source in enumerate(sources):
            root, err = resolve_root(source.get("path"))
            if err or root is None:
                continue
            spec = source_spec_or_none(
                source, index, fields_on=fields_on, template_errors=template_errors
            )
            if spec is None:
                continue
            targets.append(
                _WalkTarget(
                    walk_root=root,
                    rel_root=root,
                    recursive=bool(source.get("recursive", True)),
                    access_groups=spec.access_groups,
                    spec=spec,
                    source_index=index,
                )
            )
        return targets, None

    if len(sources) != 1:
        logger.warning("sequential_subfolders requires exactly one source; using first only")
    source = sources[0]
    root, err = resolve_root(source.get("path"))
    if err or root is None or queue is None:
        return [], None

    progress = queue.progress(root)
    if progress.completed:
        return [], progress

    sub_path = queue.current_path(root)
    if sub_path is None:
        return [], progress

    spec = source_spec_or_none(source, 0, fields_on=fields_on, template_errors=template_errors)
    if spec is None:
        return [], progress
    return [
        _WalkTarget(
            walk_root=sub_path,
            rel_root=root,
            recursive=True,
            access_groups=spec.access_groups,
            spec=spec,
        ),
    ], progress


def plan_sync_cycle(
    sync_body: dict[str, Any],
    state: SyncStateStore,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    include_documents: bool = False,
    sync_config: dict[str, Any] | None = None,
    now: datetime | None = None,
    max_upload_files: int = 0,
    max_scan_entries: int = 0,
    queue: SubfolderQueue | None = None,
    m365_max_age_seconds: float = 0,
) -> _ScanPlan:
    """Single pass over the source: inventory counts + upload queue.

    The source is the watch root's file tree, or -- with ``M365_FOLDER_URL``
    set -- the OneDrive/SharePoint folder's change-tracked inventory, which
    is refreshed first and raises rather than plan from a stale view.

    Knovas document fields (spec 3.2, 3.7): while RC_DOC_FIELDS is on, each
    file's governing config digest is compared with the stored one; a synced
    file whose digest changed is ``fields_changed`` and goes to the bounded
    side queue. When several sources yield the same relative path, the first
    one's fields configuration governs every later duplicate of the cycle
    (each keeps its own access groups: content handling is unchanged), so
    the digests of the copies cannot alternate.

    Re-extraction (spec L6): a synced file whose row ``POST
    /sync/reextract/requeue`` queued is a candidate; the first
    RC_REEXTRACT_PER_CYCLE by ``_reextract_rank`` (scan order within a rank)
    form ``reextract_queue``, trimmed to what ``max_upload_files`` leaves
    after the primary and the fields queue.
    """
    m365 = active_m365_source()
    if m365 is not None:
        m365.refresh(max_age_seconds=m365_max_age_seconds)
        queue = None
    else:
        _refuse_placeholder_root()
    filters = effective_filters(sync_body, sync_config)
    mode = sync_body.get("mode", "incremental")
    max_age = filters.get("max_document_age_seconds")
    max_age_seconds = int(max_age) if max_age is not None else None
    fingerprints = state.load_fingerprints()
    summary = DocumentSyncSummary()
    upload_queue: list[UploadItem] = []
    fields_queue: list[UploadItem] = []
    scanned_paths: set[str] = set()
    incremental = mode == "incremental"
    fields_on = doc_fields_enabled()
    per_cycle = fields_reupload_per_cycle() if fields_on else 0
    fields_states = state.load_fields_states() if fields_on else {}
    fields_digests: dict[str, str] = {}
    fields_sent: dict[str, bool] = {}
    governing: dict[str, SourceSpec] = {}
    # Re-extraction (spec L6): rows POST /sync/reextract/requeue queued
    # (``resend_reason``), with their stored text hash, read once per cycle.
    reextract_rows = state.load_reextract_queue() if incremental else {}
    partial_rows = frozenset(state.partial_paths()) if reextract_rows else frozenset()
    reextract_candidates: list[tuple[int, int, UploadItem, Optional[str], bool]] = []
    reextract_seen: set[str] = set()
    rel_collisions = 0
    template_errors: Counter = Counter()
    walk_targets, _ = (
        build_walk_targets(sync_body, sync_config, queue, template_errors=template_errors)
        if m365 is None
        else ([], None)
    )
    visit_cap = max_scan_entries if max_scan_entries > 0 else 0
    budget = (
        _WalkBudget(max_dir_visits=visit_cap, max_files=max_scan_entries)
        if visit_cap
        else _WalkBudget()
    )

    initial_stacks: dict[Path, list[Path]] = {}
    if queue is not None and walk_targets:
        sources = sync_body.get("sources") or []
        if sources:
            source_root, _ = resolve_root(sources[0].get("path"))
            if source_root is not None:
                saved = queue.load_scan_stack(source_root)
                if saved:
                    initial_stacks[walk_targets[0].walk_root] = saved
                    logger.info(
                        "Resuming subfolder scan for %s (%d dirs queued)",
                        walk_targets[0].walk_root.name,
                        len(saved),
                    )

    if m365 is not None:
        candidates = _iter_m365_candidates(
            m365, sync_body, filters=filters, should_stop=should_stop, budget=budget,
            template_errors=template_errors,
        )
    else:
        candidates = _iter_candidate_files(
            walk_targets,
            should_stop=should_stop,
            filters=filters,
            max_scan_entries=max_scan_entries,
            budget=budget,
            initial_stacks=initial_stacks,
        )
    identifier_prefix = (sync_body.get("ingestion") or {}).get("identifier_prefix", "rc-sync")
    links: list[dict[str, str]] = []

    scanned = 0
    # Coverage per folder (SS-1718): each file counted under the first source whose root holds it. Counts only.
    roots = [(str(t.walk_root).rstrip("/") + "/", t.source_index) for t in walk_targets]
    for abs_path, rel, mtime_iso, size_bytes, spec in candidates:
        scanned += 1
        where = next((i for r, i in roots if str(abs_path).startswith(r)), 0) if roots else 0
        scanned_paths.add(rel)
        digest: Optional[str] = None
        if fields_on:
            first = governing.get(rel)
            if first is None:
                governing[rel] = spec
            else:
                rel_collisions += 1
                spec = replace(first, access_groups=spec.access_groups)
            digest = config_digest(rel, spec)
        if isinstance(abs_path, RemoteFile):
            links.append(
                {
                    "doc_id": _pointer_for_relative(identifier_prefix, rel),
                    "web_url": abs_path.web_url,
                    "title": abs_path.name,
                    "modified_at": abs_path.modified_iso,
                    "item_id": abs_path.item_id,
                    "drive_id": abs_path.drive_id,
                }
            )
        stored = state.lookup_stored(rel, fingerprints)
        fields_state = fields_states.get(rel)
        status = _classify_status(
            stored,
            mtime_iso,
            size_bytes,
            max_age_seconds=max_age_seconds,
            now=now,
            stored_digest=fields_state.digest if fields_state is not None else None,
            digest=digest,
        )
        summary.total += 1
        if status == "synced":
            summary.synced += 1
        elif status == "pending":
            summary.pending += 1
        elif status == "modified":
            summary.modified += 1
        elif status == "fields_changed":
            summary.fields_changed += 1
        else:
            summary.excluded_max_age += 1
        summary.count_source(where, status)
        # Only files that still need work count toward the per-cycle file cap,
        # so a folder whose leading files are already synced keeps advancing.
        # A fields re-upload is no such work: it never truncates a scan.
        budget.note_file(
            _needs_upload(status, mode) and not (incremental and status == "fields_changed")
        )
        if include_documents:
            summary.documents.append(
                DocumentSyncRecord(
                    relative_path=rel,
                    mtime_iso=mtime_iso,
                    size_bytes=size_bytes,
                    status=status,
                )
            )
        if _needs_upload(status, mode):
            item: UploadItem = (abs_path, rel, mtime_iso, size_bytes, spec)
            queued = False
            if incremental and status == "fields_changed":
                if len(fields_queue) < per_cycle:
                    fields_queue.append(item)
                    queued = True
            elif max_upload_files <= 0 or len(upload_queue) < max_upload_files:
                upload_queue.append(item)
                queued = True
            if queued and digest is not None:
                fields_digests[rel] = digest
                fields_sent[rel] = bool(fields_state is not None and fields_state.sent)
        elif status == "synced" and rel in reextract_rows and rel not in reextract_seen:
            # A queued re-extraction the scan reached; one per path (the
            # first source governs a duplicate, as it does for fields).
            reextract_seen.add(rel)
            reextract_candidates.append((
                _reextract_rank(rel, partial_rows),
                len(reextract_candidates),
                (abs_path, rel, mtime_iso, size_bytes, spec),
                digest,
                bool(fields_state is not None and fields_state.sent),
            ))

    reextract_queue: list[UploadItem] = []
    reextract_text_sha: dict[str, Optional[str]] = {}
    for _rank, _seq, queued_item, queued_digest, queued_sent in heapq.nsmallest(
        reextract_per_cycle(), reextract_candidates
    ):
        queued_rel = queued_item[1]
        reextract_queue.append(queued_item)
        reextract_text_sha[queued_rel] = reextract_rows.get(queued_rel)
        if queued_digest is not None:
            fields_digests[queued_rel] = queued_digest
            fields_sent[queued_rel] = queued_sent

    if max_upload_files > 0:
        # Re-uploads only take what the cycle's file cap leaves after new
        # and modified work; re-extractions what is left after both.
        del fields_queue[max(0, max_upload_files - len(upload_queue)):]
        del reextract_queue[max(0, max_upload_files - len(upload_queue) - len(fields_queue)):]

    if m365 is not None and not budget.stopped and not template_errors:
        # Only a complete pass describes the folder; a partial one would drop
        # the open/preview links of every document it did not reach (also
        # those of a source skipped for a field template that does not compile).
        m365.write_links(links)

    scan_truncated = budget.truncated
    # A stop/deadline interrupt is NOT the same as a completed scan: the tail is
    # unscanned, so the checkpoint must be preserved (not cleared) exactly like a
    # truncation, otherwise the cursor would advance past unscanned documents.
    scan_stopped = budget.stopped

    if queue is not None and walk_targets:
        sources = sync_body.get("sources") or []
        if sources:
            source_root, _ = resolve_root(sources[0].get("path"))
            if source_root is not None:
                if scan_truncated or scan_stopped:
                    queue.save_scan_stack(source_root, budget.resume_stack or [walk_targets[0].walk_root])
                else:
                    queue.clear_scan_stack(source_root)

    return _ScanPlan(
        summary=summary,
        upload_queue=upload_queue,
        scanned_paths=scanned_paths,
        unreadable=budget.unreadable,
        empty_sources=budget.empty_sources,
        scan_truncated=scan_truncated,
        scan_stopped=scan_stopped,
        fields_queue=fields_queue,
        fields_digests=fields_digests,
        fields_sent=fields_sent,
        rel_collisions=rel_collisions,
        template_errors=template_errors,
        reextract_queue=reextract_queue,
        reextract_text_sha=reextract_text_sha,
        reextract_reached=len(reextract_candidates),
    )


def scan_document_inventory(
    sync_body: dict[str, Any],
    *,
    should_stop: Callable[[], bool] = lambda: False,
    include_documents: bool = False,
    sync_config: dict[str, Any] | None = None,
    now: datetime | None = None,
    max_scan_entries: int = 0,
) -> DocumentSyncSummary:
    """Scan in-scope documents and classify sync status against local state."""
    state = SyncStateStore()
    queue: SubfolderQueue | None = None
    try:
        if _sequential_subfolders_enabled(sync_config):
            queue = SubfolderQueue.from_config()
        return plan_sync_cycle(
            sync_body,
            state,
            should_stop=should_stop,
            include_documents=include_documents,
            sync_config=sync_config,
            now=now,
            max_scan_entries=max_scan_entries,
            queue=queue,
            m365_max_age_seconds=60,
        ).summary
    finally:
        if queue is not None:
            queue.close()
        state.close()


def scan_with_removals(
    sync_body: dict[str, Any],
    *,
    sync_config: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[DocumentSyncSummary, list[str], Any]:
    """A dry run's scan with what it would remove (SS-1184): (summary with documents, removals, the guard's verdict).

    Removals exist only after a complete scan (not truncated, not stopped, no source skipped, not a sequential
    import); otherwise the list is empty and the verdict None. When every source came back empty the empty-source rule
    holds them all: removing the whole index is a person's decision.
    """
    from sync.deletion_guard import check

    state = SyncStateStore()
    queue: SubfolderQueue | None = None
    try:
        if _sequential_subfolders_enabled(sync_config):
            queue = SubfolderQueue.from_config()
        plan = plan_sync_cycle(
            sync_body, state, include_documents=True, sync_config=sync_config, now=now, queue=queue,
            m365_max_age_seconds=60,
        )
        if plan.scan_truncated or plan.scan_stopped or plan.sources_skipped or queue is not None:
            return plan.summary, [], None
        removals, _kept = removal_candidates(state, plan.scanned_paths, plan.unreadable)
        empty = plan.empty_sources or (1 if removals and not plan.scanned_paths else 0)
        verdict = check(tracked=state.count_tracked_paths(), removals=len(removals), empty_sources=empty)
        return plan.summary, removals, verdict
    finally:
        if queue is not None:
            queue.close()
        state.close()


def _collect_files(
    sync_body: dict[str, Any],
    *,
    should_stop: Callable[[], bool],
    sync_config: dict[str, Any] | None = None,
    now: datetime | None = None,
    max_upload_files: int = 0,
) -> list[UploadItem]:
    """Return files that need upload (pending or modified, then the bounded
    fields re-uploads; all in-scope in full mode)."""
    state = SyncStateStore()
    try:
        plan = plan_sync_cycle(
            sync_body,
            state,
            should_stop=should_stop,
            sync_config=sync_config,
            now=now,
            max_upload_files=max_upload_files,
        )
        return plan.upload_queue + plan.fields_queue
    finally:
        state.close()


def _max_files_per_cycle(sync_config: dict[str, Any] | None) -> int:
    if not sync_config:
        return 0
    raw = sync_config.get("max_files_per_cycle")
    if raw is None:
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _max_scan_entries_per_cycle(sync_config: dict[str, Any] | None) -> int:
    if not sync_config:
        return 10000
    raw = sync_config.get("max_scan_entries_per_cycle")
    if raw is None:
        return 10000 if sync_config.get("sequential_subfolders") else 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _default_max_sync_duration_minutes(sync_config: dict[str, Any] | None) -> Optional[int]:
    if not sync_config:
        return None
    raw = sync_config.get("max_sync_duration_minutes")
    if raw is not None:
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            pass
    if sync_config.get("sequential_subfolders"):
        return 120
    return None


#: Spec F5: a cycle asks Knovas at most this often whether it takes fields.
DOC_FIELDS_PROBE_INTERVAL_SECONDS = 3600.0
#: ``time.monotonic()`` of the last probe. Module memory, like the
#: scheduler's last-cycle state: it survives the worker's cycle loop and the
#: one-time runs of POST /sync (the uploader is built anew for every cycle,
#: so it cannot keep it); a restart costs at most one extra GET.
_last_doc_fields_probe: Optional[float] = None
_doc_fields_probe_lock = threading.Lock()


def _claim_doc_fields_probe() -> bool:
    """True when no probe ran within DOC_FIELDS_PROBE_INTERVAL_SECONDS; the
    slot is then taken, whatever the probe will answer."""
    global _last_doc_fields_probe
    now = time.monotonic()
    with _doc_fields_probe_lock:
        last = _last_doc_fields_probe
        if last is not None and now - last < DOC_FIELDS_PROBE_INTERVAL_SECONDS:
            return False
        _last_doc_fields_probe = now
        return True


def _requeue_not_accepted(state: SyncStateStore, plan: _ScanPlan, stats: DocFieldsCycle) -> int:
    """Queue the ``not_accepted`` rows this cycle's scan reached for a fields
    re-upload: the next cycle finds them ``fields_changed`` and re-sends them
    within RC_FIELDS_REUPLOAD_PER_CYCLE. Returns how many."""
    count = state.requeue_fields(OUTCOME_NOT_ACCEPTED, plan.scanned_paths)
    stats.requeued += count
    return count


def _probe_doc_fields(
    uploader: Any, state: SyncStateStore, plan: _ScanPlan, stats: DocFieldsCycle
) -> bool:
    """Spec F5: re-send without a trigger upload.

    ``not_accepted`` rows come back after the first upload whose answer
    carries the fields echo -- and a cycle that uploads nothing new gets
    none. So when this cycle's scan reached such rows, at most once an hour,
    ask Knovas (``uploader.probe_doc_fields``: one GET, no body). On: the
    rows are requeued exactly like after a ``staged`` echo, and True tells
    the caller that this cycle's echo check is done. Off or unknown: nothing
    changes, and the echo trigger still works. Logs the answer class and a
    count only.
    """
    probe = getattr(uploader, "probe_doc_fields", None)
    if not callable(probe):
        return False
    if not state.count_fields_requeue_candidates(OUTCOME_NOT_ACCEPTED, plan.scanned_paths):
        return False
    if not _claim_doc_fields_probe():
        return False
    answer = probe()
    requeued = _requeue_not_accepted(state, plan, stats) if answer is True else 0
    label = "on" if answer is True else "off" if answer is False else "unknown"
    logger.info("doc_fields probe=%s requeued=%d", label, requeued)
    return answer is True


def run_sync_work(
    sync_body: dict[str, Any],
    uploader: SemantixUploader,
    *,
    should_stop: Callable[[], bool] = lambda: False,
    is_in_sync_window: Callable[[], bool] = lambda: True,
    sync_config: dict[str, Any] | None = None,
    now: datetime | None = None,
    max_transmissions_in_response: int = 100,
    only_paths: frozenset[str] | None = None,
) -> SyncRunResult:
    result = SyncRunResult()
    state = SyncStateStore()
    queue: SubfolderQueue | None = None
    # The subfolder queue bounds a filesystem walk of a huge share. The
    # Microsoft 365 inventory is already an in-memory listing, so it has
    # nothing to bound and ignores the setting.
    sequential = _sequential_subfolders_enabled(sync_config) and not m365_configured()
    source_root: Path | None = None

    try:
        ensure_mtls_certificate_freshness()
        if sequential:
            queue = SubfolderQueue.from_config()
            sources = sync_body.get("sources") or []
            if sources:
                source_root, _ = resolve_root(sources[0].get("path"))

        max_scan = _max_scan_entries_per_cycle(sync_config)
        plan = plan_sync_cycle(
            sync_body,
            state,
            should_stop=should_stop,
            include_documents=False,
            sync_config=sync_config,
            now=now,
            max_upload_files=_max_files_per_cycle(sync_config),
            max_scan_entries=max_scan,
            queue=queue,
        )
        _, progress = build_walk_targets(sync_body, sync_config, queue)
        if progress is not None:
            result.subfolder_progress = progress.as_dict()

        result.document_sync = plan.summary
        result.files_scanned = plan.summary.total
        result.files_skipped = plan.summary.synced
        result.scan_truncated = plan.scan_truncated
        if plan.scan_truncated:
            result.paused_reason = "scan_limit_reached"
        elif plan.scan_stopped:
            # Scan interrupted by should_stop (e.g. max_sync_duration). Block the
            # cursor from advancing over the unscanned tail of this subfolder.
            result.paused_reason = "cycle_time_limit"

        mode = sync_body.get("mode", "incremental")
        fields_on = doc_fields_enabled()
        stats = DocFieldsCycle() if fields_on else None
        if stats is not None:
            stats.rel_collisions = plan.rel_collisions
            stats.template_errors = plan.sources_skipped
            result.doc_fields = stats
        if plan.sources_skipped:
            result.errors.append({
                "path": "",
                "error": f"field_template_invalid: {plan.sources_skipped} source(s) skipped this cycle",
            })
        order = upload_order()
        work = [(item, "new") for item in _ordered_upload_queue(plan.upload_queue, order)]
        work += [(item, "fields") for item in _ordered_upload_queue(plan.fields_queue, order)]
        # Last, in their own order (partial, .pdf, .docx, mail, the rest):
        # the re-extractions an administrator asked for (spec L6).
        work += [(item, "reextract") for item in plan.reextract_queue]
        if only_paths is not None:
            # An apply under the Platform's protocol sends what its dry run listed, nothing that appeared since.
            work = [entry for entry in work if entry[0][1] in only_paths]
        # Spec F5: after the scan, before the first upload. When the probe
        # requeued this cycle's not_accepted rows, the echo check below is done.
        requeue_checked = stats is not None and _probe_doc_fields(uploader, state, plan, stats)
        for (abs_path, rel, mtime_iso, size_bytes, spec), kind in work:
            fields_reupload = kind == "fields"
            reextract = kind == "reextract"
            if should_stop():
                result.paused_reason = "stop_requested"
                break
            if not is_in_sync_window():
                result.paused_reason = "outside_window"
                break

            digest: Optional[str] = None
            if fields_on:
                digest = plan.fields_digests.get(rel)
                if digest is None:
                    digest = config_digest(rel, spec)
            upload_kwargs = fields_upload_kwargs(
                spec, fields_on=fields_on, previous_fields_sent=plan.fields_sent.get(rel, False)
            )
            stored_sha = plan.reextract_text_sha.get(rel) if reextract else None
            if stored_sha:
                # Re-extract and compare: an upload that would carry what
                # Knovas holds is not sent. Without a stored hash (uploaded
                # before hashes existed) the document is uploaded as always.
                upload_kwargs["unchanged_text_sha256"] = stored_sha
            if reextract:
                # Nor one that misses more OCR pages than the text Knovas
                # holds: the backfill may have completed a large scan with a
                # far larger OCR budget than this cycle's. A fields re-send
                # is not held back -- only an upload delivers its values, and
                # its partial note lists the document for the backfill.
                upload_kwargs["ocr_pages_missing_at_knovas"] = ocr_pages_missing(
                    state.partial_note(rel)
                )
            send_started = time.monotonic()
            try:
                with _local_file(abs_path) as local_path:
                    upload = uploader.upload_file(local_path, rel, sync_body, **upload_kwargs)
            except requests.RequestException as exc:
                if "rate limit" in str(exc).lower():
                    result.paused_reason = "rate_limited"
                    break
                raise
            except Exception as exc:
                logger.warning(
                    "Upload raised path=%s error=%s",
                    rel,
                    exc,
                    exc_info=True,
                )
                upload = UploadResult(
                    relative_path=rel,
                    transmission_key_id=None,
                    parts=0,
                    status="error",
                    ingestion_requests=0,
                    error=str(exc),
                )
            result.ingestion_requests_sent += upload.ingestion_requests
            if stats is not None and upload.fields_dropped:
                stats.dropped.update(upload.fields_dropped)

            outcome = record_upload_outcome(
                state, rel, mtime_iso, size_bytes, upload, mode,
                digest=digest, fields_reupload=fields_reupload, reextract=reextract, stats=stats,
            )
            # The Builder's «Tempo» and the uniform knovas_component_* metrics (SS-1718 IX2): counts only.
            component_metrics.record(outcome, size_bytes=size_bytes, changed_at=mtime_iso,
                                     duration_seconds=time.monotonic() - send_started)
            if reextract:
                if outcome == "unchanged":
                    result.reextract_unchanged += 1
                elif outcome == "kept":
                    result.reextract_kept += 1
                elif upload.status == "ok":
                    result.reextract_uploaded += 1
                else:
                    result.reextract_failed += 1
            if outcome in ("unchanged", "kept"):
                # Nothing was transmitted, so there is no transmission entry.
                continue
            if (
                stats is not None
                and not requeue_checked
                and upload.fields is not None
                and upload.fields.outcome in (OUTCOME_STAGED, OUTCOME_CLEARED)
            ):
                # The server takes fields now: documents it ignored them for
                # come back within the per-cycle bound (spec 2.3). Once per
                # cycle, so an inconsistent server cannot loop a document.
                # Only documents this cycle's scan reached: a row the scan
                # never visits again (a completed sequential subfolder, a
                # removed file kept tracked) would wait for good and be
                # reported as pending forever.
                requeue_checked = True
                if _requeue_not_accepted(state, plan, stats):
                    logger.info("doc_fields requeued=%d outcome=not_accepted", stats.requeued)
            tx_entry: dict[str, Any]
            if upload.status == "ok":
                result.files_uploaded += 1
                tx_entry = {
                    "path": rel,
                    "transmission_key_id": upload.transmission_key_id,
                    "parts": upload.parts,
                    "status": "ok",
                }
                if upload.fields is not None and upload.fields.fields_sent:
                    tx_entry["fields"] = upload.fields.as_tx_entry()
                if outcome == "partial":
                    result.files_partial += 1
                    tx_entry["partial"] = upload.partial
                    logger.info("Recorded partial document for the backfill: %s %s", rel, upload.partial)
            else:
                err = upload.error or "upload failed"
                logger.warning("Upload failed path=%s error=%s", rel, err)
                if outcome == "skipped":
                    logger.info("Marked unconvertible path as skipped: %s", rel)
                elif outcome == "partial":
                    result.files_partial += 1
                    logger.warning(
                        "Extraction retries exhausted (%d); recorded partial for the "
                        "OCR-disabled backfill pass: %s",
                        MAX_EXTRACT_RETRIES,
                        rel,
                    )
                else:
                    result.files_retry += 1
                result.errors.append({"path": rel, "error": err})
                tx_entry = {"path": rel, "status": "error", "parts": upload.parts}

            if max_transmissions_in_response > 0 and len(result.transmissions) >= max_transmissions_in_response:
                result.transmissions_truncated = True
            else:
                result.transmissions.append(tx_entry)

        result.reextract_reached = plan.reextract_reached
        if plan.reextract_queue:
            # Counts only: never a path.
            logger.info(
                "reextract uploaded=%d unchanged=%d kept=%d failed=%d reached=%d",
                result.reextract_uploaded, result.reextract_unchanged, result.reextract_kept,
                result.reextract_failed, plan.reextract_reached,
            )

        if stats is not None:
            # What a requeue request may queue until the next cycle: a row
            # this scan did not reach would wait for good (spec 3.7).
            result.requeue_reachable = frozenset(
                path for path in state.fields_requeue_candidate_paths()
                if path in plan.scanned_paths
            )

        can_prune = (
            _delete_on_remove_enabled(sync_body)
            and not plan.scan_truncated
            and not plan.scan_stopped
            and not result.paused_reason
            and not sequential
            # A source skipped for a bad field template was not scanned: its
            # documents are still there and must not be removed from Knovas.
            and not plan.sources_skipped
        )
        if can_prune and not plan.scanned_paths and state.count_tracked_paths() > 0:
            # Every source came back empty while documents are tracked: a share
            # that is not mounted, a folder emptied by mistake, a source that
            # points nowhere. Pruning would remove the whole index in one cycle.
            # Leave it, and say so; a genuine emptying is one deliberate
            # "delete_all_documents" away.
            logger.warning(
                "Sources are empty but %d document(s) are tracked; NOT removing them "
                "from Knovas. Check the document source.",
                state.count_tracked_paths(),
            )
            result.errors.append({
                "path": "",
                "error": "sources empty while documents are tracked; nothing removed",
            })
        elif can_prune:
            _guarded_prune(sync_body, uploader, state, plan, result)

        if (
            sequential
            and queue is not None
            and source_root is not None
            and result.document_sync is not None
            and not plan.sources_skipped
        ):
            ds = result.document_sync
            # A single maybe_advance handles empty/fully-synced folders too:
            # it already advances one step when pending==modified==0 and the
            # scan was neither truncated nor paused. A second call here would
            # advance again and skip the next subfolder entirely (data loss).
            # Fields re-uploads count as modified: a subfolder completes only
            # once they are done -- and so do queued re-extractions (spec
            # L6) and the documents this cycle requeued: the probe (spec F5)
            # can requeue in a quiet cycle, after the scan counted, and the
            # next scan of this subfolder re-sends them -- a completed one is
            # never scanned again. A source skipped for a bad template was
            # not scanned at all and never advances.
            requeued = stats.requeued if stats is not None else 0
            queue.maybe_advance(
                source_root,
                pending=ds.pending,
                modified=ds.modified + ds.fields_changed + result.reextract_reached + requeued,
                scan_truncated=result.scan_truncated,
                paused_reason=result.paused_reason,
            )
            updated = queue.progress(source_root)
            result.subfolder_progress = updated.as_dict()
    finally:
        if queue is not None:
            queue.close()
        state.close()

    metrics = getattr(uploader, "_rate_metrics", None)
    if isinstance(metrics, IngestRateMetrics):
        result.rate_limit = metrics.as_dict()

    return result
