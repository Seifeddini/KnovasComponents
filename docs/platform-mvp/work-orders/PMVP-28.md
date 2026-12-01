# Work order PMVP-28: «Direkt», the language model's answer without search, passages or check

**State: drafted 2026-12-01 (work order and draft acceptance test); the founding engineer answered O-1 to O-16 the
same day ("Decisions (2026-12-01)"); the draft test follows his answers. Still DRAFT: not frozen, not built.** The
coordinator freezes the test; only then a builder starts.

| | |
|---|---|
| Item | PMVP-28 (named by the founding engineer on 2026-12-01; no Jira key yet); plan `FEAT-2026-11-19-platform-mvp` W-01 (the box) and W-03 (the answer page), extended; contract L2-PLATFORM-ASSISTANT (N-1, N-2, POST-02, POST-04, POST-06) |
| Bet | `BET-2026-11-platform-mvp` |
| Class | **sensitive** (O-14): it adds an answer path that is not checked, changes what the language model receives (no passages, a new instruction), adds an installation setting, a stored answer shape and a new dependency (`markdown-it-py`, O-4). **No migration** (the stored answer is the message's JSON, as every answer's), no secret, no change to access rules. If the work needs a migration, stop and write why under "Builder's notes" |
| Depends on | PMVP-27 (the start page, the box macro `ask_box`, the model picker, `model_choice`; the greeting with «Sie»), PMVP-26 (`knovas_llm`, usage), PMVP-25 (switch, provider), PMVP-24 (deadline, waiting line, skeleton), PMVP-23 (chats, follow-ups, 90 days), RB-6 (`AsTheAssistant`): all on `feat/pmvp-13-26`, merged into this branch (`87e12746`) |
| Branch / worktree | `feat/pmvp-28` (from `feat/pmvp-13-26` @ `58735179`, `feat/pmvp-13-26` merged again at `87e12746`), worktree `.worktrees/pmvp-28` |
| Card | `docs/components/L2-platform-assistant.card.yaml` (the box's switch, `POST /fragen` and `POST /fragen/<id>` with `answer_mode`, the direct answer, the setting); cards first (DEC-0068) |
| Acceptance test | `P/tests/test_pmvp28_direct_acceptance.py`, **DRAFT** (41 tests; see "The draft test"). `P` = `KnovasPlatform/components/docbridge_integration` |
| Frozen test changed | none expected (see "Frozen tests this change meets") |
| New dependency | **`markdown-it-py`**, pinned to one exact version in `P/requirements.txt` (O-4). **It is not installed in the shared venv yet** (`.worktrees/pmvp-13/…/.venv`: `import markdown_it` fails); the builder installs the pinned version there and names it in the notes. The draft test does not import it: it reads the rendered page |

## Goal

A person can ask the language model directly, "zu Test- und Team-Zeige-Zwecken, aber auch für general use": the
question goes to the model without search, without passages and without the statement check, and the model's text
is the answer. It is a second way beside the checked answer, released by an administrator, chosen per question in
the box, and every direct answer says plainly that it has no sources and was not checked.

## Decisions (founding engineer, 2026-12-01)

He wants, "zu Test- und Team-Zeige-Zwecken, aber auch für general use", an inference-only mode: the question goes to
the language model WITHOUT search, WITHOUT passages and WITHOUT the statement check; the answer is the model's text.

1. **Switch per chat in the box:** next to the model picker a two-state control «Mit Quellen | Direkt». An
   administrator releases «Direkt» on the settings page (a new installation-wide setting, default off; propose its
   key, e.g. `assistant.direct`, env pin like the others). Not released: no switch, and a request asking for direct is
   refused (400, nothing asked, nothing stored), as a model that is not allowed is refused.
2. **Marked clearly:** above every direct answer a notice like «Direkt vom Modell · ohne Quellen, nicht geprüft»; in
   a chat's history it stays visible which round was direct. Answers are still signed «Knovas Assistent», never a
   model name.
3. **Process:** a new item PMVP-28 like PMVP-27: work order + acceptance test first, frozen by the coordinator after
   the founding engineer's answers, then a build.

## Decisions (2026-12-01)

The founding engineer's answers to the questions this order asked. Where he accepted the drafter's recommendation it
is written out here as the decision.

- **O-1, per question or per chat:** per question; mixed chats are allowed (a person checks a direct claim with «Mit
  Quellen» in the same chat). The start page has «Mit Quellen» chosen; a chat page has the way of the chat's last
  answered round chosen, read from the stored round, so nothing new is stored. The sidebar's list shows no marker.
- **O-2, the instruction:** an instruction of its own (under the Core's 4,000 bytes). The model answers from general
  knowledge, in the language of the question, addresses the person with **«Sie»** (the Platform says «Sie»
  throughout), may say that in this mode nothing was searched and it sees none of the firm's documents, points to «Mit
  Quellen» for questions about the firm's documents, matters, people, deadlines or facts and never invents them, and
  never names the AI model or vendor (if asked, it says it does not disclose it). It does not ask for statements,
  sources or quotes.
- **O-3, the history:** **the whole history.** Every earlier round goes along as `history_of` gives it: a question as
  typed; a checked answer as its statements' text, one per line, never a quote, a passage or a title; a `no_answer`
  as its reply; a direct answer as its text. Fitted into the prompt budget, oldest dropped first, the newest pair
  kept (the service's fitting). A checked round after a direct round gets the direct round in its history too (the
  check still guards every statement; its search text stays PMVP-23's). The data-protection rows (O-16) stay planned.
- **O-4, the output form:** **safe Markdown**, rendered on the server with **`markdown-it-py`** (a new dependency,
  pinned exactly in `requirements.txt`; not yet installed in the venv, the builder installs it). Rendered: paragraphs
  and line breaks, bold, italic, headings, bullet and numbered lists, inline code and code blocks, block quotes. Not
  rendered: any raw HTML from the answer (escaped as text, `html=False`); links and autolinks (shown as their text, no
  `<a>`); images (no `<img>`, the alt text or nothing). Anything else (tables, strikethrough) stays as its characters.
- **O-5, the length:** `max_tokens` 1,536 for `knovas` and `knovas_llm` (the hosted model's 8,192 context with the
  14,000-byte prompt budget), Anthropic's own floor of 8,000 as today; what is stored and shown is cut at **20,000
  characters** at a word with «…» and a muted «Antwort gekürzt».
- **O-6, the stored form:** a new stored status `direct`: `{"v": 1, "status": "direct", "text": …, "cut": …}` with the
  model's text as written (Markdown source, rendered when shown), no references, no model; owner only, deleted with
  the chat and after 90 days like every chat (D3, no change to the job). An empty answer is `failed` and stores
  nothing; busy and failed as today.
- **O-7, providers and Brain modes:** all three providers (`knovas` through `/secured/llm/generate` with the
  assistant's claim; `anthropic`; `knovas_llm` with the pseudonym and its usage counted as before). «Direkt» bypasses
  `brain_mcp` and `brain_graph`: no tool, no MCP connector, no gateway key is sent. The model picker applies, and a
  model that is not allowed is refused as in PMVP-27.
- **O-8, who may use it:** for now **every signed-in person of the installation once an administrator released it**;
  no role check. The founding engineer first tests it himself and then discusses who should use it; that question is
  open for later and does not block this item.
- **O-9, logs:** the route's line of every question and follow-up gains `mode=sources|direct`; the direct line names
  `status=direct`, stored, `chars=<n>`, `cut=0|1`, `history=<n>`, `model=<id>`; never text.
- **O-10, the field:** `answer_mode` with the values `sources` and `direct` (English, as `question` and `model`; not
  `mode`, which is `assistant.mode`'s word). Absent or empty: `sources`. Any other value is refused with 400, released
  or not.
- **O-11, the refusal:** «Direkte Antworten sind nicht freigegeben.» for `direct` while not released and for an unknown
  value; 400, the question back in the box; the order token → model → way, all before anything is searched, asked,
  granted or stored. The status is pinned, the text is not.
- **O-12, the notice:** «Direkt vom Modell · ohne Quellen, nicht geprüft» as the label beside «Knovas Assistent» above
  the text (as «Hinweis – ohne Quelle» stands over a reply), in the muted warning tone of the tokens, on every direct
  round, also when the chat is opened again.
- **O-13, waiting and skeleton:** with «Direkt» chosen, the waiting line's first text «Der Knovas Assistent fragt das
  Sprachmodell …» and a skeleton without source chips; the later texts (20 s, 170 s) unchanged. Not pinned (script
  behaviour); checked in the browser walk.
- **O-14, the class:** sensitive; no migration, no secret.
- **O-15, the setting:** `assistant.direct`, «Direkte Antworten erlauben (ohne Quellen)», choice `aus`/`an`, default
  `aus`, env `ASSISTANT_DIRECT`, installation scope; a warning line under it on the settings page like the Brain
  modes' ("Antworten ohne Quellen werden nicht geprüft").
- **O-16, data protection and docs:** `data-protection.md` gets «Direkt» rows (per provider: the direct instruction,
  the question and the chat so far, never a passage; with `knovas_llm` the pseudonym; only while released and chosen);
  `assistant.md` a bullet "Directly ask the model" with the risk in plain words. In this item's change.

## What PMVP-28 does not do

Links, images, raw HTML, tables or any Markdown beyond O-4's list in a direct answer; streaming; tools, the Brain, the
knowledge graph or any document in a direct answer (O-7); a role or person that may or may not use «Direkt» (O-8, later);
a marker in the sidebar's chat list (O-1); a change to the search page, the checked answer, its check or its stored
shape; a second model call; a direct mode for the Brain views or the Builder's assistant.

## What to build

1. **The setting** `assistant.direct` (`platform_settings.REGISTRY`, installation scope, kind `choice` with
   `("aus", "an")`, fallback `aus`, env `ASSISTANT_DIRECT`, as `assistant.show_unchecked`; O-15). The help says what
   «Direkt» is, that its answers are not checked and carry no source, and what leaves the installation. Read through
   the Resolver on every request (one function, e.g. `assistant_routes.direct_released()`, beside `show_unchecked`;
   whatever cannot be read counts as off).
2. **The switch in the box** (`ask.html`'s `ask_box`, so start page and chat page cannot drift): while released and
   the assistant on, a two-state control named **`answer_mode`** with the values **`sources`** («Mit Quellen») and
   **`direct`** («Direkt») (O-10), in the bottom row beside the picker, before the send button. Without JavaScript two
   radios (a `fieldset` with a visually hidden legend «Antwortweise»); with `ask.js` a segmented pill in the Builder's
   quiet look (tokens only, PMVP-13). It is never a submit button (PMVP-27's frozen test counts one). On the start page
   «Mit Quellen» is checked; on a chat page the way of the chat's last answered round (O-1). With every provider (O-7),
   also with `knovas`, where there is no picker. Not released: nothing of it is drawn.
3. **The server's check** (`POST /fragen`, `POST /fragen/<id>`): after the token check and the model check, read
   `request.form.get("answer_mode")`. Absent or empty: `sources`. `sources`: as today. `direct` while released: the
   direct answer. Anything else, or `direct` while not released: **400** with the page, the question back in the box,
   `DIRECT_REFUSED_TEXT` (O-11), **before** anything is searched, asked, granted or stored; logged
   `status=direct_refused`, never the value sent. The checked way goes to the service factory as the model does:
   `g.assistant_direct = True`, the factory still called with no argument (PMVP-23's frozen fakes).
4. **The direct service** (a new module `src/assistant/direct.py`, `DirectService.answer(question, history=()) ->
   Reply`, never raises). `make_service(..., direct=False)` gains the flag; `install_assistant`'s `build_service`
   passes `g.get("assistant_direct")`. With it, `make_service` returns the `DirectService` over the generate of the
   provider in force (`knovas`: `make_generate`; `anthropic`: `make_anthropic_generate` with the chosen model;
   `knovas_llm`: `make_knovas_llm_generate` with the chosen model, the pseudonym and usage), whatever `assistant.mode`
   says (O-7): no search, no `read_text`, no tool, no gateway key. `AsTheAssistant` wraps it as every service (the Core
   call carries the assistant's claim). It:
   - builds the messages: O-2's instruction as the system instruction (with «Sie»); the whole chat so far as earlier
     turns (`history_of`, O-3), fitted newest first into the prompt budget (`service.DEFAULT_PROMPT_BUDGET_BYTES`, the
     Core's limits `CORE_MAX_*`); the question last, unchanged;
   - calls `generate(system_instruction=…, messages=…, max_tokens=1536)` once, within the answer's deadline
     (`in_time`, PMVP-24); busy and failed as today (`BUSY_TEXT`, `FAILED_TEXT`), nothing stored;
   - takes the text as it is: no check, no statement parsing; `strip_thinking` where the provider leaves thinking;
     NUL removed; white space at the ends trimmed; empty → `failed` (O-6); longer than `DIRECT_MAX_CHARS` (20,000)
     → cut at a word with «…» and `cut=True` (O-5);
   - returns `Reply(status="direct", message=<text>)` (or a small result type the route maps; the route's `STATUSES`
     check accepts it). It never sets passages, sentences, graph or unchecked.
5. **The route** (`assistant_routes.py`): `direct` joins `STORED_STATUSES` (a direct round becomes the chat as an
   answer does: 303 to `#runde-N`); `granted()` grants nothing for it. `stored_answer` writes `{"v": 1, "status":
   "direct", "text": <text>, "cut": <bool>}` with **no references** (O-6); `stored_reply` reads it back; a stored
   direct answer that does not parse is drawn as `stored` today. `history_of` passes a direct round as its text.
   `chat_turns` / `ShownTurn` carry it (status `direct`, `message` the text, plus its rendered HTML, item 6). The chat
   page's switch defaults to the last answered round's way (O-1). Log lines: O-9.
6. **Safe Markdown** (O-4): one function renders a direct answer's text to HTML, e.g. `render_direct(text) -> Markup`
   in `src/assistant/direct_markdown.py`, with `markdown-it-py` configured once:
   `MarkdownIt("commonmark", {"html": False, "breaks": True, "linkify": False})` (raw HTML escaped as text; a single
   line break a `<br>`), with the renderer rules `link_open` and `link_close` drawing nothing (the link's text stays,
   autolinks too) and `image` drawing its alt text escaped (or nothing). The result is the only HTML of an answer that
   is marked safe, and only this function makes it; it is computed when the page is drawn from the stored text, so the
   stored answer stays the model's text. Headings inside the answer may be shifted to `h3`–`h6` (the page's `h1` is the
   question); the test accepts any level. `ask.css` styles the elements inside `.ask-direct` (tokens only; code in the
   mono token; lists and quotes with the page's spacing; nothing scrolls sideways at 390 px: `pre` scrolls inside
   itself).
7. **The answer on the page** (`ask.html`, macro `answer(t)`): status `direct` draws the assistant speaking, as the
   reply box does: «Knovas Assistent» and, beside it, the notice **«Direkt vom Modell · ohne Quellen, nicht
   geprüft»** (O-12) above the rendered answer; no chip, no quote, no source list, no «ausgelassen» line, no link; a
   muted «Antwort gekürzt» under a cut answer. Never a model's name. The notice stands on every direct round, also when
   the chat is opened again.
8. **While waiting** (`ask.js`, O-13): with «Direkt» chosen the waiting line's first text says «Der Knovas Assistent
   fragt das Sprachmodell …», and the skeleton draws no source chips.
9. **Logs** (POST-04, O-9): the route's line of each question and follow-up gains `mode=sources|direct`; the direct
   line as O-9 says; `DirectService` logs counts, bytes and durations only. Never a question, an answer, a history turn.
10. **Cards and pages**: the assistant's card (the switch, the field `answer_mode`, N-n "a direct question is refused
    unless released, before anything is asked", P-n "a direct answer searches nothing and sends no passage", the
    stored shape, the renderer), its rendered page, `boundaries.yaml` if the module list changes;
    `src/assistant/README.md` (a section «Direkt»); management pages: `assistant.md` (the bullet of O-16; the "Where
    it stands" row), `data-protection.md` (O-16's rows), `README.md`'s status row.

## Rules

1. **The server decides the way.** The switch is a convenience; released or not is read from the settings at the
   moment of the request; a direct request while not released is refused, never quietly answered with sources.
2. **Nothing of the documents is read for a direct answer**: no search, no `read_text`, no tool, no grant, no source
   route. The language model receives the instruction, the whole chat so far (O-3) and the question; never a passage,
   a quote, a pointer or a title.
3. **No change** to the checked answer, its instruction, its check, its stored shape, its history and search text, or
   the model picker's behaviour. A POST without `answer_mode` is exactly today's (RB-6/7's and PMVP-23's frozen tests
   post without it).
4. **Frozen fakes keep working**: the service factory is called with no argument; `answer(question, history=(), *,
   search_text=None)` is how the pages call the checked service. A direct request never calls a checked service.
5. **Text stays text, except O-4's Markdown**: autoescape everywhere; the only HTML marked safe is the output of the
   one renderer of item 6 (raw HTML off, no link, no image). Nothing else is marked safe.
6. **PMVP-13**: no new stylesheet; rules in `ask.css`; no literal colour, no negative letter-spacing, dark-mode
   tokens.
7. New `.py` files ASCII-only (`scripts/check_ascii_py.py`), umlauts as `\u` escapes.
8. Nothing at 390 px scrolls sideways (the box with picker and switch, a long direct answer, a code block).
9. **The dependency** is pinned to one exact version (`markdown-it-py==<x.y.z>`, no range) in `P/requirements.txt`;
   no other new dependency (its own, `mdurl`, comes with it).

## Risks

- **An unchecked answer in a product whose promise is checked answers.** The product's claim is "every statement has
  a word-for-word source". A direct answer has none and may be wrong, invented or out of date; rendered Markdown
  (headings, lists, bold) can make it look more authoritative than it is. Mitigations: off by default and released by
  an administrator for the whole installation; «Mit Quellen» is the start page's default; the notice above every
  direct round, also in the history and in screenshots of a demo; no chip, quote or link that could look like
  evidence; the instruction tells the model it sees no document. Residual: a person copies a direct answer into her
  work as if it were checked. The decision accepts this for tests, demos and general use; the help text and
  `assistant.md` say it. Who should use it is the founding engineer's later question (O-8).
- **What leaves the installation.** For a direct question: the direct instruction, the question and the whole chat so
  far, to the provider in force (the Core; Anthropic; the language model Knovas hosts, with the person's pseudonym).
  No passage, quote, pointer or title. But "the chat so far" holds the **statements of earlier checked answers**,
  which are taken from documents (short, checked; as today with sources, DEC-0086), and earlier direct answers. So a
  direct follow-up in a checked chat sends document-derived statements again. `data-protection.md` gets the rows.
- **Prompt injection** is moot without passages (no document text reaches the model, no tool can be called, nothing
  is read or granted). What remains: the person's own question can steer the model (her own answer only), and the
  model **may invent facts about the firm** (matters, people, deadlines) that look plausible. The instruction forbids
  it and points to «Mit Quellen»; nothing can enforce it, because nothing checks the text.
- **Rendering the model's text.** Markdown turns model output into HTML. Raw HTML off, links and images not drawn,
  one renderer the only safe HTML, and the test feeds it `<script>`, `<img onerror>`, `javascript:` links, autolinks
  and images. A future change of the renderer's options is the risk; the frozen test pins the outcome.
- **The model's name.** The page signs «Knovas Assistent», but the model's own text may say "I am Claude": the
  instruction carries today's rule, not enforceable without a check. Accepted.
- **Cost and load.** Anthropic's provider forces at least 8,000 output tokens per request (`ANTHROPIC_MIN_MAX_TOKENS`);
  a direct answer can be long. The cut at 20,000 characters bounds what is stored and shown, not what is paid. Usage
  is counted for `knovas_llm` only, as today.
- **Mode confusion.** O-1's preselection keeps a person in «Direkt» after a direct round; the switch's state is
  visible in the box and every answer says how it was made.

## The draft test (`P/tests/test_pmvp28_direct_acceptance.py`)

41 tests in five groups, following the decisions above (tests that one of them decides are marked `# O-n`). Seams:
the conftest fixtures (`workbench_app`, `member_client`, `admin_client`, `platform_db`, `fake_graph`); the box tests
use a fake service of PMVP-23's shape; every answer test runs the real service of its provider and records what the
model would receive (`anthropic`: `providers._sdk_client` replaced; `knovas_llm`: the fake client's
`hosted_llm_request`, answering with PMVP-26's fake payload; `knovas`: the fake client's `llm_generate`). «Direkt» is
released in most tests through the env pin `ASSISTANT_DIRECT=an` (a fixture that cannot fail before the feature
exists); the settings page is tested on its own. The rendering tests read the page, so the test does not need
`markdown-it-py` installed. On 2026-12-01 against `feat/pmvp-28` @ `87e12746`: **41 collected, 36 fail, 5 pass, no
errors**; every failure for a reason this order removes.

| Group | Tests | Today |
|---|---|---|
| 1 the switch | released: both states and their labels, never a second submit (start, chat); «Mit Quellen» chosen on the start page; not released: no switch (start, chat); the search page never offers it; switched off: 404 and nothing; only an administrator releases it; the settings entry, off by default | 5 fail (no control; `Unbekannte Einstellung 'assistant.direct'`); 4 pass: the not-released, search-page and switched-off pins (today's behaviour, kept on purpose) |
| 2 refused | not released: a direct question and a direct follow-up → 400, nothing searched, asked or stored; an unknown way (4 values) → 400 even when released (O-10); without the field the checked answer | 6 fail (the field is ignored: 303 and a search); 1 passes (the checked answer as before, kept on purpose) |
| 3 a direct answer | nothing searched, no passage/quote/pointer/title, no tool; the instruction asks for no statements and for «Sie» (O-2); the plain text shown unchecked under «Knovas Assistent» with the notice above it, no reference, link or source list; safe Markdown rendered (heading, bold, italic, line break, both lists, inline code, code block, block quote; O-4); raw `<script>`, `<img onerror>`, `<b>`, `<div onclick>` escaped, no tag (O-4); six link and image forms (`javascript:`, https, image, autolink, bare URL, reference) give no `<a>`, no `<img>`, no `href`/`src` (O-4); cut at 20,000 (O-5); the picker's model, a model not allowed refused; the Brain modes bypassed (2, O-7); `knovas_llm` with its usage counted; the Core | 17 fail (searched; the JSON instruction; the plain text dropped by the check, so the round is a checked `no_answer` with its passages' links; `brain_graph` sends tools, `brain_mcp` fails without its gateway key) |
| 4 the chat | stored with no reference and no model, shown again with the notice; a mixed chat marks only its direct round; a direct follow-up sends the whole chat so far without quote or passage, and an earlier direct answer (O-3); the last round's way chosen (O-1); deleted after 90 days; an empty answer stores nothing (O-6) | 7 fail |
| 5 logs | a line says `mode=direct`, none holds the text (O-9) | 1 fails |

## Frozen tests this change meets (the builder never edits them)

- `test_pmvp27_ask_and_search_acceptance.py`: the box has exactly one submit button and the field, picker and send
  button in that order (the switch must be radios or a select, not a button); the start page's one `<h1>` (the
  greeting with «Sie»); the model is stored nowhere (a direct round stores none either); the search page has no ask
  form; with `knovas` no `model` control (the switch's name is `answer_mode`).
- `test_pmvp23_chats_followups_acceptance.py`: the fake factory `lambda: fake`, `answer(question, history=(), *,
  search_text=None)`; posts without `answer_mode`; the stored shape of a checked answer; owner-only 404s; delete.
- `test_rb67_agents_acceptance.py`: `POST /fragen` without `answer_mode`, provider `knovas`, 200 or 303; off 404.
- `test_pmvp20_statements_acceptance.py`, `test_pmvp21_chats_acceptance.py`: the checked service and the chat store
  unchanged.
- `test_pmvp13_brand_acceptance.py`, `test_pmvp13_theme_acceptance.py`: no new stylesheet, tokens only, dark mode.

**Non-frozen tests the change may break** (the builder updates them, keeps what each checks, lists them in the notes):
`test_assistant_page_static.py` (the box macro; any test that forbids `|safe` or `Markup` in the assistant's
templates: the renderer's output is the one exception, O-4), `test_assistant_waiting_pages.py` (the waiting texts in
`ask.js`), `test_assistant_chats_routes.py` (stored shapes, `STORED_STATUSES`), `test_assistant_core.py`
(`make_service`), `test_assistant_start_page.py`, `test_settings_assistant.py` (if the set of entries is pinned).

## Files you may change

- `P/src/assistant/direct.py` and `P/src/assistant/direct_markdown.py` (new), `P/src/assistant/core.py`
  (`make_service`'s `direct` flag), `P/src/assistant/providers.py` (constants of «Direkt», if any),
  `P/src/platform_settings.py` (the entry), `P/src/assistant/service.py` **only** to give the history fitting a public
  name, no change of behaviour
- `P/requirements.txt` (the one exact pin of `markdown-it-py`), and the shared venv (install that version)
- `P/src/web_interface/assistant_routes.py`, `templates/ask.html`, `static/js/ask.js`, `static/css/ask.css`,
  `static/js/platform_settings.js` (only for the warning line under the entry, O-15)
- your tests (`P/tests/test_assistant_direct_*.py`) and the non-frozen tests listed above as said
- the assistant's card, its page, `docs/components/boundaries.yaml`; `P/src/assistant/README.md`;
  `docs/platform-mvp/management/assistant.md`, `data-protection.md`, `README.md`'s row; this order's "Builder's notes"

## Files you must not change

The frozen files (`docs/platform-mvp/frozen-tests.txt`, and the PMVP-28 test once frozen), `P/tests/conftest.py`,
`P/tests/fake_knovas_llm.py`, every migration, `P/src/assistant/check.py`, `conversation.py`, `brain_tools.py`,
`brain_graph.py`, `P/src/identity/**`, `P/src/knovas_client.py`, `templates/index.html`. If the work needs one of
these, stop and write the reason under "Builder's notes".

## Done when

1. The frozen PMVP-28 test green and unchanged (its blob id); the frozen tests above green; `tests/test_assistant_*.py`,
   `tests/test_settings_*.py`, `tests/test_identity_chats_store.py` green; the frozen check all OK. **Do not run the
   whole suite.** Own test database `knovas_platform_test_pmvp28`, one pytest process at a time.
2. In the browser (headless Chrome, the real app, a fake model, a database of its own): the box released and not
   released; a direct question from the start page; an answer with every Markdown element of O-4 and with a link, an
   image and raw HTML; a direct follow-up in a checked chat; the mixed chat reopened; the waiting line and skeleton in
   «Direkt»; a long answer cut; at 1440 and 390 px nothing scrolls sideways. Screenshots outside the repository (say
   where).
3. Card checks clean (`card check`, `card render --check`, `map-check --scope touched` against `feat/pmvp-13-26`).
4. Commits `PMVP-28: …`, ending with the co-author line. Not pushed unless the coordinator says so. No pull request.

## Builder's notes

Built 2026-12-01 on `feat/pmvp-28` (from the frozen test at `08652f06`). Not verified; not pushed.

**What was built.** The setting `assistant.direct` (installation, `aus`/`an`, `ASSISTANT_DIRECT`) with a warning line
under it (`providers.DIRECT_WARNING` through `settings_warnings()`, so `platform_settings.js` needed no change). The
way in the box (`ask_box(..., direct=...)`): a `fieldset` with a visually hidden legend «Antwortweise» and two radios
`answer_mode`, drawn as a segmented pill by `ask.css` (the Builder's `.b-segmented` look, a full radius like the picker;
«Direkt» chosen in the warning tone). The route's check `checked_way()` after the token and the model; the way goes to
the factory through `g.assistant_direct`; `make_service(..., direct=True)` returns `direct.DirectService` over the
provider's generate (the selection moved into `core._generate_of`, shared with the checked service, behaviour
unchanged). `direct_markdown.render_direct` (markdown-it-py) and the page's `t.html`. Stored shape, history, the
preselection (`last_way`), the log lines (`mode=` on every question's line), the waiting text and the skeleton
without chips in `ask.js`.

**Files.** New: `src/assistant/direct.py`, `src/assistant/direct_markdown.py`,
`tests/test_assistant_direct_service.py`. Changed: `src/assistant/core.py`, `src/assistant/providers.py`
(`SETTING_DIRECT`, `DIRECT_WARNING`), `src/assistant/service.py` (only `fit_history`, a public name for the existing
fitting), `src/platform_settings.py`, `src/web_interface/assistant_routes.py`, `templates/ask.html`,
`static/css/ask.css`, `static/js/ask.js`, `requirements.txt`, `src/assistant/README.md`, the assistant's card and page,
`management/assistant.md`, `management/data-protection.md`, `management/README.md`. No migration, no secret, no change
to `boundaries.yaml` (the new modules are under `src/assistant`).

**The dependency.** `markdown-it-py==4.3.0` (released 2026-11-10, the current stable; needs Python 3.10+, the image is
3.11) with its one dependency `mdurl` 0.1.2, installed into the shared venv (`.worktrees/pmvp-13/.../.venv`).

**Non-frozen tests changed:** `test_assistant_brain_tools_settings.py` (two asserts,
`test_the_warning_stands_under_the_mode_always` and `test_through_the_app_the_key_is_sealed_...`): they pinned the
settings page's warnings as exactly the mode's line; they now pin the mode's line unchanged plus the new line under
`assistant.direct` (O-15). `test_assistant_page_static.py` stays green unchanged: the template has no
`|safe` and no `Markup` (the `Markup` is made in the route), every new length is a token or 2px/3px/1px, and the
switch needs no `white-space: nowrap`.

**Decisions taken where the order left room.**
- The segmented pill is CSS only (radios styled, no script), so it looks the same with and without JavaScript;
  `ask.js` only reads the chosen radio for the waiting text and the skeleton.
- `strip_thinking` is applied to every provider's direct text (idempotent; `knovas_llm` already strips, the Core
  strips for `knovas`, Anthropic sends none).
- The Core's direct generation keeps the checked answer's temperature (0.2, `make_generate`'s default): no new
  knob. Anthropic and `knovas_llm` send none, as today.
- An empty question with «Direkt» is answered `failed` by the service (the route redirects an empty box before it
  anyway).
- The route holds a reply to the way asked: a direct question gives only `direct`, `busy` or `failed`, a question
  with sources never `direct`; anything else (a miswired factory) becomes `failed` with `FAILED_TEXT`. The checked
  path's earlier unreachable fallback (`failed` with no text) now carries `FAILED_TEXT` too.
- A direct follow-up passes no `search_text` (nothing is searched). A failed or busy direct round keeps «Direkt»
  chosen in the box; a refused one (400) shows the box with the chat's last way.
- `.ask-box-row` wraps: at 390 px the picker, the switch and the send button do not fit on one line, so the button
  goes to a second line at the right. A code block takes `width: 0; min-width: 100%` so its longest line cannot widen
  the column (found in the browser walk: 680 px at 390 before).
- The direct block: the reply's shape with a neutral sunken surface and a left edge in the warning tone (not the
  accent-soft of a reply), so a long formatted answer does not read as the checked answer's style.
- The card: R-9, `http.POST.fragen` N-4 (critical), P-8 (critical), P-9, P-10 (critical), `http.GET.fragen` P-2,
  RISK-06, RISK-07, the decision PMVP-28 and review lines.

**Checks.** The frozen PMVP-28 test: 41 passed. `card check`: valid; `card render --check`: `not_current: 0`;
`map-check --scope touched --worktree` against `feat/pmvp-13-26`: report mode, findings are the new need N-4
(`need_added`, intended), `platform_settings.py` touched without a card (the web app has none) and the card's
existing ones (budget, reachable names not listed, two operations without a contract line).

**The browser walk** (headless Chrome on the real app's pages, rendered through the test client with a fake Claude;
the pages opened as files with the source tree's stylesheets and scripts; light and dark; 1440 px and 390 px in an
iframe): the box not released and released; a direct answer with every element of O-4 plus links, an image, raw
HTML and a table; a checked chat with a direct follow-up, reopened; a cut answer; the waiting line and skeleton with
«Direkt» (a synthetic submit: «Der Knovas Assistent fragt das Sprachmodell …», no chips). At 390 px nothing scrolls
sideways on any page (scroll width 390). Screenshots outside the repository:
`/private/tmp/claude-501/-Users-janik-Knovas-repos-KnowledgeBase/54eb0517-b158-42ac-a939-3f0d29485899/scratchpad/walk/out/`
(the scratch walk beside it). Not walked: the settings page (drawn by its script from the API, tested through the
API) and a real submit over the network (the DevTools walk of `test_assistant_waiting_pages.py` needs `websockets`,
which is not in the venv).

**Open questions.**
- Who should use «Direkt» (O-8) stays the founding engineer's question.
- The Core's temperature for a direct answer (0.2) may be low for general questions; a knob would be a new setting.
- At 390 px the send button sits on its own line when the switch is shown; a compact switch (icons or shorter labels)
  would keep one line, a design question.

**Note (2026-12-01).** The founding engineer did not like the yellow left edge of a direct answer: the block is now a
quiet card (the sunken surface, a thin border all round, the reply's radius); the notice «Direkt vom Modell · ohne
Quellen, nicht geprüft» in the warning tone beside the name is the mark (`ask.css`, `.ask-reply.ask-direct`).
