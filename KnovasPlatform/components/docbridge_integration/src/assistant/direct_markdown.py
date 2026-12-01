"""The safe Markdown of a direct answer (<<Direkt>>, PMVP-28, O-4).

``render_direct(text) -> Markup`` is the one place that turns a direct answer's text into HTML, and its result is the
only HTML of an answer the page marks safe (``web_interface.assistant_routes`` hands it to ``ask.html`` as a
``Markup``; the template has no ``|safe``). It is computed when the page is drawn, from the stored text, so what is
stored stays the model's text.

``markdown-it-py`` (pinned in ``requirements.txt``) in its CommonMark preset, configured once:

- ``html`` off: raw HTML in the answer is not parsed as HTML, it is escaped and shown as text (``<script>`` comes out
  as ``&lt;script&gt;``). The renderer's ``html_block`` and ``html_inline`` rules escape too, should a token of them
  ever appear.
- ``breaks`` on: a single line break inside a paragraph is a ``<br>``.
- ``linkify`` off, and the rules ``link_open`` / ``link_close`` draw nothing: a link (inline, reference or autolink)
  shows its text only, never an ``<a>`` or an ``href``. ``image`` draws its alt text, escaped, never an ``<img>`` or a
  ``src``.
- Headings are moved two levels down (``#`` is ``h3``, at most ``h6``): the page's ``h1`` is the question.

Rendered: paragraphs and line breaks, bold, italic, headings, bullet and numbered lists, inline code and code blocks,
block quotes. Everything else the preset does not know (tables, strikethrough) stays as its characters.

This module never raises for a text: anything that is not a string renders as nothing. ASCII-only.
"""

from __future__ import annotations

from typing import Any, Optional

from markupsafe import Markup

_RENDERER: Optional[Any] = None


def _escape(text: str) -> str:
    from markdown_it.common.utils import escapeHtml

    return escapeHtml(text)


def _nothing(self: Any, tokens: Any, idx: int, options: Any, env: Any) -> str:
    return ""


def _alt_text(self: Any, tokens: Any, idx: int, options: Any, env: Any) -> str:
    token = tokens[idx]
    return _escape(self.renderInlineAsText(token.children or [], options, env))


def _escaped(self: Any, tokens: Any, idx: int, options: Any, env: Any) -> str:
    return _escape(tokens[idx].content)


def renderer() -> Any:
    """The configured ``MarkdownIt`` (built once)."""
    global _RENDERER
    if _RENDERER is None:
        from markdown_it import MarkdownIt

        md = MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False})
        md.add_render_rule("link_open", _nothing)
        md.add_render_rule("link_close", _nothing)
        md.add_render_rule("image", _alt_text)
        md.add_render_rule("html_block", _escaped)
        md.add_render_rule("html_inline", _escaped)
        _RENDERER = md
    return _RENDERER


#: Headings in an answer start at this level (the page's h1 is the question, a later question an h2).
HEADING_SHIFT = 2


def render_direct(text: Any) -> Markup:
    """A direct answer's text as safe HTML (see the module's description); ``Markup("")`` for anything else."""
    if not isinstance(text, str) or not text.strip():
        return Markup("")
    md = renderer()
    env: dict = {}
    tokens = md.parse(text.replace("\x00", ""), env)
    for token in tokens:
        if token.type in ("heading_open", "heading_close") and token.tag[:1] == "h" and token.tag[1:].isdigit():
            token.tag = "h%d" % min(6, int(token.tag[1:]) + HEADING_SHIFT)
    return Markup(md.renderer.render(tokens, md.options, env))


__all__ = ("HEADING_SHIFT", "render_direct", "renderer")
