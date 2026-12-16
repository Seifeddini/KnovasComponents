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


def _top_bar(html):
    return html[html.index('<header class="shell-top"'):html.index("</header>")]


def test_the_bar_at_the_top_and_the_profile_at_the_bottom_left():
    html = _chat_page(True)
    bar = _top_bar(html)
    assert re.findall(r'data-shell-go="(\w+)"', bar) == ["link", "brain"]
    assert bar.index("chat-brand") < bar.index("shell-places") < bar.index("data-shell-find") < bar.index("data-shell-levels")
    assert 'data-brain-src="/ontology"' in html
    left = html[html.index('class="shell-left"'):html.index("data-chat-main>")]
    assert left.index("data-shell-side") < left.index("data-shell-chats") < left.index("shell-me")
    assert html.count("data-shell-side") == 1                    # the points under the place, filled by shell.js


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
    assert re.findall(r'data-shell-go="(\w+)"', _top_bar(html)) == ["link"]
    assert "data-brain-src" not in html
    assert "data-kl-map" in html                                  # «Link» has its map, without the galaxy
