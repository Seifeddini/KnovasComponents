"""BB-01: the star view of the Brain (/ontology) is a place of the one shell, between «Link» and «Builder»."""
import re

import pytest
from flask import Flask, render_template

from web_interface import app as web
from web_interface.app import single_shell_keeps


@pytest.mark.parametrize("path", ["/ontology", "/chat", "/login", "/static/js/shell.js", "/api/ontology/summary"])
def test_kept_as_they_are(path):
    assert single_shell_keeps(path) is True


@pytest.mark.parametrize("path", ["/", "/views", "/ontology/x", "/ontologyx", "/builder", "/settings"])
def test_the_other_old_pages_still_go_to_the_chat(path):
    assert single_shell_keeps(path) is False


def _chat_page(cortex_enabled):
    app = Flask(web.__name__, root_path=web.__file__.rsplit("/", 1)[0])
    for name in ("logout", "chat_threads", "ki_threads_list", "chat_projects", "chat_models", "chat_artifacts",
                 "ontology_page"):
        app.add_url_rule("/ontology" if name == "ontology_page" else "/" + name, name, lambda: "")
    with app.test_request_context("/chat"):
        return render_template("chat.html", has_person=True, me_name="Ada", cortex_enabled=cortex_enabled)


def _left_side(html):
    return html[html.index('<aside class="chat-side shell-side"'):html.index("</aside>")]


def test_the_left_side_has_the_logo_two_places_and_the_profile():
    html = _chat_page(True)
    side = _left_side(html)
    assert re.findall(r'data-shell-go="(\w+)"', side) == ["link", "brain"]
    assert side.index("chat-brand") < side.index("shell-nav") < side.index("shell-me")
    assert 'data-brain-src="/ontology"' in html


def test_the_chats_and_the_search_stand_beside_the_chat():
    html = _chat_page(True)
    chats = html[html.index("data-shell-chats"):html.index("data-chat-main>")]
    assert "data-chat-new" in chats and "data-chat-projects" in chats and 'data-shell-go="search"' in chats


def test_the_one_chat_also_answers_over_the_stage():
    html = _chat_page(True)
    chat = html[html.index("data-chat-main>"):html.index("</main>")]
    for part in ("data-stage-chat-head", "data-stage-chat-close", "data-stage-chat-open", "data-chat-log", "data-chat-text"):
        assert chat.count(part) == 1
    assert html.count("data-chat-composer") == 1                  # one input, not a second chat


def test_no_brain_where_cortex_is_switched_off():
    html = _chat_page(False)
    assert re.findall(r'data-shell-go="(\w+)"', _left_side(html)) == ["link"]
    assert "data-brain-src" not in html
    assert "data-kl-map" in html                                  # «Link» has its map, without the galaxy
