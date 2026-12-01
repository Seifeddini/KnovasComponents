# The Knovas Assistent

State on 22 November 2026. Overview and status words: [README.md](README.md).

## What it is

The Knovas Assistent answers an employee's question from the firm's own documents. It looks for passages with the
same search the employee uses, as that employee, widens each hit to the text around it in its own document (up to
1,200 characters, PMVP-20 context), and asks a language model to answer in short statements, each tied to one passage
and carrying a word-for-word quote from it. Plain program code checks every statement before it is shown;
one that fails is left out. Where a turn makes no claim about the documents (a greeting, "what can you do", a
question back when a request is too vague, or "nothing fits, ask me like this"), it may answer in its own words: a
short **reply** without a source, which the Platform checks too (PMVP-20 conversation, below). Only when neither a
statement nor a reply is left does it say "Dazu finde ich nichts in Ihren Quellen" and list the nearest passages
instead of answering from general knowledge. Answers are signed «Knovas Assistent», never with a model's name; on «Assistent» the model picker names the models an administrator allowed («Claude Opus 5.5», a Knovas LLM model by its name), so a person sees which model she asks (the founding engineer, 30 November, PMVP-27).

## What a person can do with it

- **Ask under «Assistent»** (PMVP-27, built 30 Nov, not verified): the Workspace's menu has two entries, «Assistent» and
  «Dokumentensuche». «Assistent» opens a chat start page: «Guten Tag <first name>, was möchten Sie wissen?» in the middle, one large box under it, the
  model picker at its bottom left and the send button at its right; Enter sends, Shift+Enter starts a new line.
  «Dokumentensuche» is the document search and nothing else. (Until PMVP-27 one box on the search page asked or searched,
  with a switch "Fragen / Suchen", PMVP-22a.)
- **Choose the model** (PMVP-27): the picker lists the models an administrator allowed («Claude Opus 5.5», «Claude
  Sonnet 5.5», «Claude Haiku 5.5», «Claude Haiku 4.5» with Anthropic; a Knovas LLM model by its name), the default
  chosen; with one allowed model it shows that model and offers no choice; with the provider «Knovas» (the Core)
  there is no picker. The server answers with the chosen model and refuses any other with «Dieses Modell steht nicht
  zur Auswahl. Bitte wählen Sie ein anderes.» before anything is searched or asked. Nothing remembers the choice: a
  chat page starts with the default again.
- **Read the answer** as numbered statements. A click on a number opens the quote under the statement, with the
  document's title and page and a link that opens the document as a search hit does. All passages are listed below.
- **Talk to it** (PMVP-20 conversation, verified 22 Nov with notes; the fix round built, not yet verified): the
  model is asked to give «wagwan», «Danke» or «Was kannst du?» a short friendly reply in her language, «document» a
  question back (which matter, which kind of document, what she wants to know; the nearest five passages under it),
  and a question the documents do not answer a reply that says what was looked for and how to ask. The model may
  not always do so; when its reply breaks a rule below, she reads «Dazu finde ich nichts in Ihren Quellen». A reply
  stands in a box under «Knovas Assistent» with the label «Hinweis – ohne Quelle»: no quote, no source; it is the
  assistant speaking, not evidence. Before statements it may stand as a short lead-in.
- **See that something was left out** ("2 Aussagen ohne Beleg ausgelassen"), never the removed text.
- **Get a plain message** when the service is busy ("ausgelastet") or fails; never half an answer.
- **See what is happening while she waits** (PMVP-24): when she sends a question, the button is disabled, her
  question stays in the box and a line under it says «Der Knovas Assistent sucht in Ihren Quellen und prüft die
  Antwort …»; after 20 seconds «Das dauert länger als sonst. Die Antwort kommt, sobald sie geprüft ist.»; after
  170 seconds «Keine Antwort erhalten. Bitte versuchen Sie es noch einmal.», and the button works again. A second
  click while waiting sends nothing.
- **The states she can meet** (PMVP-24), on the start page's box and in a chat alike: the answer; «Dazu finde ich
  nichts in Ihren Quellen» with the closest passages; "ausgelastet" (the Core or the model is busy, or took too
  long: every answer ends within 150 seconds, under the web server's 180, so she never sees its error page); "konnte
  gerade keine Antwort erstellen" (anything else). Busy or failed, nothing is stored and her question stays in the
  box; in a chat the message stands under the last answer. A chat that cannot be loaded right now says so («Das
  Gespräch kann gerade nicht geladen werden …») instead of an error page; an expired form says «Formular ist
  abgelaufen».
- **Ask on in the same chat** (PMVP-23): every answered question becomes her chat, and the box at the foot of the
  chat («Nachfragen oder etwas Neues fragen …», the same box as on the start page, with the picker) asks a follow-up
  there. «Und wer hat unterschrieben?» after a question on
  a contract is searched together with that question, so it finds the same contract.
- **Find her chats again** (PMVP-23): the sidebar shows «+ Neuer Chat» (to the start page) and her newest 20 chats
  under «Heute», «Diese Woche» and «Früher», the open one marked; «Alle Gespräche» lists every chat, 50 a page. She
  opens one and reads it as it was answered, asks on in it, or deletes it: «Gespräch löschen» asks in a Knovas dialog
  («Abbrechen» or «Löschen»; Escape cancels), never in the browser's own; without JavaScript a page asks the same
  question (PMVP-27). A document of an old
  chat opens after the Core confirms she may still read it. On a phone the list folds behind «Gespräche».
- **An administrator** switches the assistant on, chooses provider and model, enters the key and presses
  "Verbindung testen" (PMVP-25). Since PMVP-27 the administrator also allows the models people may choose: «Modelle
  zur Auswahl (Claude)» (`assistant.models`) and «Modelle zur Auswahl (Knovas LLM)» (`assistant.knovas_llm_models`),
  names separated by commas; empty means the one model set above. With «Knovas LLM», "Verbindung testen" lists under
  that entry the models the gateway offers; nothing checks the released names against it.
- **An administrator chooses «Brain-Werkzeuge»** (PMVP-20 brain-mcp, built 22 Nov, not yet verified): the answer
  mode `brain_mcp` and the company's gateway key. Claude then searches and reads the Knovas Brain itself, through the
  Knovas MCP gateway, instead of the person's own search; every statement is still checked word for word against
  what the gateway returned in that answer, and the page and the chats look the same. A warning line stands under the
  mode on the settings page; the page refuses the mode without the provider Anthropic and both keys.
- **An administrator chooses «Knovas LLM»** (PMVP-26, built 29 Nov, not verified; the other side at Knovas is
  planned, not built): the provider `knovas_llm`, its key and the model's name on the settings page, with
  "Verbindung testen". The Platform then calls the language model Knovas hosts itself. Everything else stays: the
  person's own search, the passages, the check, the page and the chats. «Brain-Werkzeuge» and «Wissensgraph» stay
  with Anthropic only.
- **Directly ask the model** (PMVP-28, built 1 Dec, not verified): once an administrator released «Direkt»
  («Direkte Antworten erlauben (ohne Quellen)», off by default), the box has a switch «Mit Quellen | Direkt» beside the
  model picker. With «Direkt» the question goes to the language model alone: nothing is searched, no document is
  read, nothing is checked, and the answer is the model's own text (with simple formatting: headings, lists, bold,
  code; never a link or an image). Above every such answer stands «Direkt vom Modell · ohne Quellen, nicht geprüft»,
  also when the chat is opened again; the start page always starts with «Mit Quellen», a chat page with the way of its
  last answer. **The risk in plain words:** a direct answer can be wrong, invented or out of date, also about the
  firm's own matters, people and deadlines, and nothing checks it; formatting can make it look more reliable than it
  is. It is meant for tests, demos and general questions; for anything about the firm's documents, ask «Mit
  Quellen». For now everyone in the installation may use it once released; who should is the founding engineer's
  question for later.
- **See what she used** (PMVP-26, with «Knovas LLM»): on «Einstellungen» a card «Verbrauch des Knovas Assistenten»
  shows her own requests and tokens of the running and the last month. An administrator also sees the sum of the
  installation there, never one person's usage, and can turn a pseudonym back into a person («Pseudonym auflösen»).
- **Not yet:** the passage opened inside the document (PMVP-22b), renaming or searching
  chats (W-10, 12 January).

**What a reply may and may not contain** (PMVP-20 conversation, with the verification's fix round). The model is
asked to use a reply only to greet, thank, say what the assistant can do, ask the person to be more specific, or
say what it looked for and how to ask; never to answer a yes/no question about the documents or state anything
about them. **Program code drops a reply** (counted as `reply_dropped`; if nothing is left the person reads «Dazu
finde ich nichts in Ihren Quellen») when:

- it is longer than 400 characters (200 as a lead-in above statements), holds a letter of another alphabet, or is
  the second reply of the answer; a lead-in whose statements were all removed goes too;
- it holds a **number or a date**: a digit, a number word in German, English, French or Italian («drei», «six»,
  «deux», «dieci»; «un», «une», «uno», «una», «due», «sei», «otto» only before a span of time), «Dutzend», a Roman
  numeral (capitals; small letters when they stand alone, never «i»), a month, a weekday, a holiday, «Monatsende»
  and its kin, «letzten»/«nächsten» before a span of time;
- it **names a person by an honorific or a title** (Herr, Frau, Dr., Prof., Me, Mr, Mrs, Ms before a capitalised
  word), whatever the passages hold;
- it holds a **word that names something the model was given**: every word of a passage's title or file path (a
  client's folder), and every capitalised word of a passage's text that is not a common word (a short list of
  function words and general document vocabulary, their forms and compounds) and does not begin a sentence; a
  common word counts when a passage uses it as a name («Herr Richter», «Hans Richter»). With «Brain-Werkzeuge» that
  is every title, summary and text the tool results returned;
- it **copies four consecutive words** (case and accents aside) of anything the model was given.

Every reply is shown in a box under «Knovas Assistent» with the label **«Hinweis – ohne Quelle»**: no number, no
quote, no source, so nobody takes it for a checked fact. **Residual risk:** a reply can still carry a statement in
plain words that copies no four words and names no one («Ja, er ist gültig»). The instruction forbids it and the
label marks it; the rules cannot tell it from a harmless sentence. When the search finds nothing (as for «wagwan»
on the demo tenant) the model is still asked once, with no passage: only a reply can be shown then.

**Clean titles.** Wherever a source is listed (under a statement, in «Quellen», in «Die nächsten Stellen», in a
stored chat) a leading UUID is dropped and a file named `<Mandat>_<Art>` reads «2024-055 · Beilage-Vertrag», with
«S. n» when the page is known. «Die nächsten Stellen» stands only under a question back or a no-answer, at most five.

**The five checks.** A statement is shown only if (1) it is in the agreed form, (2) its source is a passage this
person's search returned, (3) its quote stands word for word in that passage (three words or more), (4) every number in
it stands in the passage, and (5) it has at most 500 characters and is not the "nothing found" sentence. The quote shown
is cut from the passage, never taken from the model. The verifier's 148 hand-made attacks and 120,000 generated
statements found no way past. Trade-off: 10 of 10 realistic answers with exact quotes survive, 6 of 10 with typical model
slips.

## How it protects data and access

**With «Brain-Werkzeuge» (`brain_mcp`) the first point below does not hold:** the gateway reads with the company's
key, so Claude may read and cite documents the asking person may not see. What goes to Anthropic then: the
instruction, the question and the chat so far, **plus the company's gateway key and the gateway's address**, which
Anthropic uses to call the gateway; the gateway returns search passages and fetched document text to Claude at
Anthropic. Use the mode only while every person of the firm may read everything, and never under «Ein»; CR-R5/CR-R6
would let the gateway read as the person. The Platform never grants such an answer's documents: a stored chat opens one
after the Core confirms the person may read it; an unsaved answer shows the title only. The gateway key is stored
encrypted, never shown or logged; an address outside `knovas.ch` is refused. An answer ends within 150 seconds
(PMVP-24's numbers; a timeout reads "ausgelastet").

- **One way in, and the text around its hits** (the founder, 22 November: "Yes, with limits"): documents are found
  only through the person's own search. For the hits that search returned, and only those, the assistant reads the
  text around each hit from the Knovas Core's document text, under five limits, each tested: (1) only documents this
  question's search just returned, never an id from the question, the chat, the model or an earlier question; (2) the
  Core decides every read, and any refusal or failure keeps the search's short text; (3) as the person, through the
  same connection and the same claim as the search; (4) at most 8 documents, 3 parts of 20,000 characters each and 8
  seconds of wall-clock time a question, one read at a time; (5) nothing of the text in any log line. What search would not show her, the
  assistant never sees or sends on. Until the Core takes the claim on this read (CR-1c), «Ein» (the Core's
  `brokered`) means short passages again: the Core refuses the read and each hit keeps its snippet.
- **Its own claim** (RB-6): the assistant is a member of roles like a person (every role but Administration, until an
  administrator takes it out of one, for example "Personal"). Every call it makes to the Core for an answer (the
  search, and the generation with the provider "Knovas") carries the assistant's own signed claim: the groups of its
  roles that the asking person also holds, never more than hers, and it says "the assistant, for this person". If the
  assistant cannot be read, the answer fails; it never falls back to the person's own claim. This narrows only once the
  Core enforces claims (CR-R1, "Ein"); until then it is signed and logged and changes nothing.
- **What leaves the installation:** the instruction, the passages search returned (each the text around its hit, up
  to 1,200 characters), the question and the chat so far, to the provider the administrator chose (DEC-0086;
  [data-protection.md](data-protection.md)).
- **With «Knovas LLM» (PMVP-26), what leaves the installation:** the same instruction, passages, question and chat
  so far, to the language model Knovas hosts, on the address of the secured API, with the firm's certificate and its
  key for the model. **In place of the person the model gets a pseudonym**: a fixed 64-character code computed from
  the person's id with a secret that exists only in this installation. No name, no e-mail address, no id, and no
  signed claim travel on this call (third-party software stands behind it). The same person always has the same
  pseudonym, so Knovas can count and limit per person without knowing who it is. Only an administrator of the
  installation can turn a pseudonym back into a person, and every such look is in the audit log.
- **Usage (PMVP-26):** for each answer of «Knovas LLM» the Platform counts one request and the tokens in and out,
  per person and day. Numbers only, no text; the count stays when a chat is deleted and goes when the person is
  removed.
- **Logs** hold counts, reasons, durations and error types; no question, statement, quote or passage (tested).
- **Plain text only** on the page: no formatting, code or links from the model. The one exception is a direct
  answer (PMVP-28): its formatting (headings, lists, bold, italic, code, quotes) is drawn by one renderer on the
  server (`markdown-it-py`), with raw HTML shown as text and links and images never drawn as links or images.
- **With «Direkt» (PMVP-28), what leaves the installation:** the direct instruction, the question and the chat so far
  (earlier questions, the statements of checked answers, earlier direct answers), to the provider in force; with
  «Knovas LLM» the pseudonym too. Never a passage, a quote, a document's name or a tool; only while released and
  chosen ([data-protection.md](data-protection.md)).
- **Documents open** only for this reply's passages and only for this person; the question is kept out of the page
  address, so it does not reach the web server's access log.
- **The key** is stored encrypted and never shown, logged or put into an error; without a key no call is made.
- **Chats:** only the owner reads, continues or deletes them; another person's chat, a missing one and a wrong
  address all answer the same "not found", before anything is asked or opened; deleting removes messages and
  references; removing a person removes her chats. A stored answer keeps its passages (owner only, deleted with
  it, never sent to the model again: a follow-up sends the earlier statements only). Chats are **deleted
  automatically 90 days after their last message**, by a job in each web worker that runs once a day for the whole
  installation; the audit log records how many, nothing else. A question and its answer are stored together or not
  at all; if storing fails, the answer is shown once with «Dieses Gespräch konnte nicht gespeichert werden.».
- **Off by default:** while off, the ask page does not answer and the box only searches.

**The context's three settings** (environment of the installation, read per question): `ASSISTANT_CONTEXT_DOCS`
documents a question reads, 0 to 8, default 8 (0 reads none); `ASSISTANT_CONTEXT_SECONDS` seconds of wall-clock time
for all its reads, more than 0 and at most 8, default 8; `ASSISTANT_PASSAGE_CHARS` characters of a passage, 100 to
2,000, default 1,200. A larger value is cut to the most (8, 8 s, 2,000), any other wrong value gives the default;
either way one warning line names the setting, never the value. The 8 seconds hold however slowly the Core answers:
the Platform stops waiting at that moment and the remaining hits keep their short text. Above about 1,300 characters
the prompt's budget cuts every context from its end, so 2,000 shows the model less of the hit, not more; keep the
default.

## Where it stands

| Item | What | State | Approves before main |
|---|---|---|---|
| PMVP-20 | the service: search, compose, generate, check | verified 21 Nov (with notes); integrated | Siran (sensitive) |
| PMVP-20 hardening | numbers checked whole against the cited passage; months, number words, Roman numerals, signs | two verifications failed; the coordinator's short check passed (the founder's decision); integrated | Siran (sensitive) |
| PMVP-20 passages | the longest text the search sends for one chunk | verified 21 Nov (with notes); integrated | Siran (sensitive) |
| PMVP-20 context | the text around each hit, read from the document under the founder's five limits | verified 22 Nov (with notes); the three fixes (a wall-clock deadline, the settings capped, DEC-0086) built, not yet verified | Siran (sensitive) |
| PMVP-21 | chat storage: three new tables, owner only | verified 19 Nov (with notes); integrated; no page uses it yet | management (critical: database change) |
| PMVP-22a | the ask page | built; no verification verdict yet | Jannik or Siran (routine) |
| PMVP-25 | switch, provider and model, key, connection test | built; no verification verdict yet | management (critical: a secret) |
| PMVP-20 conversation | replies in the assistant's own words, checked by the Platform (no number or date, no name of what the model was given, no honorific with a name, no copied four words, short), labelled «Hinweis – ohne Quelle»; the model asked even when the search finds nothing; clean titles; at most five nearest passages; the Brain-tools mode alike | verified 22 Nov with notes; the fix round built on `feat/pmvp-20-conversation`, not yet verified | Siran (sensitive) |
| PMVP-20 brain-mcp | «Brain-Werkzeuge»: Claude answers through the Knovas MCP gateway (search, fetch) with the company's key; the same check; off by default | built 22 Nov on `feat/pmvp-20-brain-mcp`; no verification verdict yet | management (critical: a secret) |
| PMVP-22b | passage in the document | not started | routine |
| PMVP-23 | follow-up questions and past chats (list, open, delete; deleted after 90 days); takes up FU-01, FU-02, FU-03, FU-06, FU-07 | built 22 Nov on `feat/pmvp-23` (33 frozen acceptance tests pass); no verification verdict yet; no migration | Siran (sensitive) |
| PMVP-24 | waiting line, a time limit under the web server's, failure states; takes up FU-08 | built 22 Nov on `feat/pmvp-24` (from `feat/pmvp-23`); no verification verdict yet | Jannik or Siran (routine) |
| RB-6 | the assistant as a member of roles, answering with its own claim narrowed to the person | built; no verification verdict yet | management (critical: a migration, with RB-7) |
| PMVP-26 | a third provider «Knovas LLM» (`knovas_llm`): the Platform calls the language model Knovas hosts itself (the secured API's address, the firm's certificate, its key for the model); a pseudonym per person in place of the person; requests and tokens counted per person and day; an administrator resolves a pseudonym, every call audited. **What leaves the installation with it:** the instruction, the passages the person's search returned, the question, the chat so far and the pseudonym; nothing else about the person | built 29 Nov on `feat/pmvp-26`, tested against a fake server only (the other side is planned, not built); not verified; not integrated | critical (a secret, a migration: one new table) |
| PMVP-27 | «Fragen» and «Suchen» as two menu entries; the search page only searches; a chat start page («Was möchten Sie wissen?», one large box, the model picker at its bottom left, the send button at its right) and the same box under a chat; a real model picker: an administrator allows models (`assistant.models`, `assistant.knovas_llm_models`), the server answers with the chosen allowed one and refuses any other; deleting a chat (and every other confirmation) asks in a Knovas dialog, never the browser's (founding engineer, 30 Nov) | built 30 Nov on `feat/pmvp-27` (the frozen acceptance test and the changed PMVP-11 test pass); not verified; no migration | sensitive (navigation, the model the server sends) |
| PMVP-28 | «Direkt»: a person may ask the language model directly, without search, passages or the statement check, once an administrator released it (`assistant.direct`, off by default); a switch «Mit Quellen» / «Direkt» in the box; every direct answer marked «Direkt vom Modell · ohne Quellen, nicht geprüft», also in the chat's history; signed «Knovas Assistent» | built 1 Dec on `feat/pmvp-28` (the frozen acceptance test, 41 tests, passes); not verified; no migration; one new dependency (`markdown-it-py` 4.3.0, pinned). The founding engineer's answers O-1 to O-16 (safe Markdown, no links or images; the whole chat so far goes to the model; for now everyone once released, who should use it is his question for later) | sensitive |

## Decisions taken

| Date | Who | What |
|---|---|---|
| 19 Nov | founder | No formal model needed for "reads only through search": the Brain's search enforces access (FU-14) |
| 19 Nov | founder | No customer text in the logs |
| 20 Nov | founder | Paused after two failed verifications (German legal text could not be cut into sentences safely); resumed the same day with statements, sources and quotes |
| 21 Nov | founder | The Platform calls the model itself; the customer chooses the provider; Knovas chose Anthropic, so its passages may be sent there (FU-33) |
| 21 Nov | coordinator | Probe: Claude Opus 5.5 answered 8 of 8 invented cases correctly in the statement form |
| 21 Nov | coordinator | No automatic retry towards Anthropic, so no question outlasts the web server's 180 seconds; the key has no setting in the deployment files |
| 19 Nov | verification record | Chat storage is critical under the repository's rule for database changes (the plan said sensitive) |
| 21 Nov | founder | The Platform signs agents' claims, the assistant's too; one rule for every agent (its roles, narrowed to the person) |
| 22 Nov | founder | "Yes, with limits": the assistant may read the Core's document text for the hits its search returned, under five limits; POST-02 is amended to them; the Core's change for longer passages (CR-1) is not needed for the pilot |
| 22 Nov | founder | A chat keeps its passages (owner only, deleted with it); chats are deleted automatically 90 days after their last message, by a daily job that runs once however many web workers there are |
| 22 Nov | coordinator | A follow-up searches the chat's last question and the follow-up together (D1); the sidebar shows the newest 20 chats and «Alle Gespräche» (D4) |
| 22 Nov | coordinator | After the demo tenant's question 4 lost every statement: the model is told to take numbers, dates and file numbers only from a passage's text, never from its title or file name; «ein/eine/einen…» counts as the number 1 only before a unit or quantity word (Tag, Monat, Jahr, Franken, Prozent, Hälfte, Seite, …), otherwise it is the article and not checked; an em dash before a number is no minus sign |
| 22 Nov | founder | «Brain-Werkzeuge»: the LLM with access to the Brain's MCP tools, as an answer mode now; only without «Ein» |
| 30 Nov | founding engineer | «Knovas LLM» (PMVP-26): the usage table is `llm_usage` with the columns `input_count` and `output_count`; the audit row of a resolved pseudonym does not name the person; usage stands on «Einstellungen»; no temperature is sent; a changed settings key stops the provider until the old key is back, and no new secret can be started |
| 30 Nov | founding engineer | PMVP-27: «Fragen» and «Suchen» apart, a chat start page («Was möchten Sie wissen?»), an administrator allows the models people may choose (Anthropic: `assistant.models`; Knovas LLM: `assistant.knovas_llm_models`, not checked against the gateway; Knovas (the Core): no picker); the server answers with the chosen allowed model and refuses any other; the default is preselected and nothing about the model is stored; the picker names models, answers stay «Knovas Assistent»; a Knovas dialog instead of the browser's for every confirmation |
| 1 Dec | founding engineer | The start page greets by first name, «Guten Tag <first name>, was möchten Sie wissen?» (the first word of the display name; «Guten Tag, …» without one; first per du, back to Sie the same day: the Platform says Sie throughout), with more room between title and box; the coordinator changed PMVP-27's frozen title test for it (`decisions/PMVP-27-menu-names.md`) |
| 1 Dec | founding engineer | PMVP-28 «Direkt» (O-1 to O-16): per question, mixed chats allowed; released by an administrator for the installation (`assistant.direct`, default off); every signed-in person may use it once released, who should is open for later; all three providers, «Brain-Werkzeuge» and «Wissensgraph» bypassed; the whole chat so far goes along; safe Markdown with `markdown-it-py`; cut at 20,000 characters; the notice on every direct round |
| 30 Nov | founding engineer | After seeing PMVP-27's build: the two entries are named «Assistent» (the chat) and «Dokumentensuche» (the classic search), so it is clear which is which; «+ Neue Frage» becomes «+ Neuer Chat». Addresses, order and icons stay; the coordinator changed PMVP-27's and PMVP-11's frozen tests for it (`decisions/PMVP-27-menu-names.md`) |

## Known limits and open points

- **Short passages (FU-37):** the Core's search sends each hit's own short text (2 to 172 characters on the demo
  tenant). PMVP-20 context (verified with notes) reads up to 1,200 characters around each hit from the document;
  measured on the demo tenant, 5 questions: see the work order's notes. A hit keeps its short text where the Core
  refuses the read (under «Ein» every read until CR-1c), beyond the eighth document, after 8 seconds, or when it
  stands more than 60,000 characters into its document.
- **What the check cannot see (FU-27):** a statement that says more in words than its quote; a "judge" model is planned
  after the pilot, with the Core.
- **No model in production behind the Core (FU-32):** with the provider "Knovas" the pilot gets no answers; owner to be
  named. The Anthropic path removes this once verified and approved.
- **Provider terms (FU-33):** region, retention and client contracts are open before the first law firm; the decision
  record is not yet written.
- **Numbers** are checked against the whole cited passage, now up to 1,200 characters: a number that stands elsewhere
  in the context supports a statement (the coordinator's design of 21 November). Since 22 November «ein» before a
  noun that is no unit is not checked: «eine Unterschrift» against «zwei Unterschriften» passes (the accepted cost).
- **Smaller points:** the demo profile (FU-10). Taken up by PMVP-24: a slow Core against the web server's time limit
  (FU-08: one deadline of 150 seconds per answer; a timeout reads as "ausgelastet"). The 150 and 30 seconds are set
  before the capacity test in the week of 1 December; the coordinator revisits them after it.
  Taken up by PMVP-23: long chats (FU-06: a history of numbers is weighed as tokens; FU-07: the newest question and
  answer are cut, not dropped), input edge cases in chat storage (FU-01: bad characters and page numbers are
  cleaned and a failed write answers with a message, not an error; FU-02: a long question is cut to a 200-character
  title; FU-03: the list comes in pages).
- **Follow-ups (D1):** a follow-up is searched together with the chat's last question. A follow-up that changes
  the subject still carries the last question into the search, and "und im ersten Vertrag?" further back is not
  resolved; a second model call that rewrites the follow-up was not taken (cost, time, a generation slot).
- **The component card** still says "planned" and names withdrawn test files (FU-18).
- **«Knovas LLM» (PMVP-26) is built against a fake.** The routes (`/llm/v1/chat/completions`, `/llm/v1/models`) and
  the meaning of the answers 400 and 403 are the planner's assumptions; so is who sees usage (a person their own, an
  administrator the sum). Each is kept in one place to change. Decided on 30 November (the founding engineer): the
  audit row of a resolved pseudonym names the administrator, the pseudonym and the result, **not the person found**;
  usage stands on «Einstellungen»; no temperature is sent. **If the installation's settings key
  (`PLATFORM_SETTINGS_KEY`) changes, «Knovas LLM» stops until the old key is back**: the pseudonyms' secret and the
  key for the model no longer open, the assistant sends nothing and every answer reads "konnte gerade keine Antwort
  erstellen". There is no way to start a new secret (every pseudonym would change, and those already in Knovas's
  records could never be turned back). The settings page then marks the key for the model as not readable; for the
  pseudonyms' secret itself only the log line and «Pseudonym auflösen» say that it does not open.
- **Decided by the founder on 22 Nov (PMVP-23), built:** a stored chat keeps the text of its passages (owner only,
  deleted with it); chats are deleted automatically 90 days after their last message (the coordinator's reading of
  "90 days").

## Depends on

The Knovas Core's search and its access rules; with «Brain-Werkzeuge», the Knovas MCP gateway (`mcp.knovas.ch`),
the company's gateway key and Anthropic's MCP connector (a beta); a language model, the Core's generation route, Anthropic's Claude API
or the language model Knovas hosts (`/llm/v1/...` on the secured API's address; planned at Knovas, PMVP-26),
chosen per installation; the Platform's database (PostgreSQL) for chats, usage and settings; the settings store and the
installation's settings key (it also seals the secret of the pseudonyms); the shell.

## Owner

The engine owner role, proposed on the card; a person has still to confirm it.

**Where the detail is:** `docs/platform-mvp/work-orders/PMVP-20*.md` (the context: `PMVP-20-context.md`; «Brain-Werkzeuge»: `PMVP-20-brain-mcp.md`), `PMVP-21.md`, `PMVP-22a.md`, `PMVP-25.md`, `PMVP-26.md` («Knovas LLM», branch `feat/pmvp-26`)
(builder's notes on `feat/pmvp-22a`, `feat/pmvp-25`); `docs/components/L2-platform-assistant.md`;
`docs/platform-mvp/follow-ups.md`.
