"""PMVP-28 acceptance tests: <<Direkt>>, the language model's answer without search, passages or check.

FROZEN on 2026-12-01 by the coordinator; a builder never edits this file. Its git blob id is in
docs/platform-mvp/frozen-tests.txt. Written by a drafting session for him on 2026-12-01 and brought in line the same day with the founding engineer's answers to the order's questions O-1 to O-16 (work order
docs/platform-mvp/work-orders/PMVP-28.md, "Decisions (2026-12-01)"; item PMVP-28, bet BET-2026-11-platform-mvp). A
test that one of those answers decides is marked ``# O-n``.

What is pinned (the outcome, not the implementation):

1. The switch. While an administrator has released <<Direkt>> (the installation setting ``assistant.direct``, off by
   default; ``ASSISTANT_DIRECT`` pins it) and the assistant is on, the box on the start page and on a chat page holds
   a two-state control named ``answer_mode`` (radios or a select; never a second send button) with the states
   <<Mit Quellen>> (``sources``) and <<Direkt>> (``direct``); on the start page <<Mit Quellen>> is chosen. Not
   released: no such control, neither word. The search page never has it. Only an administrator releases it.
2. Refused. A question or a follow-up asking for ``direct`` while it is not released, or naming a way that is not
   one of the two, is refused with 400 before anything is searched, asked or stored. Without the field the answer is
   the checked one, as before.
3. A direct answer. Nothing is searched; the language model receives the question (and the chat so far), never a
   passage, a pointer, a title or a quote, and no tool; its instruction does not ask for checked statements and asks
   for "Sie" (O-2). Its text is the answer, not checked (a plain sentence the check would drop is shown), rendered as
   safe Markdown (O-4: paragraphs and line breaks, bold, italic, headings, lists, inline code and code blocks, block
   quotes; raw HTML escaped as text; no link, autolink or image becomes a tag), cut at ``DIRECT_MAX_CHARS`` (O-5),
   under <<Knovas Assistent>> with the notice
   <<Direkt vom Modell . ohne Quellen, nicht geprueft>>, never a model's name, with no reference and no source list.
   The model picker's choice applies, and a model that is not allowed is refused as in PMVP-27. The Brain modes
   (``brain_mcp``, ``brain_graph``) are bypassed (O-7). All three providers answer directly (``anthropic``,
   ``knovas_llm`` with its usage counted, ``knovas`` through the Core's generation route).
4. The chat. A direct round is stored (no reference, no model) and shown again with its notice; in a mixed chat only
   the direct round carries it. A direct follow-up sends the chat so far: questions and the statements of checked
   answers, never a quote or a passage, and earlier direct answers (O-3: the whole history). On a chat page the way of the chat's last round is chosen (O-1). A
   direct chat is deleted after 90 days like any chat. An empty answer stores nothing (O-6).
5. Logs: a line says ``mode=direct``; none holds the question or the answer (O-9).

Seams: the conftest fixtures (``workbench_app`` with ``FakeGraphApi``, the signed-in clients, ``platform_db``). The
page tests replace the app's service factory with a fake of PMVP-23's shape (only for what the box shows; a direct
answer is never asked of it). The answer tests run the real services: ``anthropic`` with ``providers._sdk_client``
replaced by a recorder, ``knovas_llm`` with the secured fake client's ``hosted_llm_request`` recording and answering
as PMVP-26's fake gateway, ``knovas`` with the fake client's ``llm_generate`` recording; so what the model would
receive is what the request carries. Nothing reaches a Core or a model.

This file is ASCII-only: umlauts are \\u escapes.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
from html import unescape
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

import conftest  # noqa: E402
import fake_knovas_llm  # noqa: E402
from assistant import providers  # noqa: E402
from assistant.service import Passage, Reply, Sentence  # noqa: E402
from web_interface import assistant_routes  # noqa: E402

pytestmark = pytest.mark.skipif(not conftest.platform_db_reachable(),
                                reason="No PostgreSQL at the identity test DSN")

#: The installation setting that releases <<Direkt>> and the variable that pins it (proposal; the order, decision 1).
SETTING = "assistant.direct"
SETTING_ENV = "ASSISTANT_DIRECT"
#: The box's control and its two values (O-10).
FIELD = "answer_mode"
SOURCES, DIRECT = "sources", "direct"
LABEL_SOURCES, LABEL_DIRECT = "Mit Quellen", "Direkt"
#: The words of the notice above every direct answer (decision 2; O-12 settles the exact wording).
NOTICE_WORDS = ("Direkt vom Modell", "nicht gepr\u00fcft")
SIGNATURE = "Knovas Assistent"
#: The most characters of a direct answer that are shown and stored (O-5).
DIRECT_MAX_CHARS = 20_000

MODEL_LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-haiku-4-5": "Claude Haiku 4.5",
}
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
KEY = "sk-ant-test-not-a-key-pmvp28"
LLM_KEY = "knovas-llm-test-not-a-key-pmvp28"
LLM_V1, LLM_LARGE = fake_knovas_llm.MODEL, "knovas-llm-v1-large"

QUESTION = "Welche K\u00fcndigungsfrist gilt im Mietvertrag Seefeldstrasse?"
FOLLOW_UP = "Und was gilt allgemein bei Wohnungsmieten?"
POINTER = "mandate/2026-0142/Mietvertrag_Seefeldstrasse_48.pdf"
TITLE = "Mietvertrag_Seefeldstrasse_48.pdf"
PASSAGE = "Die K\u00fcndigungsfrist betr\u00e4gt sechs Monate auf Ende M\u00e4rz oder Ende September."
STATEMENT = "Die Frist betr\u00e4gt sechs Monate."
QUOTE = "betr\u00e4gt sechs Monate auf Ende M\u00e4rz"
ANSWER = '{"statement": "%s", "source": 1, "quote": "%s"}' % (STATEMENT, QUOTE)
#: A direct answer: plain text, which the check would drop (no JSON line, no source, no quote).
DIRECT_TEXT = ("Bei Wohnungsmieten gilt in der Schweiz in der Regel eine K\u00fcndigungsfrist von drei Monaten.\n"
               "Ihre Dokumente sehe ich in dieser Antwortweise nicht.")
DIRECT_LINES = tuple(DIRECT_TEXT.split("\n"))
SECRETS = (QUESTION, FOLLOW_UP, PASSAGE, STATEMENT, QUOTE, "Seefeldstrasse", DIRECT_LINES[0], DIRECT_LINES[1])

UUID_PATH = re.compile(r"/fragen/([0-9a-fA-F-]{36})")


# --- the switch, the service, the language model -------------------------------------------------------------------


@pytest.fixture(autouse=True)
def settings_key(monkeypatch):
    """The installation's settings key, before the app is built; no deployment pin of the assistant's settings."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("PLATFORM_SETTINGS_KEY", Fernet.generate_key().decode())
    for name in ("ASSISTANT_MODEL", "ASSISTANT_MODELS", "ASSISTANT_MODE", "ANTHROPIC_API_KEY", SETTING_ENV,
                 "ASSISTANT_KNOVAS_LLM_MODEL", "ASSISTANT_KNOVAS_LLM_MODELS", "ASSISTANT_SHOW_UNCHECKED"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def on(monkeypatch):
    """The assistant on, with the provider anthropic (both pinned by the deployment's variables)."""
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "anthropic")


@pytest.fixture
def released(monkeypatch):
    """<<Direkt>> released, pinned by the deployment's variable (the settings page is tested on its own)."""
    monkeypatch.setenv(SETTING_ENV, "an")


def answered():
    return Reply(status="answered", sentences=[Sentence(text=STATEMENT, refs=(1,), quote=QUOTE)],
                 passages=[Passage(number=1, pointer=POINTER, title=TITLE, page=4, text=PASSAGE, sentence=12)],
                 removed=0)


class FakeService:
    """The assistant as the pages call it (PMVP-23's shape). Used only for what the box shows."""

    def __init__(self):
        self.calls = []

    def answer(self, question, history=(), *, search_text=None):
        self.calls.append(question)
        return answered()


@pytest.fixture
def service(workbench_app, on):
    fake = FakeService()
    workbench_app.extensions[assistant_routes.EXTENSION]["service"] = lambda: fake
    return fake


@contextlib.contextmanager
def _nothing(*args, **kwargs):
    yield


def _secured_fake(fake_graph, monkeypatch):
    """The secured fake client finds one passage; the claim, the snippets and the deadline are no-ops."""
    fake_graph.secured = True
    fake_graph.search_results = [{"doc_id": POINTER, "title": TITLE, "page_number": 4, "snippet": PASSAGE}]
    for name in ("asserting_for", "keeping_snippets", "within_time"):
        monkeypatch.setattr(fake_graph, name, _nothing, raising=False)


class Claude:
    """Stands in for the SDK's client factory (``providers._sdk_client``): records every request, answers with the
    next text of ``texts`` (``DIRECT_TEXT`` when none is left); never calls out."""

    def __init__(self):
        self.requests = []
        self.texts = []

    def __call__(self, **kwargs):
        recorder = self

        class _Messages:
            def create(self, **request):
                recorder.requests.append(request)
                text = recorder.texts.pop(0) if recorder.texts else DIRECT_TEXT
                return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn",
                                       usage=SimpleNamespace(input_tokens=120, output_tokens=30),
                                       model=request.get("model"))

        return SimpleNamespace(beta=SimpleNamespace(messages=_Messages()), close=lambda: None)

    @property
    def models(self):
        return [request.get("model") for request in self.requests]


@pytest.fixture
def claude(workbench_app, fake_graph, admin_client, on, monkeypatch):
    """The real service of the provider anthropic on the secured fake client; Claude is the recorder."""
    _secured_fake(fake_graph, monkeypatch)
    recorder = Claude()
    monkeypatch.setattr(providers, "_sdk_client", recorder)
    _settings(admin_client, {"assistant.anthropic_api_key": KEY})
    return recorder


class Hosted:
    """``hosted_llm_request`` on the app's secured client: records what the language model Knovas hosts would be sent
    and answers as PMVP-26's fake gateway does, with ``DIRECT_TEXT``."""

    def __init__(self):
        self.requests = []

    def __call__(self, method, path, *, bearer, body=None, timeout=None):
        self.requests.append({"method": method, "path": path, "body": body})
        model = (body or {}).get("model", LLM_V1)
        return SimpleNamespace(status_code=200, json=lambda: fake_knovas_llm.chat_payload(DIRECT_TEXT, model=model))

    @property
    def chats(self):
        return [r for r in self.requests if r["path"] == fake_knovas_llm.CHAT_PATH]


@pytest.fixture
def hosted(workbench_app, fake_graph, admin_client, monkeypatch):
    """The real service of the provider knovas_llm on the secured fake client."""
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas_llm")
    _secured_fake(fake_graph, monkeypatch)
    recorder = Hosted()
    monkeypatch.setattr(fake_graph, "hosted_llm_request", recorder, raising=False)
    _settings(admin_client, {"assistant.knovas_llm_api_key": LLM_KEY})
    return recorder


class CoreGeneration:
    """``llm_generate`` on the app's client (the Core's ``/secured/llm/generate``): records each call and answers
    with ``DIRECT_TEXT``."""

    def __init__(self):
        self.calls = []

    def __call__(self, messages, *, system_instruction=None, max_tokens=None, temperature=None, timeout=None):
        self.calls.append({"messages": messages, "system_instruction": system_instruction,
                           "max_tokens": max_tokens})
        return {"content": DIRECT_TEXT, "model": "knovas_llm_v1"}


@pytest.fixture
def core(workbench_app, fake_graph, monkeypatch):
    """The real service of the provider knovas (the Core generates) on the secured fake client."""
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas")
    _secured_fake(fake_graph, monkeypatch)
    recorder = CoreGeneration()
    monkeypatch.setattr(fake_graph, "llm_generate", recorder, raising=False)
    return recorder


# --- helpers ---------------------------------------------------------------------------------------------------------


def _settings(client, values, expect=200):
    response = client.post("/api/settings/platform", json={"values": values})
    assert response.status_code == expect, (response.status_code, response.get_data(as_text=True)[:300])
    return response


def _page(client, url):
    response = client.get(url)
    assert response.status_code == 200, f"{url} answered {response.status_code}"
    return response.get_data(as_text=True)


def _main(page):
    match = re.search(r"<main\b.*?</main>", page, flags=re.S)
    assert match, "the page has no <main>"
    return match.group(0)


def _text(fragment):
    without = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", fragment, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", without)).split())


class _Forms(HTMLParser):
    """Every <form> of a page: its attributes, its controls in document order, its text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms, self._form, self._open = [], None, []

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "form":
            self._form = {"attrs": a, "controls": [], "text": []}
            self.forms.append(self._form)
            return
        if self._form is None:
            return
        if tag in ("input", "textarea", "select", "button"):
            control = {"tag": tag, "attrs": a, "options": [], "text": []}
            self._form["controls"].append(control)
            if tag != "input":
                self._open.append(control)
        elif tag == "option" and self._open and self._open[-1]["tag"] == "select":
            option = {"attrs": a, "text": []}
            self._open[-1]["options"].append(option)
            self._open.append({"tag": "option", "option": option})

    def handle_endtag(self, tag):
        if tag == "form":
            self._form, self._open = None, []
        elif self._open and self._open[-1]["tag"] == tag:
            self._open.pop()

    def handle_data(self, data):
        if self._form is None:
            return
        self._form["text"].append(data)
        for item in self._open:
            if item["tag"] == "option":
                item["option"]["text"].append(data)
            else:
                item["text"].append(data)


def _forms(page):
    parser = _Forms()
    parser.feed(page)
    return parser.forms


def _form(page, action):
    found = [f for f in _forms(page) if f["attrs"].get("action") == action
             and f["attrs"].get("method", "get").lower() == "post"]
    assert len(found) == 1, f"one form posting to {action}, found {len(found)}"
    return found[0]


def _form_text(form):
    return " ".join("".join(form["text"]).split())


def _option_value(option):
    return option["attrs"]["value"] if "value" in option["attrs"] else " ".join("".join(option["text"]).split())


def _submits(form):
    return [c for c in form["controls"]
            if (c["tag"] == "button" and c["attrs"].get("type", "submit").lower() == "submit")
            or (c["tag"] == "input" and c["attrs"].get("type", "").lower() in ("submit", "image"))]


def _switch(form):
    """The controls of the way (``answer_mode``) a person can set: a select or radios, never a hidden field."""
    return [c for c in form["controls"] if c["attrs"].get("name") == FIELD
            and not (c["tag"] == "input" and c["attrs"].get("type", "text").lower() == "hidden")]


def _ways(form):
    """The values the switch offers."""
    values = []
    for control in _switch(form):
        if control["tag"] == "select":
            values += [_option_value(o) for o in control["options"]]
        elif control["tag"] == "input" and control["attrs"].get("type", "").lower() == "radio":
            values.append(control["attrs"].get("value", ""))
    return values


def _chosen_way(form):
    """The way the form sends as it stands, as a browser does (None: it sends none)."""
    for control in _switch(form):
        if "disabled" in control["attrs"]:
            continue
        if control["tag"] == "select" and control["options"]:
            picked = [o for o in control["options"] if "selected" in o["attrs"]] or control["options"][:1]
            return _option_value(picked[0])
        if control["tag"] == "input" and "checked" in control["attrs"]:
            return control["attrs"].get("value", "")
    return None


def _chat_id(response):
    assert response.status_code == 303, f"a stored answer is a 303, got {response.status_code}"
    found = UUID_PATH.search(response.headers["Location"])
    assert found, "the 303 goes to /fragen/<chat id>"
    return found.group(1)


def _ask(client, url="/fragen", question=QUESTION, **extra):
    return client.post(url, data={"csrf_token": client._token, "question": question, **extra})


def _direct(client, url="/fragen", question=QUESTION, **extra):
    return _ask(client, url, question, **{FIELD: DIRECT, **extra})


def _count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def _chats(conn):
    return _count(conn, "SELECT count(*) FROM assistant_chats")


def _messages(conn, chat_id):
    return _count(conn, "SELECT count(*) FROM assistant_messages WHERE chat_id = %s", chat_id)


def _references(conn, chat_id):
    return _count(conn, "SELECT count(*) FROM assistant_references r JOIN assistant_messages m "
                        "ON m.id = r.message_id WHERE m.chat_id = %s", chat_id)


def _box(client, chat_id=None):
    if chat_id is None:
        return _form(_main(_page(client, "/fragen")), "/fragen")
    return _form(_main(_page(client, f"/fragen/{chat_id}")), f"/fragen/{chat_id}")


def _round(page, number):
    """Round ``number`` of a chat page (its anchor ``runde-<n>``), up to the next round or the box."""
    main = _main(page)
    start = main.index(f'id="runde-{number}"')
    ends = [i for i in (main.find('id="runde-', start + 1), main.find("<form", start)) if i > 0]
    return main[start:min(ends) if ends else len(main)]


def _sent(request):
    """Everything a request to the language model carries, as one text."""
    return json.dumps(request, ensure_ascii=False, default=str)


def _assert_marked_direct(fragment):
    text = _text(fragment)
    for word in NOTICE_WORDS:
        assert word in text, f"the direct answer carries the notice ({word})"
    assert SIGNATURE in text, "the answer is signed Knovas Assistent"
    for name in list(MODEL_LABELS) + list(MODEL_LABELS.values()) + [LLM_V1]:
        assert name not in text, f"a direct answer never names the model ({name})"


def _assert_without_sources(fragment):
    assert 'class="k-ref' not in fragment and "zitat-" not in fragment, "a direct answer has no reference or quote"
    assert "href=" not in fragment, "a direct answer opens no document and carries no link"
    assert "Die n\u00e4chsten Stellen" not in _text(fragment), "a direct answer lists no passage"
    assert "ohne Beleg ausgelassen" not in _text(fragment), "nothing was checked, so nothing was left out"


# === 1. the switch ===================================================================================================


@pytest.mark.parametrize("where", ["start", "chat"])
def test_released_the_box_offers_mit_quellen_and_direkt(where, member_client, service, released):
    chat_id = _chat_id(_ask(member_client)) if where == "chat" else None
    form = _box(member_client, chat_id)
    assert sorted(_ways(form)) == sorted([SOURCES, DIRECT]), "two states, sources and direct"
    text = _form_text(form)
    assert LABEL_SOURCES in text and LABEL_DIRECT in text
    assert len(_submits(form)) == 1, "the switch is no second send button"
    controls = form["controls"]
    assert controls.index(_switch(form)[0]) < controls.index(_submits(form)[0]), "the switch stands before the send"


def test_on_the_start_page_mit_quellen_is_chosen(member_client, service, released):
    assert _chosen_way(_box(member_client)) == SOURCES


@pytest.mark.parametrize("where", ["start", "chat"])
def test_not_released_there_is_no_switch(where, member_client, service):
    chat_id = _chat_id(_ask(member_client)) if where == "chat" else None
    form = _box(member_client, chat_id)
    assert _switch(form) == [] and not [c for c in form["controls"] if c["attrs"].get("name") == FIELD]
    assert LABEL_SOURCES not in _form_text(form) and "Direkt" not in _form_text(form)


def test_the_search_page_never_offers_direct(member_client, service, released):
    main = _main(_page(member_client, "/"))
    assert f'name="{FIELD}"' not in main and NOTICE_WORDS[0] not in main


def test_switched_off_nothing_answers_directly(member_client, monkeypatch, released, fake_graph, platform_db):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "false")
    assert member_client.get("/fragen").status_code == 404
    assert _direct(member_client).status_code == 404
    assert fake_graph.search_calls == [] and _chats(platform_db) == 0


def test_only_an_administrator_releases_direct(member_client, admin_client, service):
    _settings(member_client, {SETTING: "an"}, expect=403)
    assert _switch(_box(member_client)) == []
    _settings(admin_client, {SETTING: "an"})
    assert sorted(_ways(_box(member_client))) == sorted([SOURCES, DIRECT])
    _settings(admin_client, {SETTING: "aus"})
    assert _switch(_box(member_client)) == []


def test_the_settings_page_offers_the_entry_off_by_default(member_client, admin_client, on):
    body = admin_client.get("/api/settings/platform").get_json()
    (entry,) = [e for e in body["settings"] if e["key"] == SETTING]
    assert entry["label"] and entry["help"] and entry["scope"] == "installation"
    assert not providers.is_enabled(entry["value"]), "off by default"
    assert member_client.get("/api/settings/platform").status_code == 403


# === 2. refused before anything happens ==============================================================================


def test_not_released_a_direct_question_is_refused_and_nothing_happens(member_client, claude, fake_graph,
                                                                      platform_db):
    response = _direct(member_client)
    assert response.status_code == 400
    assert claude.requests == [] and fake_graph.search_calls == [] and _chats(platform_db) == 0


def test_not_released_a_direct_follow_up_is_refused(member_client, claude, fake_graph, platform_db):
    claude.texts = [ANSWER]
    chat_id = _chat_id(_ask(member_client))
    requests, searches = len(claude.requests), len(fake_graph.search_calls)
    assert _direct(member_client, f"/fragen/{chat_id}", FOLLOW_UP).status_code == 400
    assert len(claude.requests) == requests and len(fake_graph.search_calls) == searches
    assert _messages(platform_db, chat_id) == 2


@pytest.mark.parametrize("way", ["raw", "DIRECT", "sources,direct", "Direkt"])
def test_a_way_that_is_not_offered_is_refused_even_when_released(way, member_client, claude, fake_graph,
                                                                 platform_db, released):  # O-10
    response = _ask(member_client, **{FIELD: way})
    assert response.status_code == 400
    assert claude.requests == [] and fake_graph.search_calls == [] and _chats(platform_db) == 0


def test_released_without_the_field_the_answer_is_the_checked_one(member_client, claude, fake_graph, platform_db,
                                                                 released):
    claude.texts = [ANSWER]
    chat_id = _chat_id(_ask(member_client))
    assert fake_graph.search_calls, "searched as before"
    first = _round(_page(member_client, f"/fragen/{chat_id}"), 1)
    assert STATEMENT.rstrip(".") in _text(first)
    assert NOTICE_WORDS[0] not in _text(first)


# === 3. a direct answer ==============================================================================================


def test_a_direct_question_searches_nothing_and_sends_no_passage(member_client, claude, fake_graph, released):
    _chat_id(_direct(member_client))
    assert fake_graph.search_calls == [], "nothing is searched"
    (request,) = claude.requests
    sent = _sent(request)
    assert QUESTION in sent
    for absent in (PASSAGE, QUOTE, POINTER, TITLE):
        assert absent not in sent, f"the model receives no passage, pointer or title ({absent[:16]}...)"
    assert not request.get("tools") and not request.get("mcp_servers"), "no tool"


def test_the_direct_instruction_does_not_ask_for_checked_statements(member_client, claude, released):  # O-2
    _chat_id(_direct(member_client))
    system = _sent(claude.requests[0].get("system", ""))
    assert system.strip('"'), "the model gets an instruction of its own"
    assert '\\"statement\\"' not in system and "Numbered passages" not in system
    assert "Sie" in system, "the person is addressed with Sie, as everywhere in the Platform"


def test_the_direct_answer_is_shown_unchecked_with_its_notice(member_client, claude, released):
    chat_id = _chat_id(_direct(member_client))
    first = _round(_page(member_client, f"/fragen/{chat_id}"), 1)
    text = _text(first)
    for line in DIRECT_LINES:
        assert line in text, "the model's text is the answer; the check would have dropped it"
    _assert_marked_direct(first)
    _assert_without_sources(first)
    assert text.index(NOTICE_WORDS[0]) < text.index(DIRECT_LINES[0]), "the notice stands above the answer"


def _rendered(client, claude, text):
    """Round 1 of a chat whose direct answer is ``text``, as the chat page draws it."""
    claude.texts = [text]
    chat_id = _chat_id(_direct(client))
    page = _page(client, f"/fragen/{chat_id}")
    return page, _round(page, 1)


def test_the_direct_answer_renders_safe_markdown(member_client, claude, released):  # O-4
    _, first = _rendered(member_client, claude, (
        "# Titel der Antwort\n\n"
        "Erster Absatz mit **fett** und *kursiv*.\nZweite Zeile im Absatz.\n\n"
        "- Punkt a\n- Punkt b\n\n"
        "1. eins\n2. zwei\n\n"
        "Ein `inline_code` hier.\n\n"
        "```\nblock_code = 1\n```\n\n"
        "> ein Zitat\n"))
    assert re.search(r"<h[1-6]\b[^>]*>\s*Titel der Antwort\s*</h[1-6]>", first), "a heading"
    assert re.search(r"<strong>\s*fett\s*</strong>", first) and re.search(r"<em>\s*kursiv\s*</em>", first)
    assert re.search(r"kursiv</em>\.\s*<br\s*/?>\s*Zweite Zeile", first), "a line break stays a line break"
    assert re.search(r"<ul>\s*<li>\s*Punkt a\s*</li>\s*<li>\s*Punkt b\s*</li>\s*</ul>", first), "a bullet list"
    assert re.search(r"<ol>\s*<li>\s*eins\s*</li>\s*<li>\s*zwei\s*</li>\s*</ol>", first), "a numbered list"
    assert re.search(r"<code>\s*inline_code\s*</code>", first), "inline code"
    assert re.search(r"<pre>\s*<code\b[^>]*>\s*block_code = 1\s*</code>\s*</pre>", first), "a code block"
    assert re.search(r"<blockquote>\s*(?:<p>)?\s*ein Zitat", first), "a block quote"
    assert "**" not in _text(first) and "# Titel" not in _text(first), "the marks are rendered, not shown"
    _assert_marked_direct(first)


def test_raw_html_in_a_direct_answer_is_escaped(member_client, claude, released):  # O-4
    page, first = _rendered(member_client, claude, (
        "Vorher <script>alert(1)</script> und <img src=x onerror=alert(2)> und <b>fett</b>.\n\n"
        "<div onclick=\"alert(3)\">Block</div>\n"))
    assert "<script>alert(1)" not in page
    assert "<img" not in first and "<b>" not in first and "<div onclick" not in first, "no tag from the answer"
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in first
    assert "&lt;img src=x onerror=alert(2)&gt;" in first
    assert "alert(3)" in _text(first), "raw HTML is shown as text"
    _assert_marked_direct(first)


@pytest.mark.parametrize("markdown", [
    "[Text](javascript:alert(1))",
    "[Text](https://example.org)",
    "![alt](https://example.org/x.png)",
    "<https://example.org/auto>",
    "Siehe https://example.org/bare und www.example.org.",
    "[Text][ref]\n\n[ref]: https://example.org/ref",
])
def test_links_and_images_in_a_direct_answer_are_not_rendered(markdown, member_client, claude, released):  # O-4
    _, first = _rendered(member_client, claude, "Vorher.\n\n" + markdown + "\n\nNachher.")
    assert "<a" not in first and "<img" not in first, "no link and no image from the answer"
    assert "href=" not in first and "src=" not in first
    assert "Vorher." in _text(first) and "Nachher." in _text(first)
    _assert_marked_direct(first)


def test_a_long_direct_answer_is_cut(member_client, claude, platform_db, released):  # O-5
    claude.texts = ["wort " * 6000]
    chat_id = _chat_id(_direct(member_client))
    shown = _text(_round(_page(member_client, f"/fragen/{chat_id}"), 1))
    assert 0 < shown.count("wort") * 5 <= DIRECT_MAX_CHARS
    stored = [row[0] for row in platform_db.execute(
        "SELECT text FROM assistant_messages WHERE chat_id = %s AND role = 'assistant'", (chat_id,)).fetchall()]
    assert len(stored) == 1 and stored[0].count("wort") * 5 <= DIRECT_MAX_CHARS


def test_the_chosen_model_answers_directly(member_client, admin_client, claude, fake_graph, platform_db, released):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    chat_id = _chat_id(_direct(member_client, model=HAIKU))
    assert claude.models == [HAIKU]
    _assert_marked_direct(_round(_page(member_client, f"/fragen/{chat_id}"), 1))
    assert _direct(member_client, model=SONNET).status_code == 400, "a model that is not allowed, as in PMVP-27"
    assert claude.models == [HAIKU] and fake_graph.search_calls == [] and _chats(platform_db) == 1


@pytest.mark.parametrize("mode", ["brain_graph", "brain_mcp"])
def test_direct_bypasses_the_brain_modes(mode, member_client, claude, fake_graph, monkeypatch, released):  # O-7
    monkeypatch.setenv("ASSISTANT_MODE", mode)
    chat_id = _chat_id(_direct(member_client))
    (request,) = claude.requests
    assert not request.get("tools") and not request.get("mcp_servers"), "no tool, no gateway"
    assert fake_graph.search_calls == []
    _assert_marked_direct(_round(_page(member_client, f"/fragen/{chat_id}"), 1))


def test_knovas_llm_answers_directly_and_counts_its_usage(member_client, admin_client, hosted, fake_graph,
                                                         platform_db, released):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_V1}, {LLM_LARGE}"})
    before = _count(platform_db, "SELECT coalesce(sum(requests), 0) FROM llm_usage")
    chat_id = _chat_id(_direct(member_client, model=LLM_LARGE))
    (request,) = hosted.chats
    assert request["body"]["model"] == LLM_LARGE
    sent = _sent(request["body"])
    assert QUESTION in sent
    assert PASSAGE not in sent and POINTER not in sent, "no passage goes to the hosted model"
    assert fake_graph.search_calls == []
    assert _count(platform_db, "SELECT coalesce(sum(requests), 0) FROM llm_usage") == before + 1
    first = _round(_page(member_client, f"/fragen/{chat_id}"), 1)
    assert DIRECT_LINES[0] in _text(first)
    _assert_marked_direct(first)


def test_the_core_answers_directly(member_client, core, fake_graph, released):
    chat_id = _chat_id(_direct(member_client))
    (call,) = core.calls
    sent = _sent(call)
    assert QUESTION in sent
    assert PASSAGE not in sent and POINTER not in sent, "no passage goes to the Core's generation"
    assert fake_graph.search_calls == []
    first = _round(_page(member_client, f"/fragen/{chat_id}"), 1)
    assert DIRECT_LINES[0] in _text(first)
    _assert_marked_direct(first)
    _assert_without_sources(first)


# === 4. the chat =====================================================================================================


def test_a_direct_round_is_stored_and_shown_again_with_its_notice(member_client, claude, platform_db, released):
    chat_id = _chat_id(_direct(member_client))
    assert _messages(platform_db, chat_id) == 2
    assert _references(platform_db, chat_id) == 0, "no passage is stored with a direct answer"
    stored = [row[0] for row in platform_db.execute(
        "SELECT text FROM assistant_messages WHERE chat_id = %s", (chat_id,)).fetchall()]
    assert not [t for t in stored if OPUS in t], "the model is stored nowhere (PMVP-27, O-4)"
    for _ in range(2):  # opened again later: the same
        first = _round(_page(member_client, f"/fragen/{chat_id}"), 1)
        assert DIRECT_LINES[0] in _text(first)
        _assert_marked_direct(first)


def test_a_mixed_chat_marks_only_its_direct_round(member_client, claude, released):
    claude.texts = [ANSWER]
    chat_id = _chat_id(_ask(member_client))
    assert _chat_id(_direct(member_client, f"/fragen/{chat_id}", FOLLOW_UP)) == chat_id
    page = _page(member_client, f"/fragen/{chat_id}")
    first, second = _round(page, 1), _round(page, 2)
    assert STATEMENT.rstrip(".") in _text(first) and NOTICE_WORDS[0] not in _text(first)
    assert DIRECT_LINES[0] in _text(second)
    _assert_marked_direct(second)


def test_a_direct_follow_up_sends_the_chat_so_far_without_passages(member_client, claude, fake_graph,
                                                                  released):  # O-3
    claude.texts = [ANSWER]
    chat_id = _chat_id(_ask(member_client))
    searches = len(fake_graph.search_calls)
    _chat_id(_direct(member_client, f"/fragen/{chat_id}", FOLLOW_UP))
    assert len(fake_graph.search_calls) == searches, "a direct follow-up searches nothing"
    sent = _sent(claude.requests[-1])
    assert QUESTION in sent and FOLLOW_UP in sent and STATEMENT in sent, "the chat so far goes along"
    for absent in (QUOTE, PASSAGE, POINTER, TITLE):
        assert absent not in sent, f"never a quote, passage, pointer or title ({absent[:16]}...)"


def test_a_direct_follow_up_after_a_direct_round_sends_that_answer(member_client, claude, released):  # O-3
    chat_id = _chat_id(_direct(member_client))
    _chat_id(_direct(member_client, f"/fragen/{chat_id}", FOLLOW_UP))
    assert len(claude.requests) == 2
    sent = _sent(claude.requests[-1])
    assert QUESTION in sent and FOLLOW_UP in sent
    assert DIRECT_LINES[0] in sent, "the earlier direct answer goes along"


def test_on_a_chat_page_the_way_of_the_last_round_is_chosen(member_client, claude, released):  # O-1
    chat_id = _chat_id(_direct(member_client))
    assert _chosen_way(_box(member_client, chat_id)) == DIRECT
    claude.texts = [ANSWER]
    _chat_id(_ask(member_client, f"/fragen/{chat_id}", FOLLOW_UP, **{FIELD: SOURCES}))
    assert _chosen_way(_box(member_client, chat_id)) == SOURCES


def test_a_direct_chat_is_deleted_after_90_days_like_any_chat(member_client, claude, platform_db, released):
    from identity.chats import purge_expired_chats

    chat_id = _chat_id(_direct(member_client))
    _assert_marked_direct(_round(_page(member_client, f"/fragen/{chat_id}"), 1))
    platform_db.execute("UPDATE assistant_chats SET updated_at = now() - make_interval(days => 91) WHERE id = %s",
                        (chat_id,))
    assert purge_expired_chats(platform_db) == 1
    assert _chats(platform_db) == 0 and _messages(platform_db, chat_id) == 0


def test_an_empty_direct_answer_stores_nothing(member_client, claude, platform_db, released):  # O-6
    claude.texts = ["   \n "]
    response = _direct(member_client)
    assert response.status_code == 200
    assert _chats(platform_db) == 0


# === 5. logs =========================================================================================================


def test_a_log_line_says_direct_and_none_holds_the_text(member_client, claude, caplog, released):  # O-9
    for name in ("web_interface", "assistant", "identity"):
        caplog.set_level(logging.DEBUG, logger=name)
    chat_id = _chat_id(_direct(member_client))
    _chat_id(_direct(member_client, f"/fragen/{chat_id}", FOLLOW_UP))
    lines = [record.getMessage() + (record.exc_text or "") for record in caplog.records]
    assert any("mode=direct" in line for line in lines)
    for secret in SECRETS:
        assert not [line for line in lines if secret in line], f"a log line holds the text ({secret[:12]}...)"
