# Work order PMVP-28: «Direkt», the language model's answer without search, passages or check

**State: drafted 2026-12-01 (work order and draft acceptance test); waiting for the founding engineer's answers to
O-1 to O-16. Not frozen, not built.** The coordinator settles the answers in this file ("Decisions of …"), changes
the draft test where an answer differs from the recommendation (each such test is marked `# O-n`), and freezes it.
Only then a builder starts.

| | |
|---|---|
| Item | PMVP-28 (named by the founding engineer on 2026-12-01; no Jira key yet); plan `FEAT-2026-11-19-platform-mvp` W-01 (the box) and W-03 (the answer page), extended; contract L2-PLATFORM-ASSISTANT (N-1, N-2, POST-02, POST-04, POST-06) |
| Bet | `BET-2026-11-platform-mvp` |
| Class | **sensitive** (proposed, O-14): it adds an answer path that is not checked, changes what the language model receives (no passages, a new instruction), adds an installation setting and a stored answer shape. **No migration** (the stored answer is the message's JSON, as every answer's), no secret, no change to access rules. If the work needs a migration, stop and write why under "Builder's notes" |
| Depends on | PMVP-27 (the start page, the box macro `ask_box`, the model picker, `model_choice`), PMVP-26 (`knovas_llm`, usage), PMVP-25 (switch, provider), PMVP-24 (deadline, waiting line, skeleton), PMVP-23 (chats, follow-ups, 90 days), RB-6 (`AsTheAssistant`): all on `feat/pmvp-13-26` @ `58735179` |
| Branch / worktree | `feat/pmvp-28` from `feat/pmvp-13-26` @ `58735179`, worktree `.worktrees/pmvp-28` |
| Card | `docs/components/L2-platform-assistant.card.yaml` (the box's switch, `POST /fragen` and `POST /fragen/<id>` with `answer_mode`, the direct answer, the setting); cards first (DEC-0068) |
| Acceptance test | `P/tests/test_pmvp28_direct_acceptance.py`, **DRAFT** (34 tests; see "The draft test"). `P` = `KnovasPlatform/components/docbridge_integration` |
| Frozen test changed | none expected (see "Frozen tests this change meets") |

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

## What PMVP-28 does not do

Markdown or any rich rendering of the model's text (O-4: a follow-up if wanted); streaming; tools, the Brain, the
knowledge graph or any document in a direct answer (O-7); a role or person that may or may not use «Direkt» (O-8);
a marker in the sidebar's chat list (O-1); a change to the search page, the checked answer, its check or its stored
shape; a second model call; a direct mode for the Brain views or the Builder's assistant.

## What to build (the recommended answers applied; the coordinator corrects it with the answers)

1. **The setting** `assistant.direct` (`platform_settings.REGISTRY`, installation scope, kind `choice` with
   `("aus", "an")`, fallback `aus`, env `ASSISTANT_DIRECT`, as `assistant.show_unchecked`; O-15). Label «Direkte
   Antworten erlauben (ohne Quellen)»; the help says what «Direkt» is, that its answers are not checked and carry no
   source, and what leaves the installation. Read through the Resolver on every request (one function, e.g.
   `assistant_routes.direct_released()`, beside `show_unchecked`; whatever cannot be read counts as off).
2. **The switch in the box** (`ask.html`'s `ask_box`, so start page and chat page cannot drift): while released and
   the assistant on, a two-state control named **`answer_mode`** with the values **`sources`** («Mit Quellen») and
   **`direct`** («Direkt») (O-10), in the bottom row beside the picker, before the send button. Without JavaScript two
   radios (a `fieldset` with a visually hidden legend «Antwortweise»); with `ask.js` a segmented pill in the Builder's
   quiet look (tokens only, PMVP-13). It is never a submit button (PMVP-27's frozen test counts one). On the start page
   «Mit Quellen» is checked; on a chat page the way of the chat's last answered round (O-1). With every provider
   (O-7), also with `knovas`, where there is no picker. Not released: nothing of it is drawn.
3. **The server's check** (`POST /fragen`, `POST /fragen/<id>`): after the token check and the model check, read
   `request.form.get("answer_mode")`. Absent or empty: `sources`. `sources`: as today. `direct` while released: the
   direct answer. Anything else, or `direct` while not released: **400** with the page, the question back in the box,
   the message «Direkte Antworten sind nicht freigegeben.» (O-11; the status is pinned, the text is not), **before**
   anything is searched, asked, granted or stored; logged `status=direct_refused`, never the value sent. The checked
   way goes to the service factory as the model does: `g.assistant_direct = True`, the factory still called with no
   argument (PMVP-23's frozen fakes).
4. **The direct service** (a new module `src/assistant/direct.py`, `DirectService.answer(question, history=()) ->
   Reply`, never raises). `make_service(..., direct=False)` gains the flag; `install_assistant`'s `build_service`
   passes `g.get("assistant_direct")`. With it, `make_service` returns the `DirectService` over the generate of the
   provider in force (`knovas`: `make_generate`; `anthropic`: `make_anthropic_generate` with the chosen model;
   `knovas_llm`: `make_knovas_llm_generate` with the chosen model, the pseudonym and usage), whatever `assistant.mode`
   says (O-7): no search, no `read_text`, no tool, no gateway key. `AsTheAssistant` wraps it as every service (the Core
   call carries the assistant's claim). It:
   - builds the messages: the instruction of O-2 as the system instruction; the chat so far as earlier turns
     (`history_of`, O-3), fitted newest first into the prompt budget (`service.DEFAULT_PROMPT_BUDGET_BYTES`, the Core's
     limits `CORE_MAX_*`); the question last, unchanged;
   - calls `generate(system_instruction=…, messages=…, max_tokens=DIRECT_MAX_TOKENS)` once, within the answer's
     deadline (`in_time`, PMVP-24); busy and failed as today (`BUSY_TEXT`, `FAILED_TEXT`), nothing stored;
   - takes the text as it is: no check, no statement parsing; `strip_thinking` where the provider leaves thinking;
     NUL removed; white space at the ends trimmed; empty → `failed` (O-6); longer than `DIRECT_MAX_CHARS` (20,000)
     → cut at a word with «…» and `cut=True` (O-5);
   - returns `Reply(status="direct", message=<text>)` (or a new small result type the route maps; the route's
     `STATUSES` check accepts it). It never sets passages, sentences, graph or unchecked.
5. **The route** (`assistant_routes.py`): `direct` joins `STORED_STATUSES` (a direct round becomes the chat as an
   answer does: 303 to `#runde-N`); `granted()` grants nothing for it (it has no passage). `stored_answer` writes
   `{"v": 1, "status": "direct", "text": <text>, "cut": <bool>}` with **no references** (O-6); `stored_reply` reads it
   back; a stored direct answer that does not parse is drawn as `stored` today. `history_of` passes a direct round as
   its text. `chat_turns` / `ShownTurn` carry it (status `direct`, `message` the text). The chat page's switch
   defaults to the last answered round's way (O-1). Log lines: see O-9.
6. **The answer on the page** (`ask.html`, macro `answer(t)`): status `direct` draws the assistant speaking, as the
   reply box does: «Knovas Assistent» and, beside it, the notice **«Direkt vom Modell · ohne Quellen, nicht
   geprüft»** (O-12) above the text; the text as plain text, autoescaped, its line breaks kept (`white-space:
   pre-line` in `ask.css`), no Markdown, no link, no chip, no quote, no source list, no «ausgelassen» line; a muted
   «Antwort gekürzt» under a cut answer. Never a model's name. The notice stands on every direct round, also when the
   chat is opened again.
7. **While waiting** (`ask.js`, O-13): with «Direkt» chosen the waiting line's first text says «Der Knovas Assistent
   fragt das Sprachmodell …» (not "sucht in Ihren Quellen und prüft"), and the skeleton draws no source chips.
8. **Logs** (POST-04, O-9): the route's line of each question and follow-up gains `mode=sources|direct`; a direct
   line names status, stored, `chars=<n>`, `cut=0|1`, `history=<n>`, `model=<id>`; `DirectService` logs counts,
   bytes and durations only. Never a question, an answer, a history turn.
9. **Cards and pages**: the assistant's card (the switch, the field `answer_mode`, N-n "a direct question is refused
   unless released, before anything is asked", P-n "a direct answer searches nothing and sends no passage", the stored
   shape), its rendered page, `boundaries.yaml` if the module list changes; `src/assistant/README.md` (a section
   «Direkt»); management pages: `assistant.md` (what a person can do: «Direkt»; the "Where it stands" row),
   `data-protection.md` (a row per provider for «Direkt»: what leaves, see Risks), `README.md`'s status row.

## Rules

1. **The server decides the way.** The switch is a convenience; released or not is read from the settings at the
   moment of the request; a direct request while not released is refused, never quietly answered with sources.
2. **Nothing of the documents is read for a direct answer**: no search, no `read_text`, no tool, no grant, no source
   route. The language model receives the instruction, the chat so far (O-3) and the question; never a passage, a
   quote, a pointer or a title.
3. **No change** to the checked answer, its instruction, its check, its stored shape, its history and search text, or
   the model picker's behaviour. A POST without `answer_mode` is exactly today's (RB-6/7's and PMVP-23's frozen tests
   post without it).
4. **Frozen fakes keep working**: the service factory is called with no argument; `answer(question, history=(), *,
   search_text=None)` is how the pages call the checked service. A direct request never calls a checked service.
5. **Text stays text**: autoescape; nothing marked safe; the model's text is never parsed as HTML or Markdown.
6. **PMVP-13**: no new stylesheet; rules in `ask.css`; no literal colour, no negative letter-spacing, dark-mode
   tokens.
7. New `.py` files ASCII-only (`scripts/check_ascii_py.py`), umlauts as `\u` escapes.
8. Nothing at 390 px scrolls sideways (the box with picker and switch, a long direct answer).

## Risks

- **An unchecked answer in a product whose promise is checked answers.** The product's claim is "every statement has
  a word-for-word source". A direct answer has none and may be wrong, invented or out of date. Mitigations: off by
  default and released by an administrator for the whole installation; «Mit Quellen» is the start page's default; the
  notice above every direct round, also in the history and in screenshots of a demo; no chip, quote or link that
  could look like evidence; the instruction tells the model it sees no document. Residual: a person copies a direct
  answer into her work as if it were checked. The decision accepts this for tests, demos and general use; the help
  text and `assistant.md` say it.
- **What leaves the installation.** For a direct question: the direct instruction, the question and the chat so far,
  to the provider in force (the Core; Anthropic; the language model Knovas hosts, with the person's pseudonym). No
  passage, quote, pointer or title. But "the chat so far" holds the **statements of earlier checked answers**, which
  are taken from documents (short, checked; as today with sources, DEC-0086), and earlier direct answers. So a
  direct follow-up in a checked chat sends document-derived statements again. `data-protection.md` gets the rows.
- **Prompt injection** is moot without passages (no document text reaches the model, no tool can be called, nothing
  is read or granted). What remains: the person's own question can steer the model (her own answer only), and the
  model **may invent facts about the firm** (matters, people, deadlines) that look plausible. The instruction forbids
  it and says to point to «Mit Quellen»; nothing can enforce it, because nothing checks the text.
- **The model's name.** The page signs «Knovas Assistent», but the model's own text may say "I am Claude": the
  instruction carries today's rule (never name the model or vendor), not enforceable without a check. Accepted, or a
  small filter as a follow-up (O-2).
- **Cost and load.** Anthropic's provider forces at least 8,000 output tokens per request (`ANTHROPIC_MIN_MAX_TOKENS`);
  a direct answer can be long. The cut at 20,000 characters bounds what is stored and shown, not what is paid. Usage
  is counted for `knovas_llm` only, as today.
- **Mode confusion.** O-1's preselection keeps a person in «Direkt» after a direct round; the switch's state is
  visible in the box and every answer says how it was made.

## Open questions (with the drafter's recommendation)

- **O-1, per question or per chat.** (a) per question, the start page «Mit Quellen», a chat page always «Mit Quellen»
  again (as the model, O-4 of PMVP-27); (b) per question, a chat page preselects the way of the chat's last answered
  round; (c) per chat, fixed by its first question. **Recommended: (b).** Mixed chats allowed (a person checks a
  direct claim with «Mit Quellen» in the same chat); "Switch per chat" read as "the chat keeps its way until the person
  changes it"; derived from the stored round, so nothing new is stored. The sidebar's list shows no marker. Pinned:
  `test_on_a_chat_page_the_way_of_the_last_round_is_chosen`.
- **O-2, the instruction.** **Recommended:** an instruction of its own (under the Core's 4,000 bytes), e.g. "You are
  the Knovas Assistent of this firm. In this mode nothing was searched and you see none of the firm's documents.
  Answer from general knowledge, in the language of the question (in German, say Sie), in plain text without Markdown.
  If asked about the firm's documents, matters, people, deadlines or facts, say that you cannot see them in this mode
  and suggest «Mit Quellen»; never invent them. Never name the AI model or vendor; if asked, say you do not disclose
  it." Yes, it may say it cannot see the firm's documents. Pinned: the instruction does not ask for checked
  statements (`test_the_direct_instruction_does_not_ask_for_checked_statements`).
- **O-3, the history.** **Recommended:** every earlier round goes along as `history_of` gives it today: a question as
  typed; a checked answer as its statements' text, one per line (never a quote, a passage, a title); a `no_answer` as
  its reply; a direct answer as its text. Fitted into the prompt budget, oldest dropped first, the newest pair kept
  (the service's fitting). A checked round after a direct round gets the direct round in its history too (the check
  still guards every statement; its search text stays PMVP-23's). Pinned: two follow-up tests.
- **O-4, the output form.** **Recommended:** plain text, escaped, its line breaks kept; no Markdown and no HTML (the
  characters stay as written); the instruction asks for plain text. A safe Markdown subset (paragraphs, lists, bold)
  is a follow-up if the founding engineer wants it. Pinned: `test_the_direct_answer_is_text_escaped_with_its_lines`.
- **O-5, a length cap.** **Recommended:** `max_tokens` 1,536 for `knovas` and `knovas_llm` (the hosted model's 8,192
  context with the 14,000-byte prompt budget), Anthropic's own floor of 8,000 as today; what is stored and shown is cut
  at **20,000 characters** at a word with «…» and a muted «Antwort gekürzt». Pinned: the 20,000.
- **O-6, the stored form.** **Recommended:** a new stored status `direct`: `{"v": 1, "status": "direct", "text": …,
  "cut": …}`, no references, no model; owner only, deleted with the chat and after 90 days like every chat (D3, no
  change to the job). An empty answer is `failed` and stores nothing; busy and failed as today. Pinned: stored with no
  reference and no model, shown again, the 90 days, empty stores nothing.
- **O-7, providers and Brain modes.** **Recommended:** all three providers (`knovas` through
  `/secured/llm/generate` with the assistant's claim; `anthropic`; `knovas_llm` with the pseudonym and its usage
  counted as before). «Direkt» **bypasses** `brain_mcp` and `brain_graph`: no tool, no MCP connector, no gateway key
  is sent. The model picker applies, and a model that is not allowed is refused as in PMVP-27. Pinned: one test per
  provider, the two Brain modes, the picker.
- **O-8, who may use it.** **Recommended:** every signed-in person of the installation once released; no role check
  (the founding engineer's "general use"). A per-role release is a later item.
- **O-9, logs.** **Recommended:** the route's line of every question and follow-up gains `mode=sources|direct`; the
  direct line: `status=direct stored=yes chars=<n> cut=0 history=<n> model=<id>`; never text. Pinned: a line holds
  `mode=direct`; none holds the question, the answer or a passage.
- **O-10, the field.** **Recommended:** `answer_mode` with `sources` and `direct` (English, as `question` and
  `model`; not `mode`, which is `assistant.mode`'s word). Absent or empty: `sources`. Any other value is refused with
  400, released or not. Pinned (the name and the values are constants at the head of the test).
- **O-11, the refusal.** **Recommended:** «Direkte Antworten sind nicht freigegeben.» for `direct` while not
  released and for an unknown value; 400, the question back in the box; the order token → model → way, all before
  anything. Pinned: the status, not the text.
- **O-12, the notice.** **Recommended:** «Direkt vom Modell · ohne Quellen, nicht geprüft» as the label beside
  «Knovas Assistent» above the text (as «Hinweis – ohne Quelle» stands over a reply), in the muted warning tone of the
  tokens. Pinned: the words "Direkt vom Modell" and "nicht geprüft", above the text, «Knovas Assistent», no model's
  name.
- **O-13, waiting and skeleton.** **Recommended:** with «Direkt» chosen, the waiting line's first text «Der Knovas
  Assistent fragt das Sprachmodell …» and a skeleton without source chips; the later texts (20 s, 170 s) unchanged.
  Not pinned (script behaviour); checked in the browser walk.
- **O-14, the class.** **Recommended: sensitive** (an unchecked path, what the model receives, a new setting); no
  migration, no secret.
- **O-15, the setting.** **Recommended:** `assistant.direct`, «Direkte Antworten erlauben (ohne Quellen)», choice
  `aus`/`an`, default `aus`, env `ASSISTANT_DIRECT`; a warning line under it on the settings page like the Brain
  modes' ("Antworten ohne Quellen werden nicht geprüft"). Pinned: the key, admin only, off by default, installation
  scope.
- **O-16, data protection and docs.** **Recommended:** `data-protection.md` gets «Direkt» rows (per provider: the
  direct instruction, the question and the chat so far, never a passage; with `knovas_llm` the pseudonym; only while
  released and chosen); `assistant.md` a bullet "Ask directly" with the risk in plain words. In this item's change.

## The draft test (`P/tests/test_pmvp28_direct_acceptance.py`)

34 tests in five groups. Seams: the conftest fixtures (`workbench_app`, `member_client`, `admin_client`,
`platform_db`, `fake_graph`); the box tests use a fake service of PMVP-23's shape; every answer test runs the real
service of its provider and records what the model would receive (`anthropic`: `providers._sdk_client` replaced;
`knovas_llm`: the fake client's `hosted_llm_request`, answering with PMVP-26's fake payload; `knovas`: the fake
client's `llm_generate`). «Direkt» is released in most tests through the env pin `ASSISTANT_DIRECT=an` (a fixture
that cannot fail before the feature exists); the settings page is tested on its own. On 2026-12-01 against
`feat/pmvp-28` @ `58735179`: **34 collected, 29 fail, 5 pass, no errors**; every failure for a reason this order
removes.

| Group | Tests | Today |
|---|---|---|
| 1 the switch | released: both states and their labels, never a second submit (start, chat); «Mit Quellen» chosen on the start page; not released: no switch (start, chat); the search page never offers it; switched off: 404 and nothing; only an administrator releases it; the settings entry, off by default | 5 fail (no control; `Unbekannte Einstellung 'assistant.direct'`); 4 pass: the not-released, search-page and switched-off pins (today's behaviour, kept on purpose) |
| 2 refused | not released: a direct question and a direct follow-up → 400, nothing searched, asked or stored; an unknown way (4 values) → 400 even when released (O-10); without the field the checked answer | 6 fail (the field is ignored: 303 and a search); 1 passes (the checked answer as before, kept on purpose) |
| 3 a direct answer | nothing searched, no passage/quote/pointer/title, no tool; the instruction asks for no statements (O-2); the plain text shown unchecked under «Knovas Assistent» with the notice above it, no reference, link or source list; escaped, lines kept, no Markdown (O-4); cut at 20,000 (O-5); the picker's model, a model not allowed refused; the Brain modes bypassed (2, O-7); `knovas_llm` with its usage counted; the Core | 10 fail (searched; the JSON instruction; the plain text dropped by the check; `brain_graph` sends tools, `brain_mcp` fails without its gateway key) |
| 4 the chat | stored with no reference and no model, shown again with the notice; a mixed chat marks only its direct round; a direct follow-up sends the chat so far without quote or passage (O-3), and an earlier direct answer; the last round's way chosen (O-1); deleted after 90 days; an empty answer stores nothing (O-6) | 7 fail |
| 5 logs | a line says `mode=direct`, none holds the text (O-9) | 1 fails |

## Frozen tests this change meets (the builder never edits them)

- `test_pmvp27_ask_and_search_acceptance.py`: the box has exactly one submit button and the field, picker and send
  button in that order (the switch must be radios or a select, not a button); the model is stored nowhere (a direct
  round stores none either); the search page has no ask form; with `knovas` no `model` control (the switch's name is
  `answer_mode`).
- `test_pmvp23_chats_followups_acceptance.py`: the fake factory `lambda: fake`, `answer(question, history=(), *,
  search_text=None)`; posts without `answer_mode`; the stored shape of a checked answer; owner-only 404s; delete.
- `test_rb67_agents_acceptance.py`: `POST /fragen` without `answer_mode`, provider `knovas`, 200 or 303; off 404.
- `test_pmvp20_statements_acceptance.py`, `test_pmvp21_chats_acceptance.py`: the checked service and the chat store
  unchanged.
- `test_pmvp13_brand_acceptance.py`, `test_pmvp13_theme_acceptance.py`: no new stylesheet, tokens only, dark mode.

**Non-frozen tests the change may break** (the builder updates them, keeps what each checks, lists them in the notes):
`test_assistant_page_static.py` (the box macro), `test_assistant_waiting_pages.py` (the waiting texts in `ask.js`),
`test_assistant_chats_routes.py` (stored shapes, `STORED_STATUSES`), `test_assistant_core.py` (`make_service`),
`test_assistant_start_page.py`, `test_settings_assistant.py` (if the set of entries is pinned).

## Files you may change

- `P/src/assistant/direct.py` (new), `P/src/assistant/core.py` (`make_service`'s `direct` flag),
  `P/src/assistant/providers.py` (constants of «Direkt», if any), `P/src/platform_settings.py` (the entry),
  `P/src/assistant/service.py` **only** to give the history fitting a public name, no change of behaviour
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
   released; a direct question from the start page; a direct follow-up in a checked chat; the mixed chat reopened; the
   waiting line and skeleton in «Direkt»; a long answer cut; at 1440 and 390 px nothing scrolls sideways. Screenshots
   outside the repository (say where).
3. Card checks clean (`card check`, `card render --check`, `map-check --scope touched` against `feat/pmvp-13-26`).
4. Commits `PMVP-28: …`, ending with the co-author line. Not pushed unless the coordinator says so. No pull request.

## Builder's notes

(empty until the build)
