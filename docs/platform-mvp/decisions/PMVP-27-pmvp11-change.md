# Proposed change to a frozen test: PMVP-11's "the workspace menu holds only the search" (for PMVP-27)

**For the coordinator** (2026-11-30). Not applied. A builder never applies it; the coordinator does, before PMVP-27's
test is frozen, and then writes the file's new blob id into `docs/platform-mvp/frozen-tests.txt`.

## Why

`P/tests/test_pmvp11_navigation_acceptance.py` (frozen, blob `ba3707d2e7f6181f9b7613ee1b7bc5d2e1fd6161`) pins, in its
point 2 and in `test_the_workspace_menu_holds_only_the_search`, "Workspace (`work`): the one entry is the search"
(the founder's "Hide, place later" of 2026-11-20). The founding engineer decided on 2026-11-30 (PMVP-27, decision 1):
two entries, «Fragen» (`/fragen`) and «Suchen» (`/`), in this order; with the assistant off «Suchen» alone. He chose
the option that **replaces** the pin rather than leaving it to hold by accident.

What happens without the change: the PMVP-11 file stays green, because its app has the assistant off (the setting's
default) and «Suchen» contains «Suche». It would then pin a menu that only exists while the assistant is off, and an
installation or a developer with `ASSISTANT_ENABLED=true` in the environment would see it fail. The change makes the
switch explicit and pins both states. PMVP-27's own test pins the details (icons, the current entry, «+ Neue Frage»).

`P` = `KnovasPlatform/components/docbridge_integration`. Line numbers are those of blob `ba3707d2`.

## The change

### 1. The docstring, lines 5 to 6 (one line added after them)

Old:

```
FROZEN. Written by the coordinator before the build; a builder never edits this file. Its git blob id is in
docs/platform-mvp/frozen-tests.txt.
```

New:

```
FROZEN. Written by the coordinator before the build; a builder never edits this file. Its git blob id is in
docs/platform-mvp/frozen-tests.txt. Changed by the coordinator on 2026-11-30 for PMVP-27 (the founding engineer's
decision: the Workspace menu holds Fragen and Suchen); point 2 and two tests below.
```

### 2. The docstring, point 2, lines 13 to 14

Old:

```
2. Workspace (`work`): the one entry is the search. Founder, 2026-11-20: Cortex, Experimente, Eigene Ansichten,
   Einstellungen and Feedback get no entry until a later item places them; their addresses answer as before.
```

New:

```
2. Workspace (`work`): "Fragen" (/fragen, the Knovas Assistent) and "Suchen" (/), in this order; with the assistant
   off, "Suchen" alone (founding engineer, 2026-11-30, PMVP-27; it replaces "the one entry is the search").
   Founder, 2026-11-20: Cortex, Experimente, Eigene Ansichten, Einstellungen and Feedback get no entry until a
   later item places them; their addresses answer as before.
```

### 3. A fixture, inserted after `urls` (after line 44, before `def _page`)

New (two blank lines before and after, as the file's style):

```
@pytest.fixture
def assistant(monkeypatch):
    """The Knovas Assistent's switch, pinned by the deployment's variable (PMVP-25): assistant(True) or (False)."""

    def switch(on):
        monkeypatch.setenv("ASSISTANT_ENABLED", "true" if on else "false")

    return switch
```

### 4. `test_the_workspace_menu_holds_only_the_search`, lines 88 to 95

Old:

```
@pytest.mark.parametrize("who", ["member_client", "approver_client", "admin_client"])
def test_the_workspace_menu_holds_only_the_search(who, urls, request):
    html = _page(request.getfixturevalue(who), urls["index"])
    assert _area(html) == "work"
    assert _hrefs(_nav(html)) == [urls["index"]]
    assert "Suche" in _text(_nav(html))
    for word in HIDDEN_WORDS:
        assert word not in _text(_nav(html)), f"{word} has an entry"
```

New:

```
@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("who", ["member_client", "approver_client", "admin_client"])
def test_the_workspace_menu_holds_fragen_and_suchen_and_nothing_else(who, on, assistant, urls, request):
    assistant(on)
    html = _page(request.getfixturevalue(who), urls["index"])
    assert _area(html) == "work"
    assert _hrefs(_nav(html)) == (["/fragen", urls["index"]] if on else [urls["index"]])
    assert "Suchen" in _text(_nav(html))
    assert ("Fragen" in _text(_nav(html))) is on
    for word in HIDDEN_WORDS:
        assert word not in _text(_nav(html)), f"{word} has an entry"
```

### 5. `test_a_page_without_an_entry_shows_the_workspace_menu`, lines 114 to 117

Old:

```
def test_a_page_without_an_entry_shows_the_workspace_menu(member_client, urls):
    html = _page(member_client, urls["settings_page"])
    assert _area(html) == "work"
    assert _hrefs(_nav(html)) == [urls["index"]]
```

New:

```
@pytest.mark.parametrize("on", [False, True])
def test_a_page_without_an_entry_shows_the_workspace_menu(on, assistant, member_client, urls):
    assistant(on)
    html = _page(member_client, urls["settings_page"])
    assert _area(html) == "work"
    assert _hrefs(_nav(html)) == (["/fragen", urls["index"]] if on else [urls["index"]])
```

## Not changed, and why

- `test_the_search_is_marked_as_the_current_page_only_on_the_search` (lines 104 to 106): «Suchen» is the current
  entry on `/` and nothing is current on the settings page, with the assistant on or off. Left as it is.
- `test_an_admin_page_shows_the_admin_menu` line 188, `assert "Suche" not in _text(_nav(html))`: the admin menu holds
  neither «Suche» nor «Suchen»; still right.
- The test count grows by 4 (the menu test 3 → 6, the page-without-an-entry test
  1 → 2).

## What the coordinator does

1. Apply the five edits on `feat/pmvp-27` (or the branch the freeze happens on) in one commit naming PMVP-27.
2. Run the file on today's tree. Tried by the drafting session on 2026-11-30 on a temporary copy (removed after;
   the frozen file untouched), `feat/pmvp-27` @ `0353343c`: 7 of the changed file's tests fail, all for PMVP-27's
   reasons: the six cases of the menu test (`on=False`: the entry still reads «Suche», not «Suchen»; `on=True`: the
   menu holds `/` alone) and `test_a_page_without_an_entry_shows_the_workspace_menu[True]` (`/` alone); every other
   test of the file passes, `[False]` of the page-without-an-entry test included. The unchanged frozen file passes
   whole on the same tree. Run it again on the built branch: all pass.
3. Write the new blob id (`git hash-object P/tests/test_pmvp11_navigation_acceptance.py`) into
   `docs/platform-mvp/frozen-tests.txt` in place of `ba3707d2…`.
