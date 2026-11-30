"""PMVP-13 acceptance tests: light, dark and system for the Platform (founding engineer, 2026-11-30: "Bitte auch
light und dark mode / system switcher aktivieren für die ganze Plattform"; work order
docs/platform-mvp/work-orders/PMVP-13.md).

FROZEN on 2026-11-30 on the founding engineer's word to freeze PMVP-13's tests himself; a builder never edits this
file. Its git blob id is in docs/platform-mvp/frozen-tests.txt.

What is pinned:

1. The dark values are the Builder's (`static/css/builder/tokens.css`), read from that file, for the system's dark
   setting and for a chosen «Dunkel» alike, so Platform and Builder look alike in both themes.
2. Text stays readable in dark too: 4.5 to 1 or better for the text colours on the three backgrounds.
3. One choice for Platform and Builder: the same stored key as the Builder's, set on the page before the first
   paint, on every page that loads the base styles.
4. The menu offers the choice: System, Hell, Dunkel.
5. The stylesheets of stage a name no token that keeps its light value in dark (the brand's grey, navy, ink and
   blue scales and plain white).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

P = Path(__file__).resolve().parents[1]                     # .../components/docbridge_integration
CSS = P / "src" / "web_interface" / "static" / "css"
TEMPLATES = P / "src" / "web_interface" / "templates"
TOKENS = CSS / "knovas-tokens.css"
PLATFORM_TOKENS = CSS / "knovas-platform-tokens.css"
STYLE = CSS / "style.css"
BUILDER_TOKENS = CSS / "builder" / "tokens.css"
BUILDER_BASE = TEMPLATES / "builder" / "_base.html"

# the brand token -> the Builder's token whose value it takes, in both themes
BUILDER_OF = {
    "--k-color-page": "--color-bg",
    "--k-color-surface": "--color-surface",
    "--k-color-surface-raised": "--color-surface",
    "--k-color-surface-sunken": "--color-surface-sunken",
    "--k-color-surface-hover": "--color-surface-hover",
    "--k-color-border": "--color-border",
    "--k-color-border-strong": "--color-border-strong",
    "--k-color-text": "--color-text",
    "--k-color-text-strong": "--color-text",
    "--k-color-text-muted": "--color-text-muted",
    "--k-color-accent": "--color-accent",
    "--k-color-accent-hover": "--color-accent-hover",
    "--k-color-accent-soft": "--color-accent-soft",
    "--k-color-success-fg": "--color-good",
    "--k-color-warning-fg": "--color-warning",
    "--k-color-danger-fg": "--color-critical",
}
TEXT = ["--text-primary", "--text-secondary", "--text-muted", "--primary-color"]
BACKGROUNDS = ["--bg-color", "--card-bg", "--surface-sunken"]
STAGE_A = ["style.css", "parts.css", "shell.css", "ask.css", "brain_views.css", "custom_views.css"]
FIXED = r"--k-(?:gray-\d+|navy|ink-[a-z0-9-]+|white|blue(?:-[a-z]+)?|cyan|sky)"


# --- reading CSS -------------------------------------------------------------------------------------


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _without_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _blocks(css: str) -> list[tuple[str, str, str]]:
    """(the @media prelude or "", the selector, the body) of every rule that declares custom properties."""
    css = _without_comments(css)
    found, i = [], 0
    for match in re.finditer(r"@media\b([^{]*)\{", css):
        if match.start() < i:
            continue
        depth, j = 1, match.end()
        while depth and j < len(css):
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css[match.end():j - 1]):
            found.append((" ".join(match.group(1).split()), " ".join(sel.split()), body))
        i = j
    rest = css[:0]
    pos = 0
    for match in re.finditer(r"@media\b[^{]*\{", css):
        if match.start() < pos:
            continue
        rest += css[pos:match.start()]
        depth, j = 1, match.end()
        while depth and j < len(css):
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        pos = j
    rest += css[pos:]
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", rest):
        found.append(("", " ".join(sel.split()), body))
    return found


def _decls(body: str) -> dict[str, str]:
    return {name: " ".join(value.split()) for name, value in re.findall(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);", body)}


def _light(css: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for media, sel, body in _blocks(css):
        if not media and re.fullmatch(r":root(?:\s*,\s*\[data-theme=[\"']light[\"']\])?", sel):
            out.update(_decls(body))
    return out


def _forced_dark(css: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for media, sel, body in _blocks(css):
        if not media and re.fullmatch(r"\[data-theme=[\"']dark[\"']\]", sel):
            out.update(_decls(body))
    return out


def _system_dark(css: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for media, sel, body in _blocks(css):
        if "prefers-color-scheme: dark" in media.replace("  ", " ") and re.fullmatch(
                r":root:not\(\[data-theme=[\"']light[\"']\]\)", sel):
            out.update(_decls(body))
    return out


def _resolve(name: str, declared: dict[str, str], seen: tuple[str, ...] = ()) -> str:
    assert name in declared, f"{name} is not declared"
    assert name not in seen, f"{name} refers to itself"
    value = declared[name]
    reference = re.fullmatch(r"var\(\s*(--[A-Za-z0-9_-]+)\s*(?:,\s*(.+?)\s*)?\)", value)
    if not reference:
        return value
    if reference.group(1) in declared:
        return _resolve(reference.group(1), declared, seen + (name,))
    assert reference.group(2), f"{name} points to {reference.group(1)}, which is not declared"
    return reference.group(2)


def _hex(name: str, declared: dict[str, str]) -> str:
    value = _resolve(name, declared)
    match = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", value)
    assert match, f"{name} must resolve to a plain hex colour, got {value!r}"
    digits = match.group(1)
    return ("".join(d * 2 for d in digits) if len(digits) == 3 else digits).lower()


def _luminance(colour: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(int(colour[i:i + 2], 16)) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    lighter, darker = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _platform_dark(which) -> dict[str, str]:
    """Every token as a dark page sees it: the light values, then the dark ones of the brand and the Platform."""
    declared = {**_light(_text(TOKENS)), **_light(_text(PLATFORM_TOKENS)), **_light(_text(STYLE))}
    declared.update(which(_text(PLATFORM_TOKENS)))
    return declared


def _builder_dark(which) -> dict[str, str]:
    return {**_light(_text(BUILDER_TOKENS)), **which(_text(BUILDER_TOKENS))}


THEMES = {"chosen": _forced_dark, "system": _system_dark}


# --- 1: the Builder's dark values ----------------------------------------------------------------------


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("token, builder", sorted(BUILDER_OF.items()))
def test_in_dark_a_brand_token_has_the_builders_value(theme, token, builder):
    which = THEMES[theme]
    assert which(_text(PLATFORM_TOKENS)), f"knovas-platform-tokens.css has no {theme} dark block"
    assert _hex(token, _platform_dark(which)) == _hex(builder, _builder_dark(which))


# --- 2: readable in dark -------------------------------------------------------------------------------


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("text", TEXT)
@pytest.mark.parametrize("background", BACKGROUNDS)
def test_in_dark_text_keeps_a_contrast_of_4_5_to_1(theme, text, background):
    declared = _platform_dark(THEMES[theme])
    ratio = _contrast(_hex(text, declared), _hex(background, declared))
    assert ratio >= 4.5, f"{text} on {background}: {ratio:.2f} to 1"


# --- 3: one choice, set before the first paint ----------------------------------------------------------


def _stored_key() -> str:
    match = re.search(r"localStorage\.getItem\(\s*['\"]([^'\"]+)['\"]\s*\)", _text(BUILDER_BASE))
    assert match, "the Builder's page reads no stored theme"
    return match.group(1)


def _expanded(template: Path) -> str:
    """The template with its includes written out, one level deep (enough for a head)."""
    html = _text(template)
    for name in re.findall(r"{%-?\s*include\s+['\"]([^'\"]+)['\"]", html):
        html = html.replace(name, name + "\n" + _text(TEMPLATES / name), 1)
    return html


def test_every_page_with_the_base_styles_sets_the_stored_theme_before_its_styles():
    key = _stored_key()
    pages = [t for t in sorted(TEMPLATES.rglob("*.html")) if "css/style.css" in _text(t)]
    assert pages, "no template loads css/style.css"
    for template in pages:
        html = _expanded(template)
        assert key in html, f"{template.name} does not read the stored theme ({key})"
        assert html.index(key) < html.index("css/style.css"), f"{template.name} sets the theme after its styles"
        assert "data-theme" in html[:html.index("css/style.css")], f"{template.name} sets no data-theme"


# --- 4: the menu offers the choice ----------------------------------------------------------------------


def test_the_menu_offers_system_light_and_dark(member_client):
    html = member_client.get("/").data.decode("utf-8")
    sidebar = re.search(r'<aside class="app-sidebar".*?</aside>', html, flags=re.S)
    assert sidebar, "the page has no navigation"
    group = re.search(r'role="radiogroup"[^>]*aria-label="Darstellung".*?</div>', sidebar.group(0), flags=re.S)
    assert group, "the menu has no choice of «Darstellung»"
    values = re.findall(r'<input[^>]*type="radio"[^>]*value="(system|light|dark)"', group.group(0))
    assert sorted(values) == ["dark", "light", "system"], values
    words = re.sub(r"<[^>]+>", " ", group.group(0))
    for word in ("System", "Hell", "Dunkel"):
        assert word in words, f"no «{word}»"


# --- 5: nothing stays light ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", STAGE_A)
def test_a_stylesheet_of_stage_a_names_no_token_that_stays_light(name):
    css = _without_comments(_text(CSS / name))
    found = re.findall(r"var\(\s*(" + FIXED + r")\s*\)", css)
    assert not found, f"{name} uses {sorted(set(found))}, which keep their light value in dark"
