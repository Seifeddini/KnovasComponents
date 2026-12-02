"""Markdown to HTML for agent documents, safe by construction (plan 2026-12-02-agent-documents, I-8).

The text comes from agents and people, so it is untrusted. The rule of static/js/markdown.js holds here too:
**every piece of text is escaped first, and only then formatted.** No raw HTML passes; a link keeps its target only
for ``http:``, ``https:`` and ``mailto:`` and opens in a new tab without the opener; an image is shown as its text
(no request leaves the page). The page's preview and the document view both use this one function, so the two
cannot differ.

Supported: headings (``#`` to ``######``), paragraphs, ``**bold**``, ``*italic*``/``_italic_``, ``~~struck~~``,
``inline code``, fenced code blocks, block quotes, lists (``-``, ``*``, ``+``, ``1.``; nested by indentation),
tables (a header row, a ``|---|`` row, body rows; ``:---:`` aligns), horizontal rules.
"""
from __future__ import annotations

import html
import re
from typing import List, Optional, Tuple

_ALLOWED_LINK = re.compile(r"^(https?:|mailto:)", re.IGNORECASE)
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_LIST = re.compile(r"^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$")
_QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")

_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(([^()\s]+)\)")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^()\s]+)\)")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_ITALIC_STAR = re.compile(r"(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])")
_ITALIC_UNDER = re.compile(r"(?<![_\w])_(?=\S)(.+?)(?<=\S)_(?![_\w])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")


def _inline(raw: str) -> str:
    """One line or paragraph of text: escaped, then formatted."""
    text = html.escape(raw, quote=True)
    spans: List[str] = []

    def keep(match: "re.Match[str]") -> str:
        spans.append(f"<code>{match.group(1)}</code>")
        return f"\x00{len(spans) - 1}\x00"

    text = _CODE_SPAN.sub(keep, text)
    text = _IMAGE.sub(lambda m: m.group(1), text)

    def link(match: "re.Match[str]") -> str:
        label, href = match.group(1), match.group(2)
        if not _ALLOWED_LINK.match(html.unescape(href)):
            return label
        return f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>'

    text = _LINK.sub(link, text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    text = _ITALIC_STAR.sub(r"<em>\1</em>", text)
    text = _ITALIC_UNDER.sub(r"<em>\1</em>", text)
    text = _STRIKE.sub(r"<del>\1</del>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], text)


def _cells(line: str) -> List[str]:
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", row)]


def _alignments(separator: str) -> List[Optional[str]]:
    out: List[Optional[str]] = []
    for cell in _cells(separator):
        left, right = cell.startswith(":"), cell.endswith(":")
        out.append("center" if left and right else "right" if right else "left" if left else None)
    return out


def _table(header: str, separator: str, rows: List[str]) -> str:
    aligns = _alignments(separator)
    width = len(_cells(header))

    def cell(tag: str, text: str, index: int) -> str:
        align = aligns[index] if index < len(aligns) else None
        style = f' style="text-align:{align}"' if align else ""
        return f"<{tag}{style}>{_inline(text.replace(chr(92) + '|', '|'))}</{tag}>"

    head = "".join(cell("th", c, i) for i, c in enumerate(_cells(header)))
    body = []
    for line in rows:
        values = (_cells(line) + [""] * width)[:width]
        body.append("<tr>" + "".join(cell("td", c, i) for i, c in enumerate(values)) + "</tr>")
    tbody = f"<tbody>{''.join(body)}</tbody>" if body else ""
    return f'<div class="adoc-table"><table><thead><tr>{head}</tr></thead>{tbody}</table></div>'


def _list(lines: List[str]) -> str:
    """Lines that each start an item (or continue one); nesting follows the indentation."""
    out: List[str] = []
    stack: List[Tuple[int, str]] = []  # (indent, tag)
    for line in lines:
        match = _LIST.match(line)
        if match is None:  # continuation of the previous item
            if out and out[-1].endswith("</li>"):
                out[-1] = out[-1][:-5] + " " + _inline(line.strip()) + "</li>"
            continue
        indent, marker, body = len(match.group(1).replace("\t", "    ")), match.group(2), match.group(3)
        tag = "ol" if marker[0].isdigit() else "ul"
        while stack and indent < stack[-1][0]:
            out.append(f"</{stack.pop()[1]}></li>")
        if stack and indent == stack[-1][0] and tag != stack[-1][1]:
            out.append(f"</{stack.pop()[1]}>")
        if not stack or indent > stack[-1][0]:
            if stack and out and out[-1].endswith("</li>"):
                out[-1] = out[-1][:-5]  # the nested list goes inside the previous item
            elif stack:
                out.append("<li>")
            out.append(f"<{tag}>")
            stack.append((indent, tag))
        out.append(f"<li>{_inline(body)}</li>")
    while stack:
        closing = stack.pop()[1]
        out.append(f"</{closing}>" + ("</li>" if stack else ""))
    return "".join(out)


def render(markdown: Optional[str]) -> str:
    """The HTML of ``markdown``. Every character of the input reaches the output escaped or as formatting."""
    lines = str(markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: List[str] = []
    paragraph: List[str] = []
    i = 0

    def flush() -> None:
        if paragraph:
            out.append("<p>" + "<br>".join(_inline(p) for p in _paragraph_lines(paragraph)) + "</p>")
            paragraph.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark, body = fence.group(1), []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(mark):
                body.append(lines[i])
                i += 1
            i += 1  # the closing fence (or the end)
            out.append("<pre><code>" + html.escape("\n".join(body), quote=True) + "</code></pre>")
            continue
        if not stripped:
            flush()
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            i += 1
            continue
        if _RULE.match(line):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if "|" in line and i + 1 < len(lines) and _TABLE_SEP.match(lines[i + 1]) and "-" in lines[i + 1]:
            flush()
            header, separator = line, lines[i + 1]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append(lines[i])
                i += 1
            out.append(_table(header, separator, rows))
            continue
        if _QUOTE.match(line):
            flush()
            quoted = []
            while i < len(lines) and _QUOTE.match(lines[i]):
                quoted.append(_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append("<blockquote>" + render("\n".join(quoted)) + "</blockquote>")
            continue
        if _LIST.match(line) and not paragraph:
            items = []
            while i < len(lines) and lines[i].strip() and (_LIST.match(lines[i]) or lines[i].startswith((" ", "\t"))):
                items.append(lines[i])
                i += 1
            out.append(_list(items))
            continue
        paragraph.append(line)
        i += 1
    flush()
    return "\n".join(out)


def _paragraph_lines(lines: List[str]) -> List[str]:
    """Lines of one paragraph: joined with a space, except after a hard break (two spaces or a backslash)."""
    joined: List[str] = []
    current = ""
    for line in lines:
        hard = line.endswith("  ") or line.endswith("\\")
        text = line.rstrip().rstrip("\\").strip()
        current = f"{current} {text}".strip() if current else text
        if hard:
            joined.append(current)
            current = ""
    if current:
        joined.append(current)
    return joined
