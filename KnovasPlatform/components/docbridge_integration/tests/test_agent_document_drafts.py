"""The Knovas Assistent writes a document (plan 2026-12-02-agent-documents, AD-4): the draft, its sources and flags, the
answer that ends with it, the stored shape and which document a change belongs to. No model, no Core, no database.
ASCII-only."""
from __future__ import annotations

from types import SimpleNamespace

from agent_documents.drafts import DraftState, revised_document
from assistant import brain_graph, drafting, graph_reads
from assistant.service import Passage
from web_interface.assistant_routes import stored_answer, stored_reply

P = [Passage(number=3, pointer="a/Plan.pdf", title="Plan", page=2, text="Das Budget ist 500 Franken."),
     Passage(number=7, pointer="a/Brief.pdf", title="Brief", page=None, text="Start am 1. Mai.")]


def _draft(text, current=None, **more):
    draft, problem = drafting.read_draft({"title": "T", "text": text, "message": "Bitte.", "revises": True, **more}, P,
                                         current, "Es sind 12 Personen.")
    assert problem == ""
    return draft


def test_sources_are_renumbered_and_listed_and_code_stays():
    draft = _draft("Start im Mai [7]. Budget 500 [3], [9].\n\n```\na[3]\n```")
    assert draft["text"] == "Start im Mai [1]. Budget 500 [2], [9].\n\n```\na[3]\n```"
    assert [s["pointer"] for s in draft["sources"]] == ["a/Brief.pdf", "a/Plan.pdf"]
    assert drafting.document_text(draft).endswith("## Quellen\n\n1. Brief\n2. Plan, Seite 2\n")


def test_a_plain_document_is_plain_markdown():
    draft = _draft("Hallo\n\n- eins\n- zwei")
    assert drafting.document_text(draft) == "# T\n\nHallo\n\n- eins\n- zwei\n"
    assert draft["flags"] == {"numbers": [], "unsourced": 0} and draft["revises"] is False


def test_flags_name_numbers_outside_the_sources():
    draft = _draft("Budget 600 fuer 12 Personen [3].\n\n" + "Ein Absatz ohne Quelle. " * 5)
    assert draft["flags"] == {"numbers": ["600"], "unsourced": 1}


def test_a_change_keeps_the_sources_of_the_current_draft():
    current = _draft("Budget 500 [3].")
    assert "[A1]" in drafting.for_the_model(current)
    draft = _draft("Kurz: 500 [A1], Mai [7].", current)
    assert [s["title"] for s in draft["sources"]] == ["Plan", "Brief"] and draft["revises"] is True


def test_the_answer_ends_with_the_draft_and_is_stored():
    use = {"type": "tool_use", "id": "u1", "name": drafting.TOOL_DRAFT,
           "input": {"title": "Notiz", "text": "Hallo **Welt**", "message": "Hier ist sie.", "revises": False}}
    response = SimpleNamespace(id="msg_1", stop_reason="tool_use", content=[use])
    seen = []
    service = brain_graph.BrainGraphService(turn=lambda **kw: seen.append(kw) or response, documents=True,
                                            open_graph=lambda _left: graph_reads.GraphSession(None))
    reply = service.answer("Schreib eine Notiz")
    assert len(seen) == 1 and seen[0]["tools"][-1] is drafting.DRAFT_TOOL
    assert reply.status == "no_answer" and reply.reply_text == "Hier ist sie." and reply.draft["title"] == "Notiz"
    text, references = stored_answer(reply)
    assert stored_reply(SimpleNamespace(text=text, references=references)).draft == reply.draft


def test_without_documents_the_tool_is_not_offered():
    seen = []
    response = SimpleNamespace(id="m", stop_reason="end_turn", content=[])
    brain_graph.BrainGraphService(turn=lambda **kw: seen.append(kw) or response,
                                  open_graph=lambda _left: graph_reads.GraphSession(None)).answer("q")
    assert seen[0]["tools"] == brain_graph.TOOLS


def test_which_document_a_change_belongs_to():
    saved = DraftState("saved", "d1", 2)
    drafts = {1: {"revises": False}, 2: {"revises": True}, 3: {"revises": True}, 4: {"revises": False}}
    assert revised_document(3, drafts, {1: saved}) == saved
    assert revised_document(3, drafts, {1: saved, 2: DraftState("discarded", None, None)}) == saved
    assert revised_document(4, drafts, {1: saved}) is None
    assert revised_document(2, drafts, {1: DraftState("saved", None, 1)}) is None


def test_the_preview_marks_only_the_rendered_draft_safe():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "src" / "web_interface" / "templates" / "_agent_draft.html").read_text(
        encoding="utf-8")
    assert text.replace(" ", "").count("|safe") == 1 and "{{ d.html | safe }}" in text


def test_the_request_never_says_the_assistant_cannot_write():
    system, messages = brain_graph.compose("q", free_replies=True, documents=True)
    assert "You cannot" not in system and messages[-1]["content"].endswith(drafting.DOCUMENT_REMINDER)
