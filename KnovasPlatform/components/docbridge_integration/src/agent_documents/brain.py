"""Agent documents into the Brain, and out again when deleted (plan 2026-12-02-agent-documents, AD-5).

``sync_once`` runs every ``INTERVAL_SECONDS`` in each gunicorn worker (``BrainSyncJob``); one transaction-level
advisory lock makes one worker do a run. A run:

1. removes from the Brain each deleted document it had uploaded, then drops the row;
2. uploads each document saved at least ``DEBOUNCE_SECONDS`` ago whose newest version the Brain does not hold yet,
   at most ``PER_RUN`` per run, each taking a slot of the tenant's shared upload budget (the ``knovas_init`` slot
   Experimente uses, ``PER_MINUTE``), so the Platform's writers together stay under it.

The document goes in as Markdown parts under its pointer ``agent-documents/<folder>/<id>``, with **no access
groups** (I-4: the Platform never names rights; Knovas attaches them). While the Knovas side is not built (D11), a
document is therefore unrestricted in the Brain unless an administrator puts a folder rule on ``agent-documents/``
(or one folder under it) in Verwaltung → Zugriffsgruppen → Ordnerregeln; the feature's page says so.

A failed upload is tried again after ``RETRY_SECONDS``; a document saved again meanwhile is uploaded in its newest
version. Log lines carry ids, versions and status codes, never text.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, List, Optional

from agent_documents.store import DocumentDamaged, DocumentNotFound, DocumentStore, pointer_of

logger = logging.getLogger(__name__)

LOCK = "knovas.agent_documents.brain"
RATE_SLOT = "knovas_init"
PER_MINUTE = 2
PER_RUN = 2
DEBOUNCE_SECONDS = 60
RETRY_SECONDS = 300
INTERVAL_SECONDS = 30.0
MAX_PART_CHARS = 6000


def _status(exc: BaseException) -> Optional[int]:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None)


def split_parts(text: str, limit: int = MAX_PART_CHARS) -> List[str]:
    """Chunks of at most ``limit`` characters, cut before ``#`` headings where possible, then at paragraphs."""
    blocks: List[str] = []
    current = ""
    for paragraph in str(text or "").split("\n\n"):
        piece = paragraph if not current else "\n\n" + paragraph
        starts_section = paragraph.lstrip().startswith("#")
        if current and (len(current) + len(piece) > limit or (starts_section and len(current) > limit // 2)):
            blocks.append(current)
            current, piece = "", paragraph
        while len(piece) > limit:
            blocks.append(piece[:limit])
            piece = piece[limit:]
        current += piece
    if current.strip():
        blocks.append(current)
    return [b.strip("\n") for b in blocks if b.strip()]


def sync_once(conn: Any, client: Any, root: Path, *, take_slot: Optional[Callable[[Any], float]] = None) -> int:
    """One run; the number of documents uploaded or removed. Never raises for one document's failure."""
    if take_slot is None:
        from experiments import jobs

        def take_slot(c: Any) -> float:
            return jobs.take_rate_slot(c, RATE_SLOT, PER_MINUTE)

    done = 0
    store = DocumentStore(conn, root)
    with conn.transaction():
        if not conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (LOCK,)).fetchone()[0]:
            return 0
        removed = conn.execute(
            "SELECT id, folder, brain_version FROM agent_documents WHERE deleted_at IS NOT NULL "
            "ORDER BY deleted_at LIMIT %s FOR UPDATE SKIP LOCKED", (PER_RUN,)).fetchall()
        for document_id, folder, brain_version in removed:
            if brain_version > 0:
                try:
                    client.delete_information_object(pointer_of(folder, document_id))
                except Exception as exc:  # noqa: BLE001
                    if _status(exc) != 404:
                        logger.warning("Agent document %s: removal from the Brain failed (%s)", document_id,
                                       _status(exc) or type(exc).__name__)
                        continue
            conn.execute("DELETE FROM agent_documents WHERE id = %s", (document_id,))
            done += 1
        pending = conn.execute(
            "SELECT id, folder, title, current_version FROM agent_documents WHERE deleted_at IS NULL "
            "AND brain_state = 'pending' AND updated_at < now() - make_interval(secs => %s) "
            "AND (brain_tried_at IS NULL OR brain_tried_at < now() - make_interval(secs => %s)) "
            "ORDER BY updated_at LIMIT %s FOR UPDATE SKIP LOCKED",
            (DEBOUNCE_SECONDS, RETRY_SECONDS, PER_RUN)).fetchall()
        for document_id, folder, title, version in pending:
            try:
                text = store.read_text(document_id, version)
            except (DocumentNotFound, DocumentDamaged):
                conn.execute("UPDATE agent_documents SET brain_state = 'failed', brain_tried_at = now() "
                             "WHERE id = %s", (document_id,))
                continue
            parts = [{"snippet": part} for part in split_parts(text)]
            if not parts:
                conn.execute("UPDATE agent_documents SET brain_state = 'uploaded', brain_version = %s "
                             "WHERE id = %s", (version, document_id))
                continue
            if take_slot(conn) > 0:
                break
            pointer = pointer_of(folder, document_id)
            try:
                client.upload_text_document(pointer, title=title, description="", path=pointer, parts=parts,
                                            access_groups=None)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Agent document %s version %d: upload to the Brain failed (%s)", document_id, version,
                               _status(exc) or type(exc).__name__)
                conn.execute("UPDATE agent_documents SET brain_tried_at = now() WHERE id = %s", (document_id,))
                continue
            conn.execute("UPDATE agent_documents SET brain_state = 'uploaded', brain_version = %s, "
                         "brain_tried_at = now() WHERE id = %s", (version, document_id))
            logger.info("Agent document %s version %d uploaded to the Brain (%d parts)", document_id, version,
                        len(parts))
            done += 1
    return done


class BrainSyncJob:
    """``sync_once`` every ``interval`` seconds in this worker, on a connection of its own; never raises."""

    def __init__(self, *, connect: Callable[[], Any], client: Any, root: Path,
                 interval: float = INTERVAL_SECONDS, keep_running: Callable[[], bool] = lambda: True) -> None:
        self._connect, self._client, self._root = connect, client, Path(root)
        self._interval, self._keep_running = interval, keep_running
        self._stop = threading.Event()

    def run_once(self) -> int:
        conn = None
        try:
            conn = self._connect()
            if not getattr(conn, "autocommit", True):
                conn.autocommit = True
            return sync_once(conn, self._client, self._root)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Agent documents: Brain run failed (%s)", type(exc).__name__)
            return 0
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def run(self) -> None:
        while not self._stop.wait(self._interval):
            if not self._keep_running():
                return
            self.run_once()

    def start(self) -> "BrainSyncJob":
        threading.Thread(target=self.run, name="agent-documents-brain", daemon=True).start()
        return self

    def stop(self) -> None:
        self._stop.set()
