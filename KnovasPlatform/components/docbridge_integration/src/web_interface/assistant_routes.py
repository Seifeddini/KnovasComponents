"""The pages of the Knovas Assistent (PMVP-22a, PMVP-23; plan FEAT-2026-11-19-platform-mvp W-01, W-03, W-04, W-06,
W-07; contract L2-PLATFORM-ASSISTANT).

The addresses (blueprint ``assistant``):

- ``POST /fragen`` (``ask``): one question from the box on the search page. The service answers once for the
  signed-in person (``assistant.service.AssistantService``: it searches as that person and checks every statement).
  ``answered`` and ``no_answer`` become that person's chat (``identity.chats.ChatStore``): a new chat titled with the
  question, the question and the answer stored in one transaction, the reply's passages granted, and a 303 to the
  chat at its newest turn. ``busy`` and ``failed`` store nothing: the page shows the plain message and the question
  stands in the box again.
- ``GET /fragen/<chat id>`` (``chat``): the chat, every turn in order, each answer drawn as it was when new; the box
  "Nachfragen oder etwas Neues fragen ..." and "Gespraech loeschen".
- ``POST /fragen/<chat id>`` (``follow_up``): a follow-up in that chat (W-06, SPEC-05). The service gets the chat's
  turns as history (a question as typed, an answer as its statements' text, one per line: never a quote, a passage
  or the stored JSON; POST-02) and searches the chat's last question and the follow-up together (decision D1).
  Stored and answered with a 303 as a question is; ``busy`` / ``failed``: the chat as it was, the message under the
  last turn, the question in the box, nothing stored.
- ``POST /fragen/<chat id>/loeschen`` (``delete_chat``): deletes the chat with its messages and references; 303 to
  the search page.
- ``GET /fragen/<chat id>/quelle/<turn>/<number>`` (``source``): opens the document of reference ``number`` of answer
  ``turn`` (1 is the first answer). It asks the Core whether the person may read that document
  (``document_readable``, as the person), grants that one document, and redirects where ``_open_href`` sends a
  passage (the dossier's pattern, PMVP-30a). A stored chat outlives the grants of its answer (an hour). A reference
  to a node of the knowledge graph (<<Wissensgraph>>, PMVP-20 brain-graph: ``brain:<node id>``) redirects to that
  node's dossier while the Brain views are on (the dossier reads as the person) and is the same 404 otherwise.
  A node passage (SS-963 NS-4, pointer ``node:<node id>``) redirects to the read-only node view and grants nothing.
- ``GET /fragen/knoten/<node id>`` (``node``): the read-only node view (SS-963 NS-4). Name, type, key, status and
  text, neighbours as links. Not a graph builder page.
- ``GET /fragen/verlauf`` (``history``): every chat of the person, 50 a page, newest first.
- the sidebar's block (``assistant_chats``, for ``_sidebar.html``): "+ Neue Frage" and the person's newest 20
  chats, grouped by their last change; "Alle Gespraeche" when there are more. A failed read draws no block.

How an answer is stored (no migration): the assistant message's text is one JSON object, the answer as shown
(``stored_answer``; since PMVP-20 conversation with the assistant's checked reply and its kind, when it gave one;
since PMVP-20 brain-graph with ``graph``, the small graph under an answer of <<Wissensgraph>>, drawn again when the
chat is opened: ``assistant.answer_graph``; an older answer without it draws none);
its references are the reply's passages with the passage text as search returned it
(decision D2: read by its owner only, deleted with the chat). A message that does not parse is drawn as one plain
paragraph without chips. Before anything is stored, NUL characters are removed, a page outside 1 to 2^31-1 becomes
no page and a reference without a pointer is left out (FU-01); a question and its answer (and a new chat) go into
one transaction, and a failed write shows the reply once, unsaved, with ``NOT_SAVED_TEXT`` (never a 500).

Owner only: every address reads and writes through ``ChatStore`` with the signed-in person as the owner; no route
takes an owner from the request. Another person's chat, a missing one and a malformed id give the same 404, before
anything is asked or granted, and the same log line.

Text stays text: autoescape is on, nothing here or in the templates is marked safe, so ``<script>``, ``**bold**`` or
``[x](http://...)`` come out as those characters (FU-11). Every address is built with ``url_for`` (FU-34); none is
taken from a reply or a title.

The switch: the installation setting ``assistant.enabled`` (PMVP-25; ``ASSISTANT_ENABLED`` pins it), read through the
settings' Resolver on every request by ``assistant_enabled``. Off, every address here answers 404 and no chat list is
drawn; the service comes from PMVP-25's factory (``assistant.core.make_service``).

The forms: each form post carries a hidden ``csrf_token`` field, checked here before anything is read; app.py exempts
these endpoints from its header gate for that reason. A refused token is the form's usual 400 ("Formular ist
abgelaufen").

Logs: one line per request with the status and counts. Never a question, a title, a statement, a quote, a pointer or
a passage (POST-04).

Deletion after 90 days (D3): ``install_assistant`` starts ``identity.chats.ChatRetentionJob`` whenever personal
accounts are on, whatever the switch says.

This file is ASCII-only (scripts/check_ascii_py.py): umlauts are ``\\u`` escapes.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from flask import Blueprint, Flask, abort, current_app, g, make_response, redirect, render_template, request, url_for

from assistant.choice import Choice, ChoiceRefused
from assistant.conversation import KINDS, NEAREST_PASSAGES, clean_title
from assistant.service import (MAX_QUESTION_BYTES, NO_ANSWER_TEXT, QUESTION_TOO_LONG_TEXT, STATUSES, Passage, Reply,
                               node_id_of_pointer,
                               Sentence, Turn, clean_unchecked, cut_to_bytes)

logger = logging.getLogger(__name__)

#: The environment variable that pins the setting ``assistant.enabled`` (platform_settings.REGISTRY).
SWITCH_ENV = "ASSISTANT_ENABLED"

#: The key of ``app.extensions`` that holds the page's wiring (``service``: the service for this request, or
#: ``assistant.core.OFF``; ``retention``: the running ``ChatRetentionJob`` or None).
EXTENSION = "assistant"

EXPIRED_TEXT = "Formular ist abgelaufen. Bitte erneut versuchen."
#: Shown under a reply whose chat could not be written (FU-01): the reply is shown once, unsaved.
NOT_SAVED_TEXT = "Dieses Gespr\u00e4ch konnte nicht gespeichert werden."
#: The page of all chats when the store cannot be read.
LIST_UNAVAILABLE_TEXT = ("Die Gespr\u00e4che k\u00f6nnen gerade nicht geladen werden. "
                         "Bitte versuchen Sie es in einem Moment noch einmal.")

#: A chat's page when the chat cannot be read (the database is down; PMVP-24): status 503, never a 500.
CHAT_UNAVAILABLE_TEXT = ("Das Gespr\u00e4ch kann gerade nicht geladen werden. "
                         "Bitte versuchen Sie es in einem Moment noch einmal.")

#: The sidebar lists the newest this many chats (D4); "Alle Gespraeche" when there are more.
SIDEBAR_CHATS = 20
#: The page of all chats shows this many at a time.
HISTORY_PAGE_SIZE = 50
#: The last page number the page of all chats accepts (an offset beyond any person's chats).
MAX_HISTORY_PAGE = 100_000
#: The version of the stored answer's JSON.
STORED_VERSION = 1
#: The statuses that become a chat; ``busy`` and ``failed`` store nothing.
STORED_STATUSES = ("answered", "no_answer")
#: A page number outside 1 to this is stored as no page (FU-01: the column is a 32-bit integer).
MAX_STORED_INT = 2 ** 31 - 1
ELLIPSIS = "\u2026"
NUL = "\x00"

try:  # Dates the way people in the firm read them (as experiments/indexer.py); UTC when tzdata is missing.
    from zoneinfo import ZoneInfo

    LOCAL_TZ: Any = ZoneInfo("Europe/Zurich")
except Exception:  # noqa: BLE001
    LOCAL_TZ = timezone.utc

GROUP_TODAY = "Heute"
GROUP_WEEK = "Diese Woche"
GROUP_EARLIER = "Fr\u00fcher"


def assistant_enabled(settings: Any = None) -> bool:
    """The switch, read on every request: the setting ``assistant.enabled`` through the settings' Resolver.

    ``settings`` defaults to the app's Resolver (``app.extensions["platform_settings"]``): the deployment's
    ``ASSISTANT_ENABLED`` pins it, else the settings page's value, else off. Whatever cannot be read counts as off.
    """
    from assistant import providers

    if settings is None:
        settings = current_app.extensions.get("platform_settings")
    if settings is None:
        return False
    try:
        return providers.is_enabled(settings.value(providers.SETTING_ENABLED))
    except Exception as exc:  # noqa: BLE001 - a switch that cannot be read is off
        logger.warning("Fragen: the switch is not readable (%s)", type(exc).__name__)
        return False


def show_unchecked(settings: Any = None) -> bool:
    """Whether <<Ohne Beleg>> is on (the founder, 2026-11-28): the setting ``assistant.show_unchecked`` through the
    settings' Resolver, read on every request (``ASSISTANT_SHOW_UNCHECKED`` pins it). On, an answer is stored with
    the statements the check removed and a turn shows them apart; off (the default), nothing of them is stored or
    shown, also of an answer stored while it was on. Whatever cannot be read counts as off."""
    from assistant import providers

    if settings is None:
        settings = current_app.extensions.get("platform_settings")
    if settings is None:
        return False
    try:
        return providers.is_enabled(settings.value(providers.SETTING_SHOW_UNCHECKED))
    except Exception as exc:  # noqa: BLE001 - a setting that cannot be read is off
        logger.warning("Fragen: the setting show_unchecked is not readable (%s)", type(exc).__name__)
        return False


#: Why a statement of <<Ohne Beleg>> did not pass, in the person's words (``assistant.check`` reasons); every other
#: reason is ``UNCHECKED_OTHER``.
UNCHECKED_REASON_TEXT = {
    "unknown_source": "Quelle nicht unter den gefundenen Textstellen",
    "quote_not_found": "Zitat steht nicht w\u00f6rtlich in der Quelle",
    "number_not_found": "Zahl steht nicht in der Quelle",
    "too_long": "zu lang",
}
UNCHECKED_OTHER = "nicht pr\u00fcfbar"


#: An agent document's pointer in the Brain (``agent_documents.store.pointer_of``), with or without a prefix before.
_DOCUMENT_POINTER = re.compile(r"(?:[^/]+/)?agent-documents/[a-z0-9][a-z0-9-]{0,59}/"
                               r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")


def removed_line(count: int) -> str:
    """The small line under an answer: how many statements the check left out (counts only, never their text)."""
    if count <= 0:
        return ""
    if count == 1:
        return "1 Aussage ohne Beleg ausgelassen"
    return f"{count} Aussagen ohne Beleg ausgelassen"


#: The stops that close a statement. The reference stands before them and is kept on their line (FU-35); the words
#: before it wrap as any text does.
_STOPS = frozenset(".!?:;\u2026")


def split_tail(text: str) -> Tuple[str, str]:
    """``(head, stop)`` of a statement: the reference goes between them.

    ``stop`` is the run of closing stops at the end (trailing white space dropped). A plain scan from the end, so
    its time grows with the length of that run and nothing else.
    """
    end = len(text.rstrip())
    start = end
    while start > 0 and text[start - 1] in _STOPS:
        start -= 1
    return text[:start], text[start:end]


@dataclass(frozen=True)
class ShownPassage:
    """A passage as the page shows it: its number, its title as ``conversation.clean_title`` gives it (PMVP-20
    conversation: no leading UUID, a matter's file as "2024-055 \u00b7 Beilage-Vertrag"), its page, and the address that
    opens its document."""

    number: int
    title: str
    page: Optional[int]
    href: str
    #: A statement of this turn quoted draft text from this passage (SS-963 NS-4).
    draft: bool = False
    #: A node passage: the link opens the read-only node view.
    node: bool = False
    #: The passage text the answer already holds (the hit, or the context read around it). Not a new fetch.
    context: str = ""


@dataclass(frozen=True)
class ShownStatement:
    """A statement as the page shows it, its reference, the id of its quote and the passage the quote is from."""

    head: str
    stop: str
    number: int
    quote: str
    quote_id: str
    passage: Optional[ShownPassage]
    #: The quote stands in draft text (SS-963 NS-4). The page labels the statement and the quote.
    draft: bool = False
    #: Text of this passage already held by the answer, split around the quote so the preview can show the
    #: quoted line in place. Empty when the quote is not found inside that text.
    context_before: str = ""
    context_after: str = ""
    #: The founder, 2026-11-30 (answers as findings): the headline, whether it is an exception to notice, and the
    #: cited passage as the source panel shows it (``quote_view``: its lines as rows, the quoted ones marked).
    title: str = ""
    attention: bool = False
    view: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class ShownUnchecked:
    """A statement the check removed, as <<Ohne Beleg>> lists it: its text, the reason in plain German, and the
    number of the reply's passage it named (None when it named none the turn lists). Plain text only: no chip, no
    link, no quote."""

    text: str
    reason: str
    source: Optional[int] = None


@dataclass(frozen=True)
class ShownTurn:
    """One question and its answer as ``ask.html`` draws them.

    ``status``: one of ``STATUSES``, ``"stored"`` (a stored answer that does not parse: ``message`` is its text, one
    plain paragraph) or ``""`` (a question without an answer). ``anchor``: the element id the 303 lands on.
    ``notice``: a line under the answer (``NOT_SAVED_TEXT``). ``reply``: the assistant's own checked words (PMVP-20
    conversation), drawn as the assistant speaking and without a source: above the statements of an ``answered``
    turn, in place of the no-answer sentence of a ``no_answer`` turn. ``graph``: the block <<Im Wissensgraphen>>
    under an ``answered`` turn of <<Wissensgraph>> (``shown_graph``: its nodes with their labels and addresses),
    ``graph_json`` the same as the JSON ``static/js/ask_graph.js`` draws; None and "" for every other turn.
    """

    question: str
    status: str
    message: str = ""
    statements: List[ShownStatement] = field(default_factory=list)
    passages: List[ShownPassage] = field(default_factory=list)
    removed: str = ""
    anchor: str = ""
    notice: str = ""
    reply: str = ""
    graph: Optional[Dict[str, Any]] = None
    graph_json: str = ""
    #: <<Ohne Beleg>>, only while ``assistant.show_unchecked`` is on: ``inline`` holds the removed statements at
    #: their place in the answer (``inline[i]`` before statement ``i``, the last list after all of them; empty when
    #: none has a place), ``unchecked`` those stored without a place (older answers), listed after the statements.
    unchecked: List[ShownUnchecked] = field(default_factory=list)
    inline: List[List[ShownUnchecked]] = field(default_factory=list)
    #: The assistant's summary above the findings (the founder, 2026-11-30), plain text.
    summary: str = ""
    #: A document the assistant wrote (``shown_draft``), or None.
    draft: Optional[Dict[str, Any]] = None


def shown_draft(draft: Any, *, turn: int = 0, state: Any = None) -> Optional[Dict[str, Any]]:
    """A draft as ``ask.html`` draws it: its HTML by ``agent_documents.render`` (escaped, then formatted), what to
    check, and what became of it (``state``: ``agent_documents.drafts.DraftState`` or None)."""
    if not draft:
        return None
    from agent_documents.render import render as markdown_html
    from assistant.drafting import document_text

    return {"title": draft["title"], "html": markdown_html(document_text(draft)), "turn": turn,
            "sources": len(draft["sources"]), "numbers": draft["flags"]["numbers"],
            "unsourced": draft["flags"]["unsourced"], "state": getattr(state, "state", ""),
            "document_id": getattr(state, "document_id", None)}


def documents_on() -> bool:
    """Whether agent documents are on in this installation (app.py registers the extension only then)."""
    return bool(current_app.extensions.get("agent_documents"))


def drafts_of(chat: Any) -> Dict[int, Dict[str, Any]]:
    """The drafts a chat holds, by the turn of their answer (1 is the first answer)."""
    found: Dict[int, Dict[str, Any]] = {}
    for turn, message in enumerate(_answers(chat), start=1):
        reply = _read_stored(message)
        if reply is not None and getattr(reply, "draft", None):
            found[turn] = reply.draft
    return found


def _document_id(pointer: Any) -> Optional[str]:
    """The id of an agent document's pointer (``agent-documents/<folder>/<id>``), or None."""
    match = _DOCUMENT_POINTER.fullmatch(pointer) if isinstance(pointer, str) else None
    return match.group(1) if match else None


def _document_note(pointer: Any) -> str:
    """What stands after the title of a source that is an agent document: whether the assistant wrote it."""
    found = _document_id(pointer)
    if found is None:
        return ""
    try:
        by_agent = current_app.extensions["agent_documents"]["by_agent"](found)
    except Exception as exc:  # noqa: BLE001 - a label never breaks an answer
        logger.warning("Fragen: an agent document's author is not readable (%s)", type(exc).__name__)
        by_agent = None
    return " \u00b7 vom Assistenten erstellt" if by_agent else " \u00b7 aus \u00abDokumente\u00bb"


def _open_href(passage: Passage, pdf_preview: bool) -> str:
    """The address that opens the passage's document, built with url_for only (FU-34).

    As a search hit opens it: a PDF in the browser's own viewer at the passage's page, the passage marked (``s=``,
    its sentence number); anything else, or a PDF while the inline preview is off, as the file itself. The pointer is
    the path too (``Passage.pointer`` is the row's ``doc_id``, which the file routes resolve as the hit's path), so the
    file routes' check that the path belongs to the pointer holds. No question goes into the address.
    """
    pointer = passage.pointer
    if _document_id(pointer) and documents_on():  # no file on the share: its page, which asks for its own pass
        return url_for("agent_documents.show", document_id=_document_id(pointer))
    if pdf_preview and pointer.lower().endswith(".pdf"):
        args: Dict[str, Any] = {"doc_id": pointer, "path": pointer}
        if passage.sentence is not None:
            args["s"] = str(passage.sentence)
        if passage.page is not None and passage.page > 0:
            args["_anchor"] = f"page={passage.page}"
        return url_for("preview_document", **args)
    return url_for("download_document", doc_id=pointer, path=pointer)


def brain_views_on() -> bool:
    """Whether the members' Brain views answer (PMVP-30a): the dossier's route is registered and ``brain_views.enabled``
    is on. Whatever cannot be read counts as off."""
    try:
        if "brain_views.dossier" not in current_app.view_functions:
            return False
        from web_interface.brain_views_routes import SWITCH, switch_on

        settings = current_app.extensions.get("platform_settings")
        return settings is not None and switch_on(settings.value(SWITCH))
    except Exception as exc:  # noqa: BLE001 - an unreadable switch is off
        logger.warning("Fragen: the brain views switch is not readable (%s)", type(exc).__name__)
        return False


def _node_href(passage: Passage) -> Optional[str]:
    """The read-only node view for a node passage (``node:<id>``), else None."""
    node_id = node_id_of_pointer(getattr(passage, "pointer", None))
    if node_id is None:
        return None
    return url_for("assistant.node", node_id=node_id)


def _graph_href(passage: Passage) -> Optional[str]:
    """For a passage of the knowledge graph (<<Wissensgraph>>, pointer ``brain:...``): the node's dossier while the
    Brain views are on, else "" (the title alone; a count has no page). None for any other passage (a document's)."""
    from assistant.graph_reads import NODE_POINTER_PREFIX, node_of_pointer

    if not isinstance(passage.pointer, str) or not passage.pointer.startswith(NODE_POINTER_PREFIX):
        return None
    node_id = node_of_pointer(passage.pointer)
    if node_id is None or not brain_views_on():
        return ""
    return url_for("brain_views.dossier", node_id=node_id)


def shown_graph(graph: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """What ``ask.html`` draws of an answer's graph (<<Im Wissensgraphen>>, PMVP-20 brain-graph): ``(graph, json)``.

    Each node gets ``label`` (its name, else its type: a node whose name the person was not shown has none) and
    ``href``: a node's dossier while the Brain views are on (the address the chips use), else "" (and always "" for
    a count). ``(None, "")`` for no graph or one of fewer than two nodes. The JSON is the data attribute
    ``ask_graph.js`` reads (autoescaped in the attribute, never marked safe)."""
    from assistant.answer_graph import clean_graph
    from assistant.graph_reads import NODE_POINTER_PREFIX, node_of_pointer

    cleaned = clean_graph(graph)
    if cleaned is None:
        return None, ""
    views_on = brain_views_on()
    nodes = []
    for node in cleaned["nodes"]:
        href = ""
        if views_on and node.get("kind") != "count" and node_of_pointer(NODE_POINTER_PREFIX + node["id"]):
            href = url_for("brain_views.dossier", node_id=node["id"])
        nodes.append({**node, "label": node["name"] or node["type"] or "Knoten", "href": href})
    shown = {"nodes": nodes, "edges": cleaned["edges"]}
    if cleaned.get("view"):  # the assistant's selection (answer_graph.curate): plain text, autoescaped, never safe
        shown["view"] = cleaned["view"]
    return shown, json.dumps(shown, ensure_ascii=False, separators=(",", ":"))


def _around_quote(quote: str, context: str) -> tuple:
    """The passage text before and after ``quote``, when the answer already holds that quote inside the passage."""
    if not quote or not context or quote not in context:
        return "", ""
    at = context.index(quote)
    return context[:at], context[at + len(quote):]


#: The most rows of a passage the source panel shows; the quoted rows always among them.
QUOTE_VIEW_ROWS = 14
#: Characters of running text the panel shows before and after the quote of a passage that is prose.
QUOTE_VIEW_CONTEXT = 240
_ROW_LABEL = re.compile(r"^\s*([^:\n]{1,60}?)\s*:\s*(.*)$")


def _row_label(raw: str) -> str:
    """A passage row's label as the panel shows it: "gegenpartei -> Partei (1)" reads "Gegenpartei"."""
    label = raw.split("->", 1)[0].strip().replace("_", " ")
    return label[:1].upper() + label[1:]


def quote_view(text: str, quote: str) -> Dict[str, Any]:
    """The cited passage as the source panel shows it (the founder, 2026-11-30: the document beside the answer,
    the cited line marked). A passage of rows ("label: value", as the knowledge graph's are) is ``{"rows": [{label,
    value, hit}]}``, at most ``QUOTE_VIEW_ROWS``, the rows the quote touches marked ``hit`` and always shown;
    running text is ``{"before", "hit", "after"}`` around the quote, cut to ``QUOTE_VIEW_CONTEXT`` characters a
    side. A quote the text does not hold as written gives ``{}``: the panel then shows the quote itself. Plain text
    only: the template escapes it."""
    text = text or ""
    quote = quote or ""
    start = text.find(quote) if quote else -1
    end = start + len(quote) if start >= 0 else -1
    if quote and start < 0:     # the quote is not in the text as written: the quote itself is shown, never lost
        return {}
    lines = []
    position = 0
    for raw in text.split("\n"):
        line_start = position
        position += len(raw) + 1
        if raw.strip():
            lines.append((raw.strip(), line_start, line_start + len(raw)))
    labelled = [_ROW_LABEL.match(line) for line, _s, _e in lines]
    if len(lines) >= 2 and sum(1 for match in labelled if match) * 2 >= len(lines):
        rows = []
        for (line, line_start, line_end), match in zip(lines, labelled):
            hit = start >= 0 and line_start < end and line_end > start
            if match:
                rows.append({"label": _row_label(match.group(1)), "value": match.group(2), "hit": hit})
            else:
                rows.append({"label": "", "value": line, "hit": hit})
        hits = [i for i, row in enumerate(rows) if row["hit"]]
        first = max(0, min(hits[0] - 3, len(rows) - QUOTE_VIEW_ROWS)) if hits else 0
        return {"rows": rows[first:first + QUOTE_VIEW_ROWS]}
    if start < 0:
        cut = text[:2 * QUOTE_VIEW_CONTEXT]
        return {"before": cut + ("\u2026" if len(text) > len(cut) else ""), "hit": "", "after": ""}
    before = text[max(0, start - QUOTE_VIEW_CONTEXT):start]
    after = text[end:end + QUOTE_VIEW_CONTEXT]
    return {"before": ("\u2026" if start > QUOTE_VIEW_CONTEXT else "") + before, "hit": text[start:end],
            "after": after + ("\u2026" if end + QUOTE_VIEW_CONTEXT < len(text) else "")}


def shown_reply(reply: Reply, pdf_preview: bool, *, turn: Optional[int] = None,
                href: Optional[Callable[[Passage], str]] = None, unchecked: bool = False,
                question: str = "") -> Dict[str, Any]:
    """What ``ask.html`` draws of a reply: plain values, the addresses built here.

    ``turn``: the answer's place in its chat (1 is the first); the quote ids are then ``zitat-<turn>-<i>``, unique
    on a page of several answers. ``href``: the address of a passage's document (a stored chat's ``source`` route);
    without it, ``_open_href``, unless the reply's passages may not be opened directly (a reply of the Brain's tools,
    ``opens_directly`` False: read with the company's key, never granted): then no address, and the page shows the
    title alone. A passage of the knowledge graph (<<Wissensgraph>>, ``brain:<node id>``) always opens as the node's
    dossier while the Brain views are on (the dossier reads as the person), else shows its title alone.
    ``unchecked`` (``show_unchecked()``): the dict also holds ``"unchecked"``, the reply's removed statements
    (<<Ohne Beleg>>), each with its reason and, when it named a passage this turn lists, that number; never a
    chip, an address or a grant. Without it the dict is as before.
    """
    if href is not None:
        document_href = href
    elif getattr(reply, "opens_directly", True):
        document_href = lambda passage: _open_href(passage, pdf_preview)  # noqa: E731
    else:
        document_href = lambda passage: ""  # noqa: E731

    def open_href(passage: Passage) -> str:
        node = _node_href(passage)
        if node is not None:
            return node
        graph = _graph_href(passage)
        return document_href(passage) if graph is None else graph

    listed = list(reply.passages)
    if reply.status != "answered":  # "Die naechsten Stellen": at most five (PMVP-20 conversation), stored ones too
        listed = listed[:NEAREST_PASSAGES]
    draft_sources = {sentence.refs[0] for sentence in reply.sentences
                     if getattr(sentence, "draft", False) and sentence.refs}
    passages = [ShownPassage(number=p.number, title=clean_title(p.title) + _document_note(p.pointer), page=p.page, href=open_href(p),
                             draft=p.number in draft_sources, node=node_id_of_pointer(p.pointer) is not None,
                             context=p.text or "")
                for p in listed]
    by_number = {p.number: p for p in passages}
    text_of = {p.number: (p.text or "") for p in reply.passages}
    statements: List[ShownStatement] = []
    for index, sentence in enumerate(reply.sentences, start=1):
        number = sentence.refs[0] if sentence.refs else 0
        head, stop = split_tail(sentence.text)
        quote_id = f"zitat-{index}" if turn is None else f"zitat-{turn}-{index}"
        passage = by_number.get(number)
        before, after = _around_quote(sentence.quote, passage.context if passage is not None else "")
        statements.append(ShownStatement(head=head, stop=stop, number=number, quote=sentence.quote,
                                         quote_id=quote_id, passage=passage,
                                         draft=bool(getattr(sentence, "draft", False)),
                                         context_before=before, context_after=after,
                                         title=getattr(sentence, "title", "") or "",
                                         attention=bool(getattr(sentence, "attention", False)),
                                         view=quote_view(text_of.get(number, ""), sentence.quote)))
    graph, graph_json = shown_graph(getattr(reply, "graph", None)) if reply.status == "answered" else (None, "")
    if graph is not None:
        # The graph as a story (the founder, 2026-11-30): which nodes and edges each finding stands on, the subject
        # asked about and the hub; computed when drawn, never stored (assistant.graph_steps).
        from assistant.graph_steps import steps_for

        story = steps_for(graph, [{"n": i, "title": s.title, "text": s.head + s.stop, "ref": s.number,
                                   "flag": s.attention} for i, s in enumerate(statements, start=1)], question)
        graph = {**graph, "story": story}
        graph_json = json.dumps(graph, ensure_ascii=False, separators=(",", ":"))
    shown = {"statements": statements, "passages": passages, "removed": removed_line(reply.removed),
             "reply": getattr(reply, "reply_text", "") or "", "graph": graph, "graph_json": graph_json,
             "summary": getattr(reply, "summary", "") or "" if reply.status == "answered" else ""}
    if unchecked:
        kept = clean_unchecked([_unchecked_item(u) for u in getattr(reply, "unchecked", ()) or ()])
        inline: List[List[ShownUnchecked]] = [[] for _ in range(len(statements) + 1)]
        apart: List[ShownUnchecked] = []
        for u in kept:
            item = ShownUnchecked(text=u.text, reason=UNCHECKED_REASON_TEXT.get(u.reason, UNCHECKED_OTHER),
                                  source=u.source if u.source in by_number else None)
            if u.at is None:
                apart.append(item)
            else:
                inline[min(u.at, len(statements))].append(item)
        shown["unchecked"] = apart
        shown["inline"] = inline if any(inline) else []
    return shown


def _unchecked_item(item: Any) -> Dict[str, Any]:
    return {"text": getattr(item, "text", ""), "reason": getattr(item, "reason", ""),
            "source": getattr(item, "source", None), "at": getattr(item, "at", None)}


def _plain(status: str, message: str) -> Reply:
    return Reply(status=status, message=message)


# --- what is stored ------------------------------------------------------------------------------------------------


def _clean(text: Any) -> str:
    """Text without NUL characters (FU-01: PostgreSQL's text refuses them)."""
    return str(text if text is not None else "").replace(NUL, "")


def _storable_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_STORED_INT


def chat_title(question: str) -> str:
    """The chat's title: the question as one line, cut at a word to at most 200 characters with an ellipsis (FU-02).

    A single word longer than that is cut inside it.
    """
    from identity.chats import TITLE_MAX

    line = " ".join(_clean(question).split())
    if len(line) <= TITLE_MAX:
        return line
    head = line[:TITLE_MAX - 1]
    if line[TITLE_MAX - 1] != " " and " " in head:
        head = head[:head.rindex(" ")]
    return head.rstrip() + ELLIPSIS


def stored_answer(reply: Reply, *, keep_unchecked: bool = False) -> Tuple[str, List[Dict[str, Any]]]:
    """The assistant message of an ``answered`` or ``no_answer`` reply as it is stored: ``(text, references)``.

    ``text`` is one JSON object, the answer as shown: ``{"v": 1, "status", "statements": [{"text", "source",
    "quote"}], "removed", "sentences": {"<passage number>": <sentence number>}}``, and ``"reply"`` and ``"kind"``
    when the assistant gave a checked reply (PMVP-20 conversation; an older reader ignores them), and ``"graph"``
    (``{"nodes", "edges"}``, ``assistant.answer_graph``) under an ``answered`` reply of <<Wissensgraph>> that has
    one (PMVP-20 brain-graph), and ``"unchecked"`` (``[{"text", "reason", "source"}]``, at most
    ``service.MAX_UNCHECKED``) only with ``keep_unchecked`` (``assistant.show_unchecked`` on at answer time) and
    when the check removed a statement it can list (<<Ohne Beleg>>, the founder, 2026-11-28). ``references`` are
    the reply's
    passages: number, pointer, page, title and the passage text as search returned it (D2). Cleaned first (FU-01):
    no NUL anywhere, a page outside 1 to 2^31-1 as no page, a reference without a pointer left out.
    """
    statements = [{"text": _clean(s.text), "source": (s.refs[0] if s.refs else 0), "quote": _clean(s.quote),
                   **({"title": _clean(s.title)} if getattr(s, "title", "") else {}),
                   **({"flag": "attention"} if getattr(s, "attention", False) else {}),
                   **({"draft": True} if getattr(s, "draft", False) else {})}
                  for s in reply.sentences]
    references: List[Dict[str, Any]] = []
    sentences: Dict[str, int] = {}
    for passage in reply.passages:
        pointer = _clean(passage.pointer)
        if not pointer or not _storable_int(passage.number):
            continue
        references.append({"number": passage.number, "pointer": pointer,
                           "page": passage.page if _storable_int(passage.page) else None,
                           "title": _clean(passage.title), "text": _clean(passage.text)})
        if _storable_int(passage.sentence):
            sentences[str(passage.number)] = passage.sentence
    stored: Dict[str, Any] = {"v": STORED_VERSION, "status": reply.status, "statements": statements,
                              "removed": max(0, int(reply.removed or 0)), "sentences": sentences}
    said = _clean(getattr(reply, "reply_text", "") or "")
    if said:
        stored["reply"] = said
        stored["kind"] = _clean(getattr(reply, "reply_kind", "") or "")
    if reply.status == "answered" and getattr(reply, "graph", None):
        from assistant.answer_graph import clean_graph

        graph = clean_graph(reply.graph)
        if graph is not None:
            stored["graph"] = graph
    summary = _clean(getattr(reply, "summary", "") or "")
    if reply.status == "answered" and summary:
        stored["summary"] = summary
    if getattr(reply, "draft", None):
        stored["draft"] = reply.draft
    if keep_unchecked:
        kept = clean_unchecked([_unchecked_item(u) for u in getattr(reply, "unchecked", ()) or ()])
        if kept:
            stored["unchecked"] = [{"text": u.text, "reason": u.reason, "source": u.source,
                                    **({"at": u.at} if u.at is not None else {})} for u in kept]
    return json.dumps(stored, ensure_ascii=False), references


def _int_value(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("not an integer")
    return value


def stored_reply(message: Any) -> Reply:
    """The reply a stored assistant message holds, as the page drew it when new. Raises ValueError, TypeError or
    KeyError when the text is not the shape ``stored_answer`` writes."""
    data = json.loads(message.text)
    if not isinstance(data, dict) or data.get("v") != STORED_VERSION or data.get("status") not in STORED_STATUSES:
        raise ValueError("not a stored answer")
    statements = data["statements"]
    sentence_of = data.get("sentences", {})
    if not isinstance(statements, list) or not isinstance(sentence_of, dict):
        raise TypeError("not a stored answer")
    sentences = []
    for item in statements:
        if not isinstance(item, dict) or not isinstance(item["text"], str) or not isinstance(item["quote"], str):
            raise TypeError("not a statement")
        title = item.get("title", "")
        sentences.append(Sentence(text=item["text"], refs=(_int_value(item["source"]),), quote=item["quote"],
                                  title=" ".join(title.split()) if isinstance(title, str) else "",
                                  attention=item.get("flag") == "attention",
                                  draft=item.get("draft") is True))
    numbers = {int(key): _int_value(value) for key, value in sentence_of.items()}
    passages = [Passage(number=ref["number"], pointer=ref["pointer"], title=ref.get("title") or "",
                        page=ref.get("page"), text=ref.get("text") or "", sentence=numbers.get(ref["number"]))
                for ref in message.references]
    status = data["status"]
    said = data.get("reply", "")
    kind = data.get("kind", "")
    if not isinstance(said, str) or not isinstance(kind, str):
        raise TypeError("not a stored reply")
    said = " ".join(said.split())
    message_text = ""
    if status == "no_answer":
        message_text = said or NO_ANSWER_TEXT
    graph = None
    if status == "answered" and data.get("graph") is not None:
        from assistant.answer_graph import clean_graph

        graph = clean_graph(data["graph"])  # a graph not in the stored shape draws nothing; the answer stands
    # <<Ohne Beleg>>: an older answer has none; one not in the stored shape is left out, the answer stands.
    unchecked = clean_unchecked(data.get("unchecked"))
    summary = data.get("summary", "")
    summary = " ".join(summary.split()) if isinstance(summary, str) and status == "answered" else ""
    return Reply(status=status, sentences=sentences if status == "answered" else [], passages=passages,
                 removed=max(0, _int_value(data.get("removed", 0))), message=message_text,
                 reply_text=said, reply_kind=kind if said and kind in KINDS else "", graph=graph,
                 unchecked=unchecked, summary=summary, draft=_stored_draft(data.get("draft")))


def _stored_draft(value: Any) -> Optional[Dict[str, Any]]:
    if value is None:
        return None
    from assistant.drafting import clean_stored

    return clean_stored(value)


def _read_stored(message: Any) -> Optional[Reply]:
    try:
        return stored_reply(message)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.warning("Fragen: a stored answer is not in the stored shape (%s)", type(exc).__name__)
        return None


def history_of(chat: Any) -> List[Turn]:
    """The chat's turns for the service, oldest first: a question as typed; an answer as its statements' text, one
    per line; a ``no_answer`` as the assistant's reply (PMVP-20 conversation: a clarifying question stays the
    context of the answer to it), else as ``NO_ANSWER_TEXT``. No quote, no passage, no JSON (POST-02); an answer that
    does not parse is left out."""
    turns: List[Turn] = []
    for message in chat.messages:
        if message.role == "user":
            turns.append(Turn(role="user", text=message.text))
            continue
        reply = _read_stored(message)
        if reply is None:
            continue
        if reply.status == "answered":
            text = "\n".join(s.text for s in reply.sentences)
        else:
            text = reply.reply_text or NO_ANSWER_TEXT
            if getattr(reply, "draft", None):
                text += f" (Entwurf: {reply.draft['title']})"
        if text.strip():
            turns.append(Turn(role="assistant", text=text))
    return turns


def stored_choice(chat: Any) -> Choice:
    """The model and the effort a stored chat chose (PMVP-25 follow-up); empty fields are the settings' defaults."""
    model, effort = getattr(chat, "model", ""), getattr(chat, "effort", "")
    return Choice(model=model if isinstance(model, str) else "", effort=effort if isinstance(effort, str) else "")


def follow_up_search_text(last_question: str, follow_up: str) -> str:
    """What a follow-up searches (D1): the chat's last question and the follow-up, within ``MAX_QUESTION_BYTES``.

    The follow-up is never cut; the last question gives way to it.
    """
    room = MAX_QUESTION_BYTES - len(follow_up.encode("utf-8")) - 1
    head = cut_to_bytes(last_question.strip(), room) if room > 0 else ""
    return (head + "\n" + follow_up).strip()


def _answers(chat: Any) -> List[Any]:
    return [m for m in chat.messages if m.role == "assistant"]


# --- the sidebar ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SidebarChat:
    """One chat in the sidebar: its address, its title (the person's text) and whether it is the open one."""

    href: str
    title: str
    current: bool = False


@dataclass(frozen=True)
class SidebarChats:
    """What ``_sidebar.html`` draws of the person's chats: the address of a new question, the groups in order
    (label, chats), and the address of all chats when there are more than the sidebar holds ("" otherwise)."""

    new_href: str
    groups: List[Tuple[str, List[SidebarChat]]]
    more_href: str = ""


def group_label(moment: datetime, today: date) -> str:
    """The group of a chat in the sidebar by the day of its last change in the installation's zone: "Heute",
    "Diese Woche" (since Monday) or "Frueher"."""
    day = moment.astimezone(LOCAL_TZ).date() if moment.tzinfo else moment.date()
    if day >= today:
        return GROUP_TODAY
    if day >= today - timedelta(days=today.weekday()):
        return GROUP_WEEK
    return GROUP_EARLIER


def _local_today() -> date:
    return datetime.now(LOCAL_TZ).date()


def _when(moment: datetime) -> str:
    local = moment.astimezone(LOCAL_TZ) if moment.tzinfo else moment
    return local.strftime("%d.%m.%Y, %H:%M")


# --- the pages -----------------------------------------------------------------------------------------------------


def create_assistant_blueprint(*, csrf_valid: Callable[[str], bool], grant: Callable[[List[Dict[str, Any]]], None],
                               page_context: Callable[[], Mapping[str, Any]],
                               pdf_preview: Callable[[], bool], gate: Any = None, client: Any = None) -> Blueprint:
    """The assistant's blueprint.

    Args:
        csrf_valid: the app's check of a submitted form token.
        grant: the app's ``_grant_for_current_user``: the passages the page shows may then be opened by this person
            through the file routes, as a search hit may.
        page_context: the template values of the Platform's layout (sidebar, brand, csrf token, asset version).
        pdf_preview: whether PDFs open in the browser's own viewer (``open.pdf_inline_in_browser``).
        gate: the identity gate (the signed-in person and the request's database connection). Without it there are
            no chats: ``POST /fragen`` answers as in PMVP-22a and the chat addresses answer 404.
        client: the app's Knovas client, for ``document_readable`` on the click route (as the person).
    """
    bp = Blueprint("assistant", __name__)

    def store():
        from identity.chats import ChatStore

        return ChatStore(gate.connection())

    def refuse_unless_open():
        """The chat addresses: 404 while the switch is off, without personal accounts, or with nobody signed in."""
        if gate is None or not assistant_enabled():
            abort(404)
        person = gate.current_user()
        if person is None:
            abort(404)
        return person

    def not_found():
        # One line for another person's chat, a missing one and a malformed id: the log does not tell them apart.
        logger.info("Fragen: no such chat of this person")
        abort(404)

    def unavailable(exc: BaseException):
        """The plain page for a chat that cannot be read or deleted now (PMVP-24): 503, the error's type logged,
        nothing of it on the page."""
        logger.warning("Fragen: the chat is not readable (%s)", type(exc).__name__)
        page, _ = render([ShownTurn(question="", status="failed", message=CHAT_UNAVAILABLE_TEXT)])
        abort(make_response(page, 503))

    def read_chat(chat_id: str, person: Any):
        from identity.chats import ChatNotFound

        failure: Optional[BaseException] = None
        try:
            return store().get_chat(chat_id, owner=person.id)
        except ChatNotFound:
            not_found()
        except Exception as exc:  # noqa: BLE001 - the database is down: a plain 503, never a 500
            failure = exc
        unavailable(failure)

    def token_refused() -> bool:
        return not csrf_valid(str(request.form.get("csrf_token", "") or ""))

    def sidebar_chats(open_chat: Any = None) -> Optional[SidebarChats]:
        """The sidebar's block, or None: switched off, nobody signed in, or the list cannot be read (logged by the
        error's type; the page is drawn without it)."""
        try:
            if gate is None or not assistant_enabled():
                return None
            person = gate.current_user()
            if person is None:
                return None
            rows = store().list_chats(owner=person.id, limit=SIDEBAR_CHATS + 1)
            today = _local_today()
            groups: List[Tuple[str, List[SidebarChat]]] = []
            for row in rows[:SIDEBAR_CHATS]:
                label = group_label(row.updated_at, today)
                if not groups or groups[-1][0] != label:
                    groups.append((label, []))
                groups[-1][1].append(SidebarChat(href=url_for("assistant.chat", chat_id=str(row.id)),
                                                 title=row.title,
                                                 current=open_chat is not None and str(row.id) == str(open_chat)))
            return SidebarChats(new_href=url_for("index"), groups=groups,
                                more_href=url_for("assistant.history") if len(rows) > SIDEBAR_CHATS else "")
        except Exception as exc:  # noqa: BLE001 - the list never breaks a page
            logger.warning("Fragen: the chat list is not readable (%s)", type(exc).__name__)
            return None

    def chat_offer():
        """What a question may choose now (``assistant.choice.offer``), or None: nothing to choose, or the settings
        cannot be read (logged by the error's type; the forms then send no choice and the settings answer)."""
        from assistant.choice import offer

        try:
            resolver = current_app.extensions.get("platform_settings")
            return offer(resolver) if resolver is not None else None
        except Exception as exc:  # noqa: BLE001 - a picker never breaks a page
            logger.warning("Fragen: the model choice is not readable (%s)", type(exc).__name__)
            return None

    def picker(stored: Any = None) -> Optional[Dict[str, Any]]:
        """The two lists of a form (``_assistant_choice.html``), preselected with ``stored`` or the defaults."""
        found = chat_offer()
        return found.picker(stored) if found is not None else None

    def pick(stored: Any = None):
        """This request's choice from the form (``assistant.choice.resolve``); ``ChoiceRefused`` for a model or an
        effort that is not offered."""
        from assistant.choice import resolve

        return resolve(chat_offer(), request.form.get("model"), request.form.get("effort"), stored)

    @bp.app_context_processor
    def _assistant_context() -> Dict[str, Any]:
        # Functions, so the switch and the list are read only by a page that asks (the search page's box, the
        # Workspace's sidebar), not by every page.
        return {"assistant_box_on": assistant_enabled, "assistant_chats": sidebar_chats,
                "assistant_picker": picker}

    def render(turns: Sequence[ShownTurn], *, question_box: str = "", chat_id: Optional[str] = None,
               status: str = "", code: int = 200, choice: Any = None):
        return render_template(
            "ask.html",
            active_nav="fragen",
            view="turns",
            turns=list(turns),
            status=status or (turns[-1].status if turns else ""),
            chat_id=chat_id,
            open_chat=chat_id,
            box_value=question_box,
            chat_picker=picker(choice),
            **dict(page_context()),
        ), code

    def shown_turn(question: str, reply: Reply, *, turn: int, href: Optional[Callable[[Passage], str]] = None,
                   anchor: str = "", notice: str = "", draft_state: Any = None) -> ShownTurn:
        if reply.status in STORED_STATUSES:
            shown = shown_reply(reply, bool(pdf_preview()), turn=turn, href=href, unchecked=show_unchecked(),
                                question=question)
        else:
            shown = {}
        return ShownTurn(question=question, status=reply.status, message=reply.message, anchor=anchor,
                         notice=notice, draft=shown_draft(getattr(reply, "draft", None), turn=turn or 0,
                                                          state=draft_state), **shown)

    def draft_states(chat: Any) -> Dict[int, Any]:
        """What became of the chat's drafts, by turn; empty while agent documents are off or none was written."""
        if gate is None or not documents_on() or not drafts_of(chat):
            return {}
        from agent_documents.drafts import states

        return states(gate.connection(), chat.id)

    def current_draft(chat: Any) -> Optional[Dict[str, Any]]:
        """The chat's last draft that was not discarded: what "make it shorter" is about."""
        if not documents_on():
            return None
        found, states = drafts_of(chat), draft_states(chat)
        kept = [turn for turn in found if getattr(states.get(turn), "state", "") != "discarded"]
        return found[max(kept)] if kept else None

    def chat_turns(chat: Any) -> List[ShownTurn]:
        """The stored chat as the page draws it; every document link goes through the click route."""
        turns: List[ShownTurn] = []
        question: Optional[str] = None
        number = 0
        states = draft_states(chat)
        for message in chat.messages:
            if message.role == "user":
                if question is not None:
                    turns.append(ShownTurn(question=question, status=""))
                question = message.text
                continue
            number += 1
            anchor = f"runde-{number}"
            reply = _read_stored(message)
            if reply is None:
                turns.append(ShownTurn(question=question or "", status="stored", message=message.text,
                                       anchor=anchor))
            else:
                def href(passage: Passage, turn: int = number) -> str:
                    return url_for("assistant.source", chat_id=str(chat.id), turn=turn, number=passage.number)

                turns.append(shown_turn(question or "", reply, turn=number, href=href, anchor=anchor,
                                        draft_state=states.get(number)))
            question = None
        if question is not None:
            turns.append(ShownTurn(question=question, status=""))
        return turns

    def save(person: Any, question: str, reply: Reply, chat_id: Any = None, choice: Any = None) -> Optional[str]:
        """Store the question and its answer (and a new chat) in one transaction: the chat's id, or None when the
        write failed (logged by the error's type; nothing is left half stored). ``choice``: the model and the effort
        the question was asked with, stored with the chat so a follow-up keeps them (PMVP-25 follow-up)."""
        text, references = stored_answer(reply, keep_unchecked=show_unchecked())
        model = getattr(choice, "model", "") or None
        effort = getattr(choice, "effort", "") or None
        try:
            chats = store()
            with gate.connection().transaction():
                if chat_id is None:
                    chat_id = chats.create_chat(owner=person.id, title=chat_title(question), model=model,
                                                effort=effort)
                elif choice is not None:
                    chats.set_choice(chat_id, owner=person.id, model=model, effort=effort)
                chats.add_message(chat_id, owner=person.id, role="user", text=question)
                chats.add_message(chat_id, owner=person.id, role="assistant", text=text, references=references)
        except Exception as exc:  # noqa: BLE001 - shown once, unsaved; never a 500
            logger.warning("Fragen: the chat was not stored (%s)", type(exc).__name__)
            return None
        return str(chat_id)

    def start_the_clock() -> None:
        """The answer's deadline starts with the request (PMVP-24): the service built for it reads it from ``g``."""
        from assistant.core import Deadline

        g.assistant_deadline = Deadline()

    def service_or_404():
        from assistant.core import OFF

        service = current_app.extensions[EXTENSION]["service"]()
        if service is OFF:  # switched off since the check
            abort(404)
        return service

    def granted(reply: Reply) -> None:
        """The reply's passages may be opened by this person, as a search hit may (only a shown reply's). Never a
        reply of the Brain's tools (``opens_directly`` False): the company's key read them, not this person's search;
        a stored chat opens them through ``source``, after the Core said she may read the document."""
        if not getattr(reply, "opens_directly", True):
            return
        pointers = [_clean(p.pointer) for p in reply.passages] if reply.status in STORED_STATUSES else []
        # A node passage opens the node view, which reads as the person. It is not a document grant.
        pointers = [pointer for pointer in pointers if pointer and node_id_of_pointer(pointer) is None]
        if any(pointers):
            grant([{"doc_id": pointer} for pointer in pointers if pointer])

    @bp.route("/fragen", methods=["POST"])
    def ask():
        start_the_clock()
        if not assistant_enabled():
            abort(404)
        if token_refused():
            logger.info("Fragen: status=expired")
            return render([ShownTurn(question="", status="failed", message=EXPIRED_TEXT)], code=400)
        question = _clean(request.form.get("question", "")).strip()
        if not question:
            return redirect(url_for("index"), code=303)
        if len(question.encode("utf-8")) > MAX_QUESTION_BYTES:
            # Refused before the service (assistant/README.md), and repeated neither as the page head nor in the box.
            logger.info("Fragen: status=failed too_long=1")
            return render([ShownTurn(question="", status="failed", message=QUESTION_TOO_LONG_TEXT)])
        try:
            choice = pick()
        except ChoiceRefused as exc:  # a model or an effort that is not offered: nothing is asked
            logger.info("Fragen: status=failed choice_refused=1")
            return render([ShownTurn(question="", status="failed", message=str(exc))], question_box=question,
                          code=400)
        g.assistant_choice = choice
        reply = service_or_404().answer(question)
        if reply.status not in STATUSES:  # pragma: no cover - the service gives one of the four
            reply = _plain("failed", "")
        granted(reply)
        person = gate.current_user() if gate is not None else None
        saved = (save(person, question, reply, choice=choice)
                 if reply.status in STORED_STATUSES and person is not None else None)
        logger.info("Fragen: status=%s stored=%s statements=%d passages=%d removed=%d",
                    reply.status, "yes" if saved else "no", len(reply.sentences), len(reply.passages), reply.removed)
        if saved:
            return redirect(url_for("assistant.chat", chat_id=saved, _anchor="runde-1"), code=303)
        notice = NOT_SAVED_TEXT if reply.status in STORED_STATUSES and person is not None else ""
        box = "" if reply.status in STORED_STATUSES else question
        return render([shown_turn(question, reply, turn=1, notice=notice)], question_box=box, choice=choice)

    @bp.route("/fragen/verlauf")
    def history():
        person = refuse_unless_open()
        raw = str(request.args.get("seite", "1") or "1").strip()
        page = int(raw) if raw.isdigit() and 0 < len(raw) <= 6 else 1
        page = min(max(page, 1), MAX_HISTORY_PAGE)
        try:
            rows = store().list_chats(owner=person.id, limit=HISTORY_PAGE_SIZE + 1,
                                      offset=(page - 1) * HISTORY_PAGE_SIZE)
        except Exception as exc:  # noqa: BLE001 - a plain page, never a 500
            logger.warning("Fragen: the list of chats is not readable (%s)", type(exc).__name__)
            return render_template("ask.html", active_nav="fragen", view="verlauf", chats=[], unavailable=True,
                                   newer_page=None, older_page=None, status="failed",
                                   unavailable_text=LIST_UNAVAILABLE_TEXT, **dict(page_context())), 503
        chats = [{"id": str(row.id), "title": row.title, "when": _when(row.updated_at)}
                 for row in rows[:HISTORY_PAGE_SIZE]]
        logger.info("Fragen: list page=%d chats=%d", page, len(chats))
        return render_template("ask.html", active_nav="fragen", view="verlauf", chats=chats, unavailable=False,
                               newer_page=page - 1 if page > 1 else None,
                               older_page=page + 1 if len(rows) > HISTORY_PAGE_SIZE else None,
                               status="", **dict(page_context()))

    @bp.route("/fragen/knoten/<node_id>")
    def node(node_id: str):
        """The read-only node view (SS-963 NS-4): name, type, key, status, text, neighbours as links."""
        from assistant.node_view import NotFound, Unavailable, read_node

        refuse_unless_open()
        if client is None:
            abort(404)
        try:
            page = read_node(client, node_id)
        except NotFound:
            abort(404)
        except Unavailable as exc:
            logger.warning("Fragen: the node view is not readable (%s)", type(exc).__name__)
            return render_template("node_view.html", node=None, neighbours=[], active_nav="fragen",
                                   message="Dieser Knoten ist gerade nicht lesbar.",
                                   **dict(page_context())), 503
        neighbours = [{"name": item.name, "href": url_for("assistant.node", node_id=item.node_id)}
                      for item in page.neighbours]
        logger.info("Fragen: a node was opened")
        return render_template("node_view.html", node=page, neighbours=neighbours, message="",
                               active_nav="fragen", **dict(page_context()))

    @bp.route("/fragen/<chat_id>", methods=["GET"])
    def chat(chat_id: str):
        person = refuse_unless_open()
        found = read_chat(chat_id, person)
        turns = chat_turns(found)
        logger.info("Fragen: chat shown turns=%d", len(_answers(found)))
        return render(turns, chat_id=str(found.id), choice=stored_choice(found))

    @bp.route("/fragen/<chat_id>", methods=["POST"])
    def follow_up(chat_id: str):
        start_the_clock()
        person = refuse_unless_open()
        if token_refused():
            logger.info("Fragen: follow-up status=expired")
            return render([ShownTurn(question="", status="failed", message=EXPIRED_TEXT)], code=400)
        found = read_chat(chat_id, person)
        here = str(found.id)
        question = _clean(request.form.get("question", "")).strip()
        if not question:
            return redirect(url_for("assistant.chat", chat_id=here), code=303)
        turns = chat_turns(found)
        stored = stored_choice(found)
        if len(question.encode("utf-8")) > MAX_QUESTION_BYTES:
            logger.info("Fragen: follow-up status=failed too_long=1")
            return render(turns + [ShownTurn(question="", status="failed", message=QUESTION_TOO_LONG_TEXT)],
                          chat_id=here, choice=stored)
        try:
            choice = pick(stored)
        except ChoiceRefused as exc:  # a model or an effort that is not offered: nothing is asked
            logger.info("Fragen: follow-up status=failed choice_refused=1")
            return render(turns + [ShownTurn(question="", status="failed", message=str(exc))],
                          question_box=question, chat_id=here, choice=stored, code=400)
        g.assistant_choice = choice
        g.assistant_draft = current_draft(found)
        history = history_of(found)
        last_question = next((t.text for t in reversed(history) if t.role == "user"), "")
        reply = service_or_404().answer(question, history,
                                        search_text=follow_up_search_text(last_question, question))
        if reply.status not in STATUSES:  # pragma: no cover - the service gives one of the four
            reply = _plain("failed", "")
        granted(reply)
        saved = (save(person, question, reply, chat_id=found.id, choice=choice)
                 if reply.status in STORED_STATUSES else None)
        logger.info("Fragen: follow-up status=%s stored=%s turns=%d history=%d statements=%d passages=%d removed=%d",
                    reply.status, "yes" if saved else "no", len(_answers(found)), len(history),
                    len(reply.sentences), len(reply.passages), reply.removed)
        number = len(_answers(found)) + 1
        if saved:
            return redirect(url_for("assistant.chat", chat_id=here, _anchor=f"runde-{number}"), code=303)
        if reply.status in STORED_STATUSES:  # the write failed: the reply once, unsaved
            return render(turns + [shown_turn(question, reply, turn=number, anchor=f"runde-{number}",
                                              notice=NOT_SAVED_TEXT)], chat_id=here, choice=choice)
        # busy, failed: the chat as it was, the message under the last turn, the question back in the box.
        return render(turns + [ShownTurn(question="", status=reply.status, message=reply.message)],
                      question_box=question, chat_id=here, choice=choice)

    @bp.route("/fragen/<chat_id>/loeschen", methods=["POST"])
    def delete_chat(chat_id: str):
        from identity.chats import ChatNotFound

        person = refuse_unless_open()
        if token_refused():
            logger.info("Fragen: delete status=expired")
            return render([ShownTurn(question="", status="failed", message=EXPIRED_TEXT)], code=400)
        failure: Optional[BaseException] = None
        try:
            store().delete_chat(chat_id, owner=person.id)
        except ChatNotFound:
            not_found()
        except Exception as exc:  # noqa: BLE001 - the database is down: a plain 503, never a 500
            failure = exc
        if failure is not None:
            unavailable(failure)
        logger.info("Fragen: chat deleted")
        return redirect(url_for("index"), code=303)

    @bp.route("/fragen/<chat_id>/quelle/<int:turn>/<int:number>")
    def source(chat_id: str, turn: int, number: int):
        person = refuse_unless_open()
        found = read_chat(chat_id, person)
        answers = _answers(found)
        if not 1 <= turn <= len(answers):
            not_found()
        message = answers[turn - 1]
        reference = next((r for r in message.references if r.get("number") == number), None)
        if reference is None:
            not_found()
        node_id = node_id_of_pointer(reference.get("pointer"))
        if node_id is not None:  # a node passage: the read-only view, as the person, no document grant
            logger.info("Fragen: a stored node source was opened")
            return redirect(url_for("assistant.node", node_id=node_id))
        graph = _graph_href(Passage(number=number, pointer=reference["pointer"], title="", page=None, text=""))
        if graph is not None:  # a node of the knowledge graph: its dossier, which reads as the person
            if not graph:
                not_found()
            logger.info("Fragen: a stored graph source was opened")
            return redirect(graph)
        try:
            readable = client is not None and client.document_readable(reference["pointer"]) is True
        except Exception as exc:  # noqa: BLE001 - the door stays shut
            logger.warning("Fragen: the readability check failed (%s)", type(exc).__name__)
            readable = False
        if not readable:
            logger.info("Fragen: a stored source was not opened")
            not_found()
        grant([{"doc_id": reference["pointer"]}])
        stored = _read_stored(message)
        sentence = next((p.sentence for p in stored.passages if p.number == number), None) if stored else None
        passage = Passage(number=number, pointer=reference["pointer"], title=reference.get("title") or "",
                          page=reference.get("page"), text="", sentence=sentence)
        logger.info("Fragen: a stored source was opened")
        return redirect(_open_href(passage, bool(pdf_preview())))

    return bp


class AsTheAssistant:
    """The service, answering with the Knovas Assistent's own claim for the signed-in person (RB-6).

    The whole answer runs inside ``client.asserting_for(AgentPrincipal(<the assistant>, <the person>))``, so every
    Core call of it (the search, the document-fields probe inside it, ``/secured/llm/generate``) carries the claim
    ``AgentStore.claim_for`` gives the assistant for that person (its roles' groups and functions, narrowed to what
    the person holds) and declares ``{"kind": "agent", "id": <the assistant>, "on_behalf_of": {"kind": "user",
    "id": <the person>}}``. It fails closed: a client that cannot assert for someone else, no signed-in person or no
    assistant answers ``failed`` and nothing is searched as the person instead. A follow-up's ``search_text``
    (PMVP-23) is passed on.
    """

    def __init__(self, service: Any, *, client: Any, identity_gate: Any) -> None:
        self._service = service
        self._client = client
        self._gate = identity_gate

    def answer(self, question: str, history: Sequence[Any] = (), *, search_text: Optional[str] = None) -> Reply:
        from assistant.service import FAILED_TEXT
        from identity.agents import AgentPrincipal, AgentStore

        asserting = getattr(self._client, "asserting_for", None)
        try:
            person = self._gate.current_user() if self._gate is not None else None
            if not callable(asserting) or person is None:
                raise LookupError("no principal for the assistant")
            principal = AgentPrincipal(agent_id=AgentStore(self._gate.connection()).assistant().id,
                                       on_behalf_of=person.id)
        except Exception as exc:  # noqa: BLE001 - fail closed: no claim, no answer
            logger.warning("Fragen: the assistant's claim is not available (%s)", type(exc).__name__)
            return _plain("failed", FAILED_TEXT)
        with asserting(principal):
            if search_text is None:
                return self._service.answer(question, history)
            return self._service.answer(question, history, search_text=search_text)


def install_assistant(app: Flask, *, client: Any, identity_gate: Any, split: Callable[..., Any],
                      csrf_valid: Callable[[str], bool], grant: Callable[[List[Dict[str, Any]]], None],
                      page_context: Callable[[], Mapping[str, Any]], pdf_preview: Callable[[], bool],
                      start_retention: bool = True) -> None:
    """Register the assistant's pages, the factory of its service and the chats' deletion job (one call in app.py).

    The service is built per request, inside it, by PMVP-25's ``make_service`` on the settings' Resolver: so the
    switch and the provider apply without a restart (``assistant/README.md``, "Wiring"). It answers as the Knovas
    Assistent for the signed-in person (``AsTheAssistant``, RB-6): the client signs every call with the assistant's
    claim narrowed to that person. A test replaces ``app.extensions["assistant"]["service"]``.

    With personal accounts on (an identity gate), ``ChatRetentionJob`` runs in this worker whatever the switch says
    (chats stored earlier still expire, D3): its first tick is an hour after the start; it does not start for an
    app that is already in testing, and it ends at its next tick once the app is (a test app is marked after it is
    built).
    """
    from identity.chats import ChatRetentionJob

    def build_service():
        from assistant.core import OFF, make_service
        from web_interface import doc_fields_routes

        service = make_service(app.extensions["platform_settings"], client, split=split,
                               user_key=lambda: doc_fields_routes.user_key_for(identity_gate),
                               deadline=g.get("assistant_deadline"), choice=g.get("assistant_choice"),
                               documents=documents_on(), current_draft=g.get("assistant_draft"))
        if service is OFF:
            return OFF
        return AsTheAssistant(service, client=client, identity_gate=identity_gate)

    retention = None
    if start_retention and identity_gate is not None and not app.testing:
        retention = ChatRetentionJob(connect=identity_gate.open_connection,
                                     keep_running=lambda: not app.testing).start()
    app.extensions[EXTENSION] = {"service": build_service, "retention": retention}
    app.register_blueprint(create_assistant_blueprint(
        csrf_valid=csrf_valid, grant=grant, page_context=page_context, pdf_preview=pdf_preview,
        gate=identity_gate, client=client))


__all__: Sequence[str] = (
    "EXPIRED_TEXT", "NOT_SAVED_TEXT", "SWITCH_ENV", "AsTheAssistant", "ShownTurn", "SidebarChats",
    "assistant_enabled", "chat_title", "create_assistant_blueprint", "follow_up_search_text", "group_label",
    "history_of", "install_assistant", "removed_line", "show_unchecked", "shown_graph", "shown_reply", "split_tail",
    "stored_answer", "stored_choice", "stored_reply",
)
