"""BB-01: the star view of the Brain (/ontology) is a place of the one shell, next to the Brain Builder."""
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


def test_the_left_column_has_brain_before_the_brain_builder():
    html = _chat_page(True)
    assert 'data-brain-src="/ontology"' in html
    assert html.index('data-shell-go="brain"') < html.index('data-shell-go="builder"')


def test_no_brain_where_cortex_is_switched_off():
    html = _chat_page(False)
    assert 'data-shell-go="brain"' not in html and "data-brain-src" not in html
    assert 'data-shell-go="builder"' in html
