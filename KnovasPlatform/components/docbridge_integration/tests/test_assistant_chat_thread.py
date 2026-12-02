"""The ask page reads as a chat: a thread in order, then a send box (ask.html, ask.js, ask.css).

The first question stays the page's h1 and a later one an h2, so the existing pages keep their headings.
Around them the person's message comes before the assistant's reply, oldest first, and Enter sends.
"""
from __future__ import annotations

from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "web_interface"


def _read(*parts):
    return (WEB.joinpath(*parts)).read_text(encoding="utf-8")


def test_the_template_is_a_thread_oldest_first_with_a_send_box():
    html = _read("templates", "ask.html")
    thread = html.split('class="ask-thread"', 1)[1].split("ask-again", 1)[0]
    assert thread.index("ask-msg--user") < thread.index("ask-msg--assistant")
    assert "{% for t in turns %}" in thread
    assert "turns|reverse" not in html and "turns | reverse" not in html
    assert '<textarea class="ask-again-input"' in html
    assert 'class="k-title"' in html or "parts.page_head" in html
    assert '<h2 class="ask-turn-question" dir="auto">' in html
    css = _read("static", "css", "ask.css")
    assert "column-reverse" not in css
    assert "ask-msg--user" in css and "ask-msg--assistant" in css
    js = _read("static", "js", "ask.js")
    assert "requestSubmit" in js
    assert "event.shiftKey" in js
    assert ".value = ''" not in js and '.value = ""' not in js
