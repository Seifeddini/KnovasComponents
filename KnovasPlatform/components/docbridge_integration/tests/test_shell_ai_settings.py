"""The one shell's navigation (BB-01; Siran, 18 Dec 2026).

With PLATFORM_SINGLE_SHELL every page navigation goes to the chat. The pages where AI models, AI access and agents
get their API keys stay reachable by address, but nothing at the foot of the left side links them any more, and
such a page shows no menu of the old pages: only the way back to the chat. The Builder is a place in the top bar,
beside Link and Brain, for whoever may build.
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


def _app():
    app = Flask(web.__name__, root_path=web.__file__.rsplit("/", 1)[0])
    for name in ("logout", "chat_threads", "ki_threads_list", "chat_projects", "chat_models", "chat_artifacts",
                 "ontology_page"):
        app.add_url_rule("/ontology" if name == "ontology_page" else "/" + name, name, lambda: "")
    return app


def _chat_page(is_admin, builder_nav=True):
    with _app().test_request_context("/chat"):
        return render_template("chat.html", has_person=True, me_name="Ada", cortex_enabled=True,
                               chat_is_admin=is_admin, builder_nav=builder_nav)


def _profile(html):
    start = html.index('class="shell-me"')
    return html[start:html.index("</form>", start)]


def _places(html):
    start = html.index('class="shell-places"')
    return html[start:html.index("</nav>", start)]


@pytest.mark.parametrize("is_admin", [True, False])
def test_the_profile_links_no_ai_pages(is_admin):
    profile = _profile(_chat_page(is_admin))
    for href in ('href="/ki-modelle"', 'href="/ki-zugaenge"', 'href="/admin/agents"'):
        assert href not in profile


def test_the_builder_is_a_place_in_the_top_bar():
    places = _places(_chat_page(True))
    assert places.count('data-shell-go="builder"') == 1
    assert 'data-shell-go="link"' in places and 'data-shell-go="brain"' in places


def test_no_builder_place_for_who_may_not_build():
    assert 'data-shell-go="builder"' not in _places(_chat_page(False, builder_nav=False))


def test_a_page_the_shell_keeps_leads_only_back_to_the_chat():
    with _app().test_request_context("/ki-modelle"):
        html = render_template("_sidebar.html", single_shell=True, app_title="Knovas", company_name="Knovas",
                               builder_nav=True, console_url="/admin/users")
    assert 'href="/chat"' in html and "Zurück zum Chat" in html
    for gone in ("Builder", "Verwaltung", "/builder", "/admin/users", "KI-Modelle"):
        assert gone not in html
