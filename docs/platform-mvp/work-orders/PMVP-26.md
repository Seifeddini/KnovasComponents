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

## Decisions of 2026-11-30, founding engineer

On the builder's six open questions of 2026-11-29 (passed on by the coordinator):

1. **The usage table does not begin with `assistant_`: it is `llm_usage`.** The two tests of
   `tests/test_identity_chats_store.py` stay unchanged. The migration was new and applied nowhere, so `0029` itself
   was edited and its file renamed to `0029_llm_usage.sql` (the index is `idx_llm_usage_day`).
2. **The columns stay `input_count` and `output_count`**; the frozen RB-6/RB-7 test is not touched.
3. **The audit row of a found pseudonym does not name the person.**
4. **Usage stands on «Einstellungen».**
5. **No `temperature` is sent.**
6. **If `PLATFORM_SETTINGS_KEY` changes, `knovas_llm` stops until the old key is back; there is no way to start a new
   secret.** Said in `src/assistant/README.md` and `docs/platform-mvp/management/data-protection.md` (and in
   `assistant.md` and the card's RISK-05).

## Builder's notes (interim, 2026-11-30: waiting for the database)

Builder session, 2026-11-29 and 2026-11-30, branch `feat/pmvp-26` (from `origin/feat/platform-mvp` `04e7fce`).
**Nothing here is verified, and the work is not finished.** On 2026-11-30 the test database (127.0.0.1:55433) did not
answer (checked three times with a connect; the builder starts neither Colima nor Docker), so every step that needs it
is open and its result is not known. Nothing was pushed or merged. Everything ran against a fake server on 127.0.0.1;
nothing was sent to Knovas, Anthropic or any other address.

### Done on 2026-11-30

- **Decision 1:** the table, its index and the migration file renamed (`0029_llm_usage.sql`, `llm_usage`,
  `idx_llm_usage_day`); the store's statements, the new tests, the README, `data-protection.md`, the card and
  `boundaries.yaml` follow. The Python modules keep their names (`identity/assistant_usage.py`,
  `web_interface/assistant_usage_routes.py`): they are the assistant's, only the table had to leave the prefix.
  **Whether the two tests of `tests/test_identity_chats_store.py` now pass is not known** (they need the database).
- **Decisions 3 to 6** written into `src/assistant/README.md`, `management/assistant.md`,
  `management/data-protection.md` and the card. Correcting an earlier sentence of mine on the way: the settings page
  has **no line of its own** for a pseudonym secret that does not open. After a changed settings key the page marks
  the key for the model as not readable; for the secret itself the route's log line and «Pseudonym auflösen» say
  it. The pages no longer claim more.
- **Deliberate faults in the provider, one at a time, each restored** (the two files compared with their copies
  afterwards). `tests/test_assistant_knovas_llm.py` (97 tests, no database) against each:

  | Fault | Result | Among the failing tests |
  |---|---|---|
  | the request without `Authorization` | 4 failed, 93 passed | `test_the_request_carries_the_certificate_and_the_key`, `test_with_knovas_llm_the_assistant_answers_a_question_against_the_fake_server` |
  | the client's own headers in place of the key's | 4 failed, 93 passed | the same two, `test_the_clients_own_api_key_is_not_sent` |
  | the person's assertion attached to the body | 2 failed, 95 passed | `test_no_assertion_no_actor_and_no_person_travel_whoever_is_signed_in` |
  | any text accepted as `user` (an id, an address, a name) | 7 failed, 90 passed | `test_without_a_pseudonym_of_the_right_form_nothing_is_sent` (seven cases) |
  | no `user` field | 4 failed, 93 passed | `test_the_request_is_the_ordered_shape_and_nothing_else`, `test_two_people_send_different_pseudonyms_and_one_person_always_the_same` |
  | the pseudonym in the call's log line | 10 failed, 87 passed | `test_every_outcome_writes_one_line_and_nothing_of_the_content_or_the_key` |
  | the `<think>` block left in the answer | 7 failed, 90 passed | `test_a_think_block_never_reaches_the_service` |
  | 503 treated as busy | 3 failed, 94 passed | `test_only_429_is_busy_and_every_error_is_a_code_and_a_status` |

- **Card checks** (KnowledgeBase `scripts/`, `brain_runner`, nothing written outside this worktree): `card check` 25
  cards valid, 0 errors, 0 warnings; `card render --check` 0 not current.
- **`map-check --scope touched --worktree`** (base `origin/feat/platform-mvp`, report mode, exit 0), scope
  `EXT-KNOVAS-LLM` and `L2-PLATFORM-ASSISTANT`: touched without a card 2 groups (`knovas_client.py` and
  `platform_settings.py`; `app.py`, `settings_routes.py` and the settings page's files: the web app, which has no
  card); declared 1 (`assistant_routes.py` pulls in L2-PLATFORM-BRAIN-VIEWS, a line this change did not write);
  compatible 2 (`need_added` on the two new operations `knovas_llm_connection_test` and `http.POST.settings.pseudonym`,
  no consumer); budget 1 (the assistant's card is over the budget, as before); complete 5 (`OutOfTime`, `call_within`
  and `brain_mcp_url_problem` not listed, `brain_mcp_refusal` and `settings_warnings` without a contract line: all
  names of earlier items; not checked by a run on the base). Three findings on this change's own operations were
  closed with contract lines.

### Waiting for the database (not run, results not known)

1. `tests/test_identity_chats_store.py` (the two tests that failed on 2026-11-29), with
   `tests/test_identity_assistant_usage.py` (13 of its 41 tests need the database), `tests/test_identity_pseudonyms.py`
   (55), `tests/test_assistant_usage_pages.py` (25) and `tests/test_rb67_agents_acceptance.py`.
2. The deliberate faults that need the database: the audit row on every exit of the resolve function, and the usage
   after a chat is deleted.
3. The targeted set once more.
4. The final "Builder's notes" in place of this section.

### Tests

Python of the `pmvp-13` worktree's venv; from `KnovasPlatform/components/docbridge_integration`;
`PLATFORM_DB_TEST_DSN=postgresql://platform:testpw@127.0.0.1:55433/knovas_platform_test_pmvp26
PLATFORM_DB_REQUIRED=true <python> -m pytest <files> -p no:cacheprovider` (the project's `addopts` already holds
`-q`; a second `-q` hides the count).

New files, 266 tests: `test_assistant_knovas_llm.py` 97 (the wire, against `tests/fake_knovas_llm.py`: HTTPS on
127.0.0.1 that requires a client certificate, reached by the real `KnovasAPIClient`), `test_settings_knovas_llm.py`
48, `test_identity_pseudonyms.py` 55, `test_identity_assistant_usage.py` 41, `test_assistant_usage_pages.py` 25 (the
real app on the test database, with a stand-in Knovas client).

**On 2026-11-30, after the rename, without the database** (and so without `PLATFORM_DB_REQUIRED`):
`test_assistant_knovas_llm.py` and `test_settings_knovas_llm.py` 145 passed; `test_identity_assistant_usage.py` 28
passed, 13 skipped (the database). Nothing else was run that day.

**The last run of the targeted set is of 2026-11-29, before the rename**: 3 failed, 3107 passed, 3 skipped in
9 min 25 s (every `tests/test_assistant_*.py`, `test_settings_assistant.py`, `test_settings_knovas_llm.py`,
`test_identity_chats_store.py`, `test_identity_migrations.py`, `test_identity_pseudonyms.py`,
`test_identity_assistant_usage.py`, `test_platform_settings.py`, `test_identity_audit_failure.py`,
`test_identity_audit_recent.py`, `test_knovas_client_logs.py`, `test_knovas_client_assertion.py`,
`test_knovas_client_errors.py`, `test_knovas_client_hardening.py`, `test_csrf_enforcement.py`, `test_page_markers.py`,
`test_frontend_static.py`, `test_shell_parts_css.py`, `test_shell_tokens.py`, `test_product_has_no_knovas_defaults.py`,
`test_security_hardening.py` and the thirteen frozen acceptance files).

- `tests/test_identity_chats_store.py::test_running_the_migration_again_changes_nothing` and
  `::test_every_link_is_deleted_along` failed because the table was named `assistant_usage`; decision 1 renames it.
  Not run since.
- `tests/test_product_has_no_knovas_defaults.py::test_no_product_file_names_a_knovas_default`: on the list of known
  failures (`docs/platform-mvp/baseline-failing-ids.txt`); it named 44 lines, none of them a line this change added
  (checked on the diff). Not run on the base branch here.
- The 3 skipped: not looked at.

**Frozen files** (the check of `docs/platform-mvp/frozen-tests.txt`, run in `bash`; in `zsh` the command as written
prints `CHANGED` for every line, because its loop variable `path` is zsh's search path): all 13 `OK` on 2026-11-30.

**Not run at all:** the whole Platform suite; anything in a browser; anything against Knovas.

One existing test was changed: `tests/test_settings_assistant.py` pinned the provider's choices as `("knovas",
"anthropic")`; it now names the third. No frozen file was touched.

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

**3. Verbrauch: built, tests written.** Migration `0029_llm_usage.sql` (one new table, `llm_usage`, nothing else;
renamed on 2026-11-30, see the decisions); `src/identity/assistant_usage.py` (`UsageStore.add`,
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
RISK-05, the dependency; on 2026-11-30 a contract line each for `knovas_llm_model_problem`, `page_values` and
`create_assistant_usage_blueprint`), a new `docs/components/EXT-knovas-llm.card.yaml`, `boundaries.yaml`, both pages
rendered.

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
13. **The audit row does not name the person found** (the order lists who, when, which pseudonym, the result;
    confirmed on 2026-11-30).
14. **A new card `EXT-KNOVAS-LLM`** for the dependency, as PMVP-25 made one for Anthropic.

The three assumptions of the planner, as built and each in one place: who sees usage (`UsageStore.of_person`,
`of_installation`, `assistant_usage_routes.page_values`); the two routes and the meaning of 400 and 403
(`knovas_client.HOSTED_LLM_PATHS`, `providers._knovas_llm_failure`); the item, PMVP-26.

### Open

- **The settings page does not say when the pseudonym secret does not open** (decision 6's case, once the key for
  the model has been entered again under the new settings key): the answers fail, the log line names the reason and
  «Pseudonym auflösen» says it, the page has no line. (a) Leave it. (b) Add a line next to the provider on the
  settings page. Not built: it was not asked for.
- The settings page was not looked at in a browser. The new cards use existing classes only (`settings-card`,
  `settings-list`, `settings-note`, `platform-setting-field`, `platform-setting-label`, `btn btn-outline`,
  `platform-settings-ok`, `platform-settings-error`); no new colour, font, radius or letter-spacing; no new CSS.
- The other side's code in the KnowledgeBase repository was not read (the order is the contract here).

### The exact next step

When the database answers: run the five files of "Waiting for the database", point 1; then the two deliberate
faults of point 2, each restored; then the targeted set; then write the final "Builder's notes" in place of this
section and commit.
