"""«Dokumente»: agent documents in the Platform (plan docs/superpowers/plans/2026-12-02-agent-documents.md).

Pages under ``/dokumente``: the list, a document (rendered), its editor with a live preview, its versions (each one
viewable and restorable), the download of the ``.md`` file, a new document, and "Gespräch als Dokument speichern"
on a chat of the Knovas Assistent (the assistant writes the document for the signed-in person).

Load-bearing:

    One check (I-1). Every route calls ``passes.require_pass`` before it reads or writes anything, through
    ``_pass``; ``tests/test_agent_documents.py`` reads this module and fails on a route that does not. Until the
    Knovas side exists the check is off (D11, ``passes.CHECKED_BY_KNOVAS``) and every signed-in person may act.

    Everything recorded (I-10). Every action and every refusal writes an audit row ``agent_document.<action>``
    with the document id and whether its pass was checked; never a title or text.

    Forms carry their own token. The browser's form posts (new, save, restore, delete, from a chat) carry a hidden
    ``csrf_token`` the handler checks first (400), as the ask page's forms do; they are listed in app.py's
    ``_CSRF_EXEMPT_ENDPOINTS``. The preview is an XHR and goes through the header gate.

    Safe display (I-8). Text reaches the page only through ``agent_documents.render`` (escaped, then formatted) or
    Jinja's autoescape. The download is ``text/markdown`` as an attachment, never shown inline.

Off unless ``AGENT_DOCUMENTS_ENABLED`` (app.py registers nothing otherwise).
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for

from agent_documents import passes
from agent_documents.render import render
from agent_documents.store import (DEFAULT_FOLDER, MAX_BYTES, DocumentDamaged, DocumentNotFound, DocumentStore,
                                   LimitReached, VersionConflict)
from identity import audit as audit_log

logger = logging.getLogger(__name__)

#: The agent id the Knovas Assistent writes under (it acts for the signed-in person).
ASSISTANT_AGENT = "knovas-assistent"
#: The form posts that check their own hidden csrf_token (app.py exempts them from the header gate).
FORM_ENDPOINTS = ("agent_documents.create", "agent_documents.save", "agent_documents.restore",
                  "agent_documents.delete", "agent_documents.from_chat", "agent_documents.save_draft",
                  "agent_documents.discard_draft")

BAD_FORM = "Das Formular ist abgelaufen. Bitte die Seite neu laden."
PAGE_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'; object-src 'none'; base-uri 'self'",
    "Cache-Control": "no-store",
}


def download_name(title: str) -> str:
    """A file name for the download: the title in ASCII letters, digits and dashes, ``.md``."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    stem = re.sub(r"[^A-Za-z0-9]+", "-", plain).strip("-")[:80] or "dokument"
    return f"{stem}.md"


def chat_markdown(chat: Any, *, stored_reply: Callable[[Any], Any]) -> tuple:
    """A chat of the Knovas Assistent as Markdown: each question a heading, each answer its statements with their
    reference numbers, then the sources. Returns ``(title, text, source pointers)``."""
    lines: List[str] = []
    sources: List[str] = []
    numbered: Dict[str, int] = {}
    listing: List[str] = []
    title = (chat.title or "Gespräch mit dem Knovas Assistenten").strip()
    lines.append(f"# {title}")
    for message in chat.messages:
        if message.role == "user":
            lines += ["", f"## {' '.join(message.text.split())}"]
            continue
        try:
            reply = stored_reply(message)
        except (ValueError, TypeError, KeyError):
            lines += ["", message.text.strip()]
            continue
        said = (getattr(reply, "reply_text", "") or "").strip()
        if said:
            lines += ["", said]
        if getattr(reply, "draft", None):
            lines += ["", f"### Entwurf: {reply.draft['title']}", "", reply.draft["text"]]
        local: Dict[int, int] = {}
        for passage in reply.passages:
            pointer = passage.pointer
            if pointer not in numbered:
                numbered[pointer] = len(numbered) + 1
                sources.append(pointer)
                page = f", Seite {passage.page}" if passage.page else ""
                listing.append(f"{numbered[pointer]}. {passage.title or pointer}{page}")
            local[passage.number] = numbered[pointer]
        for sentence in reply.sentences:
            ref = local.get(sentence.refs[0]) if sentence.refs else None
            mark = f" [{ref}]" if ref else ""
            lines += ["", f"{sentence.text.strip()}{mark}"]
            if sentence.quote:
                lines += ["", f"> {' '.join(sentence.quote.split())}"]
    if listing:
        lines += ["", "## Quellen", ""] + listing
    return title[:200], "\n".join(lines).strip() + "\n", sources


def create_agent_documents_blueprint(*, gate: Any, root: Path, csrf_valid: Callable[[str], bool],
                                     page_context: Callable[[], Dict[str, Any]]) -> Blueprint:
    bp = Blueprint("agent_documents", __name__, url_prefix="/dokumente")

    def store() -> DocumentStore:
        return DocumentStore(gate.connection(), root)

    def _pass(action: str, target: str, *, agent: Optional[str] = None) -> passes.Pass:
        """The pass for the signed-in person (and ``agent``, when one acts for them), or a 403 that is audited."""
        user = gate.current_user()
        try:
            return passes.require_pass(passes.Subject(user=user, agent=agent), target, action)
        except passes.PassRefused as exc:
            audit_log.record(gate.connection(), action=f"agent_document.{action}", actor=user,
                             target_type="agent_document", target_id=target, outcome="refused")
            abort(Response(str(exc), status=403))

    def _audit(granted: passes.Pass, document_id: Any, **detail: Any) -> None:
        audit_log.record(gate.connection(), action=f"agent_document.{granted.action}", actor=granted.subject.user,
                         target_type="agent_document", target_id=str(document_id),
                         detail={**granted.audit_detail, **detail})

    def _form_ok() -> None:
        if not csrf_valid(str(request.form.get("csrf_token", "") or "")):
            abort(Response(BAD_FORM, status=400))

    def _page(template: str, status: int = 200, **values: Any):
        response = Response(render_template(template, **page_context(), active_nav="dokumente", **values),
                            status=status)
        response.headers.update(PAGE_HEADERS)
        return response

    def _document_or_404(document_id: str):
        try:
            return store().get(document_id)
        except DocumentNotFound:
            abort(404)

    def _text_or_error(document_id: str, version: Optional[int] = None) -> str:
        try:
            return store().read_text(document_id, version)
        except DocumentNotFound:
            abort(404)
        except DocumentDamaged as exc:
            abort(Response(str(exc), status=500))

    def _editor(doc: Any, text: str, *, error: str = "", status: int = 200):
        return _page("agent_documents.html", status=status, view="edit", doc=doc, text=text, error=error,
                     max_kb=MAX_BYTES // 1024)

    # -- reading -------------------------------------------------------------------------------------------------

    @bp.get("")
    def index():
        folder = (request.args.get("ordner") or "").strip()
        granted = _pass("list", folder or "*")
        try:
            documents = store().list(folder=folder or None)
        except ValueError:
            abort(404)
        _audit(granted, folder or "*", count=len(documents))
        return _page("agent_documents.html", view="list", documents=documents, folders=store().folders(),
                     folder=folder, pass_checked=passes.CHECKED_BY_KNOVAS)

    @bp.get("/<document_id>")
    def show(document_id: str):
        granted = _pass("read", document_id)
        doc = _document_or_404(document_id)
        html = render(_text_or_error(document_id))
        _audit(granted, doc.id, version=doc.current_version)
        return _page("agent_documents.html", view="show", doc=doc, html=html, version=None)

    @bp.get("/<document_id>/fassungen")
    def versions(document_id: str):
        granted = _pass("read", document_id)
        doc = _document_or_404(document_id)
        _audit(granted, doc.id, listing="versions")
        return _page("agent_documents.html", view="versions", doc=doc, versions=store().versions(document_id))

    @bp.get("/<document_id>/fassungen/<int:version>")
    def show_version(document_id: str, version: int):
        granted = _pass("read", document_id)
        doc = _document_or_404(document_id)
        html = render(_text_or_error(document_id, version))
        _audit(granted, doc.id, version=version)
        return _page("agent_documents.html", view="show", doc=doc, html=html, version=version)

    @bp.get("/<document_id>/herunterladen")
    def download(document_id: str):
        granted = _pass("download", document_id)
        doc = _document_or_404(document_id)
        text = _text_or_error(document_id)
        _audit(granted, doc.id, version=doc.current_version)
        name = download_name(doc.title)
        response = Response(text.encode("utf-8"), mimetype="text/markdown")
        response.headers["Content-Disposition"] = f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.post("/vorschau")
    def preview():
        _pass("edit", "*")
        data = request.get_json(silent=True) or {}
        text = data.get("text")
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
            return jsonify({"success": False, "error": "Kein gültiger Text."}), 400
        return jsonify({"success": True, "html": render(text)})

    # -- writing -------------------------------------------------------------------------------------------------

    @bp.get("/neu")
    def new():
        _pass("create", request.args.get("ordner") or DEFAULT_FOLDER)
        return _page("agent_documents.html", view="new", folder=request.args.get("ordner") or DEFAULT_FOLDER,
                     title="", text="", error="", max_kb=MAX_BYTES // 1024)

    @bp.post("/neu")
    def create():
        _form_ok()
        folder = request.form.get("folder") or DEFAULT_FOLDER
        granted = _pass("create", folder)
        title, text = request.form.get("title", ""), request.form.get("text", "")
        try:
            doc = store().create(folder=folder, title=title, text=text, author_user=gate.current_user().id)
        except (ValueError, LimitReached) as exc:
            return _page("agent_documents.html", status=400, view="new", folder=folder, title=title, text=text,
                         error=str(exc), max_kb=MAX_BYTES // 1024)
        _audit(granted, doc.id, version=1)
        return redirect(url_for("agent_documents.show", document_id=doc.id), code=303)

    @bp.get("/<document_id>/bearbeiten")
    def edit(document_id: str):
        granted = _pass("edit", document_id)
        doc = _document_or_404(document_id)
        text = _text_or_error(document_id)
        _audit(granted, doc.id, step="open", version=doc.current_version)
        return _editor(doc, text)

    @bp.post("/<document_id>/bearbeiten")
    def save(document_id: str):
        _form_ok()
        granted = _pass("edit", document_id)
        doc = _document_or_404(document_id)
        text = request.form.get("text", "")
        try:
            saved = store().save(document_id, text=text, title=request.form.get("title"),
                                 base_version=request.form.get("base_version"), author_user=gate.current_user().id)
        except VersionConflict as exc:
            return _editor(doc, text, error=str(exc), status=409)
        except (ValueError, LimitReached) as exc:
            return _editor(doc, text, error=str(exc), status=400)
        except DocumentNotFound:
            abort(404)
        _audit(granted, saved.id, version=saved.current_version)
        return redirect(url_for("agent_documents.show", document_id=saved.id), code=303)

    @bp.post("/<document_id>/fassungen/<int:version>/wiederherstellen")
    def restore(document_id: str, version: int):
        _form_ok()
        granted = _pass("restore", document_id)
        doc = _document_or_404(document_id)
        try:
            saved = store().restore(document_id, version=version, base_version=request.form.get("base_version"),
                                    author_user=gate.current_user().id)
        except VersionConflict as exc:
            return _page("agent_documents.html", status=409, view="versions", doc=doc,
                         versions=store().versions(document_id), error=str(exc))
        except DocumentNotFound:
            abort(404)
        except DocumentDamaged as exc:
            abort(Response(str(exc), status=500))
        _audit(granted, saved.id, version=saved.current_version, restored_from=version)
        return redirect(url_for("agent_documents.show", document_id=saved.id), code=303)

    @bp.post("/<document_id>/loeschen")
    def delete(document_id: str):
        _form_ok()
        granted = _pass("delete", document_id)
        try:
            doc = store().delete(document_id)
        except DocumentNotFound:
            abort(404)
        _audit(granted, doc.id)
        return redirect(url_for("agent_documents.index"), code=303)

    @bp.post("/aus-gespraech/<chat_id>")
    def from_chat(chat_id: str):
        """The Knovas Assistent writes the chat as a document, acting for the signed-in person."""
        _form_ok()
        granted = _pass("create", DEFAULT_FOLDER, agent=ASSISTANT_AGENT)
        from identity.chats import ChatNotFound, ChatStore
        from web_interface.assistant_routes import stored_reply

        user = gate.current_user()
        try:
            chat = ChatStore(gate.connection()).get_chat(chat_id, owner=user.id)
        except ChatNotFound:
            abort(404)
        title, text, sources = chat_markdown(chat, stored_reply=stored_reply)
        try:
            doc = store().create(folder=DEFAULT_FOLDER, title=title, text=text, author_user=user.id,
                                 author_agent=ASSISTANT_AGENT, sources=sources)
        except LimitReached as exc:
            abort(Response(str(exc), status=429))
        except ValueError as exc:
            abort(Response(str(exc), status=400))
        _audit(granted, doc.id, version=1, sources=len(sources))
        return redirect(url_for("agent_documents.show", document_id=doc.id), code=303)

    def _chat_drafts(chat_id: str):
        """The signed-in person's own chat and its drafts by turn, or 404."""
        from identity.chats import ChatNotFound, ChatStore
        from web_interface.assistant_routes import drafts_of

        try:
            chat = ChatStore(gate.connection()).get_chat(chat_id, owner=gate.current_user().id)
        except ChatNotFound:
            abort(404)
        return chat, drafts_of(chat)

    def _back(chat: Any, turn: int):
        return redirect(url_for("assistant.chat", chat_id=str(chat.id), _anchor=f"runde-{turn}"), code=303)

    @bp.post("/aus-entwurf/<chat_id>/<int:turn>/speichern")
    def save_draft(chat_id: str, turn: int):
        """The person saves a draft the Knovas Assistent wrote in their chat (AD-4): once, whatever is pressed."""
        _form_ok()
        granted = _pass("create", DEFAULT_FOLDER, agent=ASSISTANT_AGENT)
        from agent_documents import drafts
        from assistant.drafting import document_text

        chat, found = _chat_drafts(chat_id)
        if turn not in found:
            abort(404)
        before = drafts.revised_document(turn, found, drafts.states(gate.connection(), chat.id))
        if before is not None:
            granted = _pass("edit", str(before.document_id), agent=ASSISTANT_AGENT)
        pointers = list(dict.fromkeys(source["pointer"] for source in found[turn]["sources"]))
        try:
            doc, written = drafts.save(gate.connection(), store(), chat_id=chat.id, turn=turn, drafts=found,
                                       text=document_text(found[turn]), sources=pointers,
                                       user_id=gate.current_user().id, agent=ASSISTANT_AGENT)
        except LimitReached as exc:
            abort(Response(str(exc), status=429))
        except ValueError as exc:
            abort(Response(str(exc), status=400))
        if written:
            _audit(granted, doc.id, version=doc.current_version, sources=len(pointers), draft=True)
        return _back(chat, turn)

    @bp.post("/aus-entwurf/<chat_id>/<int:turn>/verwerfen")
    def discard_draft(chat_id: str, turn: int):
        _form_ok()
        granted = _pass("create", DEFAULT_FOLDER, agent=ASSISTANT_AGENT)
        from agent_documents import drafts

        chat, found = _chat_drafts(chat_id)
        if turn not in found:
            abort(404)
        drafts.discard(gate.connection(), chat.id, turn)
        _audit(granted, DEFAULT_FOLDER, step="draft_discarded")
        return _back(chat, turn)

    return bp


__all__ = ("ASSISTANT_AGENT", "FORM_ENDPOINTS", "chat_markdown", "create_agent_documents_blueprint",
           "download_name")
