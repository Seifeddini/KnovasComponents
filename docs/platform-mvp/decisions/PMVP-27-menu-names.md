# The Workspace menu's names: «Assistent» and «Dokumentensuche» (PMVP-27)

**Decided by the founding engineer, 2026-11-30, after seeing PMVP-27's build.** Applied by the coordinator.

## Why

PMVP-27 gave the Workspace two entries, «Fragen» (`/fragen`, the Knovas Assistent's chat) and «Suchen» (`/`, the
classic document search). Seen in the Platform, the two words did not say which is which. The founding engineer:
"Suchen sollte irgendwie konkret sein Dokumentensuche, dass man weiss einfach herkömmliche Suche und Fragen sollte
sein irgendwie ein neuer Chat oder so". From three proposals he chose: «Assistent» and «Dokumentensuche», the link
under the menu «+ Neuer Chat».

## What changes

- `templates/_sidebar.html`: the entries' names and the link's text. Addresses (`/fragen`, `/`), order, icons
  (chat, search), the name before its icon in the markup and the current entry stay.
- Two frozen tests, by the coordinator on that decision:
  - `P/tests/test_pmvp27_ask_and_search_acceptance.py`: the docstring's point 1 and a note in its head; the names in
    `test_the_workspace_menu_holds_fragen_then_suchen`, `test_each_entry_carries_its_icon` and
    `test_switched_off_the_menu_holds_suchen_alone_and_there_is_no_start_page`; «+ Neuer Chat» in
    `test_neue_frage_stands_after_the_menu_and_leads_to_the_start_page`. Test names stay (they name the routes).
  - `P/tests/test_pmvp11_navigation_acceptance.py`: the docstring's point 2 and its head; the two names in
    `test_the_workspace_menu_holds_fragen_and_suchen_and_nothing_else`.
  - Their new blob ids are in `docs/platform-mvp/frozen-tests.txt`.
- Non-frozen tests that read the names: `test_shell_nav_partial.py`, `test_assistant_chats_list.py`,
  `test_assistant_chats_routes.py`.
- Cards and management pages: the current names; the decision logs keep the earlier rows and add this one.

`P` = `KnovasPlatform/components/docbridge_integration`. The send button keeps the word «Fragen».

## Then: «+ Neuer Chat» at the top (founding engineer, 2026-11-30)

"mache zwischen neuer Chat und den Verläufen einen kleinen fast transparenten Strich, ebenfalls den neuen Chat
Button zuoberst". «+ Neuer Chat» now stands at the top of the Workspace's sidebar, above the menu and outside any
`<nav>` (the first `<nav>` stays the menu); the chats follow the menu after a faint line (the border colour at 55 %).
In a narrow window the button stands in the top row beside the logo. Frozen change: in
`test_pmvp27_ask_and_search_acceptance.py` point 1 says "above the menu", and the test
`test_neue_frage_stands_after_the_menu_and_leads_to_the_start_page` became
`test_neuer_chat_stands_above_the_menu_and_leads_to_the_start_page`, its last line asking for the link before the
menu. A person without chats sees the button and no chat block.

## Then: the start page greets by name (founding engineer, 2026-12-01)

"zwischen Titel und Chat-Eingabe etwas Abstand und der Text: Hey <Name des Users>, was möchtest du wissen?". The
title is «Hey <first name>, was möchtest du wissen?», the first word of the person's display name (`users.display_name`),
«Hey, was möchtest du wissen?» without one; 24px more room under it. Frozen change in
`test_pmvp27_ask_and_search_acceptance.py`: `START_TITLE` is the part after the greeting, and
`test_the_start_page_has_its_title_and_one_box` asks for one `<h1>` that is "Hey", an optional name and that part.
The rest of the Platform still says «Sie»; only this title says «du», as he wrote it.

Later the same day the founding engineer chose «Sie» throughout ("Alles auf Sie zurück"): the title is «Guten Tag
<first name>, was möchten Sie wissen?», «Guten Tag, was möchten Sie wissen?» without a name. Frozen change: the
test's `START_TITLE` and the greeting word in `test_the_start_page_has_its_title_and_one_box`.
