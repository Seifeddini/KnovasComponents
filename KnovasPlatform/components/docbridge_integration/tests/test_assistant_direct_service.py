"""PMVP-28: <<Direkt>>, the parts below the pages (the frozen acceptance test covers the pages).

assistant.direct (the service: one generate, no check, the cut, busy and failed, the history fitted as the checked
service fits it), assistant.direct_markdown (the one safe renderer), make_service's direct flag, the stored shape
read back, the setting's warning and the box's script. This file is ASCII-only: umlauts are \\u escapes.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from assistant import providers
from assistant.core import OFF, make_service
from assistant.direct import (DIRECT_INSTRUCTION, DIRECT_MAX_CHARS, DIRECT_MAX_TOKENS, DirectReply, DirectService,
                              compose_direct, cut_text)
from assistant.errors import CoreBusy, CoreFailed
from assistant.service import (BUSY_TEXT, CORE_MAX_SYSTEM_BYTES, FAILED_TEXT, MAX_HISTORY_TURN_BYTES, Turn,
                               _fit_history, _usable_turns, fit_history)

markupsafe = pytest.importorskip("markupsafe")
pytest.importorskip("markdown_it")

from assistant.direct_markdown import render_direct  # noqa: E402

QUESTION = "Was ist eine K\u00fcndigungsfrist?"
ANSWER = "Eine K\u00fcndigungsfrist ist die Zeit zwischen K\u00fcndigung und Ende des Vertrags."


class Generate:
    def __init__(self, result=ANSWER):
        self.calls, self.result = [], result

    def __call__(self, *, system_instruction, messages, max_tokens):
        self.calls.append({"system": system_instruction, "messages": messages, "max_tokens": max_tokens})
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


# --- the service -------------------------------------------------------------------------------------------------


def test_one_call_with_the_instruction_the_history_and_the_question_last():
    generate = Generate()
    history = [Turn("user", "Erste Frage"), Turn("assistant", "Erste Antwort")]
    reply = DirectService(generate=generate).answer(QUESTION, history)
    assert reply.status == "direct" and reply.message == ANSWER and reply.cut is False
    assert reply.passages == [] and reply.sentences == [] and reply.graph is None
    (call,) = generate.calls
    assert call["system"] == DIRECT_INSTRUCTION and call["max_tokens"] == DIRECT_MAX_TOKENS == 1536
    assert call["messages"] == [{"role": "user", "content": "Erste Frage"},
                                {"role": "assistant", "content": "Erste Antwort"},
                                {"role": "user", "content": QUESTION}]


def test_the_instruction_fits_the_core_says_sie_and_names_no_model():
    assert len(DIRECT_INSTRUCTION.encode("utf-8")) <= CORE_MAX_SYSTEM_BYTES
    assert "Sie" in DIRECT_INSTRUCTION and "\u00abMit Quellen\u00bb" in DIRECT_INSTRUCTION
    for word in ("Claude", "Anthropic", "Qwen", '"statement"', '"quote"', "passage"):
        assert word not in DIRECT_INSTRUCTION, word


def test_the_history_is_fitted_as_the_checked_service_fits_it():
    long = "x" * (3 * MAX_HISTORY_TURN_BYTES)
    history = [Turn("user", "q%d" % i) if i % 2 == 0 else Turn("assistant", long) for i in range(20)]
    assert fit_history(history, 5000) == _fit_history(_usable_turns(history), 5000, 31)
    _, messages = compose_direct(QUESTION, history)
    assert messages[-1] == {"role": "user", "content": QUESTION}
    assert sum(len(m["content"].encode("utf-8")) for m in messages) + len(DIRECT_INSTRUCTION.encode()) <= 14_000
    assert messages[-3]["content"] == "q18", "the newest pair is kept"


@pytest.mark.parametrize("error, status, text", [(CoreBusy("x"), "busy", BUSY_TEXT),
                                                 (CoreFailed("x"), "failed", FAILED_TEXT),
                                                 (RuntimeError("secret text"), "failed", FAILED_TEXT)])
def test_busy_and_failed_as_today(error, status, text):
    reply = DirectService(generate=Generate(error)).answer(QUESTION)
    assert (reply.status, reply.message) == (status, text)


@pytest.mark.parametrize("result", ["", "   \n ", "<think>nur gedacht</think>", None, 42, "\x00"])
def test_an_empty_answer_is_failed(result):
    reply = DirectService(generate=Generate(result)).answer(QUESTION)
    assert reply.status == "failed" and reply.message == FAILED_TEXT


def test_thinking_and_nul_are_removed_and_the_ends_trimmed():
    reply = DirectService(generate=Generate("<think>x</think>\n  Ant\x00wort \n")).answer(QUESTION)
    assert reply.message == "Antwort"


def test_a_long_answer_is_cut_at_a_word():
    reply = DirectService(generate=Generate("wort " * 6000)).answer(QUESTION)
    assert reply.cut is True and len(reply.message) <= DIRECT_MAX_CHARS
    assert reply.message.endswith("wort\u2026")
    assert cut_text("a" * (DIRECT_MAX_CHARS + 5))[0] == "a" * (DIRECT_MAX_CHARS - 1) + "\u2026"
    assert cut_text("kurz") == ("kurz", False)


def test_the_log_line_holds_counts_only(caplog):
    caplog.set_level(logging.DEBUG, logger="assistant")
    DirectService(generate=Generate()).answer(QUESTION, [Turn("user", "Vorher"), Turn("assistant", "Antwort davor")])
    text = caplog.text
    assert "direct status=direct" in text and "history_sent=2" in text
    for secret in (QUESTION, ANSWER, "Vorher", "Antwort davor"):
        assert secret not in text


def test_a_question_too_long_or_not_text_never_raises():
    generate = Generate()
    assert DirectService(generate=generate).answer("x" * 5000).status == "failed"
    assert DirectService(generate=generate).answer(None).status == "failed"
    assert generate.calls == []


# --- make_service ------------------------------------------------------------------------------------------------


class Settings:
    def __init__(self, **values):
        self.values = {providers.SETTING_ENABLED: "an", **values}

    def value(self, key):
        return self.values.get(key)

    def secret(self, key):
        return "sk-test" if key == providers.SETTING_API_KEY else None


@pytest.mark.parametrize("mode", ["passages", "brain_mcp", "brain_graph"])
def test_make_service_direct_is_the_direct_service_whatever_the_mode(mode):
    settings = Settings(**{providers.SETTING_PROVIDER: "anthropic", providers.SETTING_MODE: mode})
    service = make_service(settings, object(), split=lambda answer: (answer, []), direct=True)
    assert isinstance(service, DirectService)
    assert make_service(Settings(**{providers.SETTING_ENABLED: "aus"}), object(), split=lambda a: (a, []),
                        direct=True) is OFF


def test_make_service_direct_with_anthropic_sends_no_tool_and_the_chosen_model():
    requests = []

    def factory(**kwargs):
        def create(**request):
            requests.append(request)
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=ANSWER)], stop_reason="end_turn",
                                   usage=None, model=request["model"])

        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)), close=lambda: None)

    settings = Settings(**{providers.SETTING_PROVIDER: "anthropic", providers.SETTING_MODE: "brain_mcp"})
    service = make_service(settings, object(), split=lambda a: (a, []), anthropic_client=factory,
                           model="claude-haiku-5-5", direct=True)
    assert service.answer(QUESTION).status == "direct"
    (request,) = requests
    assert request["model"] == "claude-haiku-5-5" and request["system"] == DIRECT_INSTRUCTION
    assert "tools" not in request and "mcp_servers" not in request
    assert request["max_tokens"] >= providers.ANTHROPIC_MIN_MAX_TOKENS


# --- the renderer ------------------------------------------------------------------------------------------------


def test_the_renderer_gives_markup_and_moves_headings_down():
    html = render_direct("# Eins\n\n###### Sechs\n\nText")
    assert isinstance(html, markupsafe.Markup)
    assert "<h3>Eins</h3>" in html and "<h6>Sechs</h6>" in html


@pytest.mark.parametrize("text", [
    "<script>alert(1)</script>", "<a href=\"https://x\">x</a>", "[x](https://x)", "![x](https://x/y.png)",
    "<https://x>", "[x](javascript:alert(1))", "```\" onclick=\"a\nb\n```", "<b>x</b> **y**",
])
def test_the_renderer_makes_no_tag_from_the_answer(text):
    html = str(render_direct(text))
    for tag in ("<script", "<a", "<img", "<b>", 'href="', 'src="', 'onclick="'):
        assert tag not in html, (tag, html)


@pytest.mark.parametrize("value", [None, 3, "", "   "])
def test_the_renderer_renders_nothing_for_no_text(value):
    assert render_direct(value) == ""


# --- what is stored, the setting, the script -------------------------------------------------------------------


def test_the_stored_shape_and_its_reading():
    from web_interface.assistant_routes import history_of, last_way, stored_answer, stored_reply

    text, references = stored_answer(DirectReply(status="direct", message="Ant\x00wort", cut=True))
    assert json.loads(text) == {"v": 1, "status": "direct", "text": "Antwort", "cut": True} and references == []
    message = SimpleNamespace(role="assistant", text=text, references=[])
    reply = stored_reply(message)
    assert (reply.status, reply.message, reply.cut) == ("direct", "Antwort", True)
    chat = SimpleNamespace(messages=[SimpleNamespace(role="user", text="Frage", references=[]), message])
    assert [(t.role, t.text) for t in history_of(chat)] == [("user", "Frage"), ("assistant", "Antwort")]
    assert last_way(chat) == "direct"
    for broken in ({"v": 1, "status": "direct"}, {"v": 1, "status": "direct", "text": 3},
                   {"v": 1, "status": "direct", "text": "x", "cut": "ja"}, {"v": 1, "status": "direct", "text": " "}):
        with pytest.raises((ValueError, TypeError, KeyError)):
            stored_reply(SimpleNamespace(text=json.dumps(broken), references=[]))
    chat.messages[-1] = SimpleNamespace(role="assistant", text="kein JSON", references=[])
    assert last_way(chat) == "sources"


def test_the_settings_page_warns_under_the_entry():
    warnings = providers.settings_warnings()
    assert warnings[providers.SETTING_DIRECT] == providers.DIRECT_WARNING
    assert "nicht gepr\u00fcft" in providers.DIRECT_WARNING


def test_the_script_says_the_direct_waiting_text_and_hides_the_chips():
    js = (Path(__file__).resolve().parents[1] / "src" / "web_interface" / "static" / "js" / "ask.js").read_text(
        encoding="utf-8")
    assert "Der Knovas Assistent fragt das Sprachmodell \\u2026" in js
    assert "input[name=\"answer_mode\"]:checked" in js and "sourceChips.hidden = direct()" in js
