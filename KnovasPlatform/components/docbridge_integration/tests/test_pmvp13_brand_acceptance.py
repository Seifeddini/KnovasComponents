"""PMVP-13 acceptance tests, stage a: the Platform takes the look of the Knovas website (founding engineer,
2026-11-29; work order docs/platform-mvp/work-orders/PMVP-13.md).

FROZEN on 2026-11-29 on the founding engineer's word ("friere den Test selbst ein"); a builder never edits this
file. Its git blob id is in docs/platform-mvp/frozen-tests.txt. It replaces tests/test_pmvp10_brand_acceptance.py,
retired the same day, whose checks it carries on (the tokens file, the names of style.css, contrast, nothing from
outside, the styleguide's gate); two say the opposite on purpose: the sans face and the styleguide's font names.

What is pinned:

1. `static/css/knovas-tokens.css` stays the brand's own file, unchanged. The website's values stand in a second
   file, `static/css/knovas-website-tokens.css`, loaded directly after it: the website does the same (its
   site.css overrides the brand file under `.k-root`).
2. The values are the website's (knovas-website `src/styles/site.css` at `ed7a1d9`), with one difference the
   website's own product pictures make too: cards and panels are #FDFDFD on the grey page.
3. The base stylesheet keeps its own variable names and gives them those values, through var() only.
4. Text stays readable: 4.5 to 1 or better for the text colours on the three backgrounds.
5. Type: body text and headings in Inter Tight (SIL OFL; Switzer may not be handed to a customer's server, so no
   file of it is in the installation), codes in IBM Plex Mono, and no negative letter-spacing anywhere (Inter
   Tight at 0 em runs as wide as Switzer at the website's -0.04 em).
6. Nothing is loaded from outside the installation, and every font or image a stylesheet names is there.
7. No colour of its own: the stylesheets of stage a name no literal colour; the others name no more than on the
   day this file was written (their stages bring them to zero).
8. `/styleguide` shows the tokens to an administrator and to nobody else.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

P = Path(__file__).resolve().parents[1]                     # .../components/docbridge_integration
REPO = Path(__file__).resolve().parents[4]
STATIC = P / "src" / "web_interface" / "static"
CSS = STATIC / "css"
FONTS = STATIC / "fonts"
TEMPLATES = P / "src" / "web_interface" / "templates"
TOKENS = CSS / "knovas-tokens.css"
WEBSITE_TOKENS = CSS / "knovas-website-tokens.css"
STYLE = CSS / "style.css"
REFERENCE = REPO / "docs" / "platform-mvp" / "reference-screens" / "assets" / "knovas-tokens.css"

# the website's values (lower-case hex), as a brand token resolves to them
WEBSITE = {
    "--k-color-page": "e5e8ed",
    "--k-color-surface": "fdfdfd",
    "--k-color-surface-raised": "fdfdfd",
    "--k-navy": "07172d",
    "--k-blue": "3b79f2",
    "--k-blue-deep": "193284",
    "--k-color-text": "283647",
    "--k-color-text-strong": "07172d",
    "--k-color-text-muted": "475569",
    "--k-color-accent": "1a45c7",
    "--k-color-accent-hover": "193284",
    "--k-color-border": "cbd5e1",
}
# the Platform's variable -> the brand token it takes its value from
BRAND_OF = {
    "--primary-color": "--k-color-accent",
    "--primary-hover": "--k-color-accent-hover",
    "--bg-color": "--k-color-page",
    "--card-bg": "--k-color-surface",
    "--surface-sunken": "--k-color-surface-sunken",
    "--text-primary": "--k-color-text",
    "--text-muted": "--k-color-text-muted",
    "--border-color": "--k-color-border",
    "--success-color": "--k-color-success-fg",
    "--error-color": "--k-color-danger-fg",
}
TEXT = ["--text-primary", "--text-secondary", "--text-muted", "--primary-color"]
BACKGROUNDS = ["--bg-color", "--card-bg", "--surface-sunken"]
SHOWN_ON_THE_STYLEGUIDE = [
    "--k-navy", "--k-blue", "--k-color-accent", "--k-color-text", "--k-color-text-muted", "--k-color-surface-sunken",
    "--k-color-border", "--k-success", "--k-warning", "--k-danger", "--k-font-sans", "--k-font-mono",
]
# files that define colours; every other stylesheet takes its colours from them
DEFINITIONS = {"knovas-tokens.css", "knovas-website-tokens.css", "builder/tokens.css"}
# stylesheets of stage a: no literal colour at all
NO_LITERAL_COLOUR = ["style.css", "parts.css", "shell.css", "ask.css", "brain_views.css", "custom_views.css",
                     "builder/builder.css"]
# the others: no more literal colours than on 2026-11-29 (stages b to e bring each to zero)
LITERAL_COLOURS_AT_MOST = {"admin.css": 34, "experiments.css": 19, "views.css": 32, "ontology.css": 149}


# --- reading CSS -------------------------------------------------------------------------------------


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _without_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _without_at_blocks(css: str) -> str:
    """Drop @media, @supports and the like with their whole block, so only the default theme is read."""
    out, i = [], 0
    for match in re.finditer(r"@(?:media|supports|container|layer)\b[^{;]*\{", css):
        if match.start() < i:
            continue
        out.append(css[i:match.start()])
        depth, j = 1, match.end()
        while depth and j < len(css):
            depth += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        i = j
    out.append(css[i:])
    return "".join(out)


def _root_declarations(css: str) -> dict[str, str]:
    """The custom properties of the :root blocks of the default (light) theme; a later one wins."""
    declared: dict[str, str] = {}
    plain = _without_at_blocks(_without_comments(css))
    for block in re.findall(r"(?:^|[}\s,]):root\s*\{([^{}]*)\}", plain):
        for name, value in re.findall(r"(--[A-Za-z0-9_-]+)\s*:\s*([^;]+);", block):
            declared[name] = " ".join(value.split())
    return declared


def _declared() -> dict[str, str]:
    assert WEBSITE_TOKENS.is_file(), "static/css/knovas-website-tokens.css is missing"
    return {**_root_declarations(_text(TOKENS)), **_root_declarations(_text(WEBSITE_TOKENS)),
            **_root_declarations(_text(STYLE))}


def _resolve(name: str, declared: dict[str, str], seen: tuple[str, ...] = ()) -> str:
    assert name in declared, f"{name} is not declared in a :root block"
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
    assert match, f"{name} must resolve to a plain hex colour through var() only, got {value!r}"
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(d * 2 for d in digits)
    return digits.lower()


def _rgb(hex_colour: str) -> tuple[int, ...]:
    return tuple(int(hex_colour[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(hex_colour: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(v) for v in _rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    lighter, darker = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _stylesheets():
    return sorted(CSS.rglob("*.css"))


def _name(sheet: Path) -> str:
    return sheet.relative_to(CSS).as_posix()


def _literal_colours(css: str) -> list[str]:
    """Colours written out in a rule: hex, rgb()/hsl() with numbers, and the words white and black."""
    plain = re.sub(r"url\([^)]*\)", "", _without_comments(css))
    found = re.findall(r"#[0-9a-fA-F]{3,8}\b", plain)
    found += re.findall(r"\b(?:rgba?|hsla?)\(\s*[0-9.]", plain)
    found += re.findall(r":[^;{}]*(?<![-\w])(?:white|black)(?![-\w])", plain)
    return found


# --- 1: the brand's file stays, the website's values come after it -------------------------------------


def test_the_tokens_file_is_the_brands_own_unchanged():
    assert TOKENS.is_file(), "static/css/knovas-tokens.css is missing"
    assert _text(TOKENS) == _text(REFERENCE)


def test_the_websites_values_are_loaded_directly_after_the_brands():
    style = _without_comments(_text(STYLE))
    imports = re.findall(r"@import\s+(?:url\(\s*)?[\"']?(?:\./)?([A-Za-z0-9_./-]+\.css)", style)
    if "knovas-tokens.css" in imports:                      # the base stylesheet pulls them in itself
        at = imports.index("knovas-tokens.css")
        assert imports[at + 1:at + 2] == ["knovas-website-tokens.css"], (
            "style.css must import knovas-website-tokens.css directly after knovas-tokens.css")
        return
    pages = [t for t in sorted(TEMPLATES.rglob("*.html")) if "css/style.css" in _text(t)]
    assert pages, "no template loads css/style.css"
    for template in pages:
        html = _text(template)
        for sheet in ("css/knovas-tokens.css", "css/knovas-website-tokens.css"):
            assert sheet in html, f"{template.name} loads the base styles without {sheet}"
        assert (html.index("css/knovas-tokens.css") < html.index("css/knovas-website-tokens.css")
                < html.index("css/style.css")), f"{template.name} loads the three in another order"


# --- 2 and 3: the website's values, under the Platform's names ------------------------------------------


@pytest.mark.parametrize("token, colour", sorted(WEBSITE.items()))
def test_a_brand_token_has_the_websites_value(token, colour):
    assert _hex(token, _declared()) == colour


@pytest.mark.parametrize("ours, brand", sorted(BRAND_OF.items()))
def test_the_platforms_variable_has_the_brands_value(ours, brand):
    declared = _declared()
    assert ours in _root_declarations(_text(STYLE)), f"{ours} must stay declared in style.css (other stylesheets use it)"
    assert _hex(ours, declared) == _hex(brand, declared)


@pytest.mark.parametrize("triple, colour", [("--text-primary-rgb", "--text-primary"), ("--accent-rgb", "--accent")])
def test_an_rgb_triple_follows_its_colour(triple, colour):
    declared = _declared()
    numbers = tuple(int(n) for n in re.findall(r"\d+", _resolve(triple, declared)))
    assert numbers == _rgb(_hex(colour, declared))


# --- 4: readable ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", TEXT)
@pytest.mark.parametrize("background", BACKGROUNDS)
def test_text_keeps_a_contrast_of_4_5_to_1(text, background):
    declared = _declared()
    ratio = _contrast(_hex(text, declared), _hex(background, declared))
    assert ratio >= 4.5, f"{text} on {background}: {ratio:.2f} to 1"


# --- 5: type ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("font", ["--font-body", "--font-heading"])
def test_body_text_and_headings_are_set_in_inter_tight(font):
    assert _resolve(font, _declared()).lstrip("'\" ").startswith("Inter Tight")


def test_codes_stay_in_the_mono_face():
    assert _resolve("--font-mono", _declared()).lstrip("'\" ").startswith("IBM Plex Mono")


def test_inter_tight_is_in_the_installation_with_its_licence():
    faces = re.findall(r"@font-face\s*\{([^{}]*)\}", "".join(_without_comments(_text(s)) for s in _stylesheets()))
    inter = [f for f in faces if re.search(r"font-family\s*:\s*[\"']?Inter Tight", f)]
    assert inter, "no @font-face rule for Inter Tight"
    for face in inter:
        assert re.search(r"url\(\s*[\"']?[^\"')]+\.woff2", face), "Inter Tight must come from a .woff2 file of ours"
    licences = [_text(p) for p in FONTS.glob("*.txt")]
    assert any("Inter" in text and "SIL Open Font License" in text for text in licences), (
        "static/fonts/ holds no licence file for Inter Tight (its copyright line and the SIL Open Font License)")


def test_no_switzer_in_the_installation():
    """Switzer's licence (ITF FFL) forbids handing the font file to another party; the Platform runs at customers."""
    for path in (P / "src").rglob("*"):
        if not path.is_file():
            continue
        assert "switzer" not in path.name.lower(), f"{path.relative_to(P)} is a Switzer file"
        if path.suffix in {".css", ".html", ".js"}:
            assert "switzer" not in _text(path).lower(), f"{path.relative_to(P)} names Switzer"


def test_no_text_is_set_tighter_than_the_font_runs():
    for sheet in _stylesheets():
        css = _without_comments(_text(sheet))
        assert not re.search(r"letter-spacing\s*:\s*-", css), f"{_name(sheet)} sets a negative letter-spacing"
        assert not re.search(r"--[A-Za-z0-9_-]*tracking[A-Za-z0-9_-]*\s*:\s*-", css) or _name(sheet) == "knovas-tokens.css", (
            f"{_name(sheet)} declares a negative tracking")


# --- 6: nothing from outside ---------------------------------------------------------------------------


def test_no_stylesheet_loads_anything_from_outside_the_installation():
    for sheet in _stylesheets():
        css = _without_comments(_text(sheet))
        assert not re.search(r"url\(\s*[\"']?(?:https?:)?//", css), sheet.name
        assert not re.search(r"@import\s+(?:url\(\s*)?[\"']?(?:https?:)?//", css), sheet.name


def test_every_file_a_stylesheet_names_is_there():
    for sheet in _stylesheets():
        css = _without_comments(_text(sheet))
        for target in re.findall(r"url\(\s*[\"']?([^\"')]+)[\"']?\s*\)", css):
            if target.startswith(("data:", "#")):
                continue
            path = target.split("?")[0].split("#")[0]
            found = (STATIC / path.lstrip("/").removeprefix("static/")) if path.startswith("/") \
                else (sheet.parent / path)
            assert found.resolve().is_file(), f"{sheet.name} names {target}, which is not in static/"


# --- 7: no colour of its own ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", NO_LITERAL_COLOUR)
def test_a_stylesheet_of_stage_a_names_no_colour_of_its_own(name):
    found = _literal_colours(_text(CSS / name))
    assert not found, f"{name} writes out {len(found)} colours, the first: {found[:5]}"


@pytest.mark.parametrize("name, most", sorted(LITERAL_COLOURS_AT_MOST.items()))
def test_a_later_stages_stylesheet_gains_no_colour(name, most):
    found = _literal_colours(_text(CSS / name))
    assert len(found) <= most, f"{name} writes out {len(found)} colours, {most} on 2026-11-29"


def test_every_stylesheet_is_accounted_for():
    known = DEFINITIONS | set(NO_LITERAL_COLOUR) | set(LITERAL_COLOURS_AT_MOST)
    assert {_name(s) for s in _stylesheets()} <= known, "a new stylesheet must name no colour of its own: list it"


# --- 8: the styleguide page ---------------------------------------------------------------------------


def test_a_signed_out_visitor_is_sent_to_sign_in(anon_client):
    response = anon_client.get("/styleguide")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_a_member_is_refused(member_client):
    assert member_client.get("/styleguide").status_code == 403


def test_an_administrator_sees_the_tokens_by_name(admin_client):
    response = admin_client.get("/styleguide")
    assert response.status_code == 200
    page = response.data.decode("utf-8")
    assert "Styleguide" in page
    for name in SHOWN_ON_THE_STYLEGUIDE:
        assert name in page, f"{name} is not shown"
    assert "Inter Tight" in page and "IBM Plex Mono" in page
    loaded = re.findall(r"<(?:link|script|img|iframe|source|embed|object|video|audio)[^>]*>", page, flags=re.I)
    for tag in loaded:                                      # a plain link to another site (<a href>) loads nothing
        assert not re.search(r"(?:src|href|data)=[\"'](?:https?:)?//", tag, flags=re.I), (
            "the page loads something from outside the installation")
