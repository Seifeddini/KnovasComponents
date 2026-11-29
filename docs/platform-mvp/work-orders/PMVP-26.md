# Auftrag: Anbieter «Knovas LLM» im Knovas Assistenten, mit Pseudonym, Verbrauch und Auflösung

Branch: `feat/platform-mvp`. Punkt im Plan: PMVP-26, `BET-2026-11-platform-mvp`.

## Ziel

Der Knovas Assistent bekommt einen dritten Anbieter neben `knovas` und `anthropic`: das von
Knovas gehostete Sprachmodell. Die Platform ruft es direkt auf, nicht über
`/secured/llm/generate`. Dazu kommen ein Pseudonym pro Person, die Anzeige des Verbrauchs und
eine Funktion, die ein Pseudonym wieder einer Person zuordnet.

## Gegenseite (geplant, noch nicht gebaut: gegen einen Fake testen)

- Derselbe Host und Port wie die secured API (`api.base_url`), Pfadpräfix `/llm`:
  - `POST /llm/v1/chat/completions`
  - `GET /llm/v1/models`
- Anmeldung: das Client-Zertifikat des Tenants wie bei `/secured/*` (mTLS), dazu
  `Authorization: Bearer <Schlüssel des Tenants>`. Der Schlüssel ist ein eigener für das
  Sprachmodell, nicht der Gateway-Schlüssel des MCP.
- Keine Principal-Assertion und keine Signatur-Header auf diesen Pfaden: Dahinter steht
  Fremdsoftware (LiteLLM), sie soll nichts über die Person bekommen ausser dem Pseudonym.
- Anfrage im OpenAI-Format: `model` (Standard `knovas-llm-v1`), `messages` (Rollen `system`,
  `user`, `assistant`), `max_tokens`, `user` (das Pseudonym, Pflicht),
  `chat_template_kwargs: {"enable_thinking": false}`. Kein `stream`. Kein `cache_salt`
  (die Gegenseite setzt ihn selbst und überschreibt einen mitgeschickten).
- Antwort im OpenAI-Format: `choices[0].message.content`, `usage.prompt_tokens`,
  `usage.completion_tokens`, `model`.
- Fehler: 401 Schlüssel abgelehnt; 403 Schlüssel gehört nicht zum Tenant des Zertifikats;
  400 Anfrage ohne `user`; 429 ausgelastet; 5xx und Zeitüberschreitung. Die Codes für 400
  und 403 sind geplant, nicht endgültig: nicht hart darauf verlassen.

## Zu bauen

### 1. Anbieter `knovas_llm`

- Neuer Wert in `providers.PROVIDERS`, auf der Einstellungsseite wählbar.
- Neue Einstellungen in der Registry: der Schlüssel (Geheimnis, über die `SecretBox`
  versiegelt, nie angezeigt, kein Rückgriff auf eine Umgebungsvariable) und das Modell.
- `make_knovas_llm_generate(...)` mit derselben Signatur wie die anderen:
  `generate(*, system_instruction, messages, max_tokens) -> str`. Service und Prüfung
  ändern sich nicht.
- Das Zertifikat und seine Erneuerung kommen vom `KnovasAPIClient`; kein zweiter Ort für
  Zertifikate.
- Das Denken des Modells abschalten (Feld oben) und zusätzlich `<think>…</think>` aus der
  Antwort entfernen. Heute macht das der Core für den Anbieter `knovas`; dieser Weg geht
  am Core vorbei.
- Fehler wie bei `anthropic` abbilden: 429 ist `CoreBusy`, alles andere `CoreFailed`, mit
  Grundcode und Status, nie mit dem Antworttext. Keine Wiederholungen. Die Frist der
  Antwort gilt wie bei `anthropic` (`core.call_within`).
- «Verbindung testen»: ein Aufruf von `GET /llm/v1/models` mit dem eingegebenen oder dem
  gespeicherten Schlüssel; Ergebnis in denselben Worten wie heute.
- Die Modi «Brain-Werkzeuge» und «Wissensgraph» bleiben nur mit `anthropic` möglich.

### 2. Pseudonym

- `HMAC-SHA256(Geheimnis der Installation, Nutzer-ID)`, als Hex in Kleinbuchstaben.
- Das Geheimnis entsteht einmal pro Installation (32 zufällige Bytes), liegt versiegelt in
  der Registry, wird nie angezeigt und verlässt die Platform nie. Es wird nicht gewechselt.
- Bei jeder Anfrage an `knovas_llm` im Feld `user`. Nie die Nutzer-ID, E-Mail oder der Name.
- Ohne angemeldete Person keine Anfrage.

### 3. Verbrauch

- Aus `usage` jeder Antwort zählen: Anfragen, Tokens hinein, Tokens heraus.
- Eigene Tabelle ohne Text, pro Person, Tag, Anbieter und Modell. Sie hängt nicht an den
  Chats: Wird ein Chat gelöscht, bleibt der Verbrauch. Wird die Person entfernt, geht er
  mit. Nur neue Tabellen, keine bestehende ändern.
- Anzeige: Die Person sieht ihren eigenen Verbrauch (laufender und letzter Monat). Ein
  Admin sieht die Summe der Installation, nicht den Verbrauch einzelner Personen.
- Pflicht nur für `knovas_llm`; die Tabelle so anlegen, dass andere Anbieter folgen können.

### 4. Pseudonym auflösen

- Eine Funktion nur für Admins: Pseudonym hinein, Person heraus oder «nicht gefunden».
- Umsetzung: für jede Person neu rechnen und vergleichen (zeitkonstant). Keine Tabelle,
  die Pseudonym und Person nebeneinander speichert.
- Jeder Aufruf schreibt ein Ereignis ins Audit-Log: wer, wann, welches Pseudonym, mit
  welchem Ausgang. Das gilt auch für «nicht gefunden», einen Abbruch und einen Fehler;
  jeder dieser Ausgänge braucht einen Test.

## Regeln

- Eingefrorene Tests nicht anfassen (`docs/platform-mvp/frozen-tests.txt`).
- `knovas` und `anthropic` verhalten sich danach genau wie vorher.
- Pro Aufruf eine Logzeile: Modell, Tokens, Millisekunden, Art des Ausgangs. Nie Schlüssel,
  Frage, Passage, Antwort oder Pseudonym. Die Logger der HTTP-Bibliotheken bleiben auf
  INFO oder höher.
- Tests mit einem Fake-Server; die Gegenseite gibt es noch nicht.
- `src/assistant/README.md` und die Beschreibung der Einstellungen in derselben Änderung.
- Texte in der Oberfläche auf Deutsch.

## Nicht im Umfang

Streaming, Werkzeug-Aufrufe mit dem gehosteten Modell, Abrechnung, Limits.

## Anhalten und fragen bei

- dem Punkt im Plan, unter dem das läuft;
- der Stelle in der Oberfläche, an der der Verbrauch steht, falls sie sich nicht aus den
  bestehenden Seiten ergibt;
- allem, was einen eingefrorenen Test berühren würde.

## Abnahme

- Mit `assistant.provider = knovas_llm` beantwortet der Assistent eine Frage gegen den
  Fake-Server; die Anfrage trägt Zertifikat, Schlüssel und Pseudonym, aber keine Assertion.
- Zwei Personen haben verschiedene Pseudonyme; dieselbe Person hat immer dasselbe.
- Eine Antwort mit `<think>`-Block kommt ohne ihn beim Service an.
- 401, 403, 429, 5xx und eine Zeitüberschreitung führen zu den erwarteten Meldungen, und
  nichts davon schreibt Inhalt oder den Schlüssel in ein Log.
- Der Verbrauch einer Person stimmt nach drei Antworten und bleibt nach dem Löschen des
  Chats stehen.
- Die Auflösung findet die Person, meldet «nicht gefunden», und jeder Ausgang steht im
  Audit-Log.

## Builder's notes (interim, 2026-11-29)

Builder session, 2026-11-29, branch `feat/pmvp-26` (from `origin/feat/platform-mvp` `04e7fce`), stopped in the evening
at the coordinator's word, to be continued. **Nothing here is verified, and the work is not finished**: three tests of
the targeted set fail (below), and the closing steps are open. Nothing was pushed. Everything ran against a fake
server on 127.0.0.1; nothing was sent to Knovas, Anthropic or any other address.

### State per part of the order

**1. Anbieter `knovas_llm`: built, tests written and seen passing.**

- `src/assistant/providers.py`: `PROVIDER_KNOVAS_LLM` in `PROVIDERS`; `make_knovas_llm_generate(client, api_key=,
  model=, pseudonym=, record_usage=, time_left=)` with the service's own `generate` signature; `strip_thinking`;
  `knovas_llm_connection_test`; `knovas_llm_model_problem`; `settings_problems` names a missing key and a missing
  settings key.
- `src/knovas_client.py`: `KnovasAPIClient.hosted_llm_request` (the client's session, so its certificate and its
  renewal; `Authorization: Bearer <key>`; no assertion, no actor, not the client's own `api.api_key`; only the two
  routes of `HOSTED_LLM_PATHS`; no retry; the answer returned whatever its status) and the two routes' names for log
  lines.
- `src/assistant/core.py`: `make_service(..., pseudonym=, usage=)` builds the provider; `knovas_llm_timeout` is a
  timeout reason (read as busy through the answer's deadline, as Claude's).
- `src/platform_settings.py`, `config/config.yaml`: `assistant.provider` offers `knovas_llm`;
  `assistant.knovas_llm_api_key` (secret, no environment variable, no file); `assistant.knovas_llm_model` (text,
  `knovas-llm-v1`, `ASSISTANT_KNOVAS_LLM_MODEL` pins it).
- `src/web_interface/settings_routes.py`, `static/js/platform_settings.js`, `app.py`: the key's Test is «Verbindung
  testen» (one `GET /llm/v1/models`).

**2. Pseudonym: built, tests written and seen passing.** `src/identity/pseudonyms.py`: `pseudonym_of` (HMAC-SHA256,
lower-case hex), `PseudonymSecret` (32 random bytes, made once with `ON CONFLICT DO NOTHING`, sealed by the
`SecretBox` in `platform_settings` under `assistant.pseudonym_secret`, tenant `''`, not an entry of the registry,
never replaced), `pseudonym_for`. Wired in `web_interface/assistant_routes.py` (`install_assistant`: the signed-in
person's pseudonym; nobody signed in gives none, and then nothing is sent).

**3. Verbrauch: built, tests written; two older tests fail because of the table's name (below).** Migration
`0029_assistant_usage.sql` (one new table, nothing else); `src/identity/assistant_usage.py` (`UsageStore.add`,
`of_person`, `of_installation`); the display in `src/web_interface/assistant_usage_routes.py` and
`templates/settings.html` (a person's own two months on «Einstellungen»; for administrators the installation's sum).

**4. Pseudonym auflösen: built, tests written and seen passing.** `identity.pseudonyms.resolve` and `record_aborted`
(every person compared with `hmac.compare_digest`, no early end; one audit row `assistant.pseudonym.resolve` per call
for found, not found, refused, aborted and error; without the row `AuditNotWritten` and no result); the form
«Pseudonym auflösen» on «Einstellungen» and `POST /settings/pseudonym` (`assistant_usage_routes.py`; the endpoint is in
`app.py`'s list of forms that check their own token).

**Documents, in the same change:** `src/assistant/README.md` (a section for the provider, two knobs), the settings'
help texts, `docs/platform-mvp/management/assistant.md`, `data-protection.md`, `README.md`,
`docs/components/L2-platform-assistant.card.yaml` (R-6 to R-8, five operations, P-12 to P-14, two operation contracts,
RISK-05, the dependency), a new `docs/components/EXT-knovas-llm.card.yaml`, `boundaries.yaml`, both pages rendered.

### Not started, or not finished

1. **The two failing tests of `tests/test_identity_chats_store.py`** (the decision below, then the fix).
2. **No check that the new tests bite**: no test was run against a deliberately broken implementation (for example a
   pseudonym in a log line, an early end of the comparison, an assertion in the request).
3. **`map-check --scope touched`** was not run (it reads a commit).
4. **The settings page was not looked at in a browser.** The new cards use existing classes only (`settings-card`,
   `settings-list`, `settings-note`, `platform-setting-field`, `platform-setting-label`, `btn btn-outline`,
   `platform-settings-ok`, `platform-settings-error`); no new colour, font, radius or letter-spacing; no new CSS.
5. **The targeted set was not run again after the last edits.** The run below started before the README, the
   management pages, the cards and `boundaries.yaml` were written; no code or test changed after it started.
6. **The final "Builder's notes"** (this section is the interim one).
7. Not looked at: the other side's code in the KnowledgeBase repository (the order is the contract here).

### Tests

Python of the `pmvp-13` worktree's venv; from `KnovasPlatform/components/docbridge_integration`;
`PLATFORM_DB_TEST_DSN=postgresql://platform:testpw@127.0.0.1:55433/knovas_platform_test_pmvp26
PLATFORM_DB_REQUIRED=true <python> -m pytest <files> -p no:cacheprovider` (the project's `addopts` already holds
`-q`; a second `-q` hides the count).

New files, 266 tests: `test_assistant_knovas_llm.py` 97 (the wire, against `tests/fake_knovas_llm.py`: HTTPS on
127.0.0.1 that requires a client certificate, reached by the real `KnovasAPIClient`), `test_settings_knovas_llm.py`
48, `test_identity_pseudonyms.py` 55, `test_identity_assistant_usage.py` 41, `test_assistant_usage_pages.py` 25 (the
real app on the test database, with a stand-in Knovas client). Each file was seen passing on its own.

**Last run of the targeted set** (every `tests/test_assistant_*.py`, `test_settings_assistant.py`,
`test_settings_knovas_llm.py`, `test_identity_chats_store.py`, `test_identity_migrations.py`,
`test_identity_pseudonyms.py`, `test_identity_assistant_usage.py`, `test_platform_settings.py`,
`test_identity_audit_failure.py`, `test_identity_audit_recent.py`, `test_knovas_client_logs.py`,
`test_knovas_client_assertion.py`, `test_knovas_client_errors.py`, `test_knovas_client_hardening.py`,
`test_csrf_enforcement.py`, `test_page_markers.py`, `test_frontend_static.py`, `test_shell_parts_css.py`,
`test_shell_tokens.py`, `test_product_has_no_knovas_defaults.py`, `test_security_hardening.py` and the thirteen frozen
acceptance files): **3 failed, 3107 passed, 3 skipped** in 9 min 25 s.

- `tests/test_identity_chats_store.py::test_running_the_migration_again_changes_nothing` and
  `::test_every_link_is_deleted_along`: **caused by this change.** Both count the tables named `assistant_%` and expect
  PMVP-21's three; `assistant_usage` is a fourth. The file is PMVP-21's builder's, not frozen.
- `tests/test_product_has_no_knovas_defaults.py::test_no_product_file_names_a_knovas_default`: on the list of known
  failures (`docs/platform-mvp/baseline-failing-ids.txt`); it names 44 lines, none of them a line this change added
  (checked on the diff). Not run on the base branch here.
- The 3 skipped: not looked at; a run before the change over fewer files also had 3.

**Frozen files** (the check of `docs/platform-mvp/frozen-tests.txt`, run in `bash`): all 13 `OK`. In `zsh` the
command as written prints `CHANGED` for every line, because its loop variable `path` is zsh's search path and `git` is
then not found.

**Card checks** (KnowledgeBase `scripts/`, `brain_runner`, on this worktree, nothing written outside it): `card check`
25 cards valid, 0 errors, 0 warnings; `card render --check` 0 not current.

**Not run:** the whole Platform suite; `map-check`; anything in a browser; anything against Knovas.

One existing test was changed: `tests/test_settings_assistant.py` pinned the provider's choices as `("knovas",
"anthropic")`; it now names the third. No frozen file was touched.

### Decisions taken where the order left room

1. **The request is sent by `KnovasAPIClient`** (a new method), not by a second HTTP client: its session carries the
   certificate, and the renewal is its own.
2. **The deadline is the client's `within_time`** (PMVP-24), which runs the request through `core.call_within`. The
   client is shared, so it cannot be closed on an overrun as Claude's is. Timeout 120 s (the Core's own time for a
   generation), or the answer's time left.
3. **No `temperature`**: the order's list of fields has none. The Core's own path sends 0.2.
4. **An unclosed `<think>` is removed to the end** (the Core removes closed blocks only).
5. **Status mapping:** 429 busy; 401, 403, 400, every other status (503 too), no connection, a timeout and an answer
   of another shape failed. Nothing depends on what 400 and 403 mean.
6. **«Verbindung testen»:** 401 «Schlüssel abgelehnt», 403 the same with «(HTTP 403)»; «dieses Modell wird nicht
   angeboten» only when the answer is a list in the OpenAI shape that does not name the model; new words «kein
   Zertifikat eingerichtet (gesicherte Knovas-API)» and «Fehler des Knovas LLM (HTTP n)».
7. **The model's name is free text** with a check, not a choice.
8. **The secret is outside the registry** (a registry secret would get a field on the settings page). A secret that
   no longer opens stops the provider and is never replaced.
9. **Usage:** one request per answer with HTTP 200 and a JSON object (0 tokens for a count it does not name); the
   model counted is the one asked for, not the one the answer names; the day is Europe/Zurich's; a count that cannot be
   written is logged at ERROR and does not take the answer.
10. **The token columns are `input_count` and `output_count`**: the frozen `tests/test_rb67_agents_acceptance.py`
    applies every migration after 0027 and refuses any new column with "key", "secret", "hash" or "token" in its name.
11. **Where usage stands:** on «Einstellungen», the only page with the person's own account; the administrators' card
    beside the assistant's settings there. No new navigation entry.
12. **«Abbruch»** is read as: the text is no pseudonym, or the form had expired.
13. **The audit row does not name the person found** (the order lists who, when, which pseudonym, the result).
14. **A new card `EXT-KNOVAS-LLM`** for the dependency, as PMVP-25 made one for Anthropic.

The three assumptions of the planner, as built and each in one place: who sees usage (`UsageStore.of_person`,
`of_installation`, `assistant_usage_routes.page_values`); the two routes and the meaning of 400 and 403
(`knovas_client.HOSTED_LLM_PATHS`, `providers._knovas_llm_failure`); the item, PMVP-26.

### Open questions

1. **The table's name against PMVP-21's two tests.** (a) Rename the table so that it does not begin with
   `assistant_` (for example `llm_usage`): no older test changes; the migration, the store, the new tests, the card
   and the pages are renamed. (b) Keep `assistant_usage` and narrow the two tests of `test_identity_chats_store.py`
   to the three chat tables. The builder leans to (a): it changes no existing test. Not decided, not done.
2. **The token columns' names.** (a) Keep `input_count`, `output_count`. (b) Have the frozen RB-6/RB-7 test narrowed
   to migration 0028's own tables and name them `input_tokens`, `output_tokens`; this must happen before the
   migration is applied anywhere, since an applied migration cannot be edited.
3. **Should the audit row of a found pseudonym name the person?** (a) No, as built. (b) Yes: an auditor sees whose
   identity was looked at, and the audit log then holds pseudonyms beside people.
4. **Where usage stands**: is «Einstellungen» right (decision 11), or should it stand elsewhere?
5. **`temperature`**: none, as the order lists, or 0.2 as the Core's path?
6. **The settings key.** If `PLATFORM_SETTINGS_KEY` changes, the secret no longer opens and `knovas_llm` stops until
   the old key is back. Is that right, or is a way to start a new secret wanted (every pseudonym then changes)?

### The exact next step

Decide open question 1, then make the two tests of `tests/test_identity_chats_store.py` pass that way and run that
file with `tests/test_identity_assistant_usage.py`, `tests/test_assistant_usage_pages.py` and
`tests/test_rb67_agents_acceptance.py`. After that, in this order: break the implementation on purpose in a few places
to see the new tests fail (not started, item 2 above); run the targeted set once more; `map-check --scope touched`;
replace this section by the final "Builder's notes".
