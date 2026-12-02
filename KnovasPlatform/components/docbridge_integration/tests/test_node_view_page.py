"""SS-963 NS-4: a node source opens a read-only node view.

The view shows the node's name, type, key, status and text, and its neighbours as
links only. A statement quoted from draft text is labelled Entwurf in the answer
and in the quote under it. A retired node is marked. The page is not a graph
builder view.

This file is ASCII-only. It renders the assistant blueprint without the identity
database: the sidebar's chat list fails closed when there is no database.
"""
from __future__ import annotations

import html as html_lib
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, render_template, url_for

from assistant.node_view import NotFound, read_node
from assistant.service import NODE_PASSAGE_PREFIX, Passage, Reply, Sentence
from web_interface.assistant_routes import create_assistant_blueprint, shown_reply

NODE = "6f1c2c1e-0000-4000-8000-000000000001"
OTHER = "6f1c2c1e-0000-4000-8000-000000000002"
SECRET = "GEHEIMNIS-NACHBAR darf niemand auf dieser Seite lesen"
WEB = Path(__file__).resolve().parents[1] / "src" / "web_interface"


class Core:
    def __init__(self):
        self.calls = []
        self.neighbour_calls = []
        self.nodes = {}
        self.neighbours = {}

    def graph_node(self, node_id, *, include_retired=False):
        self.calls.append((node_id, include_retired))
        return self.nodes.get(node_id)

    def graph_neighbors(self, node_id, depth=1, include_edges=False):
        self.neighbour_calls.append((node_id, depth, include_edges))
        return self.neighbours.get(node_id, {"neighbors": []})


class Settings:
    def __init__(self, on=True):
        self.on = on

    def value(self, key):
        if key == "assistant.enabled":
            return "an" if self.on else "aus"
        return "aus"


class Gate:
    def __init__(self, person):
        self.person = person

    def current_user(self):
        return self.person

    def connection(self):
        return object()


def _page(**overrides):
    node = {
        "id": NODE,
        "name": "Wie funktioniert RBAC",
        "type": "Question",
        "key": "MOD-RBAC/Q-HOW",
        "description": "Die Frage nach dem Zugriff.",
        "valid_to": None,
    }
    facts = [
        {"label": "answer", "value": "Rollen legen fest wer lesen darf."},
        {"label": "draft_text", "value": "Der Zugriff wird je Rolle geprueft.", "draft": True},
        {"label": "key", "value": "MOD-RBAC/Q-HOW"},
    ]
    node.update(overrides.pop("node", {}))
    payload = {"node": node, "facts": overrides.pop("facts", facts)}
    return payload


def _app(core=None, *, on=True, person=True, grants=None):
    core = core or Core()
    app = Flask(__name__, template_folder=str(WEB / "templates"), static_folder=str(WEB / "static"))
    app.config.update(TESTING=True, SECRET_KEY="test")
    app.extensions["platform_settings"] = Settings(on=on)
    recorded = grants if grants is not None else []

    @app.route("/")
    def index():
        return "home"

    @app.route("/settings")
    def settings_page():
        return "settings"

    @app.route("/api/document/<path:doc_id>")
    def download_document(doc_id):
        return doc_id

    app.register_blueprint(create_assistant_blueprint(
        csrf_valid=lambda token: True,
        grant=recorded.append,
        page_context=lambda: {"app_title": "Knovas", "company_name": "Kanzlei", "asset_version": "t",
                              "csrf_token": "t", "brand": "Knovas"},
        pdf_preview=lambda: False,
        gate=Gate(SimpleNamespace(id="person-1") if person else None),
        client=core,
    ))
    return app, core, recorded


def _text(page):
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", page)).split())


def _main(page):
    match = re.search(r"<main\b.*?</main>", page, flags=re.S)
    assert match, "the page has no main"
    return match.group(0)


# --- the read ---------------------------------------------------------------------------------------


def test_the_read_shows_name_type_key_status_text_and_neighbour_links_only():
    core = Core()
    core.nodes[NODE] = _page()
    core.nodes[OTHER] = _page(node={"id": OTHER, "name": "Modul RBAC", "description": SECRET})
    core.neighbours[NODE] = {"neighbors": [
        {"id": OTHER, "name": "Modul RBAC", "text": SECRET, "facts": [{"value": SECRET}]},
        {"node_id": NODE, "name": "Wie funktioniert RBAC"},
    ]}
    page = read_node(core, NODE)
    assert page.name == "Wie funktioniert RBAC"
    assert page.type_name == "Question"
    assert page.key == "MOD-RBAC/Q-HOW"
    assert page.status == "draft"
    assert page.description == "Die Frage nach dem Zugriff."
    texts = [fact.text for fact in page.facts]
    assert "Rollen legen fest wer lesen darf." in texts
    assert "Der Zugriff wird je Rolle geprueft." in texts
    assert any(fact.draft for fact in page.facts)
    assert [n.node_id for n in page.neighbours] == [OTHER]
    assert core.calls == [(NODE, True)]
    assert core.neighbour_calls == [(NODE, 1, False)]
    assert SECRET not in " ".join(texts)


def test_a_retired_node_is_marked_with_its_date():
    core = Core()
    core.nodes[NODE] = _page(node={"valid_to": "2026-03-01T00:00:00Z"}, facts=[])
    page = read_node(core, NODE)
    assert page.status == "retired"
    assert page.retired_since == "01.03.2026"


def test_an_accepted_node_is_not_a_draft():
    core = Core()
    core.nodes[NODE] = _page(facts=[{"label": "answer", "value": "Rollen legen fest wer lesen darf."}])
    assert read_node(core, NODE).status == "accepted"


def test_a_missing_node_and_a_bad_id_are_not_found_and_the_bad_id_is_not_sent():
    core = Core()
    with pytest.raises(NotFound):
        read_node(core, NODE)
    with pytest.raises(NotFound):
        read_node(core, "../etc/passwd")
    assert core.calls == [(NODE, True)]


# --- the page ---------------------------------------------------------------------------------------


def test_the_node_route_is_the_assistant_page_and_not_a_graph_view(tmp_path):
    app, _, _ = _app()
    adapter = app.url_map.bind("localhost")
    endpoint, arguments = adapter.match("/fragen/knoten/" + NODE)
    assert endpoint == "assistant.node"
    assert arguments == {"node_id": NODE}
    assert "graph_views" not in Path(app.view_functions[endpoint].__code__.co_filename).parts


def test_the_page_shows_the_node_and_neighbour_links_and_not_neighbour_text():
    core = Core()
    core.nodes[NODE] = _page()
    core.neighbours[NODE] = {"neighbors": [{"id": OTHER, "name": "Modul RBAC", "text": SECRET}]}
    app, _, _ = _app(core)
    response = app.test_client().get("/fragen/knoten/" + NODE)
    assert response.status_code == 200
    main = _main(response.get_data(as_text=True))
    text = _text(main)
    assert "Wie funktioniert RBAC" in text
    assert "Question" in text
    assert "MOD-RBAC/Q-HOW" in text
    assert "Entwurf" in text
    assert "Rollen legen fest wer lesen darf." in text
    assert "Der Zugriff wird je Rolle geprueft." in text
    assert SECRET not in text
    assert 'data-status="draft"' in main
    hrefs = re.findall(r'href="([^"]+)"', main)
    assert any(OTHER in html_lib.unescape(href) for href in hrefs)
    assert "<form" not in main
    assert core.calls == [(NODE, True)]
    assert core.neighbour_calls == [(NODE, 1, False)]
    assert "&lt;" not in main or "<script>" not in text


def test_a_name_is_text_and_not_markup():
    core = Core()
    core.nodes[NODE] = _page(node={"name": "<script>alert(1)</script>"}, facts=[])
    app, _, _ = _app(core)
    page = app.test_client().get("/fragen/knoten/" + NODE).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page


def test_a_retired_node_is_marked_on_the_page():
    core = Core()
    core.nodes[NODE] = _page(node={"valid_to": "2026-03-01"}, facts=[
        {"label": "answer", "value": "Dieser Text bleibt lesbar."}])
    app, _, _ = _app(core)
    page = app.test_client().get("/fragen/knoten/" + NODE).get_data(as_text=True)
    assert 'data-status="retired"' in page
    assert "Stillgelegt" in page and "01.03.2026" in page
    assert "Dieser Text bleibt lesbar." in page


def test_a_hidden_node_and_a_switched_off_assistant_are_404():
    app, core, _ = _app()
    missing = app.test_client().get("/fragen/knoten/" + NODE)
    assert missing.status_code == 404 and core.calls == [(NODE, True)]
    off, core_off, _ = _app(on=False)
    assert off.test_client().get("/fragen/knoten/" + NODE).status_code == 404
    assert core_off.calls == []
    signed_out, _, _ = _app(person=False)
    assert signed_out.test_client().get("/fragen/knoten/" + NODE).status_code == 404


def test_posting_to_the_node_view_is_refused():
    app, core, _ = _app()
    core.nodes[NODE] = _page()
    assert app.test_client().post("/fragen/knoten/" + NODE).status_code == 405


def test_a_node_source_opens_the_node_view_and_a_draft_quote_is_labelled():
    node = Passage(number=1, pointer=NODE_PASSAGE_PREFIX + NODE, title="Wie funktioniert RBAC", page=None,
                   text="Wie funktioniert RBAC\n\nDer Zugriff wird je Rolle geprueft.",
                   kind="node", node_id=NODE, status="draft")
    document = Passage(number=2, pointer="mandate/frist.pdf", title="Frist.pdf", page=2,
                       text="Die Frist betraegt drei Monate.")
    reply = Reply(status="answered", passages=[node, document], sentences=[
        Sentence(text="Der Zugriff wird je Rolle geprueft.", refs=(1,),
                 quote="Der Zugriff wird je Rolle geprueft.", draft=True),
        Sentence(text="Die Frist betraegt drei Monate.", refs=(2,),
                 quote="Die Frist betraegt drei Monate.", draft=False),
    ])
    app, _, _ = _app()
    with app.test_request_context():
        shown = shown_reply(reply, False, turn=1)
        html = render_template(
            "ask.html", active_nav="fragen", view="turns", status="answered", chat_id=None, box_value="",
            turns=[SimpleNamespace(question="Wie funktioniert RBAC?", status="answered", anchor="",
                                   notice="", reply="", graph=None, graph_json="", removed="",
                                   unchecked=[], inline=[], message="",
                                   **{k: shown[k] for k in ("statements", "passages")})],
            app_title="Knovas", company_name="Kanzlei", asset_version="t", csrf_token="t", brand="Knovas",
        )
        node_href = url_for("assistant.node", node_id=NODE)
    main = _main(html)
    assert node_href in main
    assert "Im Knoten zeigen" in main
    assert "Im Dokument zeigen" in main
    assert main.count("Entwurf") >= 2
    statements = shown["statements"]
    assert statements[0].draft is True and statements[0].passage.href == node_href
    assert statements[1].draft is False and statements[1].passage.node is False
    assert shown["passages"][0].draft is True and shown["passages"][1].draft is False


def test_a_stored_node_source_opens_the_view_and_grants_no_document(monkeypatch):
    grants = []
    app, _, recorded = _app(grants=grants)
    message = SimpleNamespace(
        role="assistant", text="{}",
        references=[{"number": 1, "pointer": NODE_PASSAGE_PREFIX + NODE, "title": "Wie funktioniert RBAC",
                     "page": None, "text": "Der Zugriff wird je Rolle geprueft."}],
    )
    chat = SimpleNamespace(id="chat-1", messages=[
        SimpleNamespace(role="user", text="Wie funktioniert RBAC?"), message])

    class Store:
        def __init__(self, connection):
            pass

        def get_chat(self, chat_id, owner):
            assert owner == "person-1"
            return chat

    monkeypatch.setattr("identity.chats.ChatStore", Store)
    response = app.test_client().get("/fragen/chat-1/quelle/1/1")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/fragen/knoten/" + NODE)
    assert recorded == []
