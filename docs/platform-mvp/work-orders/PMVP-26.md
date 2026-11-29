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
