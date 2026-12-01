"""PMVP-27 acceptance tests: asking and searching apart, a chat start page, and a real model picker.

FROZEN on 2026-11-30 by the coordinator, written by a drafting session for him; a builder never edits this file.
Its git blob id is in docs/platform-mvp/frozen-tests.txt. Work order: docs/platform-mvp/work-orders/PMVP-27.md (item PMVP-27, bet
BET-2026-11-platform-mvp; the founding engineer's decisions of 2026-11-30, his answers to the order's open
questions O-1 to O-10 included). Changed by the coordinator on 2026-11-30 on the founding engineer's decision after
seeing the build: the entries are named «Assistent» and «Dokumentensuche», the link «+ Neuer Chat»; addresses,
order, icons and the current entry stay (docs/platform-mvp/decisions/PMVP-27-menu-names.md); and «+ Neuer Chat»
stands at the top, above the menu (the same decision note). On 2026-12-01 the title became a greeting with the
person's first name, "Guten Tag <first name>, was moechten Sie wissen?" (the same decision note; first "Hey ...,
was moechtest du wissen?", then back to Sie the same day).

What is pinned (the outcome, not the implementation):

1. The Workspace menu (the first <nav> of the sidebar): "Assistent" (href /fragen, the icon chat) and
   "Dokumentensuche" (href /, the icon search), in this order, for a member and an administrator. The current entry:
   "Assistent" on /fragen, /fragen/<chat id> and /fragen/verlauf; "Dokumentensuche" on /. With the assistant off:
   "Dokumentensuche" alone, and GET /fragen answers 404. "+ Neuer Chat" stands above the menu and leads to /fragen.
2. The search page is only the search: no switch "Fragen / Suchen", no ask form; its search box is the same with
   the assistant on and off.
3. GET /fragen, the chat start page: in the Workspace, its title as the page's <h1>, one form posting to /fragen
   with the session's form token, a multi-line field ``question`` (a <textarea>), the model picker and one send
   button, in that order. Opening it asks nothing and stores nothing; sending it asks as before (303 to the chat).
   The chat page /fragen/<chat id> has the same box at its foot, posting the follow-up to /fragen/<chat id>.
4. The picker is a form control named ``model`` (a <select>, or radios) whose values are the model ids; each shows
   its label (MODEL_LABELS for anthropic; a Knovas LLM model by its name). It offers exactly the allowed models,
   the default chosen: ``assistant.model`` (anthropic) or ``assistant.knovas_llm_model`` (knovas_llm), and the first
   allowed model when that default is not allowed (O-5). With one allowed model it shows that model and offers no
   choice. On a chat page the default is chosen, whatever model the chat's questions had; the model is stored
   nowhere (O-4). With the provider ``knovas`` (the Core) there is no picker (O-2).
5. The server takes the chosen model only when it is allowed: the answer is generated with it (the request to the
   language model names it), on a question and on a follow-up; no model sent means ``assistant.model``; a model
   that is not allowed is refused with 400 before anything is searched, asked or stored. A log line names the
   model; none holds the question or a passage. The same with ``knovas_llm``: the chosen released model goes in
   the hosted model's request (its ``model``), a model not released is refused before any request, none sent
   means ``assistant.knovas_llm_model`` (O-3).
6. The setting ``assistant.models``: the models people may choose, written on the settings page by an
   administrator only, as names separated by commas (white space around them ignored); a name the provider does
   not offer is refused (400) and nothing changes. Not set, the one model of ``assistant.model`` is allowed.
   ``assistant.knovas_llm_models`` (O-3): the Knovas LLM models an administrator releases, in the same shape;
   a name that cannot be a model's name is refused; whether the gateway offers it is the administrator's business
   (no live check). The value is comma text (O-6).
7. No browser dialog (the founding engineer, 2026-11-30: "und wenn ich ein Gespraech loesche sollte ein Knovas
   Prompt kommen, nicht vom Browser"): no script under static/ (vendor excluded) and no template calls the
   browser's ``confirm(``. The chat page asks before a delete in a Knovas dialog: a <dialog> with the sentence,
   "Abbrechen" and one button "Loeschen" that posts the delete with the form token; no form posting the delete
   stands outside such a dialog. Without JavaScript (O-7):
   ``GET /fragen/<chat id>/loeschen`` is a confirmation page with the same question and form, which deletes nothing
   and answers another person's chat like a missing one. The delete itself (token, owner only) is PMVP-23's.
   The menu's name stands before its icon in the markup (PMVP-13's rule of 0353343c; the CSS draws the icon first).

Seams: the conftest fixtures (``workbench_app`` with ``FakeGraphApi``, the signed-in clients, ``platform_db``);
the page tests replace the app's service factory with a fake (as PMVP-22a's and PMVP-23's tests do); the model
tests run the real service of the provider ``anthropic`` (``ASSISTANT_PROVIDER`` pins it) and replace only the
SDK's client factory (``assistant.providers._sdk_client``) and the secured client's few context managers, so what
reaches Anthropic is what the request would carry. The knovas_llm tests run the real service of that provider and
give the secured client a ``hosted_llm_request`` that records what the hosted model would be sent and answers with
PMVP-26's fake gateway's payload (``fake_knovas_llm.chat_payload``), as test_assistant_usage_pages.py does; the wire
itself is PMVP-26's. Nothing reaches a Core or a model.

This file is ASCII-only: umlauts are \\u escapes.
"""
from __future__ import annotations

import contextlib
import logging
import re
import uuid
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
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

START_TITLE = "was m\u00f6chten Sie wissen?"
#: What the picker shows for each model the provider anthropic offers (providers.ANTHROPIC_MODELS).
MODEL_LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-haiku-4-5": "Claude Haiku 4.5",
}
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
LLM_KEY = "knovas-llm-test-not-a-key-pmvp27"
LLM_V1, LLM_LARGE, LLM_SMALL = fake_knovas_llm.MODEL, "knovas-llm-v1-large", "knovas-llm-v1-small"
HIDDEN_WORDS = ["Cortex", "Experimente", "Eigene Ansichten", "Einstellungen", "Feedback"]

KEY = "sk-ant-test-not-a-key-pmvp27"
QUESTION = "Welche K\u00fcndigungsfrist gilt im Mietvertrag Seefeldstrasse?"
FOLLOW_UP = "Und wer hat unterschrieben?"
POINTER = "mandate/2026-0142/Mietvertrag_Seefeldstrasse_48.pdf"
PASSAGE = "Die K\u00fcndigungsfrist betr\u00e4gt sechs Monate auf Ende M\u00e4rz oder Ende September."
STATEMENT = "Die Frist betr\u00e4gt sechs Monate."
QUOTE = "betr\u00e4gt sechs Monate auf Ende M\u00e4rz"
ANSWER = '{"statement": "%s", "source": 1, "quote": "%s"}' % (STATEMENT, QUOTE)
SECRETS = (QUESTION, FOLLOW_UP, PASSAGE, STATEMENT, QUOTE, "Seefeldstrasse")

UUID_PATH = re.compile(r"/fragen/([0-9a-fA-F-]{36})")


# --- the switch, the service, the language model -------------------------------------------------------------------


@pytest.fixture(autouse=True)
def settings_key(monkeypatch):
    """The installation's settings key, before the app is built: the anthropic key is a sealed secret."""
    from cryptography.fernet import Fernet

    monkeypatch.setenv("PLATFORM_SETTINGS_KEY", Fernet.generate_key().decode())
    for name in ("ASSISTANT_MODEL", "ASSISTANT_MODELS", "ASSISTANT_MODE", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def on(monkeypatch):
    """The assistant on, with the provider anthropic (both pinned by the deployment's variables)."""
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "anthropic")


@pytest.fixture
def off(monkeypatch):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "false")


def answered():
    return Reply(status="answered", sentences=[Sentence(text=STATEMENT, refs=(1,), quote=QUOTE)],
                 passages=[Passage(number=1, pointer=POINTER, title="Mietvertrag_Seefeldstrasse_48.pdf", page=4,
                                   text=PASSAGE, sentence=12)], removed=0)


class FakeService:
    """The assistant as the pages call it (PMVP-23's shape, unchanged by this item). Records each question."""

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


class Claude:
    """Stands in for the SDK's client factory (``providers._sdk_client``): records every request; never calls out."""

    def __init__(self):
        self.requests = []

    def __call__(self, **kwargs):
        recorder = self

        class _Messages:
            def create(self, **request):
                recorder.requests.append(request)
                return SimpleNamespace(content=[SimpleNamespace(type="text", text=ANSWER)], stop_reason="end_turn",
                                       usage=SimpleNamespace(input_tokens=120, output_tokens=30),
                                       model=request.get("model"))

        return SimpleNamespace(beta=SimpleNamespace(messages=_Messages()), close=lambda: None)

    @property
    def models(self):
        return [request.get("model") for request in self.requests]


@contextlib.contextmanager
def _nothing(*args, **kwargs):
    yield


@pytest.fixture
def claude(workbench_app, fake_graph, admin_client, on, monkeypatch):
    """The real service of the provider anthropic: the secured client finds one passage, Claude is the recorder."""
    fake_graph.secured = True
    fake_graph.search_results = [{"doc_id": POINTER, "title": "Mietvertrag_Seefeldstrasse_48.pdf", "page_number": 4,
                                  "snippet": PASSAGE}]
    for name in ("asserting_for", "keeping_snippets", "within_time"):
        monkeypatch.setattr(fake_graph, name, _nothing, raising=False)
    recorder = Claude()
    monkeypatch.setattr(providers, "_sdk_client", recorder)
    _settings(admin_client, {"assistant.anthropic_api_key": KEY})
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


def _sidebar(page):
    match = re.search(r"<aside\b[^>]*\bapp-sidebar\b[^>]*>.*?</aside>", page, flags=re.S)
    assert match, "the page has no navigation"
    return match.group(0)


def _area(page):
    tag = re.match(r"<aside\b[^>]*>", _sidebar(page)).group(0)
    return re.search(r'data-area="([^"]*)"', tag).group(1)


def _menu(page):
    """The Workspace menu: the sidebar's first <nav>."""
    match = re.search(r"<nav\b[^>]*>.*?</nav>", _sidebar(page), flags=re.S)
    assert match, "the navigation has no <nav>"
    return match.group(0)


def _hrefs(fragment):
    return [unescape(h) for h in re.findall(r'href="([^"]+)"', fragment)]


def _text(fragment):
    without = re.sub(r"<(script|style|svg)\b.*?</\1>", " ", fragment, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", without)).split())


def _current(fragment):
    return _hrefs(" ".join(re.findall(r'<a\b[^>]*aria-current="page"[^>]*>', fragment)))


def _entries(menu):
    return re.findall(r"<a\b.*?</a>", menu, flags=re.S)


def _icon(app, name):
    with app.app_context():
        svg = app.jinja_env.get_template("_icons.html").module.icon(name)
    return " ".join(str(svg).split())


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


def _option_value(option):
    return option["attrs"]["value"] if "value" in option["attrs"] else " ".join("".join(option["text"]).split())


def _model_controls(form):
    return [c for c in form["controls"] if c["attrs"].get("name") == "model"
            and not (c["tag"] == "input" and c["attrs"].get("type", "text").lower() == "hidden")]


def _offered(form):
    """The model ids a person can choose in the form (a select's options, the radios)."""
    values = []
    for control in _model_controls(form):
        if control["tag"] == "select":
            values += [_option_value(o) for o in control["options"]]
        elif control["tag"] == "input" and control["attrs"].get("type", "").lower() == "radio":
            values.append(control["attrs"].get("value", ""))
    return values


def _chosen(form):
    """The model the form sends as it stands, as a browser does (a select without a selected option sends its first)."""
    for control in form["controls"]:
        if control["attrs"].get("name") != "model" or "disabled" in control["attrs"]:
            continue
        if control["tag"] == "select" and control["options"]:
            picked = [o for o in control["options"] if "selected" in o["attrs"]] or control["options"][:1]
            return _option_value(picked[0])
        if control["tag"] == "input" and control["attrs"].get("type", "").lower() == "radio":
            if "checked" in control["attrs"]:
                return control["attrs"].get("value", "")
        elif control["tag"] == "input":
            return control["attrs"].get("value", "")
    return None


def _submits(form):
    return [c for c in form["controls"]
            if (c["tag"] == "button" and c["attrs"].get("type", "submit").lower() == "submit")
            or (c["tag"] == "input" and c["attrs"].get("type", "").lower() in ("submit", "image"))]


def _question_field(form):
    found = [c for c in form["controls"] if c["attrs"].get("name") == "question"]
    assert len(found) == 1, f"one field named question, found {len(found)}"
    return found[0]


def _form_text(form):
    return " ".join("".join(form["text"]).split())


def _what_a_browser_sends(form, question):
    data = {}
    for control in form["controls"]:
        name = control["attrs"].get("name")
        if not name or "disabled" in control["attrs"]:
            continue
        kind = control["attrs"].get("type", "text").lower()
        if control["tag"] == "input" and kind == "hidden":
            data[name] = control["attrs"].get("value", "")
    data["question"] = question
    model = _chosen(form)
    if model is not None:
        data["model"] = model
    return data


def _chat_id(response):
    assert response.status_code == 303, f"a stored answer is a 303, got {response.status_code}"
    found = UUID_PATH.search(response.headers["Location"])
    assert found, "the 303 goes to /fragen/<chat id>"
    return found.group(1)


def _ask(client, url="/fragen", question=QUESTION, **extra):
    return client.post(url, data={"csrf_token": client._token, "question": question, **extra})


def _count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def _chats(conn):
    return _count(conn, "SELECT count(*) FROM assistant_chats")


def _messages(conn, chat_id):
    return _count(conn, "SELECT count(*) FROM assistant_messages WHERE chat_id = %s", chat_id)


def _a_chat_of(conn, person):
    from identity.chats import ChatStore

    store = ChatStore(conn)
    chat_id = store.create_chat(owner=person.id, title="Eine Frage")
    store.add_message(chat_id, owner=person.id, role="user", text="Eine Frage?")
    return str(chat_id)


# === 1. the Workspace menu ===========================================================================================


@pytest.mark.parametrize("who", ["member_client", "admin_client"])
def test_the_workspace_menu_holds_fragen_then_suchen(who, on, request):
    page = _page(request.getfixturevalue(who), "/")
    assert _area(page) == "work"
    menu = _menu(page)
    assert _hrefs(menu) == ["/fragen", "/"]
    assert [_text(entry) for entry in _entries(menu)] == ["Assistent", "Dokumentensuche"]
    for word in HIDDEN_WORDS:
        assert word not in _text(menu), f"{word} has an entry"


def test_each_entry_carries_its_icon(workbench_app, member_client, on):
    entries = _entries(_menu(_page(member_client, "/")))
    assert len(entries) == 2
    fragen, suchen = (" ".join(entry.split()) for entry in entries)
    assert _icon(workbench_app, "chat") in fragen, "Assistent carries the icon chat"
    assert _icon(workbench_app, "search") in suchen, "Dokumentensuche carries the icon search"
    for entry, name in ((fragen, "Assistent"), (suchen, "Dokumentensuche")):
        assert entry.index(name) < entry.index("<svg"), f"{name} stands before its icon in the markup"


@pytest.mark.parametrize("address, current", [("/", "/"), ("/fragen", "/fragen"), ("/fragen/verlauf", "/fragen"),
                                              ("chat", "/fragen")])
def test_the_current_entry_follows_the_page(address, current, member, member_client, platform_db, on):
    url = f"/fragen/{_a_chat_of(platform_db, member)}" if address == "chat" else address
    assert _current(_menu(_page(member_client, url))) == [current]


def test_a_page_without_an_entry_shows_the_menu_and_marks_none(member_client, on):
    page = _page(member_client, "/settings")
    assert _area(page) == "work"
    assert _hrefs(_menu(page)) == ["/fragen", "/"]
    assert _current(_menu(page)) == []


@pytest.mark.parametrize("who", ["member_client", "admin_client"])
def test_switched_off_the_menu_holds_suchen_alone_and_there_is_no_start_page(who, off, request):
    client = request.getfixturevalue(who)
    menu = _menu(_page(client, "/"))
    assert _hrefs(menu) == ["/"]
    assert _text(menu) == "Dokumentensuche"
    assert client.get("/fragen").status_code == 404


@pytest.mark.parametrize("url", ["/", "/fragen"])
def test_neuer_chat_stands_above_the_menu_and_leads_to_the_start_page(url, member_client, on):
    sidebar = _sidebar(_page(member_client, url))
    links = re.findall(r'<a\b[^>]*>(?:(?!</a>).)*Neuer Chat(?:(?!</a>).)*</a>', sidebar, flags=re.S)
    assert len(links) == 1, "one link + Neuer Chat"
    assert _hrefs(links[0]) == ["/fragen"]
    assert sidebar.index(links[0]) + len(links[0]) <= sidebar.index(_menu(sidebar))


# === 2. the search page is only the search ===========================================================================


def _search_section(page):
    match = re.search(r'<section class="search-section">.*?</section>', page, flags=re.S)
    assert match, "the search page has its search section"
    return match.group(0)


def test_the_search_page_has_no_switch_and_no_ask_form(member_client, on):
    main = _main(_page(member_client, "/"))
    assert not [f for f in _forms(main) if f["attrs"].get("action", "").startswith("/fragen")]
    assert 'name="question"' not in main and 'name="mode"' not in main
    assert "Fragen oder suchen" not in main
    assert 'id="searchInput"' in main and 'id="searchButton"' in main


def test_the_search_box_is_the_same_with_the_assistant_on_or_off(member_client, monkeypatch):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "false")
    switched_off = _search_section(_page(member_client, "/"))
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "anthropic")
    assert _search_section(_page(member_client, "/")) == switched_off


# === 3. the chat start page and the chat's box =======================================================================


def test_signed_out_the_start_page_sends_to_sign_in(anon_client, on):
    response = anon_client.get("/fragen")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_the_start_page_has_its_title_and_one_box(member_client, on):
    page = _page(member_client, "/fragen")
    assert _area(page) == "work"
    main = _main(page)
    titles = [_text(h) for h in re.findall(r"<h1\b.*?</h1>", main, flags=re.S)]
    assert len(titles) == 1 and re.fullmatch(r"Guten Tag(?: \S+)?, " + re.escape(START_TITLE), titles[0]), titles
    assert "runde-" not in main, "the start page shows no turn"
    form = _form(main, "/fragen")
    field = _question_field(form)
    assert field["tag"] == "textarea", "the message field is multi-line"
    assert len(_submits(form)) == 1, "one send button"
    controls = form["controls"]
    assert controls.index(field) < controls.index(_submits(form)[0])


def test_the_start_pages_box_carries_the_form_token(member_client, on):
    form = _form(_main(_page(member_client, "/fragen")), "/fragen")
    tokens = [c["attrs"].get("value") for c in form["controls"] if c["attrs"].get("name") == "csrf_token"]
    assert tokens == [member_client._token]


def test_opening_the_start_page_asks_nothing_and_stores_nothing(member_client, service, platform_db):
    _page(member_client, "/fragen")
    assert service.calls == [] and _chats(platform_db) == 0


def test_sending_the_start_pages_form_asks_as_before(member_client, service, platform_db):
    form = _form(_main(_page(member_client, "/fragen")), "/fragen")
    response = member_client.post("/fragen", data=_what_a_browser_sends(form, QUESTION))
    _chat_id(response)
    assert service.calls == [QUESTION] and _chats(platform_db) == 1


def test_the_chat_page_has_the_same_box_at_its_foot(member_client, service):
    chat_id = _chat_id(_ask(member_client))
    page = _page(member_client, f"/fragen/{chat_id}")
    main = _main(page)
    form = _form(main, f"/fragen/{chat_id}")
    assert _question_field(form)["tag"] == "textarea"
    assert len(_submits(form)) == 1
    assert [c["attrs"].get("value") for c in form["controls"]
            if c["attrs"].get("name") == "csrf_token"] == [member_client._token]
    assert MODEL_LABELS[OPUS] in _form_text(form), "the picker stands in the chat's box"
    assert main.index(f'action="/fragen/{chat_id}"') > main.index(STATEMENT.rstrip(".")), "the box is under the answer"


# === 4. the picker ===================================================================================================


def _box_of(client, where, platform_db, person):
    if where == "start":
        return _form(_main(_page(client, "/fragen")), "/fragen")
    chat_id = _a_chat_of(platform_db, person)
    return _form(_main(_page(client, f"/fragen/{chat_id}")), f"/fragen/{chat_id}")


@pytest.mark.parametrize("where", ["start", "chat"])
def test_with_one_allowed_model_the_picker_shows_it_and_offers_no_choice(where, member, member_client, platform_db,
                                                                         on):
    form = _box_of(member_client, where, platform_db, member)
    assert len(set(_offered(form))) <= 1, "no choice with one allowed model"
    assert not [c for c in _model_controls(form) if c["tag"] == "select" and len(c["options"]) > 1]
    assert MODEL_LABELS[OPUS] in _form_text(form)
    for other in (SONNET, HAIKU):
        assert MODEL_LABELS[other] not in _form_text(form)
    assert _chosen(form) in (None, OPUS)


@pytest.mark.parametrize("where", ["start", "chat"])
def test_the_picker_lists_exactly_the_allowed_models_the_default_chosen(where, member, member_client, admin_client,
                                                                        platform_db, on):
    _settings(admin_client, {"assistant.models": f"{HAIKU}, {OPUS}"})
    form = _box_of(member_client, where, platform_db, member)
    assert sorted(_offered(form)) == sorted([HAIKU, OPUS])
    assert _chosen(form) == OPUS, "assistant.model is the default"
    text = _form_text(form)
    assert MODEL_LABELS[HAIKU] in text and MODEL_LABELS[OPUS] in text and MODEL_LABELS[SONNET] not in text
    controls = form["controls"]
    picker = _model_controls(form)[0]
    assert controls.index(_question_field(form)) < controls.index(picker) < controls.index(_submits(form)[0]), (
        "the field, then the picker at the left of the bottom row, then the send button at its right")


def test_not_set_the_allowed_model_is_the_one_of_assistant_model(member_client, admin_client, on):
    _settings(admin_client, {"assistant.model": SONNET})
    form = _form(_main(_page(member_client, "/fragen")), "/fragen")
    assert len(set(_offered(form))) <= 1
    assert MODEL_LABELS[SONNET] in _form_text(form) and MODEL_LABELS[OPUS] not in _form_text(form)


# === 5. the server uses the chosen model, and only an allowed one ====================================================


def test_the_chosen_model_answers_the_question(member_client, admin_client, claude, platform_db):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    _chat_id(_ask(member_client, model=HAIKU))
    assert claude.models == [HAIKU]


def test_the_chosen_model_answers_a_follow_up(member_client, admin_client, claude, platform_db):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    chat_id = _chat_id(_ask(member_client, model=OPUS))
    assert _chat_id(_ask(member_client, f"/fragen/{chat_id}", FOLLOW_UP, model=HAIKU)) == chat_id
    assert claude.models == [OPUS, HAIKU]


def test_without_a_model_the_default_answers(member_client, admin_client, claude):
    _settings(admin_client, {"assistant.model": SONNET, "assistant.models": f"{HAIKU}, {SONNET}"})
    _chat_id(_ask(member_client))
    assert claude.models == [SONNET]


@pytest.mark.parametrize("model", [HAIKU, "claude-3-opus", "gpt-4o"])
def test_a_model_that_is_not_allowed_is_refused_before_anything_is_asked(model, member_client, claude, fake_graph,
                                                                        platform_db):
    response = _ask(member_client, model=model)
    assert response.status_code == 400
    assert claude.requests == [] and fake_graph.search_calls == [] and _chats(platform_db) == 0


def test_a_follow_up_with_a_model_that_is_not_allowed_is_refused(member_client, claude, fake_graph, platform_db):
    chat_id = _chat_id(_ask(member_client))
    requests, searches = len(claude.requests), len(fake_graph.search_calls)
    response = _ask(member_client, f"/fragen/{chat_id}", FOLLOW_UP, model=HAIKU)
    assert response.status_code == 400
    assert len(claude.requests) == requests and len(fake_graph.search_calls) == searches
    assert _messages(platform_db, chat_id) == 2


def test_a_log_line_names_the_model_and_none_holds_the_text(member_client, admin_client, claude, caplog):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    for name in ("web_interface", "assistant", "identity"):
        caplog.set_level(logging.DEBUG, logger=name)
    chat_id = _chat_id(_ask(member_client, model=HAIKU))
    _ask(member_client, f"/fragen/{chat_id}", FOLLOW_UP, model=OPUS)
    lines = [record.getMessage() + (record.exc_text or "") for record in caplog.records]
    assert any(HAIKU in line for line in lines) and any(OPUS in line for line in lines)
    for secret in SECRETS:
        assert not [line for line in lines if secret in line], f"a log line holds the firm's text ({secret[:12]}...)"


def test_on_a_chat_page_the_default_is_chosen_and_the_model_is_stored_nowhere(member_client, admin_client, claude,
                                                                             platform_db):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    chat_id = _chat_id(_ask(member_client, model=HAIKU))
    assert claude.models == [HAIKU]
    form = _form(_main(_page(member_client, f"/fragen/{chat_id}")), f"/fragen/{chat_id}")
    assert _chosen(form) == OPUS, "the default, not the chat's last model"
    stored = [row[0] for row in platform_db.execute(
        "SELECT m.text FROM assistant_messages m WHERE m.chat_id = %s", (chat_id,)).fetchall()]
    assert stored and not [text for text in stored if HAIKU in text or OPUS in text]


def test_a_default_that_is_not_allowed_gives_way_to_the_first_allowed(member_client, admin_client, claude):
    _settings(admin_client, {"assistant.model": OPUS, "assistant.models": f"{SONNET}, {HAIKU}"})
    form = _form(_main(_page(member_client, "/fragen")), "/fragen")
    assert sorted(_offered(form)) == sorted([SONNET, HAIKU])
    assert _chosen(form) == SONNET
    _chat_id(_ask(member_client))
    assert claude.models == [SONNET]


@pytest.mark.parametrize("where", ["start", "chat"])
def test_with_the_provider_knovas_there_is_no_picker(where, member, member_client, platform_db, monkeypatch):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas")
    form = _box_of(member_client, where, platform_db, member)
    assert not [c for c in form["controls"] if c["attrs"].get("name") == "model"]
    for label in list(MODEL_LABELS.values()) + [LLM_V1]:
        assert label not in _form_text(form)
    assert len(_submits(form)) == 1 and _question_field(form)["tag"] == "textarea"


# === 5b. the provider knovas_llm: the models an administrator released =============================================


class Hosted:
    """``hosted_llm_request`` on the app's secured client: records what the language model Knovas hosts would be
    sent and answers as PMVP-26's fake gateway does."""

    def __init__(self):
        self.requests = []

    def __call__(self, method, path, *, bearer, body=None, timeout=None):
        self.requests.append({"method": method, "path": path, "body": body})
        model = (body or {}).get("model", LLM_V1)
        return SimpleNamespace(status_code=200,
                               json=lambda: fake_knovas_llm.chat_payload(ANSWER, model=model))

    @property
    def models(self):
        return [r["body"].get("model") for r in self.requests if r["path"] == fake_knovas_llm.CHAT_PATH]


@pytest.fixture
def hosted(workbench_app, fake_graph, admin_client, monkeypatch):
    """The real service of the provider knovas_llm on the secured fake client."""
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas_llm")
    monkeypatch.delenv("ASSISTANT_KNOVAS_LLM_MODEL", raising=False)
    monkeypatch.delenv("ASSISTANT_KNOVAS_LLM_MODELS", raising=False)
    fake_graph.secured = True
    fake_graph.search_results = [{"doc_id": POINTER, "title": "Mietvertrag_Seefeldstrasse_48.pdf", "page_number": 4,
                                  "snippet": PASSAGE}]
    for name in ("asserting_for", "keeping_snippets", "within_time"):
        monkeypatch.setattr(fake_graph, name, _nothing, raising=False)
    recorder = Hosted()
    monkeypatch.setattr(fake_graph, "hosted_llm_request", recorder, raising=False)
    _settings(admin_client, {"assistant.knovas_llm_api_key": LLM_KEY})
    return recorder


def test_knovas_llm_not_released_the_one_model_of_its_setting_is_shown(member_client, hosted):
    form = _form(_main(_page(member_client, "/fragen")), "/fragen")
    assert len(set(_offered(form))) <= 1
    assert LLM_V1 in _form_text(form)
    for label in MODEL_LABELS.values():
        assert label not in _form_text(form)


@pytest.mark.parametrize("where", ["start", "chat"])
def test_knovas_llm_the_picker_lists_exactly_the_released_models(where, member, member_client, admin_client,
                                                                 platform_db, hosted):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_LARGE}, {LLM_V1}"})
    form = _box_of(member_client, where, platform_db, member)
    assert sorted(_offered(form)) == sorted([LLM_LARGE, LLM_V1])
    assert _chosen(form) == LLM_V1, "assistant.knovas_llm_model is the default"
    assert LLM_LARGE in _form_text(form) and LLM_V1 in _form_text(form), "a Knovas LLM model by its name"


def test_knovas_llm_the_chosen_model_goes_in_the_request(member_client, admin_client, hosted):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_V1}, {LLM_LARGE}"})
    chat_id = _chat_id(_ask(member_client, model=LLM_LARGE))
    _chat_id(_ask(member_client, f"/fragen/{chat_id}", FOLLOW_UP, model=LLM_V1))
    assert hosted.models == [LLM_LARGE, LLM_V1]


def test_knovas_llm_without_a_model_its_setting_answers(member_client, admin_client, hosted):
    _settings(admin_client, {"assistant.knovas_llm_model": LLM_LARGE,
                             "assistant.knovas_llm_models": f"{LLM_V1}, {LLM_LARGE}"})
    _chat_id(_ask(member_client))
    assert hosted.models == [LLM_LARGE]


@pytest.mark.parametrize("model", [LLM_SMALL, OPUS, "../etc"])
def test_knovas_llm_a_model_not_released_is_refused_before_any_request(model, member_client, admin_client, hosted,
                                                                       fake_graph, platform_db):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_V1}, {LLM_LARGE}"})
    response = _ask(member_client, model=model)
    assert response.status_code == 400
    assert hosted.requests == [] and fake_graph.search_calls == [] and _chats(platform_db) == 0


def test_knovas_llm_a_released_name_is_not_checked_against_the_gateway(member_client, admin_client, hosted):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_V1}, {LLM_SMALL}"})
    assert hosted.requests == [], "releasing a model asks the gateway nothing"
    _chat_id(_ask(member_client, model=LLM_SMALL))
    assert hosted.models == [LLM_SMALL]


@pytest.mark.parametrize("value", ["knovas llm", f"{LLM_V1}, /etc"])
def test_knovas_llm_a_name_that_cannot_be_a_models_is_refused(value, member_client, admin_client, hosted):
    _settings(admin_client, {"assistant.knovas_llm_models": f"{LLM_V1}, {LLM_LARGE}"})
    _settings(admin_client, {"assistant.knovas_llm_models": value}, expect=400)
    assert sorted(_offered(_form(_main(_page(member_client, "/fragen")), "/fragen"))) == sorted([LLM_V1, LLM_LARGE])
    _settings(member_client, {"assistant.knovas_llm_models": LLM_V1}, expect=403)


# === 6. the setting: which models people may choose ==================================================================


def test_only_an_administrator_changes_the_allowed_models(member_client, admin_client, on):
    _settings(member_client, {"assistant.models": f"{OPUS}, {HAIKU}"}, expect=403)
    assert len(set(_offered(_form(_main(_page(member_client, "/fragen")), "/fragen")))) <= 1
    _settings(admin_client, {"assistant.models": f"{OPUS}, {HAIKU}"})
    assert sorted(_offered(_form(_main(_page(member_client, "/fragen")), "/fragen"))) == sorted([OPUS, HAIKU])


@pytest.mark.parametrize("value", [f"{OPUS}, gpt-4o", "claude-3-opus", f"{OPUS}; {HAIKU}"])
def test_a_model_the_provider_does_not_offer_is_refused(value, member_client, admin_client, on):
    _settings(admin_client, {"assistant.models": f"{OPUS}, {SONNET}"})
    _settings(admin_client, {"assistant.models": value}, expect=400)
    assert sorted(_offered(_form(_main(_page(member_client, "/fragen")), "/fragen"))) == sorted([OPUS, SONNET])


def test_the_settings_page_offers_the_entry_to_an_administrator(member_client, admin_client, on):
    body = admin_client.get("/api/settings/platform").get_json()
    (entry,) = [e for e in body["settings"] if e["key"] == "assistant.models"]
    assert entry["label"] and entry["help"]
    assert member_client.get("/api/settings/platform").status_code == 403


def test_the_labels_name_exactly_the_models_the_provider_offers():
    assert set(MODEL_LABELS) == set(providers.ANTHROPIC_MODELS)


# === 7. no browser dialog: deleting asks in a Knovas dialog ==========================================================

WEB = Path(__file__).resolve().parents[1] / "src" / "web_interface"
#: A call of the browser's confirm: window.confirm(, self.confirm(, globalThis.confirm(, or confirm( on its own
#: (a method of the Platform's own, such as KX.confirm(, and a function's own declaration are not the browser's).
BROWSER_CONFIRM = re.compile(r"\b(?:window|self|globalThis|top|parent)\s*\.\s*confirm\s*\("
                             r"|(?<![\w.$])(?<!function )confirm\s*\(")


def _without_comments(source):
    source = re.sub(r"/\*.*?\*/", " ", source, flags=re.S)
    source = re.sub(r"<!--.*?-->", " ", source, flags=re.S)
    source = re.sub(r"\{#.*?#\}", " ", source, flags=re.S)
    return re.sub(r"(?m)(^|\s)//.*$", r"\1", source)


def test_no_script_and_no_template_calls_the_browsers_confirm():
    files = [f for f in sorted((WEB / "static").rglob("*.js")) if "vendor" not in f.relative_to(WEB).parts]
    files += sorted((WEB / "templates").rglob("*.html"))
    assert len(files) > 20, "the scripts and templates are where this test looks"
    found = []
    for path in files:
        source = _without_comments(path.read_text(encoding="utf-8"))
        found += [f"{path.relative_to(WEB)}: {m.group(0)}" for m in BROWSER_CONFIRM.finditer(source)]
    assert not found, f"the browser's confirm is still called: {found}"


def _dialogs(page):
    return re.findall(r"<dialog\b.*?</dialog>", page, flags=re.S)


def _delete_dialog(page, chat_id):
    action = f"/fragen/{chat_id}/loeschen"
    found = [d for d in _dialogs(page) if [f for f in _forms(d) if f["attrs"].get("action") == action]]
    assert len(found) == 1, f"one Knovas dialog holds the delete, found {len(found)}"
    return found[0]


def _posting_submits(form):
    return [c for c in _submits(form) if c["attrs"].get("formmethod", "").lower() != "dialog"]


def test_the_chat_page_asks_before_a_delete_in_a_knovas_dialog(member_client, service):
    chat_id = _chat_id(_ask(member_client))
    page = _page(member_client, f"/fragen/{chat_id}")
    dialog = _delete_dialog(page, chat_id)
    text = _text(dialog)
    assert "nicht r\u00fcckg\u00e4ngig" in text and "Abbrechen" in text
    form = _form(dialog, f"/fragen/{chat_id}/loeschen")
    (delete,) = _posting_submits(form)
    assert "L\u00f6schen" in " ".join("".join(delete["text"]).split()) or "L\u00f6schen" in delete["attrs"].get(
        "value", ""), "the dialog's one posting button is Loeschen"
    assert [c["attrs"].get("value") for c in form["controls"]
            if c["attrs"].get("name") == "csrf_token"] == [member_client._token]
    outside = page
    for each in _dialogs(page):
        outside = outside.replace(each, "")
    assert not [f for f in _forms(outside) if f["attrs"].get("action") == f"/fragen/{chat_id}/loeschen"], (
        "no form deletes the chat without the dialog's question")


def test_the_dialogs_form_deletes_the_chat_and_needs_its_token(member_client, service, platform_db):
    chat_id = _chat_id(_ask(member_client))
    form = _form(_delete_dialog(_page(member_client, f"/fragen/{chat_id}"), chat_id), f"/fragen/{chat_id}/loeschen")
    sent = {c["attrs"]["name"]: c["attrs"].get("value", "") for c in form["controls"]
            if c["tag"] == "input" and c["attrs"].get("type", "").lower() == "hidden" and c["attrs"].get("name")}
    refused = member_client.post(f"/fragen/{chat_id}/loeschen", data={**sent, "csrf_token": "falsch"})
    assert refused.status_code == 400 and _messages(platform_db, chat_id) == 2
    assert member_client.post(f"/fragen/{chat_id}/loeschen", data=sent).status_code == 303
    assert _count(platform_db, "SELECT count(*) FROM assistant_chats WHERE id = %s", chat_id) == 0


def test_without_javascript_the_confirmation_page_asks_and_deletes_nothing(member_client, service, platform_db):
    chat_id = _chat_id(_ask(member_client))
    page = _page(member_client, f"/fragen/{chat_id}/loeschen")
    assert "nicht r\u00fcckg\u00e4ngig" in _text(_main(page)) and "Abbrechen" in _text(_main(page))
    form = _form(page, f"/fragen/{chat_id}/loeschen")
    assert len(_posting_submits(form)) == 1
    assert [c["attrs"].get("value") for c in form["controls"]
            if c["attrs"].get("name") == "csrf_token"] == [member_client._token]
    assert f"/fragen/{chat_id}" in _hrefs(_main(page)), "Abbrechen leads back to the chat"
    assert _messages(platform_db, chat_id) == 2, "showing the question deletes nothing"


def test_the_confirmation_page_of_another_persons_chat_answers_like_a_missing_one(alice_client, bob_client, service,
                                                                                 platform_db):
    chat_id = _chat_id(_ask(alice_client))
    assert bob_client.get(f"/fragen/{chat_id}/loeschen").status_code == 404
    assert bob_client.get(f"/fragen/{uuid.uuid4()}/loeschen").status_code == 404
    assert _messages(platform_db, chat_id) == 2
