"""Free replies (the founder, 2026-12-02): assistant.free_replies, the English "I" and "one", and the page's words when
nothing was looked up. No model and no Core is reached. This file is ASCII-only."""
from __future__ import annotations

import json

import pytest

from assistant import brain_graph, brain_tools, graph_reads
from assistant.check import REPLY_DROPPED
from assistant.conversation import MAX_FREE_REPLY_CHARS, NOT_LOOKED_UP_TEXT, check_replies, holds_a_number
from assistant.service import FREE_REPLY_RULES

NATURAL = "Sure, Anna! A contract needs 3 parts: the parties, the work and the price. Is it for Dr. Meier?"


def _line(text):
    return json.dumps({"reply": text, "kind": "chat"})


class _Response:
    stop_reason = "end_turn"
    id = "msg_free"

    def __init__(self, text):
        self.content = [{"type": "text", "text": text}]


def _graph(text, free):
    return brain_graph.BrainGraphService(
        turn=lambda **_kw: _Response(text), free_replies=free,
        open_graph=lambda _left: graph_reads.GraphSession(None)).answer("Can you help?")


def _tools(text, free):
    call = type("Call", (), {"responses": [_Response(text)]})()
    return brain_tools.BrainToolsService(ask=lambda **_kw: call, free_replies=free).answer("Can you help?")


@pytest.mark.parametrize("ask", [_graph, _tools])
def test_on_a_reply_without_a_look_up_is_shown_as_written(ask):
    reply = ask(_line(NATURAL), True)
    assert reply.reply_text == NATURAL and reply.removed == 0 and reply.passages == []


@pytest.mark.parametrize("ask", [_graph, _tools])
def test_off_it_is_dropped_and_the_page_asks_back(ask):
    reply = ask(_line(NATURAL), False)
    assert reply.reply_text == reply.message == NOT_LOOKED_UP_TEXT and reply.removed == 0
    assert reply.removed_by[REPLY_DROPPED] == 1


def test_free_keeps_the_length_one_reply_and_the_lead_in_rules():
    assert check_replies(_line("x" * (MAX_FREE_REPLY_CHARS + 1)), (), statements_shown=0, free=True) == (None, 1)
    said, dropped = check_replies(_line("Hallo") + "\n" + _line("Noch etwas"), (), statements_shown=0, free=True)
    assert said.text == "Hallo" and dropped == 1
    mixed = _line(NATURAL) + "\n" + json.dumps({"statement": "a", "source": 1, "quote": "b"})
    assert check_replies(mixed, (), statements_shown=0, free=True) == (None, 1)
    assert check_replies(mixed, (), statements_shown=1, free=True) == (None, 1)      # a lead-in keeps every rule


def test_the_instructions():
    for module, strict in ((brain_graph, brain_graph.GRAPH_SYSTEM_INSTRUCTION),
                           (brain_tools, brain_tools.BRAIN_SYSTEM_INSTRUCTION)):
        assert module.compose("q")[0] == strict and FREE_REPLY_RULES not in strict
        free = module.compose("q", free_replies=True)[0]
        assert FREE_REPLY_RULES in free and module._REPLY_RULES not in free


@pytest.mark.parametrize("text", [
    "I answer questions about your company.", "Should I look something up?", "Sure, I can help. Which one do you need?",
    "I can't create one for you.", "What can I do?",
])
def test_english_words_are_no_numbers(text):
    assert not holds_a_number(text)


@pytest.mark.parametrize("text", [
    "There is one.", "Only one contract.", "It takes one month.", "Is it part I of the contract?", "Gilt Teil I?",
    "Which one month?", "Create one contract.",
])
def test_numbers_stay_numbers(text):
    assert holds_a_number(text)
