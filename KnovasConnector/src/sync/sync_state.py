"""Incremental sync state persisted locally (per-document path)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Literal, Optional

from config import get_config
from sync.ocr_cache import OcrDiskCache
from sync.sync_state_db import (
    ExtractionState,
    FieldsState,
    SyncStateDatabase,
    json_state_path_to_db,
)

logger = logging.getLogger(__name__)

#: ``fields_changed``: the file itself is synced, but the Knovas document
#: fields configuration that governs it changed since it was uploaded
#: (``sync_executor._classify_status``). Only the executor's scan produces
#: it; ``document_status`` and ``summarize`` stay fingerprint-only.
DocumentSyncStatus = Literal["synced", "pending", "modified", "excluded_max_age", "fields_changed"]

#: Partial-note key ``scripts/backfill_partial_ocr.py`` writes (its
#: ``UNCHANGED``): runs in a row that left the document no better. Later
#: runs skip a note that carries it; every upload is billed.
BACKFILL_UNCHANGED = "backfill_unchanged"


@dataclass(frozen=True)
class DocumentSyncRecord:
    relative_path: str
    mtime_iso: str
    size_bytes: int
    status: DocumentSyncStatus


@dataclass
class DocumentSyncSummary:
    total: int = 0
    synced: int = 0
    pending: int = 0
    modified: int = 0
    excluded_max_age: int = 0
    fields_changed: int = 0
    documents: list[DocumentSyncRecord] = field(default_factory=list)
    #: Counts per sync_body source (its index), for the Builder's coverage per folder (SS-1718).
    by_source: dict[int, dict[str, int]] = field(default_factory=dict)

    def count_source(self, index: int, status: str) -> None:
        row = self.by_source.setdefault(int(index), {"total": 0, "synced": 0, "pending": 0, "modified": 0,
                                                     "fields_changed": 0, "excluded_max_age": 0})
        row["total"] += 1
        row[status if status in row else "excluded_max_age"] += 1

    def as_dict(self, *, include_documents: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "total": self.total,
            "synced": self.synced,
            "pending": self.pending,
            "modified": self.modified,
            "excluded_max_age": self.excluded_max_age,
            "fields_changed": self.fields_changed,
        }
        if self.by_source:
            out["sources"] = [{"index": i, **row} for i, row in sorted(self.by_source.items())]
        if include_documents:
            out["documents"] = [
                {
                    "path": d.relative_path,
                    "status": d.status,
                    "mtime_iso": d.mtime_iso,
                    "size_bytes": d.size_bytes,
                }
                for d in self.documents
            ]
        return out


def status_from_fingerprint(
    stored: Optional[tuple[str, int]], mtime_iso: str, size_bytes: int
) -> DocumentSyncStatus:
    if stored is None:
        return "pending"
    if stored[0] == mtime_iso and stored[1] == size_bytes:
        return "synced"
    return "modified"


class SyncStateStore:
    """Tracks upload state per document path using mtime + size as content fingerprint."""

    def __init__(self, path: Optional[str] = None, *, read_only: bool = False):
        json_path = Path(path or get_config().rc_sync_state_path)
        self._json_path = json_path
        self._db = SyncStateDatabase(json_state_path_to_db(json_path), json_path=json_path, read_only=read_only)
        self._fingerprints: Optional[dict[str, tuple[str, int]]] = None

    def load_fingerprints(self) -> dict[str, tuple[str, int]]:
        """Load all tracked fingerprints once per scan cycle."""
        if self._fingerprints is None:
            self._fingerprints = self._db.load_fingerprints()
        return self._fingerprints

    def lookup_stored(
        self, relative_path: str, fingerprints: dict[str, tuple[str, int]]
    ) -> Optional[tuple[str, int]]:
        return self._db.lookup_fingerprint(fingerprints, relative_path)

    def document_status(
        self,
        relative_path: str,
        mtime_iso: str,
        size_bytes: int,
        *,
        fingerprints: Optional[dict[str, tuple[str, int]]] = None,
    ) -> DocumentSyncStatus:
        """Return sync status for a file at its current fingerprint."""
        fp_map = fingerprints if fingerprints is not None else self.load_fingerprints()
        stored = self._db.lookup_fingerprint(fp_map, relative_path)
        return status_from_fingerprint(stored, mtime_iso, size_bytes)

    def file_key(self, relative_path: str, mtime_iso: str, size_bytes: int) -> str:
        """Legacy composite key (tests / backward compatibility)."""
        return f"{relative_path}|{mtime_iso}|{size_bytes}"

    def should_skip(self, relative_path: str, mtime_iso: str, size_bytes: int) -> bool:
        return self.document_status(relative_path, mtime_iso, size_bytes) == "synced"

    def record_upload(
        self,
        relative_path: str,
        mtime_iso: str,
        size_bytes: int,
        transmission_key_id: str,
        *,
        fields: Any = None,
    ) -> None:
        """Record a clean upload: fingerprint stored, any partial note and
        retry counter for the path cleared. ``fields`` (a ``FieldsRecord``)
        writes the document-fields columns; None leaves them untouched."""
        fp_map = self.load_fingerprints()
        self._db.record_upload(
            relative_path,
            mtime_iso,
            size_bytes,
            transmission_key_id,
            fingerprints=fp_map,
            fields=fields,
        )
        self._db.clear_partial(relative_path)
        self._db.clear_retries(relative_path)

    def record_skip(
        self,
        relative_path: str,
        mtime_iso: str,
        size_bytes: int,
        *,
        reason: str,
        fields: Any = None,
    ) -> None:
        """Mark a path handled so incremental sync does not retry it forever."""
        self.record_upload(relative_path, mtime_iso, size_bytes, f"skip:{reason}", fields=fields)

    # ----- partial documents (GI-EXTRACT-02) ---------------------------------

    def record_partial(
        self,
        relative_path: str,
        mtime_iso: str,
        size_bytes: int,
        transmission_key_id: str,
        note: dict[str, Any],
        *,
        fields: Any = None,
    ) -> None:
        """Record a document whose text landed only in part.

        The fingerprint is stored like a clean upload, so the incremental
        cycle does not re-upload the file every time; the note keeps it
        listed for ``scripts/backfill_partial_ocr.py`` until a clean upload
        or a removal clears it. The note carries counts and reasons only.
        """
        fp_map = self.load_fingerprints()
        self._db.record_upload(
            relative_path,
            mtime_iso,
            size_bytes,
            transmission_key_id,
            fingerprints=fp_map,
            fields=fields,
        )
        self._db.set_partial(relative_path, dict(note or {}))
        self._db.clear_retries(relative_path)

    def partial_paths(self) -> list[str]:
        return self._db.list_partial_paths()

    def partial_note(self, relative_path: str) -> Optional[dict[str, Any]]:
        return self._db.get_partial(relative_path)

    def clear_partial(self, relative_path: str) -> None:
        self._db.clear_partial(relative_path)

    def count_partial_paths(self) -> int:
        return self._db.count_partial()

    # ----- Indexierung in the Builder (SS-1718 IX2) ---------------------------

    def not_indexed_counts(self) -> dict[str, int]:
        """Why documents are not (fully) in Knovas, counts only."""
        skipped = self._db.count_skipped()
        return {
            "retrying": self._db.count_retrying(),
            "partial": self._db.count_partial(),
            "unconvertible": int(skipped.get("unconvertible", 0)),
            "skipped_other": sum(v for k, v in skipped.items() if k != "unconvertible"),
        }

    def find_documents(self, text: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return self._db.find_documents(text, limit=limit)

    # ----- extraction retries ----------------------------------------------

    def retry_count(self, relative_path: str) -> int:
        return self._db.get_retry_count(relative_path)

    def increment_retry_count(self, relative_path: str, *, error: Optional[str] = None) -> int:
        """Count one retryable extraction failure; returns the new count."""
        return self._db.increment_retry(relative_path, error=error)

    def clear_retries(self, relative_path: str) -> None:
        self._db.clear_retries(relative_path)

    # ----- Knovas document fields (spec 3.7) ----------------------------------

    def load_fields_states(self) -> dict[str, FieldsState]:
        """The fields columns of every tracked path, read once per scan cycle."""
        return self._db.load_fields_states()

    def fields_state(self, relative_path: str) -> Optional[FieldsState]:
        return self._db.fields_state(relative_path)

    def update_fields(self, relative_path: str, record: Any) -> Optional[int]:
        """Write only the fields columns of a tracked path (no fingerprint);
        returns ``fields_attempts`` afterwards, None when untracked."""
        return self._db.update_fields(relative_path, record)

    def increment_fields_attempts(self, relative_path: str) -> int:
        return self._db.increment_fields_attempts(relative_path)

    def requeue_fields(self, outcome: str, paths: Optional[Collection[str]] = None) -> int:
        """Queue documents with this stored outcome for a fields re-upload
        (``not_accepted``, ``refused``, ``reupload_failed`` or ``all``);
        ``paths`` limits it to documents a scan reaches."""
        return self._db.requeue_fields(outcome, paths)

    def count_fields_requeue_candidates(
        self, outcome: str, paths: Optional[Collection[str]] = None
    ) -> int:
        return self._db.count_fields_requeue_candidates(outcome, paths)

    def fields_requeue_candidate_paths(self, outcome: str = "all") -> list[str]:
        return self._db.fields_requeue_candidate_paths(outcome)

    def fields_counts(self) -> dict[str, int]:
        return self._db.fields_counts()

    # ----- re-extraction (spec L6) ---------------------------------------------

    def extraction_state(self, relative_path: str) -> Optional[ExtractionState]:
        return self._db.extraction_state(relative_path)

    def set_extraction(
        self, relative_path: str, stamp: Optional[str], text_sha: Optional[str]
    ) -> bool:
        """After an upload: its extraction stamp and the hash of what it
        carried; the path leaves the re-extraction queue."""
        return self._db.set_extraction(relative_path, stamp, text_sha)

    def set_extraction_stamp(self, relative_path: str, stamp: str) -> bool:
        return self._db.set_extraction_stamp(relative_path, stamp)

    def record_reextract_unchanged(
        self, relative_path: str, stamp: str, partial: Optional[dict[str, Any]]
    ) -> None:
        """A re-extraction that would upload exactly what Knovas holds:
        nothing was sent. The stamp moves on, the path leaves the queue,
        and the partial note follows the NEW extraction -- a born-digital
        PDF an older release recorded partial is complete now and leaves
        the backfill list. A still partial note keeps the backfill's
        ``backfill_unchanged`` count: Knovas holds the text that pass could
        not improve, and its next run would only send it again, billed.
        Fingerprint and upload columns stay."""
        self._db.set_extraction_stamp(relative_path, stamp)
        if partial:
            note = dict(partial)
            stored = (self._db.get_partial(relative_path) or {}).get(BACKFILL_UNCHANGED)
            if isinstance(stored, int) and not isinstance(stored, bool) and stored > 0:
                note[BACKFILL_UNCHANGED] = stored
            self._db.set_partial(relative_path, note)
        else:
            self._db.clear_partial(relative_path)

    def record_reextract_kept(self, relative_path: str, stamp: str) -> None:
        """A re-extraction that would have missed more OCR pages than the
        text Knovas holds: nothing was sent. The stamp moves on, so the path
        leaves the queue and a later request does not read it again for
        nothing; it is counted as kept until an upload replaces that text.
        Hash and partial note stay: they describe what Knovas holds, and a
        partial document stays on the backfill list."""
        self._db.set_extraction_kept(relative_path, stamp)

    def count_reextract_kept(self) -> int:
        return self._db.count_reextract_kept()

    def uploads_by_minute(self, since_iso: str) -> list[tuple[str, int, int]]:
        return self._db.uploads_by_minute(since_iso)

    def count_extraction_outdated(self, stamp: str) -> int:
        return self._db.count_extraction_outdated(stamp)

    def requeue_reextract(self, stamp: str) -> int:
        """Queue every tracked path an older extraction produced (another
        stamp, or none); returns how many were newly queued."""
        return self._db.requeue_reextract(stamp)

    def count_reextract_queued(self) -> int:
        return self._db.count_reextract_queued()

    def load_reextract_queue(self) -> dict[str, Optional[str]]:
        return self._db.load_reextract_queue()

    def count_reextract_failure(self, relative_path: str, max_attempts: int) -> bool:
        return self._db.count_reextract_failure(relative_path, max_attempts)

    def status_for(self, relative_path: str, mtime_iso: str, size_bytes: int) -> str:
        """``synced`` / ``pending`` / ``modified`` for the file's current
        fingerprint. A partial document counts as synced here (it is not
        re-uploaded by the incremental cycle) but stays in ``partial_paths``."""
        return self.document_status(relative_path, mtime_iso, size_bytes)

    def summarize(
        self,
        scanned: list[tuple[str, str, int]],
        *,
        include_documents: bool = False,
    ) -> DocumentSyncSummary:
        """Classify scanned files against persisted sync state."""
        fp_map = self.load_fingerprints()
        summary = DocumentSyncSummary()
        for rel, mtime_iso, size_bytes in scanned:
            status = self.document_status(
                rel, mtime_iso, size_bytes, fingerprints=fp_map
            )
            summary.total += 1
            if status == "synced":
                summary.synced += 1
            elif status == "pending":
                summary.pending += 1
            else:
                summary.modified += 1
            if include_documents:
                summary.documents.append(
                    DocumentSyncRecord(
                        relative_path=rel,
                        mtime_iso=mtime_iso,
                        size_bytes=size_bytes,
                        status=status,
                    )
                )
        return summary

    def count_tracked_paths(self) -> int:
        return self._db.count_tracked()

    def list_tracked_paths(self) -> list[str]:
        return self._db.list_tracked_paths()

    def remove_tracked(self, relative_path: str) -> None:
        """Forget a document (deleted on the share / pruned from Knovas):
        fingerprint, partial note, retry counter and its OCR cache entries."""
        fp_map = self.load_fingerprints()
        self._db.remove_tracked(relative_path, fingerprints=fp_map)
        self._purge_ocr_cache(relative_path)

    def reset_all(self) -> None:
        """Forget every document and drop the OCR cache file."""
        self._db.remove_all()
        self._fingerprints = None
        try:
            OcrDiskCache.beside_state_path(self._json_path).purge_all()
        except Exception as exc:  # noqa: BLE001 - never fail a reset over the cache
            logger.warning("OCR cache not purged on reset: %s", type(exc).__name__)

    def _purge_ocr_cache(self, relative_path: str) -> None:
        try:
            OcrDiskCache.beside_state_path(self._json_path).purge_document(relative_path)
        except Exception as exc:  # noqa: BLE001 - never fail a prune over the cache
            logger.warning("OCR cache not purged for a removed document: %s", type(exc).__name__)

    def close(self) -> None:
        self._db.close()
