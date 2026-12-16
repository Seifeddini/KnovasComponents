"""The one shell keeps the pages where AI models, AI access and agents get their API keys reachable (BB-01).

With PLATFORM_SINGLE_SHELL every page navigation goes to the chat, so without these the KI-Modelle, «Meine
KI-Zugänge» and the agents' page (where an administrator registers an external agent) could not be opened at all.
The profile at the foot of the left side links them: the access for everyone, the other two for administrators.
"""
import pytest
from flask import Flask, render_template

from web_interface import app as web
from web_interface.app import single_shell_keeps


@pytest.mark.parametrize("path", ["/ki-modelle", "/ki-zugaenge", "/admin/agents"])
def test_the_ai_pages_stay_reachable(path):
    assert single_shell_keeps(path) is True


@pytest.mark.parametrize("path", ["/ki-modellex", "/admin", "/admin/users", "/admin/agentsx"])
def test_only_those_pages(path):
    assert single_shell_keeps(path) is False


def _chat_page(is_admin):
    app = Flask(web.__name__, root_path=web.__file__.rsplit("/", 1)[0])
    for name in ("logout", "chat_threads", "ki_threads_list", "chat_projects", "chat_models", "chat_artifacts",
                 "ontology_page"):
        app.add_url_rule("/ontology" if name == "ontology_page" else "/" + name, name, lambda: "")
    with app.test_request_context("/chat"):
        return render_template("chat.html", has_person=True, me_name="Ada", cortex_enabled=True,
                               chat_is_admin=is_admin)


def _profile(html):
    start = html.index('class="shell-me"')
    return html[start:html.index("</form>", start)]


def test_an_administrator_finds_models_access_and_agents_in_the_profile():
    links = _profile(_chat_page(True))
    for href in ('href="/ki-modelle"', 'href="/ki-zugaenge"', 'href="/admin/agents"'):
        assert links.count(href) == 1


def test_a_person_finds_only_their_own_access():
    links = _profile(_chat_page(False))
    assert 'href="/ki-zugaenge"' in links
    assert 'href="/ki-modelle"' not in links
    assert 'href="/admin/agents"' not in links
