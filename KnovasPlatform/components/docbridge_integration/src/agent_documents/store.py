"""Agent documents: the rows (migration 0029) and the files (plan 2026-12-02-agent-documents, AD-2).

Each version of a document is a file ``<root>/<document id>/<version>.md`` (UTF-8, ``\\n`` line ends). The root is
the documents folder on the server (``/app/data/agent-documents``, on the Platform's data volume, apart from the
program files a GitHub update replaces). Names are generated: a title, a folder or anything an agent sends never
becomes part of a path (I-7). A row holds each version's SHA-256; a file that no longer matches is refused when it
is read (``DocumentDamaged``), never shown.

Load-bearing properties:

    No lost edits (I-9). A save names the version it started from; if another save came first it raises
    ``VersionConflict`` and writes nothing. Every save adds a version; a restore is a save of an old version's text.
    The document's row is locked for the save, so two writers queue.

    Fixed limits (I-11, D9). A text is at most ``MAX_BYTES`` (UTF-8); an agent saves at most ``AGENT_SAVES_PER_HOUR``
    versions in any hour. Constants, not settings.

    No rights (I-4). Nothing here stores or reads an access group; who may act is ``passes.require_pass``'s.

    No text in logs. Log lines carry ids, versions and sizes only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, List, Optional, Tuple
from uuid import UUID

logger = logging.getLogger(__name__)

#: The first part of every document's pointer in the Brain; a folder rule in Knovas on
#: ``agent-documents/<folder>/`` governs a folder's documents there.
POINTER_PREFIX = "agent-documents"
DEFAULT_FOLDER = "allgemein"
FOLDER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,59}$")
TITLE_MAX = 200
AGENT_MAX = 80
#: I-11 (D9: founders, 2026-12-02).
MAX_BYTES = 500 * 1024
AGENT_SAVES_PER_HOUR = 60
MAX_SOURCES = 200
SOURCE_MAX = 2000


class DocumentNotFound(LookupError):
    """No document by that id: missing, deleted, or not an id. Says which never."""

    status = 404

    def __init__(self) -> None:
        super().__init__("Dokument nicht gefunden.")


class VersionConflict(Exception):
    status = 409

    def __init__(self) -> None:
        super().__init__("Jemand hat das Dokument inzwischen gespeichert. Bitte neu laden und die Änderung erneut "
                         "vornehmen.")


class LimitReached(Exception):
    status = 429


class DocumentDamaged(RuntimeError):
    """A version's file is missing or no longer matches its SHA-256."""

    status = 500

    def __init__(self) -> None:
        super().__init__("Diese Fassung ist auf dem Server beschädigt oder fehlt.")


@dataclass(frozen=True)
class Document:
    id: UUID
    folder: str
    title: str
    current_version: int
    created_by_user: Optional[UUID]
    created_by_agent: Optional[str]
    created_at: datetime
    updated_at: datetime
    brain_state: str
    brain_version: int

    @property
    def pointer(self) -> str:
        return pointer_of(self.folder, self.id)


@dataclass(frozen=True)
class Version:
    version: int
    author_user: Optional[UUID]
    author_agent: Optional[str]
    author_name: str
    sha256: str
    size_bytes: int
    created_at: datetime
    restored_from: Optional[int] = None
    sources: Tuple[str, ...] = field(default_factory=tuple)


def pointer_of(folder: str, document_id: Any) -> str:
    return f"{POINTER_PREFIX}/{folder}/{document_id}"


def _uuid(value: Any) -> Optional[UUID]:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def clean_folder(value: Any) -> str:
    folder = str(value if value is not None else "").strip().lower() or DEFAULT_FOLDER
    if not FOLDER_RE.match(folder):
        raise ValueError("Ein Ordner besteht aus Kleinbuchstaben, Ziffern und Bindestrichen (höchstens 60 Zeichen).")
    return folder


def clean_title(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Der Titel fehlt.")
    title = " ".join(value.split())
    if not title:
        raise ValueError("Der Titel fehlt.")
    if len(title) > TITLE_MAX:
        raise ValueError(f"Der Titel hat höchstens {TITLE_MAX} Zeichen.")
    return title


def clean_text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Der Text fehlt.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    if "\x00" in text:
        raise ValueError("Der Text enthält ein unzulässiges Zeichen.")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError(f"Der Text ist länger als {MAX_BYTES // 1024} KB.")
    return text


def clean_sources(values: Optional[Iterable[Any]]) -> List[str]:
    out: List[str] = []
    for value in values or ():
        text = str(value or "").strip()
        if text and text not in out:
            if len(text) > SOURCE_MAX:
                raise ValueError("Eine Quelle ist zu lang.")
            out.append(text)
    if len(out) > MAX_SOURCES:
        raise ValueError(f"Höchstens {MAX_SOURCES} Quellen.")
    return out


def _agent(value: Any) -> Optional[str]:
    if value is None:
        return None
    agent = str(value).strip()
    if not agent or len(agent) > AGENT_MAX:
        raise ValueError("agent ist eine Kennung von 1 bis 80 Zeichen.")
    return agent


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_DOC_COLUMNS = ("id, folder, title, current_version, created_by_user, created_by_agent, created_at, updated_at, "
                "brain_state, brain_version")


def _document(row: Any) -> Document:
    return Document(id=row[0], folder=row[1], title=row[2], current_version=row[3], created_by_user=row[4],
                    created_by_agent=row[5], created_at=row[6], updated_at=row[7], brain_state=row[8],
                    brain_version=row[9])


class DocumentStore:
    """Rows on ``conn`` (autocommit, as the identity gate's), files under ``root``."""

    def __init__(self, conn: Any, root: Path) -> None:
        self._conn = conn
        self._root = Path(root)

    # -- files -----------------------------------------------------------------------------------------------------

    def _dir(self, document_id: UUID) -> Path:
        return self._root / str(document_id)

    def _file(self, document_id: UUID, version: int) -> Path:
        return self._dir(document_id) / f"{int(version)}.md"

    def _write(self, document_id: UUID, version: int, data: bytes) -> None:
        folder = self._dir(document_id)
        folder.mkdir(parents=True, exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=folder, prefix=".save-", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp, self._file(document_id, version))
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise

    # -- reading ---------------------------------------------------------------------------------------------------

    def get(self, document_id: Any) -> Document:
        did = _uuid(document_id)
        if did is None:
            raise DocumentNotFound()
        row = self._conn.execute(f"SELECT {_DOC_COLUMNS} FROM agent_documents WHERE id = %s AND deleted_at IS NULL",
                                 (did,)).fetchone()
        if row is None:
            raise DocumentNotFound()
        return _document(row)

    def list(self, *, folder: Optional[str] = None, limit: int = 500) -> List[Document]:
        sql = f"SELECT {_DOC_COLUMNS} FROM agent_documents WHERE deleted_at IS NULL"
        params: List[Any] = []
        if folder:
            sql += " AND folder = %s"
            params.append(clean_folder(folder))
        sql += " ORDER BY updated_at DESC, id LIMIT %s"
        params.append(max(1, min(int(limit), 2000)))
        return [_document(r) for r in self._conn.execute(sql, params).fetchall()]

    def folders(self) -> List[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT folder FROM agent_documents WHERE deleted_at IS NULL ORDER BY folder").fetchall()
        return [r[0] for r in rows]

    def versions(self, document_id: Any) -> List[Version]:
        doc = self.get(document_id)
        rows = self._conn.execute(
            "SELECT v.version, v.author_user, v.author_agent, coalesce(u.display_name, ''), v.sha256, v.size_bytes, "
            "v.created_at, v.restored_from, v.sources FROM agent_document_versions v "
            "LEFT JOIN users u ON u.id = v.author_user WHERE v.document_id = %s ORDER BY v.version DESC",
            (doc.id,)).fetchall()
        return [Version(version=r[0], author_user=r[1], author_agent=r[2], author_name=r[3], sha256=r[4],
                        size_bytes=r[5], created_at=r[6], restored_from=r[7], sources=tuple(r[8] or ()))
                for r in rows]

    def read_text(self, document_id: Any, version: Optional[int] = None) -> str:
        doc = self.get(document_id)
        wanted = doc.current_version if version is None else int(version)
        row = self._conn.execute("SELECT sha256 FROM agent_document_versions WHERE document_id = %s AND version = %s",
                                 (doc.id, wanted)).fetchone()
        if row is None:
            raise DocumentNotFound()
        try:
            data = self._file(doc.id, wanted).read_bytes()
        except OSError as exc:
            logger.error("Agent document %s version %d: file unreadable (%s)", doc.id, wanted, type(exc).__name__)
            raise DocumentDamaged() from exc
        if _sha(data) != row[0]:
            logger.error("Agent document %s version %d: file does not match its SHA-256", doc.id, wanted)
            raise DocumentDamaged()
        return data.decode("utf-8")

    # -- writing ---------------------------------------------------------------------------------------------------

    def _check_agent_limit(self, agent: Optional[str]) -> None:
        if agent is None:
            return
        count = self._conn.execute(
            "SELECT count(*) FROM agent_document_versions WHERE author_agent = %s "
            "AND created_at > now() - interval '1 hour'", (agent,)).fetchone()[0]
        if count >= AGENT_SAVES_PER_HOUR:
            raise LimitReached(f"Dieser Agent hat in der letzten Stunde schon {AGENT_SAVES_PER_HOUR} Mal gespeichert.")

    def _add_version(self, document_id: UUID, version: int, data: bytes, *, author_user: Any, author_agent: Any,
                     sources: List[str], restored_from: Optional[int]) -> None:
        self._write(document_id, version, data)
        self._conn.execute(
            "INSERT INTO agent_document_versions (document_id, version, author_user, author_agent, sha256, "
            "size_bytes, sources, restored_from) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)",
            (document_id, version, _uuid(author_user) if author_user is not None else None, author_agent,
             _sha(data), len(data), json.dumps(sources), restored_from))

    def create(self, *, folder: Any, title: Any, text: Any, author_user: Any = None, author_agent: Any = None,
               sources: Optional[Iterable[Any]] = None) -> Document:
        folder_key = clean_folder(folder)
        title_text = clean_title(title)
        data = clean_text(text).encode("utf-8")
        agent = _agent(author_agent)
        source_list = clean_sources(sources)
        if author_user is None and agent is None:
            raise ValueError("Ein Dokument hat einen Autor.")
        with self._conn.transaction():
            self._check_agent_limit(agent)
            row = self._conn.execute(
                "INSERT INTO agent_documents (folder, title, current_version, created_by_user, created_by_agent) "
                f"VALUES (%s, %s, 1, %s, %s) RETURNING {_DOC_COLUMNS}",
                (folder_key, title_text, _uuid(author_user) if author_user is not None else None, agent)).fetchone()
            doc = _document(row)
            self._add_version(doc.id, 1, data, author_user=author_user, author_agent=agent, sources=source_list,
                              restored_from=None)
        logger.info("Agent document %s created in %s (%d bytes)", doc.id, folder_key, len(data))
        return doc

    def save(self, document_id: Any, *, text: Any, base_version: Any, author_user: Any = None,
             author_agent: Any = None, title: Any = None, sources: Optional[Iterable[Any]] = None,
             restored_from: Optional[int] = None) -> Document:
        did = _uuid(document_id)
        if did is None:
            raise DocumentNotFound()
        data = clean_text(text).encode("utf-8")
        new_title = clean_title(title) if title is not None else None
        agent = _agent(author_agent)
        source_list = clean_sources(sources)
        try:
            base = int(base_version)
        except (TypeError, ValueError):
            raise ValueError("Die Fassung, von der die Änderung ausgeht, fehlt.") from None
        if author_user is None and agent is None:
            raise ValueError("Eine Fassung hat einen Autor.")
        with self._conn.transaction():
            row = self._conn.execute("SELECT current_version FROM agent_documents WHERE id = %s AND deleted_at IS NULL "
                                     "FOR UPDATE", (did,)).fetchone()
            if row is None:
                raise DocumentNotFound()
            if row[0] != base:
                raise VersionConflict()
            self._check_agent_limit(agent)
            version = base + 1
            self._add_version(did, version, data, author_user=author_user, author_agent=agent,
                              sources=source_list, restored_from=restored_from)
            doc = _document(self._conn.execute(
                "UPDATE agent_documents SET current_version = %s, title = coalesce(%s, title), updated_at = now(), "
                f"brain_state = 'pending' WHERE id = %s RETURNING {_DOC_COLUMNS}",
                (version, new_title, did)).fetchone())
        logger.info("Agent document %s saved as version %d (%d bytes)", did, version, len(data))
        return doc

    def restore(self, document_id: Any, *, version: Any, base_version: Any, author_user: Any) -> Document:
        """Save an old version's text as a new version (I-9). People only: the routes ask for the pass."""
        try:
            old = int(version)
        except (TypeError, ValueError):
            raise DocumentNotFound() from None
        text = self.read_text(document_id, old)
        return self.save(document_id, text=text, base_version=base_version, author_user=author_user,
                         restored_from=old)

    def delete(self, document_id: Any) -> Document:
        """Remove the document's files and versions at once; the row stays, marked, until the Brain's copy is gone
        (``brain.sync_once``)."""
        doc = self.get(document_id)
        with self._conn.transaction():
            self._conn.execute("UPDATE agent_documents SET deleted_at = now() WHERE id = %s", (doc.id,))
            self._conn.execute("DELETE FROM agent_document_versions WHERE document_id = %s", (doc.id,))
        shutil.rmtree(self._dir(doc.id), ignore_errors=True)
        logger.info("Agent document %s deleted", doc.id)
        return doc
