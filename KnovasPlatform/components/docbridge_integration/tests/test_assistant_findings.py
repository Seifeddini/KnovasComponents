"""The live assistant's lenient check and the answer as findings (the founder, 2026-11-30).

The services keep the strict check by default (check.check_answer with word_for_word=True). The Platform builds the
live assistant with core.LIVE_WORD_FOR_WORD (False): every statement that names a passage of the answer is shown,
its quote the passage's own piece (closest_quote) or none ("Everything that has some source should show as if there
is a source"). A statement carries a short headline and an attention flag; the source panel shows the cited passage
as rows (or running text) with the quoted part marked.
"""
from __future__ import annotations

import json
import time

import pytest

from assistant import core
from assistant.check import NOT_A_STATEMENT, QUOTE_NOT_FOUND, UNKNOWN_SOURCE, check_answer, closest_quote
from assistant.service import AssistantService, Passage, Reply, Sentence
from test_pmvp20_statements_acceptance import FakeGenerate, FakeSearch, _row
from web_interface.assistant_routes import quote_view, stored_answer, stored_reply

P = {1: "Die Kuendigungsfrist betraegt drei Monate zum Monatsende.",
     2: "Der Mietzins betraegt CHF 4'200 pro Monat."}


def st(statement, source, quote, **more):
    return json.dumps({"statement": statement, "source": source, "quote": quote, **more}, ensure_ascii=False)


# --- the live check -------------------------------------------------------------------------------------------------


def test_the_live_assistant_is_lenient_and_the_services_default_strict():
    assert core.LIVE_WORD_FOR_WORD is False
    line = st("Die Frist betraegt sechs Monate.", 1, "Kuendigungsfrist betraegt sechs Monate")
    assert check_answer(line, P)[0] == []                                          # strict: removed
    shown, removed = check_answer(line, P, word_for_word=False)
    assert [(s.text, s.quote) for s in shown] == [("Die Frist betraegt sechs Monate.",
                                                   "Kuendigungsfrist betraegt drei Monate")]
    assert not any(removed.values())


def test_lenient_shows_every_statement_that_names_a_passage_and_only_those():
    answer = "\n".join([
        st("Die Frist betraegt drei Monate.", 1, "Kuendigungsfrist betraegt drei Monate"),   # word for word
        st("Zwei Akten sind abgeschlossen.", 1, "Kuendigungsfrist betraegt drei Monate"),     # number not there
        st("Der Mieter zahlt monatlich.", 2, "steht nirgends im Text"),                       # quote like nothing
        st("Das Gericht hat entschieden.", 9, "Das Gericht hat entschieden"),                 # no such passage
        "Eine Zeile Prosa.",
    ])
    shown, removed = check_answer(answer, P, word_for_word=False)
    assert [s.source for s in shown] == [1, 1, 2]
    assert shown[2].quote == ""                                                     # the source without a quote
    assert removed[UNKNOWN_SOURCE] == 1 and removed[NOT_A_STATEMENT] == 1 and removed[QUOTE_NOT_FOUND] == 0


def test_a_service_built_lenient_shows_a_statement_whose_number_is_not_in_its_passage():
    rows = [_row(1, "Die Kuendigungsfrist betraegt drei Monate zum Monatsende.")]
    line = st("Die Kuendigungsfrist betraegt sechs Monate.", 1, "Kuendigungsfrist betraegt drei Monate")
    strict = AssistantService(search=FakeSearch(rows), generate=FakeGenerate(line)).answer("Welche Frist?")
    lenient = AssistantService(search=FakeSearch(rows), generate=FakeGenerate(line),
                               word_for_word=False).answer("Welche Frist?")
    assert strict.status == "no_answer"
    assert lenient.status == "answered" and [s.refs for s in lenient.sentences] == [(1,)]


@pytest.mark.parametrize("quote, piece", [
    ("Kuendigungsfrist betraegt drei Monate", "Kuendigungsfrist betraegt drei Monate"),
    ("kuendigungsfrist betraegt 3 Monate zum Monatsende", "Kuendigungsfrist betraegt drei Monate zum Monatsende."),
    ("Frist betraegt drei Monate", "betraegt drei Monate"),
    ("zum zum zum", ""),
    ("", ""),
])
def test_closest_quote_is_whole_words_of_the_passage_or_nothing(quote, piece):
    assert closest_quote(quote, P[1]) == piece


@pytest.mark.parametrize("tail", ["a " * 75_000, "z w e i " * 19_000, "one " + "hundred " * 19_000],
                         ids=["letters", "spelled", "hundreds"])
def test_a_hostile_passage_and_50_loose_quotes_take_at_most_a_second(tail):
    passage = ("Die Frist betraegt drei Monate. " + tail)[:150_000]
    quotes = ["Die Frist betraegt drei Monate a", "a a a b a a", "zwei hundert one hundred", "x00001monattag"]
    answer = "\n".join(st("Die Frist gilt.", 1, f"{quotes[n % len(quotes)]} q{n}") for n in range(50))
    started = time.monotonic()
    shown, _removed = check_answer(answer, {1: passage}, word_for_word=False)
    assert time.monotonic() - started <= 1.0
    assert len(shown) == 50


# --- the headline and the flag ---------------------------------------------------------------------------------------


def test_a_statement_carries_its_headline_and_its_attention_flag():
    line = st("Sie ist von der Akte ausgeschlossen.", 1, "Kuendigungsfrist betraegt drei Monate",
              title="Informationsschranke: Nadia Marti", flag="attention")
    (statement,), _ = check_answer(line, P)
    assert statement.title == "Informationsschranke: Nadia Marti" and statement.attention is True
    (plain,), _ = check_answer(st("Die Frist betraegt drei Monate.", 1, "Kuendigungsfrist betraegt drei Monate"), P)
    assert plain.title == "" and plain.attention is False


@pytest.mark.parametrize("title", ["x" * 91, "Срок три месяца"])
def test_a_headline_too_long_or_not_latin_is_left_out_and_the_statement_stays(title):
    line = st("Die Frist betraegt drei Monate.", 1, "Kuendigungsfrist betraegt drei Monate", title=title)
    (statement,), _ = check_answer(line, P)
    assert statement.title == ""


def test_headline_and_flag_are_stored_and_read_back():
    reply = Reply(status="answered",
                  sentences=[Sentence(text="Sie ist ausgeschlossen.", refs=(1,), quote="ausgeschlossen",
                                      title="Informationsschranke", attention=True),
                             Sentence(text="Die Frist gilt.", refs=(1,), quote="Frist")],
                  passages=[Passage(number=1, pointer="doc-1", title="Dokument 1", page=None, text="Text")])
    text, references = stored_answer(reply)
    statements = json.loads(text)["statements"]
    assert statements[0]["title"] == "Informationsschranke" and statements[0]["flag"] == "attention"
    assert "title" not in statements[1] and "flag" not in statements[1]
    message = type("Stored", (), {"text": text, "references": references})()
    back = stored_reply(message)
    assert [(s.title, s.attention) for s in back.sentences] == [("Informationsschranke", True), ("", False)]


# --- the source panel ------------------------------------------------------------------------------------------------


def test_a_graph_passage_is_shown_as_rows_with_the_quoted_row_marked():
    text = ("Akte: 2024-017\nmandant -> Partei (1): Meierhans Bau AG\n"
            "ausgeschlossen -> Mitarbeiter (1): MLaw Nadia Marti")
    view = quote_view(text, "ausgeschlossen -> Mitarbeiter (1): MLaw Nadia Marti")
    assert [(r["label"], r["value"], r["hit"]) for r in view["rows"]] == [
        ("Akte", "2024-017", False), ("Mandant", "Meierhans Bau AG", False),
        ("Ausgeschlossen", "MLaw Nadia Marti", True)]


def test_running_text_is_shown_around_the_quote():
    text = "Vorher steht etwas. Die Kuendigungsfrist betraegt drei Monate. Nachher steht etwas."
    view = quote_view(text, "Kuendigungsfrist betraegt drei Monate")
    assert (view["before"], view["hit"], view["after"]) == (
        "Vorher steht etwas. Die ", "Kuendigungsfrist betraegt drei Monate", ". Nachher steht etwas.")
    assert quote_view(text, "")["hit"] == ""


# --- the summary above the findings -------------------------------------------------------------------------------


def test_the_summary_line_is_read_and_never_counted_as_a_statement():
    from assistant.check import summary_of

    answer = "\n".join([json.dumps({"summary": "Ja, einmal als Gegenpartei [1]."}),
                        st("Die Frist betraegt drei Monate.", 1, "Kuendigungsfrist betraegt drei Monate")])
    shown, removed = check_answer(answer, P)
    assert len(shown) == 1 and not any(removed.values())
    assert summary_of(answer, P) == "Ja, einmal als Gegenpartei."


@pytest.mark.parametrize("value", ["x" * 701, "Срок три месяца", "Dazu finde ich nichts in Ihren Quellen."])
def test_a_summary_too_long_not_latin_or_saying_nothing_is_left_out(value):
    from assistant.check import summary_of

    assert summary_of(json.dumps({"summary": value}), P) == ""


def test_the_summary_is_stored_and_read_back():
    reply = Reply(status="answered", sentences=[Sentence(text="A.", refs=(1,), quote="q")],
                  passages=[Passage(number=1, pointer="doc-1", title="Dokument 1", page=None, text="Text")],
                  summary="Kurz gesagt: einmal.")
    text, references = stored_answer(reply)
    assert json.loads(text)["summary"] == "Kurz gesagt: einmal."
    back = stored_reply(type("Stored", (), {"text": text, "references": references})())
    assert back.summary == "Kurz gesagt: einmal."
