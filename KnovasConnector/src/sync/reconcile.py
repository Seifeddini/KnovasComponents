"""Reconcile the sync state with what Knovas holds (SS-875).

Between 29 October and 4 November 2026 Knovas answered uploads ``200`` and
then could not store them (its search database was read-only, then out of
memory). The Knovas Connector recorded each as synced, so it never sent them
again, and they are missing from search. Resetting the whole sync state
would re-send every document, each a billed upload with a fresh extraction.

The reconcile re-sends only what is missing. It walks Knovas's document
inventory (``GET /secured/documents``, every active document the
connector's certificate may read, with all of its pointers), maps each
tracked document to its pointer (``<identifier_prefix>/<relative path>``,
as the upload does) and lists those Knovas does not hold, optionally only
the ones uploaded in a window (``since`` / ``until``, on
``last_uploaded_at``). A document never uploaded (``skip:…``, parked as
unconvertible) is not counted.

Two steps, as the deletion guard's approval: a dry run counts, and an apply
must name that count (``count``), so the person approves what they saw; a
count that no longer matches is refused and nothing changes. The apply
forgets those uploads in the sync state, so the next cycle finds them new
and sends them again (billed; the OCR cache stays). An inventory walk that
did not finish, or any page that failed, refuses the apply: a partial walk
would read as "missing" and re-send documents Knovas has.

Counts only in answers and logs: never a path or a pointer (the uploads
are client documents).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

logger = logging.getLogger(__name__)

#: A walk longer than this many pages is cut and refused (1,000 per page:
#: five million documents).
MAX_PAGES = 5000


@dataclass
class ReconcilePlan:
    tracked: int = 0
    in_window: int = 0
    held: int = 0
    missing: list[str] = field(default_factory=list)
    pages: int = 0

    def summary(self) -> dict[str, int]:
        return {"tracked": self.tracked, "in_window": self.in_window,
                "held_by_knovas": self.held, "missing": len(self.missing),
                "pages": self.pages}


class ReconcileError(Exception):
    """The reconcile could not finish; ``code`` says why (no path)."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parse_instant(value: Optional[str]) -> Optional[datetime]:
    """An ISO 8601 instant (``Z`` or an offset; a date alone is midnight UTC)."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("an instant must be an ISO 8601 string")
    text = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def walk_inventory(list_page: Callable[[Optional[str]], tuple[list[str], Optional[str]]],
                   max_pages: int = MAX_PAGES) -> tuple[set[str], int]:
    """Every pointer Knovas lists, and the pages read. Raises
    ``ReconcileError("inventory_unreadable")`` on a failed page and
    ``("inventory_too_long")`` past *max_pages*."""
    held: set[str] = set()
    after: Optional[str] = None
    pages = 0
    while True:
        if pages >= max_pages:
            raise ReconcileError("inventory_too_long")
        try:
            pointers, after = list_page(after)
        except Exception as exc:  # noqa: BLE001 - classified, never a path
            logger.warning("reconcile: inventory page failed (%s)", type(exc).__name__)
            raise ReconcileError("inventory_unreadable") from exc
        pages += 1
        held.update(pointers)
        if not after:
            return held, pages


def plan_reconcile(uploads: Iterable[tuple[str, Optional[str], Optional[str]]],
                   held: set[str], identifier_prefix: str, *,
                   since: Optional[datetime] = None,
                   until: Optional[datetime] = None) -> ReconcilePlan:
    """The tracked uploads Knovas does not hold. *uploads* is the sync state's
    ``(relative_path, last_uploaded_at, transmission_key_id)``."""
    plan = ReconcilePlan()
    for rel, uploaded_at, key in uploads:
        plan.tracked += 1
        if key and str(key).startswith("skip:"):
            continue
        if since is not None or until is not None:
            try:
                at = parse_instant(uploaded_at) if uploaded_at else None
            except ValueError:
                at = None
            if at is None:
                continue
            if since is not None and at < since:
                continue
            if until is not None and at >= until:
                continue
        plan.in_window += 1
        pointer = f"{identifier_prefix}/{rel.replace(chr(92), '/')}"
        if pointer in held:
            plan.held += 1
        else:
            plan.missing.append(rel)
    return plan


def reconcile(state, uploader, identifier_prefix: str, *,
              since: Optional[datetime] = None, until: Optional[datetime] = None,
              apply_count: Optional[int] = None,
              max_pages: int = MAX_PAGES) -> dict:
    """Dry run (``apply_count`` None) or apply. Returns the summary, plus
    ``requeued`` on an apply. Raises ``ReconcileError`` with
    ``count_mismatch`` when *apply_count* is not the missing count now."""
    held, pages = walk_inventory(uploader.list_documents_page, max_pages=max_pages)
    plan = plan_reconcile(state.list_uploads(), held, identifier_prefix,
                          since=since, until=until)
    plan.pages = pages
    summary = plan.summary()
    if apply_count is None:
        logger.info("reconcile dry run tracked=%d in_window=%d held=%d missing=%d pages=%d",
                    plan.tracked, plan.in_window, plan.held, len(plan.missing), pages)
        return summary
    if apply_count != len(plan.missing):
        raise ReconcileError("count_mismatch")
    requeued = state.forget_uploads(plan.missing) if plan.missing else 0
    logger.info("reconcile applied requeued=%d tracked=%d held=%d pages=%d",
                requeued, plan.tracked, plan.held, pages)
    summary["requeued"] = requeued
    return summary
