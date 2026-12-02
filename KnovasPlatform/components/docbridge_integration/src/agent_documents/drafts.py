"""The drafts of a chat of the Knovas Assistent, saved or discarded (migration 0031; plan AD-4).

``save`` writes a draft into <<Dokumente>> once, however often the button is pressed: the row of (chat, turn) is
inserted first, in the same transaction. A draft that revises an earlier one becomes the next version of the document
that one was saved as; if that document is gone, or someone saved it in the meantime (I-9: no lost edits), the draft
becomes a document of its own.
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, NamedTuple, Optional, Sequence, Tuple

from agent_documents.store import DEFAULT_FOLDER, Document, DocumentNotFound, DocumentStore, VersionConflict

SAVED, DISCARDED = "saved", "discarded"


class DraftState(NamedTuple):
    state: str
    document_id: Any
    version: Optional[int]


def states(conn: Any, chat_id: Any) -> Dict[int, DraftState]:
    """By turn. A saved draft whose document was deleted has no ``document_id``."""
    rows = conn.execute(
        "SELECT r.turn, r.state, d.id, r.version FROM agent_document_drafts r LEFT JOIN agent_documents d "
        "ON d.id = r.document_id AND d.deleted_at IS NULL WHERE r.chat_id = %s", (chat_id,)).fetchall()
    return {row[0]: DraftState(row[1], row[2], row[3]) for row in rows}


def _claim(conn: Any, chat_id: Any, turn: int, state: str) -> bool:
    return conn.execute("INSERT INTO agent_document_drafts (chat_id, turn, state) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING RETURNING turn", (chat_id, turn, state)).fetchone() is not None


def discard(conn: Any, chat_id: Any, turn: int) -> None:
    _claim(conn, chat_id, turn, DISCARDED)


def revised_document(turn: int, drafts: Mapping[int, Mapping[str, Any]],
                     found: Mapping[int, DraftState]) -> Optional[DraftState]:
    """The saved document the draft of ``turn`` is a change of, or None: back along the drafts that revise."""
    at = turn
    while drafts.get(at, {}).get("revises"):
        at = max((t for t in drafts if t < at and getattr(found.get(t), "state", "") != DISCARDED), default=0)
        state = found.get(at)
        if state is not None and state.state == SAVED:
            return state if state.document_id is not None and state.version else None
    return None


def save(conn: Any, store: DocumentStore, *, chat_id: Any, turn: int, drafts: Mapping[int, Mapping[str, Any]],
         text: str, sources: Sequence[str], user_id: Any, agent: str) -> Tuple[Optional[Document], bool]:
    """``(document, whether this call wrote it)``; ``(None, False)`` when it was discarded or its document is gone."""
    found = states(conn, chat_id)
    title = drafts[turn]["title"]
    with conn.transaction():
        if not _claim(conn, chat_id, turn, SAVED):
            known = states(conn, chat_id).get(turn)
            return (store.get(known.document_id) if known and known.document_id else None), False
        doc: Optional[Document] = None
        before = revised_document(turn, drafts, found)
        if before is not None:
            try:
                doc = store.save(before.document_id, text=text, title=title, base_version=before.version,
                                 author_user=user_id, author_agent=agent, sources=sources)
            except (VersionConflict, DocumentNotFound):
                doc = None
        if doc is None:
            doc = store.create(folder=DEFAULT_FOLDER, title=title, text=text, author_user=user_id,
                               author_agent=agent, sources=sources)
        conn.execute("UPDATE agent_document_drafts SET document_id = %s, version = %s WHERE chat_id = %s AND turn = %s",
                     (doc.id, doc.current_version, chat_id, turn))
    return doc, True


__all__ = ("DISCARDED", "SAVED", "DraftState", "discard", "revised_document", "save", "states")
