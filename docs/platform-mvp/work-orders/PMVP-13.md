# Work order PMVP-13: the Platform takes the look of the Knovas website

| | |
|---|---|
| Item | PMVP-13 (new, named by the founding engineer on 2026-11-29; no Jira key yet) |
| Bet | `BET-2026-11-platform-mvp` |
| Class | routine (styles, fonts and one styleguide page; no route, no data, no access rule changes) |
| Branch / worktree | `feat/pmvp-13-26` from `feat/platform-mvp`, worktree `.worktrees/pmvp-13`. The branch also takes PMVP-26 (the provider «Knovas LLM», built on `feat/pmvp-26`): the founding engineer wants both in one change |
| Acceptance tests | `P/tests/test_pmvp13_brand_acceptance.py`, frozen 2026-11-29 (blob id in `docs/platform-mvp/frozen-tests.txt`); it replaces `test_pmvp10_brand_acceptance.py`, retired the same day. `P` = `KnovasPlatform/components/docbridge_integration` |
| Card | `docs/components/L2-platform-shell.card.yaml` (cards first, DEC-0068) |

**State: stage a built on 2026-11-29 against the website's look and then redirected the same evening to the Builder's parts ("Changes to this order" below); to be rebuilt. Not verified.** The founding engineer told the coordinator session to freeze
the test itself and build stage a ("friere den Test selbst ein und bau Stufe a"); the same session wrote the test
and built against it, so a fresh session has to verify. Stages b to e are not built.

## Goal

Every page and every component of the Platform looks like the Knovas website: its colours, its type, its shapes,
and the parts the website itself draws when it shows the product. Not only the search: the Workspace, the chats,
the Brain views, Verwaltung, the Builder, Experimente, the views and Cortex.

## Decisions (founding engineer, 2026-11-29)

1. **The website's look, one to one, on all interfaces and components.** Grey page, near-white cards, buttons as
   pills.
2. **Inter Tight instead of Switzer.** The website is set in Switzer. Its licence (ITF Free Font License) allows
   Knovas to host the font on its own servers and forbids handing the file to another party; the Platform is set
   up by Knovas and runs at the customer. Inter Tight is under the SIL Open Font License, which allows shipping it
   with our software. Of four free faces compared against Switzer it was the closest.
3. **Letter-spacing 0.** Inter Tight at 0 em runs as wide as Switzer at the website's −0.04 em (measured on the
   website's headline, 841 against 840 pixels). The website's negative values are not taken over.
4. **The website's pictures of the product are the contract.** `ProductView` (sources, question, answer, case)
   shows how the product's parts look. For dense pages the website's own admin console is the model.
5. **This item replaces PMVP-10's brand test** (it pins IBM Plex Sans). A person retires it; see "Before the build".

## The visual contract

Source: the repository `knovas-website` at `ed7a1d9`: `src/styles/site.css` (the overrides under `.k-root`, lines
15 to 140, and the parts), `src/styles/admin.css`, `src/styles/docs.css`, `src/components/ProductView.astro`.

**Values**

| Token | Brand file today | Website |
|---|---|---|
| `--k-color-page` | `#FFFFFF` | `#E5E8ED` |
| `--k-color-surface`, `-raised` | `#FFFFFF` | `#FDFDFD` (see "Where the Platform differs") |
| `--k-navy`, `--k-color-text-strong` | `#0A1628` | `#07172D` |
| `--k-color-text` | `#1E293B` | `#283647` |
| `--k-color-text-muted` | `#64748B` | `#475569` |
| `--k-color-accent` / `-hover` | `#2C4AC2` / `#1B3BB0` | `#1A45C7` / `#193284` |
| `--k-color-accent-soft` / `-ring` | 10 % / 35 % of `#2C4AC2` | 10 % of `#1A45C7` / 55 % of `#3B79F2` |
| `--k-blue`, `--k-blue-bright` | `#2C4AC2`, `#4D7CFE` | `#3B79F2` |
| `--k-blue-deep` | `#1E1B4B` | `#193284` |
| `--k-color-border` | `#E2E8F0` | `#CBD5E1` |
| dark surfaces (`--k-ink-900`, `--k-ink-700`) | `#060B14`, `#0E1B2E` | `#141F4F`; text `#D1D6DF`, muted `#6E88DC`, lines 22 % of `#D1D6DF` |
| `--k-font-sans` | IBM Plex Sans | Switzer on the website, **Inter Tight** here |
| `--k-font-mono` | IBM Plex Mono | unchanged |
| `--k-tracking-label` | `0.1em` | `0.01em` |
| `--k-leading-normal` | `1.6` | `1.5` |

**Rules that make the look**

- Headings in regular weight (400), large, with a tight line height; semibold only for small labels and a
  document's title.
- Every button and every tab is a pill. Primary: filled, white text. Secondary: an outline. No shadow, no lift.
  On dense pages (the website's console): 8px 18px, weight 500, outline `#64748B`.
- Two blues with fixed jobs: `#1A45C7` for links, accent text and the focus ring; `#3B79F2` for icons, the bar of
  the current entry and focus lines. `#3B79F2` is never text: 3.3 to 1 on the page.
- IBM Plex Mono in capitals (400, 0.01em, 12px) for every label and every piece of metadata: counts, file and
  page locations, dates, table heads, step numbers. Never for headings, body text, buttons or links.
- Cards: `#FDFDFD`, 16px radius, no border, at most the small shadow. Boxes inside a card: 1px `#CBD5E1`, 8px
  radius. Dividers 1px `#CBD5E1`.
- Fields: on dense pages `#FDFDFD` fill, 1px `#64748B`, 8px radius; the search field 1.5px `#1A45C7` with a 3px
  soft ring.
- A found passage: semibold `#1A45C7` on 18 % of `#6E88DC`, 4px radius.
- Tables (the website's console): container `#FDFDFD` with 16px radius, heads in mono capitals without a fill,
  1px `#CBD5E1` under each row, row hover `#F3F5F7`.
- A selected entry of a segmented control: navy fill, light text.
- Code always on the dark surface `#141F4F`.
- Icons: Lucide, stroke 1.75, in `#3B79F2` or muted, without a tinted tile behind them.
- States: success `#15803D`, warning `#B45309`, danger `#B91C1C`, each with its light fill; a status dot is green.

**Where the Platform differs from the website (draft, for the founding engineer to confirm)**

1. `--k-color-surface` is `#FDFDFD`. The website sets the surface to the page colour and gives its cards a colour
   of their own; the Platform's parts read `--k-color-surface` for cards, so the token takes the card's colour.
2. One action blue: the primary button is `#1A45C7` (hover `#193284`), as in the website's product pictures. The
   website's marketing buttons use `#2C4AC2`.
3. Left out: what only a marketing page has (hero, logo band, scroll effects, photo backdrops, the frosted rim
   around a window that lies on a photo, the root font size that grows on very large screens).

## Stages

The inventory of 2026-11-29 (48 full pages: 26 of the main app, 22 of the Builder; 13 stylesheets):

| Stage | What | Why it is a stage of its own |
|---|---|---|
| a | The website's values, Inter Tight, letter-spacing 0, the shared parts; the pages that follow the tokens: navigation, page parts, search, Fragen and chats, Brain views, Eigene Ansichten, settings, sync, sign-in, styleguide | `parts.css`, `shell.css`, `ask.css`, `brain_views.css` read tokens only; `style.css` writes out 23 colours (toasts, error badge, sign-in error) and two RGB triples |
| b | Verwaltung (10 pages) | `admin.css` lines 530 to 1520 ("Verwaltung 2.0") override the token rules with their own colours (34), radii of 5 to 9px and their own table, field and button; its sidebar colours are dead code |
| c | Builder (22 pages) | Its own token file `builder/tokens.css` (87 colours, radii 4/8px, a live dark mode), which does not read `--k-*`; `builder.css` itself is clean, so the token file carries the change |
| d | Experimente and the views | `experiments.css` (19 colours, chart series, three RGB triples), `views.css` (32), and the type palette copied into `views_core.js`, `views_graph.js`, `views_spine.js`, `ask_graph.js` |
| e | Cortex | `ontology.css` replaces nine of the Platform's names with its own colours and fonts (Inter, SF Mono) and writes out 149 colours, 42 radii and 16 shadows; `point_cloud_mockup.js` draws with 60 colours of its own |

Each stage has its own acceptance test, written and frozen before its build. The draft test of stage a already
holds the later stylesheets to today's count of written-out colours, so none grows while it waits.

Seven definitions of a button, eight of a field, six of tabs and about ten of a chip exist across the stylesheets.
A stage brings its own onto the shared rules; it does not merge the others'.

## Stage a: what to build (the draft test pins the outcome)

1. **The website's values.** New file `P/src/web_interface/static/css/knovas-website-tokens.css`: a `:root` block
   that sets the brand tokens of the table above. `knovas-tokens.css` stays the brand's file, byte for byte.
   `style.css` imports the new file directly after it.
2. **The Platform's names follow.** `style.css`, the `:root` block: every name stays and takes its value through
   `var(--k-…)`; the two RGB triples follow their colours. Text keeps 4.5 to 1 on the three backgrounds.
3. **Type.** Inter Tight as one variable `.woff2` (weights 100 to 900) and its italic, taken from the font's
   official release, with its licence text (copyright line and SIL OFL) under `static/fonts/`. `--k-font-sans`
   names it. The IBM Plex Sans files and their `@font-face` rules go; IBM Plex Mono stays. No file of Switzer.
4. **Letter-spacing.** No negative value in any stylesheet (today: `style.css` 1, `admin.css` 3,
   `experiments.css` 1, `builder.css` 1). The mono labels keep 0.01em.
5. **No colour of its own** in `style.css`, `parts.css`, `shell.css`, `ask.css`, `brain_views.css`,
   `custom_views.css`: the toasts, the error badge and the sign-in error take the state tokens; the literal mono
   stack becomes `var(--font-mono)`.
6. **The shared parts take the contract's rules**: headings 400; buttons and tabs as pills; the search field and
   its button as in `ProductView`'s question view; a result as in its answer view (mono location line, title, the
   found passage marked); cards 16px; mono capitals for meta lines; links and the focus ring in `#1A45C7`.
7. **The styleguide** shows Inter Tight and IBM Plex Mono and the new values, read from the token files.
8. **Card and management pages**: `L2-platform-shell.card.yaml` (the new file in `source_paths`), its rendered
   page, `management/workspace-and-navigation.md`, `management/README.md`.

## Rules

1. Pages keep working. No template's structure, no script and no route changes in stage a, except the line that
   loads the new file if it is not imported.
2. Evidence: screenshots before and after at 1440 and 390 pixels of sign-in, search with results, Fragen with an
   answer, a dossier, one Verwaltung page, settings and `/styleguide`, beside the website's `ProductView`, saved
   outside the repository. `docs/platform-mvp/tools/show_platform.py` runs the app with invented data.
3. What a later stage owns is listed, not fixed: where a page of stage b to e now clashes, write file and line
   in the notes.
4. No new dependency. Nothing is loaded from outside the installation. No customer text in a log line.
5. The builder's own tests that name IBM Plex Sans or the old values (`test_shell_tokens.py`,
   `test_shell_styleguide.py`, `test_shell_nav_styles.py`, `test_shell_parts_css.py`,
   `test_assistant_page_static.py`) change with the build; they are not frozen.

## Files you must not change

The frozen test files; `P/tests/conftest.py`; `docs/platform-mvp/reference-screens/**`;
`static/css/knovas-tokens.css`; in stage a the stylesheets of stages b to e, beyond removing a negative
letter-spacing; scripts under `static/js/`; `requirements.txt`; migrations; anything under `P/src/identity/`.

## Before the build

Done 2026-11-29 by the coordinator session on the founding engineer's word: the test is frozen (its line in
`frozen-tests.txt`), `P/tests/test_pmvp10_brand_acceptance.py` is deleted and its line taken out. What it pinned
lives on in the new test, except two checks that now say the opposite on purpose: the sans face (IBM Plex Sans
there, Inter Tight here) and the font names on the styleguide.

## Done when (stage a)

1. `cd P && python -m pytest tests/test_pmvp13_brand_acceptance.py -q -p no:cacheprovider` is green and not
   skipped (three tests need the test database, `PLATFORM_DB_REQUIRED=true`); every line of the check in
   `frozen-tests.txt` says OK.
2. The builder's own tests green; the whole Platform suite with the same failing ids as `feat/platform-mvp`, or
   each new one explained.
3. The card checks (`card check`, `card render`, `map-check --scope touched`).
4. Commits `PMVP-13: …` on `feat/pmvp-13-26`. A fresh session verifies; nobody marks their own work verified.

## Open, for the founding engineer

1. **Stages b to e and the pilot of 15 December.** Stage e (Cortex) is close to a rewrite of its stylesheet and
   of the canvas drawing. Cortex, Experimente and Eigene Ansichten have no navigation entry in the MVP (PMVP-11).
   Before or after the pilot?
2. **The Builder's dark mode.** It is live there and nowhere else. Keep it, with the website's dark surface
   `#141F4F`?
3. **Verwaltung's head.** The website's console has a solid dark bar (`#141F4F`) across the top; the Platform has
   a sidebar on every page. Keep the sidebar (the draft's assumption) or take the bar?
4. **Error pages.** 403, 404 and 500 are the web framework's unstyled pages. Not in this order.

## Changes to this order (founding engineer, 2026-11-29 evening, after seeing stage a)

**Stage a as built takes the wrong model.** The founding engineer: "das Styling der Elemente genau wie beim Knovas
Builder, nur halt die angepasste Font", and on the question which reading he means: «Builder-Elemente überall».

1. **The model is the Builder's light theme, not the website.** Every page and component of the Platform takes the
   Builder's parts (`static/css/builder/tokens.css` and `builder.css`): page `#F5F7FB`; cards and panels white, 1px
   `#D6DCE8`, radius 8px (`.b-card`); buttons and fields 32px high, radius 4px (`.b-button--primary` `#1A45C7`,
   hover `#193284`; `--secondary` white with 1px `#A6B0C4`; `--quiet`; `--danger` `#B42318`); fields 1px
   `#A6B0C4` (`.b-input`); tags as pills, 20px, sunken fill (`.b-tag`); tabs underlined, the chosen one in the
   accent (`.b-tab`); the segmented control with a white raised chip (`.b-segmented`); tables with a sunken head
   (`.b-table`); callouts with a 2px accent bar on `#E4EAFA` (`.b-callout`); headings semibold (`.b-h1` 24px,
   `.b-h2` 20px, `.b-h3` 16px); text 14px; text `#1F2A3A`, muted `#536175`; states good `#1A6B4A`, warning
   `#8A5A00`, critical `#B42318`, each with its soft fill; focus `#3B79F2`.
2. **The font stays Inter Tight at 0 letter-spacing**, in the Builder too (its `tokens.css` names IBM Plex Sans
   today). IBM Plex Mono stays for codes.
3. **The website's look of stage a goes**: the grey `#E5E8ED`, pills for buttons, borderless 16px cards, mono
   capitals for labels, headings at 400, the navy segmented chip. Kept: Inter Tight and its files, letter-spacing 0,
   `style.css` without colours of its own, the token layer as a mechanism (its values become the Builder's).
4. **The sign-in page** gets a gradient as on the website, laid out after the founding engineer's reference (a
   sign-up page of another product, shown in the session): a split screen; on the left a large panel with rounded
   corners filled by a soft vertical gradient (light at the top, deep below, a fine grain), the logo and a short
   title with one line under it, centred in its lower half; on the right, on the page's colour, the title, one
   line, the fields with labels above them and the full-width button. The website's gradient is its hero's
   fallback (`site.css` `.photo--fallback`: mist `#CDD5DC`, slate `#7C8FA2`, sage `#869A88`, two radial glows
   over a 172deg linear) and its tones over photos (`--tone-navy`, `--tone-steel`, `--tone-petrol`); which of them
   is for the founding engineer to pick from a contact sheet, never chosen by an agent alone. On a phone the panel
   becomes a band above the form.
5. **The frozen test pins the website's values** (`#E5E8ED`, `#FDFDFD`, `#283647`, …) and has to be rewritten for the
   Builder's and frozen again; the founding engineer allowed the coordinator session to freeze it itself.
6. The stages stay; stage c (Builder) shrinks to the font and the dark mode question.

7. **Later the same evening, narrowing point 1:** "beim Builder gefällt mir einfach die Menüpunkte, aber Farben /
   Styling können wir dann immer noch überarbeiten". What he likes in the Builder is its menu: the rail's entries
   (an icon before each label, the numbered steps with their state under the name, the group at the foot:
   Zugriff, Verbindung, Freigaben, Stilvorlage, the way back), `builder/_base.html` and `builder.css` (`.b-rail*`).
   Colours and the styling of the other parts stay open and are reworked later. So the Platform's navigation
   (`_sidebar.html`, `shell.css`) takes the Builder's menu items; buttons, fields, cards and colours take the
   Builder's values only as a starting point, not as a decision.

**Next session:** first confirm with the founding engineer how far point 1 goes beside the menu; then rewrite and freeze the test for points 1 to 3, rebuild stage a on the Builder's parts, then the
sign-in page (point 4) with a contact sheet of gradients first.

## Builder's notes

Coordinator session of 2026-11-29 (AGENT-claude-code), stage a, on `feat/pmvp-13-26` from `04e7fcec`. The same
session wrote and froze the test; nothing here is verified.

### What was built

| Part | Files |
|---|---|
| The website's values | new `static/css/knovas-website-tokens.css` (a `:root` block, 25 tokens); `style.css` imports it directly after `knovas-tokens.css`, which is unchanged |
| The Platform's names | `style.css` `:root`: the two RGB triples follow `#1A45C7` and `#283647`; `--radius-lg` is 16px |
| Type | Inter Tight 5.3.0 (Fontsource's build of the official release), four variable `.woff2` files (Latin and Latin Extended, upright and italic, weights 100 to 900) and `static/fonts/OFL-InterTight.txt`; `@font-face` rules in `style.css`. The IBM Plex Sans files stay: the views' and Cortex's drawings and the Builder still name the face until their stages |
| Letter-spacing | six negative values removed (`style.css` 1, `admin.css` 3, `experiments.css` 1, `builder/builder.css` 1); `--k-tracking-tight` is 0 |
| No colour of its own | `style.css`: 23 written-out colours to 0 (buttons' white, toasts, the error badge, the sign-in error, the preview's backdrop and the toast's shadow, the settings' fallbacks); the mono stack is `var(--font-mono)` |
| Shared parts | headings and `.k-title` 400; section titles, eyebrows, the menu's group name and the answer's fold titles in IBM Plex Mono capitals (400, 12px, 0.01em); cards (`.k-card`, the search card, settings, sign-in, results) `#FDFDFD`, 16px, the smallest shadow, no visible border; «+ Neue Frage» a pill; the menu in the page's colour, its current entry on a white tile; the «Fragen / Suchen» switch as the website's segmented control (navy fill when chosen); fields 1px `#64748B` on `#FDFDFD` with a 3px soft ring on focus; a plain link in the action colour |
| Styleguide | reads the website's file after the brand's (`shell_routes.py`); its first lede names both files |
| Card | `L2-platform-shell.card.yaml`: the new file in two `source_paths`, the evidence of `http.GET.styleguide/N-1` points to the new test, the statement and the "why"; its page re-rendered |

Builder's own tests changed with the build (not frozen): `test_shell_tokens.py` and `test_shell_styleguide.py`
read both token files; `test_shell_nav_styles.py` and `test_shell_parts_css.py` expect the new import and the
navigation's page colour, `xs` shadow and medium weight.

### Decisions where the order left room

1. `--k-color-surface-sunken` and `-hover` are `#F3F5F7`, the website's console row hover: the website sets them to
   the page colour, which would make a sunken well invisible on a card.
2. Two new tokens: `--k-color-match` (the found passage's fill, 18 % of `#6E88DC`) and `--k-color-scrim` (the
   preview's backdrop); not used by stage a beyond the backdrop.
3. `--k-ink-900` and `--k-ink-700` are `#141F4F`; nothing in stage a draws a dark surface.
4. A card's border is `1px solid var(--k-color-surface)`, not `transparent`: `test_shell_parts_css.py` forbids a
   colour word in `parts.css`, and a border the card's own colour keeps the box the same size.

### Checks

- `python -m pytest tests/test_pmvp13_brand_acceptance.py tests/test_shell_*.py tests/test_assistant_page_static.py
  tests/test_assistant_page_layout.py tests/test_assistant_page_routes.py tests/test_assistant_waiting_pages.py
  tests/test_pmvp11_navigation_acceptance.py tests/test_pmvp23_chats_followups_acceptance.py` (test database,
  `PLATFORM_DB_REQUIRED=true`): **642 passed, 2 skipped**. The frozen test alone: 61 passed.
- The check of `frozen-tests.txt`: every line OK.
- `card check` on the shell card: valid, 0 errors, 0 warnings. `card render --root docs/components --check`: one page
  not current, `L2-platform-assistant.md`, which is not current on `feat/platform-mvp` either (not touched here).
- `map-check --scope touched --worktree`: on `L2-PLATFORM-SHELL` one finding, "no contract line on the operation",
  the gap the card's own "why" names for `create_shell_blueprint`.
- **Not run:** the whole Platform suite (the founding engineer runs whole suites himself); so the baseline's
  failing ids are not compared. `docs/platform-mvp/baseline-failing-ids.txt` still lists 30 ids of the deleted
  PMVP-10 test.

### What I looked at

Screenshots before (`feat/platform-mvp`) and after, 1440 pixels: the start page, a chat with an answer, the chats'
list, settings, the styleguide, Personen (Verwaltung), the Builder; at 390 pixels the start page and a chat. Saved
outside the repository, in the session's scratchpad (`shots/`). The app ran with `docs/platform-mvp/tools/show_platform.py`
and a fixed, invented answer. Not looked at: search with results, the preview, the Brain views, sign-in.

At 390 pixels the chat page runs past the right edge, before and after alike; headless Chrome likely draws at least
500 pixels wide. Not followed up.

### What a later stage owns (seen, not fixed)

- **Verwaltung (b):** the page takes the grey page and the font, but its own rules (`admin.css` 530 to 1520) keep
  6px buttons, a light-blue outline on the selected «Verwalten», hex badges («Passwortwechsel offen») and a sunken
  field fill.
- **Builder (c):** unchanged; it follows the system's dark mode (the screenshot shows it dark) and its own tokens.
- **Experimente, views, Cortex (d, e):** not opened.


### Round 2 (2026-11-30): the Builder's menu and parts

The founding engineer, 2026-11-30, on how far point 7 goes: «Menü + Builder-Bausteine». The coordinator session
rewrote the test (`6d5ea0c9`, frozen on his word) and rebuilt stage a:

| Part | What changed |
|---|---|
| Values | `knovas-website-tokens.css` became `knovas-platform-tokens.css`: the Builder's light theme (page `#F5F7FB`, white surfaces, borders `#D6DCE8` / `#A6B0C4`, text `#1F2A3A` / `#536175`, accent `#1A45C7`, soft `#E4EAFA`, focus `#3B79F2`, states good / warning / critical with soft fills), the brand's radius steps set to 4px for controls and 8px for surfaces, the Builder's control heights and two shadows. The test reads `builder/tokens.css`, so a later change of colour is made in both files or fails |
| Type | the Builder is set in Inter Tight too (`builder/tokens.css`); body text 14px as in the Builder |
| Icons | one icon set for Platform and Builder: `templates/_icons.html` (the Builder's icons and eleven new ones); `builder/_icons.html` draws from it |
| Menu | `_sidebar.html`: an icon before every entry, the way back and the links to Verwaltung and Builder; `shell.css` as the Builder's rail: a white column, entries 14px medium on 4px corners, the current one on the accent's soft fill, group names small and muted, the foot under a line, the avatar on the soft fill |
| Parts | buttons as `.b-button` (32px, 4px, medium; secondary and outline white with a line); fields as `.b-input` (line `#A6B0C4`, 2px focus outline); cards white with a 1px line and 8px corners, no shadow; headings and titles semibold; section titles and fold titles small, medium, muted, not in capitals; the «Fragen / Suchen» switch as `.b-segmented` |
| Back from round 1 | the website's grey, pills, borderless 16px cards, mono capitals and the navy chip are gone; Inter Tight, letter-spacing 0 and `style.css` without colours of its own stay |

Builder's own tests changed with it (not frozen): `test_shell_nav_styles.py` (the rail's look; tokens from both
files), `test_shell_tokens.py`, `test_shell_styleguide.py`, `test_shell_parts_css.py` (the file name).

Checks without the database (Colima was off): the frozen test, `test_shell_*` (non-page), `test_builder_*`:
1250 passed, 74 skipped, 5 errors (the five tests that need the database), 1 failed
(`test_builder_sources.py::TestTheRoutes::test_the_credential_is_written_only`, failing on `feat/platform-mvp`
too: brain-runner is not installed locally). The page tests, the styleguide, screenshots and the card checks wait
for the database.

### The sign-in page (2026-11-30)

The founding engineer chose from a contact sheet of six gradients "entweder B oder F" (B: the website's fog
gradient into its dark blue `#141F4F`; F: the website's photograph of a sea of fog under its navy tone), and: "der
Titel Knovas Platform wegmachen ... einfach nur das Knovas Logo und dann rechts die Anmeldemaske".

Built with B: `login.html` has a panel at the left with only the Knovas logo (white) on the gradient and a fine
grain, the form at the right on the page's colour («Anmelden», the firm's name, the two fields, «Einloggen» full
width, 40px fields); in a narrow window the panel is a 160px band above the form. The gradient and the grain are
tokens (`--k-login-gradient`, `--k-login-grain` in `knovas-platform-tokens.css`), so F is one value and one image.
The slogan «Search Made Smarter» and the title are gone. A fault found on the way: the e-mail field
(`type="email"`) had none of the field rules and drew 20px high; it now has them.

**F is open:** `hero.webp` came into the website on 2026-11-19 (`f9d2017`) without a source or licence note; the
spec names only the about page's picture as the founding engineer's own (Higgsfield). F ships only when the
picture may be given to customers. It is also 2560 × 1072 and 37 KB, so in the tall panel it is cropped hard and
looks soft.

Checks: the frozen test, `test_web_login*.py`, `test_identity_passwords.py`, `test_shell_*`: 508 passed.

Then (founding engineer, 2026-11-30): "der Button ist jetzt aber eckig und unten finde ich es immer noch wichtig dass
der Tenant angezeigt wird". Buttons are pills again on every page of stage a, through one token
(`--k-radius-button` in `knovas-platform-tokens.css`; fields and cards keep 4px and 8px). The firm's name stands
under the logo on the panel, white, no longer under «Anmelden». Checks: the frozen test, `test_web_login*.py`,
`test_shell_*`, `test_assistant_page_static.py`, `test_assistant_chats_list.py`: 529 passed, 1 skipped.

Then the title (founding engineer, 2026-11-30): from a contact sheet of eight he chose 5, «Alles, was Ihr Unternehmen
weiss» with «An einem Ort, jede Antwort mit ihrer Quelle.» under it, and asked for a step list as in his model:
"anmelden -> Inhaltsuche -> Schneller fertig". The panel now reads, from the top of its lower part: the logo, the
firm's name, the title, the line under it, three step cards in a row («1 Anmelden» on a white card as the current
step, «2 Fragen oder suchen», «3 Schneller fertig» translucent; «Fragen oder suchen» names the two menu entries of
PMVP-27). One new token, `--k-login-ink` (the gradient's dark blue for the white card's text, the same in both
themes). In a narrow window the band keeps only the logo and the firm's name. Checks: both frozen tests,
`test_web_login*.py`, `test_shell_*`: green.

The Builder's buttons (founding engineer, 2026-11-30: "Builder-Buttons auch als Pille"): `.b-button` takes
`--radius-pill`, as the Platform's buttons; fields and cards keep their corners. Stages b to e come after the pilot
on 15 December (founding engineer, same day).

### Light, dark and system (2026-11-30)

The founding engineer: "Bitte auch light und dark mode / system switcher aktivieren für die ganze Plattform". A
second frozen test, `test_pmvp13_theme_acceptance.py` (frozen on his word), pins the Builder's dark values, contrast
in dark, the stored choice before the first paint on every page with the base styles, the menu's «Darstellung» and
no theme-fixed token in stage a's stylesheets. Built:

- `knovas-platform-tokens.css`: two dark blocks with the Builder's dark values (the system's dark when nothing is
  chosen; «Dunkel»), dark shadows, `color-scheme`, `--k-logo-filter` (the menu's logo white in dark) and
  `--k-color-on-fill` (white on a coloured fill: the sign-in panel, the graph's numbered dots).
- `templates/_theme.html`: the stored choice set before the styles, included in all 26 pages that load
  `style.css`. The key is the Builder's (`knovas.builder.theme`), so one choice holds for Platform and Builder.
- `_sidebar.html`: «Darstellung» (System, Hell, Dunkel) at the foot, as the Builder's segmented switch; in a narrow
  window only the icons.
- Sixteen uses of the brand's fixed grey and white in `parts.css`, `shell.css`, `ask.css`, `style.css` and
  `brain_views.css` take colour tokens instead.

Seen in dark (screenshots with the system set to dark): search, chats, settings, the menu, the sign-in page follow.
**Not yet:** Verwaltung keeps light islands (`admin.css`'s own colours: the filter bar, fields); Cortex stays light
(it sets `color-scheme: light` and its own colours); Experimente and the views not looked at. These are stages b, d
and e. Checks: both frozen tests, `test_shell_*`, navigation, the assistant's pages, sign-in, `test_builder_shell.py`:
747 passed, 2 skipped. Builder's own tests changed: `test_shell_nav_partial.py` (two scripts),
`test_shell_nav_styles.py` (the switch's classes, the menu 248px). The demo tool now invents twelve chats per person.
