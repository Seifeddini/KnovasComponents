# Work order PMVP-27: «Fragen» and «Suchen» apart; a chat start page; a real model picker; no browser dialog

**State: drafted 2026-11-30 (work order and acceptance test); the founding engineer answered the open questions the
same day ("Decisions of 2026-11-30, founding engineer"); the test finalized as a draft, not frozen, not built.** The
coordinator applies the PMVP-11 change and freezes; only then a builder starts.

| | |
|---|---|
| Item | PMVP-27 (named by the founding engineer on 2026-11-30; no Jira key yet); plan `FEAT-2026-11-19-platform-mvp` W-01 (the box) and W-03 (the answer page), reworked; contract L2-PLATFORM-ASSISTANT (N-1, N-2, POST-01, POST-04, POST-06) and L2-PLATFORM-SHELL (POST-01) |
| Bet | `BET-2026-11-platform-mvp` |
| Class | **sensitive** (the founding engineer, O-10): it changes the Workspace's navigation (PMVP-11 was sensitive), what the server takes from the form and hands the language model (the model), and adds two installation settings. **No migration** (the model is not stored: "nothing else about the answer, its check or storage changes"); no secret, no change to access rules. If the work needs a migration, stop and write why under "Builder's notes" |
| Depends on | PMVP-22a (ask page), PMVP-23 (chats), PMVP-24 (waiting), PMVP-25 (switch, provider, model), PMVP-26 (`knovas_llm`), PMVP-13 stage a (the Builder's parts; its rule of `0353343c`: a menu entry's name before its icon in the markup, CSS draws the icon first): all on `feat/pmvp-13-26` |
| Branch / worktree | `feat/pmvp-27` from `feat/pmvp-13-26` (with `0353343c` merged), worktree `.worktrees/pmvp-27` |
| Visual contract | `docs/platform-mvp/reference-screens/08-fragen.png`, the founding engineer's reference screen of 2026-11-30 (a chat app: «What's on your mind today?» centred, one large message box, its tools at the bottom left and the send button at the bottom right, the model picker «Model 2.5»), filed on 2026-11-30 beside the founder's package of 17 November (the folder's `README.txt` is the founder's and is not changed; it does not list this file). The tools at the bottom left and the suggestion chips under the box are not part of this item. The Builder's dialog (`.b-dialog`, `static/css/builder/builder.css`) for the confirmation |
| Card | `docs/components/L2-platform-assistant.card.yaml` (the start page, the picker, the confirmation), `L2-platform-shell.card.yaml` (the menu, the shared dialog part); cards first (DEC-0068) |
| Acceptance tests | `P/tests/test_pmvp27_ask_and_search_acceptance.py`, **DRAFT** (59 tests; see "The draft test"). `P` = `KnovasPlatform/components/docbridge_integration` |
| Frozen test changed | `P/tests/test_pmvp11_navigation_acceptance.py` pins "the workspace menu holds only the search". The founding engineer chose the option that replaces it; the proposed change (exact lines) is `docs/platform-mvp/decisions/PMVP-27-pmvp11-change.md`, applied by the coordinator, never by the builder |

## Goal

Asking and searching are two things with two entries. «Fragen» opens a chat with the Knovas Assistent: a page with a
centred question and one large message box, a model picker at its bottom left and the send button at its bottom
right, as in a chat app. «Suchen» is the classic document search and nothing else. A person chooses among the models
an administrator allowed; the server answers with that model and refuses any other. Deleting a chat asks in a Knovas
dialog, never in the browser's own.

## Decisions (founding engineer, 2026-11-30)

He finds the split between the classic Knovas search and the LLM-based asking confusing and wants it broken up, and
the chat interface extended, after a reference screen (a chat app: in the main area, centred horizontally and
vertically, a title like "What's on your mind today?", under it one large message box with a row at its bottom: tools
at the left, the send button at the right; a model picker).

1. **Two menu entries** in the Workspace: «Fragen» (the chat with the Knovas Assistent) and «Suchen» (the classic
   document search), in this order, each with an icon from `templates/_icons.html` (`chat`, `search`). «Fragen»
   opens a new chat start page `GET /fragen`; «Suchen» is `/` (index). The current entry: «Fragen» on `/fragen`,
   `/fragen/<id>` and `/fragen/verlauf`; «Suchen» on `/`. With the assistant switched off: only «Suchen», and
   `GET /fragen` answers 404. «+ Neue Frage» and the chat list stay under the menu; «+ Neue Frage» leads to
   `GET /fragen`.
2. **The search page is only the search**: the «Fragen / Suchen» switch and the ask box leave `index.html`; the
   search works as before.
3. **The chat start page** (`GET /fragen`): title centred, under it the message field (multi-line), at its bottom
   row the model picker at the left and the send button at the right ("wie bisher": it still submits to
   `POST /fragen` with the form token). The chat page `/fragen/<id>` keeps its answers and puts the same field (with
   picker) at its foot for follow-ups.
4. **A real model picker**: an administrator decides on the settings page which models people may choose (a new
   setting, `assistant.models`, a list from the provider's offered models; default: the one model set today). The
   picker shows exactly those; with one allowed model it shows that model and offers no choice. The chosen model
   goes with every question (`POST /fragen` and the follow-up POST) and the server refuses a model that is not
   allowed (it never takes the browser's word); no model sent means the default. The answer is generated with the
   chosen model. Log lines name the model, never content. Nothing else about the answer, its check or storage
   changes.
5. **No browser dialog anywhere** ("und wenn ich ein Gespräch lösche sollte ein Knovas Prompt kommen, nicht vom
   Browser"). Deleting a chat («Gespräch löschen», today `window.confirm` in `static/js/ask.js` with the form's
   `data-confirm`) asks in a Knovas dialog: a shared part (a `<dialog>`-based confirm in the Platform's parts and the
   Builder's dialog look: title, the sentence, «Abbrechen» and a danger button «Löschen»; Escape and «Abbrechen»
   cancel, focus goes to the dialog and back). The same shared dialog replaces every other `window.confirm(` the
   Platform and the Builder use today: `static/js/point_cloud_mockup.js` (3), `static/js/builder/site.js` (2),
   `builder/sources.js` (2), `builder/component.js` (1). `experiments_common.js` already has its own confirm
   (`KX.confirm`, a dialog of its own); leave it, it does not call the browser's.

## Decisions of 2026-11-30, founding engineer (his answers to the open questions)

- **O-1, words.** The picker names the models: «Claude Opus 5.5», «Claude Sonnet 5.5», «Claude Haiku 5.5», «Claude
  Haiku 4.5» with `anthropic`; a Knovas LLM model by its name (`knovas-llm-v1`). Answers stay «Knovas Assistent».
  The rule on `management/assistant.md` says exactly that now. The start page's title is **«Was möchten Sie
  wissen?»**.
- **O-2, the provider `knovas` (the Core): no picker.** The bottom row holds the send button alone.
- **O-3, the provider `knovas_llm`:** an administrator releases the choosable models in a setting of its own,
  **`assistant.knovas_llm_models`**, as `assistant.models` does for Anthropic. The picker lists exactly the released
  models; the chosen one goes in the hosted model's request (`model`); a model not released is refused before any
  request; none sent means `assistant.knovas_llm_model`. «Verbindung testen» may show what the gateway offers
  (`GET /llm/v1/models`). A released name the gateway does not offer is the administrator's business: no live check,
  neither on saving nor on a question (the answer then fails as any refused request of PMVP-26 does).
- **O-4:** on a chat page the default is preselected. Nothing is stored (no model in the chat, the message or the
  browser).
- **O-5: (b).** When the default (`assistant.model`, `assistant.knovas_llm_model`) is not in the allowed list, the
  first allowed model is the default: first in the order the administrator wrote them.
- **O-6, the value's shape** (left to this order): kind **`text`** with a `check`, the registry's existing kind, so
  no new kind and no change to `platform_settings.js`. The value is the model names separated by commas, white
  space around them ignored, stored canonically as `name, name` (duplicates dropped, the administrator's order
  kept). The API takes exactly that (`POST /api/settings/platform` with `{"values": {"assistant.models": "a, b"}}`),
  which the draft test sends. Empty: the entry is removed and the default applies. Each name is checked: with
  `assistant.models` one of `providers.ANTHROPIC_MODELS`, with `assistant.knovas_llm_models` a name
  `providers.knovas_llm_model_problem` accepts. Env pins `ASSISTANT_MODELS`, `ASSISTANT_KNOVAS_LLM_MODELS`. The help
  text names the offered models.
- **O-7:** the confirmation page `GET /fragen/<id>/loeschen`, as drafted.
- **O-8:** the reference screen is filed as `reference-screens/08-fragen.png` (see the table above).
- **O-9:** the refusal's text «Dieses Modell steht nicht zur Auswahl. Bitte wählen Sie ein anderes.»; the status
  400 is pinned, the text is not.
- **O-10:** sensitive.

## What PMVP-27 does not do

The reference screen's tools at the bottom left (attachments, modes) and its suggestion chips; a model remembered
per chat or per person (O-4); a live check of a released Knovas LLM model against the gateway (O-3); a second model
call; renaming chats (W-10); the passage inside the document (PMVP-22b).

## What to build

1. **The menu** (`templates/_sidebar.html`, Workspace branch). The first `<nav>`: «Fragen» (`/fragen`, icon `chat`)
   then «Suchen» (`/`, icon `search`), each name **before** its icon in the markup (PMVP-13's rule; `shell.css`
   already draws the icon first). The search entry's word becomes «Suchen» (today «Suche»). The current entry:
   `active_nav == 'fragen'` marks «Fragen» (`aria-current="page"` and `active`), `'suche'` marks «Suchen»; the chat
   page, the page of all chats and the start page set `'fragen'` (today they set `'fragen'` and nothing matches it).
   With the assistant off, «Fragen» is not drawn. Read the switch through the context function the sidebar already
   has (`assistant_box_on` / `assistant_enabled`), never a second copy. The chats block stays after the menu and its
   `<script>`; «+ Neue Frage» goes to `url_for('assistant.start')` (or whatever the start page's endpoint is called).
2. **The search page** (`templates/index.html`): the box exactly as with the assistant off today (no form, no
   switch, no `name="question"`, the search button visible). `ask.css`/`ask.js` are no longer loaded there. The
   switch's code leaves `ask.js`.
3. **The start page** `GET /fragen` (the blueprint `assistant`, a new endpoint beside `ask`). 404 with the switch off
   or without personal accounts; signed out, the sign-in redirect as everywhere. It renders, in the Workspace,
   the title **«Was möchten Sie wissen?»** (O-1) as the page's one `<h1>`, centred horizontally and
   vertically in the main area, and under it one form `method="post" action="{{ url_for('assistant.ask') }}"`:
   the hidden `csrf_token`, a `<textarea name="question">` (grows with its text up to a few lines; Enter sends,
   Shift+Enter breaks the line; without JavaScript the button sends), then a bottom row with the picker at the left
   and the one send button at the right. PMVP-24's waiting line stays with the form. Opening the page asks nothing
   and stores nothing. Sending it is `POST /fragen` as today (303 to the chat).
4. **The chat page's box** (`ask.html`, the turns view): the same box at the foot of the chat, posting the follow-up
   to `url_for('assistant.follow_up', chat_id=…)`: `<textarea name="question">`, the picker, the send button. One
   template part for both boxes (a macro), so they cannot drift.
5. **The picker** is a real form control that works without JavaScript: `<select name="model">`, one `<option
   value="<model id>">` per allowed model, its text the model's label, the default `selected` (item 6). Labels
   (O-1): `claude-opus-5-5` «Claude Opus 5.5», `claude-sonnet-5-5` «Claude Sonnet 5.5», `claude-haiku-5-5` «Claude
   Haiku 5.5», `claude-haiku-4-5` «Claude Haiku 4.5»; a Knovas LLM model by its name. **With one allowed model**
   there is no control to choose: the label stands as text in the row (a hidden `model` input is allowed, not
   needed). **With the provider `knovas`** there is no picker and no model's name (O-2). On a chat page the default
   is chosen (O-4). Style it as the Builder's quiet select; no colour of its own (PMVP-13).
6. **The settings `assistant.models` and `assistant.knovas_llm_models`** (`platform_settings.REGISTRY`,
   installation scope, kind `text` with a check, env `ASSISTANT_MODELS` / `ASSISTANT_KNOVAS_LLM_MODELS`; O-6): the
   models people may choose with `anthropic` and with `knovas_llm`. Written on the settings page by an administrator
   (as every entry; the page's existing gate), as names separated by commas; any name the check refuses refuses the
   whole value (`SettingError`, 400) and nothing changes. Not set: the one model of `assistant.model` /
   `assistant.knovas_llm_model`. **The default** is that model when it is allowed, else the first allowed model
   (O-5). One place computes "the allowed models" and "the default" for the provider in force
   (`assistant/providers.py`, e.g. `allowed_models(settings)` and `default_model(settings)`; `knovas`: none, no
   default), read on every request; the picker, the server's check and the settings page's lines all use it. With
   `knovas_llm`, «Verbindung testen» may list what `GET /llm/v1/models` offers beside the released ones; nothing
   checks the released names against the gateway (O-3).
7. **The server's check.** `POST /fragen` and `POST /fragen/<id>` read `request.form.get("model")`. Absent: the
   default. Present and in the allowed list of the provider in force: that model. Anything else: **400** with the page and the message
   «Dieses Modell steht nicht zur Auswahl. Bitte wählen Sie ein anderes.» (O-9; the question stays in the box),
   **before** anything is searched, asked, granted or stored; logged as `status=model_refused`, never the value
   sent. The token check stays first (an expired form is 400 «Formular ist abgelaufen» as today).
8. **The answer with the chosen model.** The route hands the model to the service factory **without changing its
   signature or the service's**: PMVP-23's and PMVP-22a's frozen fakes are `lambda: fake` and
   `answer(question, history=(), *, search_text=None)`. Suggested: `g.assistant_model`, set by the route after the
   check, as `g.assistant_deadline` is today; `install_assistant`'s `build_service` passes it to
   `make_service(..., model=…)`, and `make_service` uses it in place of `settings.value(SETTING_MODEL)` for the three
   paths of `anthropic` (passages, «Brain-Werkzeuge», «Wissensgraph») and of `settings.value(SETTING_KNOVAS_LLM_MODEL)`
   for `knovas_llm`. Without it, the default of item 6. With `knovas`, a model sent is ignored or refused (see "Still
   open").
   `providers.make_anthropic_generate` keeps refusing a name outside `ANTHROPIC_MODELS`. The connection test on the
   settings page keeps testing `assistant.model`.
9. **Logs** (POST-04): the route's line per question names the model (`model=<id>`), as `providers` already does
   per call; never a question, statement, quote, passage or title.
10. **The Knovas dialog** (decision 5). A shared part: a Jinja macro in `_parts.html` (e.g.
    `confirm_dialog(id, title, text, action, confirm_label='Löschen')`) drawing `<dialog class="k-dialog"
    aria-labelledby=…>` with the title, the sentence, «Abbrechen» (`type="button"`, or `formmethod="dialog"`) and
    the danger button «Löschen» inside a `<form method="post" action=…>` with the hidden `csrf_token`; and one small
    script (`static/js/confirm_dialog.js` or inside an existing shared script) exposing
    `KnovasConfirm.ask({title, text, confirmLabel, danger}) -> Promise<boolean>` for scripts that build their dialog
    at run time. Opening moves focus into the dialog (to «Abbrechen»), Escape and «Abbrechen» cancel, closing
    returns focus to the control that opened it (`showModal()` gives the backdrop, the focus trap and Escape). The
    look is the Builder's `.b-dialog` (radius, scrim, buttons), through tokens only; in the Builder it may use
    `.b-dialog` itself.
    - **The chat page**: «Gespräch löschen» opens the dialog (title «Gespräch löschen», the sentence «Dieses
      Gespräch wird mit allen Antworten gelöscht. Das lässt sich nicht rückgängig machen.», «Abbrechen», «Löschen»);
      the dialog's form posts `POST /fragen/<id>/loeschen` with the token. **No form that posts the delete stands
      outside the dialog.** `ask.js` loses its `window.confirm`.
    - **Without JavaScript** (proposal; O-7): «Gespräch löschen» is a link to **`GET /fragen/<id>/loeschen`**, a
      confirmation page in the Workspace with the same title, sentence and form (and «Abbrechen» as a link back to
      the chat); with JavaScript the click is caught and the dialog opens instead. The page deletes nothing; another
      person's chat, a missing one and a malformed id give the same 404 as every chat address. The delete itself
      stays exactly PMVP-23's (`POST` with the token, owner only, 303 to `/`): **no extra confirmation field** on the
      POST, because PMVP-23's frozen test deletes with the token alone.
    - **Every other browser confirm** goes: `point_cloud_mockup.js` (3), `builder/site.js` (2), `builder/sources.js`
      (2), `builder/component.js` (1) ask through `KnovasConfirm.ask` with the same wording they use today (as title
      and sentence) and a danger button where they delete. No `confirm(`, `window.confirm(`, `alert(` replacement is
      needed beyond these; `KX.confirm` stays.
11. **The cards and pages**: the assistant's card (the operations `GET /fragen`, `GET /fragen/<id>/loeschen`, the
    model's line under `POST /fragen` and `POST /fragen/<id>`: N-3 "a model outside the allowed list is refused
    before anything is asked", P-n "the answer is generated with the chosen model"), the shell's card (the menu's
    two entries, the dialog part), their rendered pages, `boundaries.yaml`; card checks as in `PMVP-01.md`.
    `src/assistant/README.md` (the setting, the model's way). Management pages: `assistant.md` (what a person can do:
    «Fragen» and the start page, the picker; the earlier line "Customers see «Knovas Assistent», never a model's name"
    now reads as decided under O-1), `workspace-and-navigation.md` (the menu: two entries), `README.md`'s
    status row. The PMVP-22a lines on "one box with a switch" become history there.

## Rules

1. **The server decides the model.** The picker is a convenience; the list the server checks against is computed
   from the settings at the moment of the request. A model id never goes into a log line unless it was allowed.
2. **No change** to the answer, the check, what is sent besides `model`, the stored chat (no `model` key in the
   stored JSON, no column), the follow-up's history and search text, the deadline.
3. **Frozen fakes keep working**: the service factory is called with no argument; `answer(question, history=(), *,
   search_text=None)` is how the pages call the service; a POST without `model` is the default (RB-6/7's frozen test
   posts without one, with the provider `knovas`).
4. **The switch**: off, `GET /fragen`, `GET /fragen/<id>/loeschen` and every assistant address answer 404, and the
   menu holds «Suchen» alone.
5. **Hrefs and actions only from `url_for`** (FU-34). Text stays text (autoescape; labels and titles escaped).
6. **PMVP-13**: no new stylesheet (its frozen `test_every_stylesheet_is_accounted_for`); rules go into `ask.css`,
   `parts.css` or `shell.css`; no literal colour there, no negative letter-spacing, no token that stays light in dark;
   a new template that loads `style.css` includes `_theme.html` and the token files in PMVP-13's order.
7. New `.py` files ASCII-only (`scripts/check_ascii_py.py`), umlauts as `\u` escapes.
8. Nothing at 390 px scrolls sideways (the start page, the chat page with its box, the dialog).

## The draft test (`P/tests/test_pmvp27_ask_and_search_acceptance.py`)

59 tests in eight groups. Seams: the conftest fixtures (`workbench_app`, `member_client`, `admin_client`,
`alice_client`, `bob_client`, `platform_db`, `fake_graph`); page tests replace the service factory with a fake of
PMVP-23's shape; the model tests run the **real** service of the provider `anthropic` and replace only
`providers._sdk_client` (a recorder) and three context managers of the secured fake client, so the test reads the
`model` of the request Anthropic would get. The `knovas_llm` tests run the real service of that provider; the
secured fake client gets a `hosted_llm_request` that records the request and answers with PMVP-26's fake gateway's
payload (`tests/fake_knovas_llm.py`, `chat_payload`), as `test_assistant_usage_pages.py` does (PMVP-26's own tests
pin the wire over the HTTPS fake; the app's client in the conftest fixtures is `FakeGraphApi`, not the real client). What it pins and on which values is in the file's docstring. On
2026-11-30 against `feat/pmvp-27` @ `0353343c` (today's tree): **59 collected, 56 fail, 3 pass**, each failure for a
reason this order removes (the table below). It collects without errors.

| Group | Tests | Today |
|---|---|---|
| 1 menu | holds «Fragen» then «Suchen» (member, admin); icons `chat`/`search`, name before icon; current entry on `/`, `/fragen`, `/fragen/verlauf`, a chat; a page without an entry marks none; switched off «Suchen» alone and `GET /fragen` 404 (member, admin); «+ Neue Frage» after the menu, to `/fragen` (on `/` and `/fragen`) | 11 fail (menu `['/']`; `GET /fragen` 405; label «Suche»; «+ Neue Frage» to `/`); 1 passes: «Suchen» current on `/` (unchanged behaviour, kept on purpose) |
| 2 search page | no switch and no ask form; the search box the same with the assistant on and off | 2 fail (the ask form and switch are there) |
| 3 start page and the chat's box | signed out to sign-in; the title as the one `<h1>`, a textarea, one send button; the box carries the session's token; opening asks and stores nothing; sending the form as a browser does gives the 303; the chat page's box at its foot (textarea, token, picker) | 5 fail (`GET /fragen` 405; the chat's field is an `<input>`, no picker); 1 passes: signed out → 302 (the app's sign-in gate answers before the method check; right, a pin that must stay) |
| 4 picker | one allowed model: its label, no choice (start, chat); several: exactly those, the default chosen, field → picker → button (start, chat); not set: follows `assistant.model`; on a chat page the default is chosen after a question with another model, and no model id stands in the stored messages (O-4); a default outside the list gives way to the first allowed one, on the page and in the request (O-5); `knovas`: no picker (start, chat; O-2) | 9 fail (no start page; `assistant.models` unknown; the chat's field is an `<input>`) |
| 5b `knovas_llm` | not released: the one model of `assistant.knovas_llm_model` by its name; the picker lists exactly the released models, the default chosen (start, chat); the chosen model goes in the request's `model` (question and follow-up); none sent → `assistant.knovas_llm_model`; not released (`knovas-llm-v1-small`, `claude-opus-5-5`, `../etc`) → 400, no request, no search, no chat; releasing asks the gateway nothing and a released name is sent as it is; a name that cannot be a model's refused, a member refused (O-3) | 11 fail (`GET /fragen` 405; `assistant.knovas_llm_models` unknown) |
| 5 the server's model | the chosen model answers a question; a follow-up; no model → the default; not allowed (`claude-haiku-5-5`, `claude-3-opus`, `gpt-4o`) → 400, nothing searched, asked or stored; the same on a follow-up; a log line names the model, none holds the text | 8 fail (the setting is unknown; the field is ignored: 303 and the model asked) |
| 6 the setting | only an administrator changes it; a name not offered refused (three values); the settings API lists the entry | 5 fail (unknown setting) |
| 7 no browser dialog | no `confirm(` in any script or template (comments, `KX.confirm` and a function's declaration excluded): today 9 calls, exactly the list in decision 5; the chat page's delete in one `<dialog>` (sentence, «Abbrechen», one posting «Löschen», the token) and none outside; the dialog's form deletes and needs the token; without JS `GET /fragen/<id>/loeschen` asks and deletes nothing; another person's → 404 | 5 fail (9 calls; no dialog; `GET …/loeschen` 405) |
| guard | the labels name exactly `providers.ANTHROPIC_MODELS` | passes (a guard on the draft's constants) |

**Frozen tests this change collides with** (the builder never edits them):

- `test_pmvp11_navigation_acceptance.py`: its point 2 and `test_the_workspace_menu_holds_only_the_search` pin "the
  one entry is the search". It stays green with the assistant off (its default), but the decision replaces that pin;
  the coordinator applies `decisions/PMVP-27-pmvp11-change.md` before the freeze. Its "Suche" checks still hold for
  «Suchen» (a substring) and on the admin pages.
- `test_pmvp23_chats_followups_acceptance.py`: its fake service (`lambda: fake`, `answer(question, history=(), *,
  search_text=None)`), its delete with the token alone (`POST /fragen/<id>/loeschen`), the sidebar on `/` (the
  newest 20, `/fragen/verlauf`), and owner-only 404s. All must stay green unchanged (rules 3, item 10).
- `test_rb67_agents_acceptance.py`: `POST /fragen` without `model`, with the provider `knovas`, answers 200 or 303;
  with the assistant off 404.
- `test_pmvp13_brand_acceptance.py`: every menu entry carries an icon; no new stylesheet unlisted; no literal colour
  in the stage-a sheets; no negative letter-spacing; the token files' order in every template with `style.css`.
- `test_pmvp13_theme_acceptance.py`: every template with `style.css` sets the stored theme first; no light-only token
  in the stage-a sheets.
- `test_pmvp41_what_sees_acceptance.py`: reads a menu link's first text (hence the name before the icon).
- `test_pmvp20_statements_acceptance.py`, `test_pmvp21_chats_acceptance.py`: the service and the chat store are
  unchanged.

**Non-frozen tests the change breaks** (the builder updates them, keeps what each checks, and lists them in the
notes): `test_assistant_page_routes.py` (`test_get_is_not_a_question` pins 405 on `GET /fragen`; the box and switch
tests), `test_assistant_page_static.py` (the switch in `ask.js`, the form actions of `ask.html`),
`test_assistant_waiting_pages.py` (reads `askForm` on the search page), `test_assistant_chats_list.py` (line 68:
«+ Neue Frage» to `/`; line 117: the first `<nav>` «Suche» alone), `test_assistant_chats_routes.py` (line 379: the
delete form with `data-confirm`), `test_shell_nav_partial.py` (line 108: «Suche»), `test_shell_nav_links.py` (the
menu's entries), `test_settings_assistant.py` (`test_the_four_entries…`, `test_the_page_and_the_assistant_name_the_same_entries`
if the set of entries is pinned), and any Builder test that clicks through a `window.confirm`.

## Files you may change

- `P/src/web_interface/assistant_routes.py`, `templates/ask.html`, `templates/index.html` (the box only),
  `templates/_sidebar.html` (the Workspace menu and «+ Neue Frage»), `templates/_parts.html` (the dialog macro),
  `static/js/ask.js`, a shared dialog script, `static/css/ask.css`, `parts.css`, `shell.css` (rules for these parts)
- `P/src/assistant/providers.py` (the allowed list and the default), `P/src/assistant/core.py` (`make_service`'s
  `model` argument and its four uses), `P/src/platform_settings.py` (the entries `assistant.models` and
  `assistant.knovas_llm_models`, kind `text` with a check), `P/src/web_interface/settings_routes.py` (only for
  «Verbindung testen» of `knovas_llm` listing the gateway's models, O-3)
- `static/js/point_cloud_mockup.js`, `static/js/builder/site.js`, `builder/sources.js`, `builder/component.js` (the
  confirms only) and the Builder's base template (to load the shared script)
- `P/src/web_interface/app.py`: only the `_CSRF_EXEMPT_ENDPOINTS` entry of a new form post, if any (none expected)
- your tests (`P/tests/test_assistant_start_*.py`, `test_confirm_dialog_*.py`), the non-frozen tests listed above as
  said
- the two cards, their pages, `docs/components/boundaries.yaml`; `P/src/assistant/README.md`;
  `docs/platform-mvp/management/assistant.md`, `workspace-and-navigation.md`, `README.md`'s row; this order's
  "Builder's notes"

## Files you must not change

The frozen files (`docs/platform-mvp/frozen-tests.txt`, and the PMVP-27 test once frozen), `P/tests/conftest.py`, `P/tests/fake_knovas_llm.py` (the PMVP-27 test reads its payload),
every migration, `P/src/assistant/service.py`, `check.py`, `conversation.py`, `P/src/identity/**`,
`P/src/knovas_client.py`, `static/js/experiments_common.js`, `P/src/brain_views/**`. If the work needs one of these,
stop and write the reason under "Builder's notes".

## Done when

1. The frozen PMVP-27 test green and unchanged (its blob id); the frozen `test_pmvp11_navigation_acceptance.py` (as
   changed by the coordinator), `test_pmvp23_chats_followups_acceptance.py`, `test_rb67_agents_acceptance.py`,
   `test_pmvp13_brand_acceptance.py`, `test_pmvp13_theme_acceptance.py`, `test_pmvp41_what_sees_acceptance.py`,
   `test_pmvp20_statements_acceptance.py`, `test_pmvp21_chats_acceptance.py` green; `tests/test_assistant_*.py`,
   `tests/test_settings_*.py`, `tests/test_shell_*.py`, `tests/test_builder_*.py` green; the frozen check all OK.
   **Do not run the whole suite.** Own test database `knovas_platform_test_pmvp27`, one pytest process at a time.
2. In the browser (headless Chrome, the real app, a fake service, a database of its own, not the test one): the menu
   on `/`, `/fragen` and a chat; the start page (centred title, the box, the picker with one and with three models);
   a question sent with a chosen model; a follow-up; the delete dialog opened, cancelled by Escape and by «Abbrechen»
   (focus back on «Gespräch löschen»), then confirmed; the same without JavaScript (the confirmation page); one
   Builder confirm through the shared dialog; at 1440 and 390 px nothing scrolls sideways. Screenshots outside the
   repository, beside the founding engineer's reference screen (say where).
3. Card checks clean (`card check`, `card render --check`, `map-check --scope touched` against `feat/pmvp-13-26`).
4. Commits `PMVP-27: …`, ending with the co-author line; `feat/pmvp-27` pushed. No pull request.

## Still open (small; the coordinator decides at the freeze or leaves them to the builder's notes)

- **A model sent with the provider `knovas`** (which has no picker): ignored, or refused with 400 like any model not
  allowed. Recommended: refused (one rule: the server takes no model it did not offer). Not pinned.
- **Where «Verbindung testen» shows the gateway's list** for `knovas_llm` (O-3 says "may"): under the settings entry
  of `assistant.knovas_llm_models`, as plain names. Not pinned.

## Builder's notes

(empty: not built)
