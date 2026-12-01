# Data protection in the Platform MVP

State on 22 November 2026. Overview and status words: [README.md](README.md).

## What it is

How the Platform MVP keeps a firm's documents and its people's data where they belong: what leaves the installation,
who may see which document, what logs may hold, how secrets are kept, and which data is used for building and which
for the pilot. It is not one component; each rule lives in the part named beside it.

## What a person can do with it

- **An administrator** decides whether the assistant is on and which provider answers (the Knovas Core, Anthropic or,
  since PMVP-26, the language model Knovas hosts),
  enters the provider's key, and sets access groups and folder rules; she sees the enforcement position and, alone,
  switches it after a confirmation (PMVP-42, built; it acts once the Knovas Core offers it). With «Knovas LLM» she
  sees the installation's usage as a sum and can turn a pseudonym back into a person; every such look is audited.
- **An employee** sees, continues and deletes only her own chats; a document opens only if her own search or view
  handed it to her, or, from an old chat, after the Knovas Core confirms she may still read it (PMVP-23).
- **Who may do what is decided by roles** (RB-1, RB-2, built, not yet verified): a person may do what her roles allow,
  and the Platform signs her requests with the access groups she holds directly and through her roles, never more than
  32.

## How it protects data and access

**What leaves the installation.**

| To | What | When |
|---|---|---|
| The chosen provider: the Knovas Core or Anthropic | the assistant's instruction, the passages this person's search returned (each up to 1,200 characters of the text around the hit, PMVP-20 context), the question and the chat so far (its questions and the statements of its answers; never an earlier passage or quote) (DEC-0086) | every question, only while the assistant is on |
| Anthropic | one invented passage and question, no customer text | an administrator presses "Verbindung testen" |
| The language model Knovas hosts («Knovas LLM», `knovas_llm`; on the secured API's address, with the firm's certificate and its key for the model) | the assistant's instruction, the passages this person's search returned, the question and the chat so far (as in the first row), **and the asking person's pseudonym** in place of the person. No name, e-mail address or id; no signed claim, no "the assistant, for this person", no signature | every question, only while the assistant is on and the provider is «Knovas LLM» (PMVP-26, built, not verified; the other side is planned) |
| The language model Knovas hosts | a request for the list of models with the key; no text, no pseudonym | an administrator presses "Verbindung testen" on that key |
| Anthropic, with «Brain-Werkzeuge» (`brain_mcp`) | the assistant's instruction, the question and the chat so far (as above), **and the company's gateway key and the gateway's address**: Anthropic uses the key to call the Knovas MCP gateway itself. What the gateway returns (search passages and up to 20,000 characters of each document Claude fetches) is read by Claude at Anthropic, and the passages Claude cites come back to the Platform | every question, only while the assistant is on and the mode is «Brain-Werkzeuge» (off by default; PMVP-20 brain-mcp) |
| The Knovas MCP gateway (from Anthropic, not from the Platform) | Claude's searches (`search`, a short query) and reads (`fetch`, a grant the search handed out), with the company's gateway key | the same; the gateway reads in the key's tenant **with no access groups and no person**: what a caller without groups may read, whatever the asking person's roles |
| The Knovas Core («Direkt», provider `knovas`, `/secured/llm/generate`) | the direct instruction, the question and the chat so far (its questions, the statements of its checked answers, its earlier direct answers; never a passage, quote, document name or pointer), with the assistant's own signed claim as every generation call; no search, no document read | a question with «Direkt» chosen, only while an administrator released it (`assistant.direct`, off by default; PMVP-28) |
| Anthropic («Direkt», provider `anthropic`) | the direct instruction, the question and the chat so far (as in the row above); no tool, no MCP server, no gateway key, also when «Brain-Werkzeuge» or «Wissensgraph» is the answer mode | the same (PMVP-28) |
| The language model Knovas hosts («Direkt», provider `knovas_llm`) | the direct instruction, the question and the chat so far (as above) **and the asking person's pseudonym**; its usage counted as for every answer | the same (PMVP-28) |
| The Knovas Core | searches and per-thing reads as the signed-in person, over the Platform's certificate (as today) | search, dossier |
| The Knovas Core | the assistant's searches and its generation calls with **the assistant's own signed claim** (its id, the groups and functions of its roles that the person also holds) and "the assistant, for this person" (both ids) | every question, only while the assistant is on (RB-6) |
| The Knovas Core | the assistant's reads of a document's text (`GET /secured/document/<id>/text`): only the documents this question's search returned, at most 8, with the same claim and "the assistant, for this person"; the document's id and where to read from, no text | every question, only while the assistant is on (PMVP-20 context) |
| The Knovas Core (for its MCP gateway) | per external agent, every minute: **20 signed claims** (the agent's id, the groups and functions of its roles, narrowed to its person if it has one), each valid at most 300 seconds; or "drop this agent's claims" | only while the switch «Agenten über das Knovas-Gateway» is on (off by default; RB-7) |

The pilot (Knovas GmbH) chose Anthropic on 21 November, so its passages may be sent there. Fonts and styles load from
the installation itself.

**«Brain-Werkzeuge»: a second way to read, with the company's key** (PMVP-20 brain-mcp, built 22 Nov, not yet
verified). With the answer mode `brain_mcp` the assistant does not search as the person: Claude calls the Knovas MCP
gateway with the company's gateway key, and the gateway reads **everything that key sees, whatever the asking person's
roles** (all documents under `disabled`, open ones under `enforcing`). The settings page says so in one line under the
mode («Brain-Werkzeuge lesen alles, was der Schlüssel Ihres Unternehmens sieht, unabhängig von den Rollen der Person.
Nur ohne «Ein» verwenden.»). **It must stay off under «Ein»** and wherever the people of one firm may not all read
everything; Core requests CR-R5 and CR-R6 (a gateway key bound to an agent's signed claims) would let the gateway read
as the person. The gateway key is stored encrypted like the Claude API key, never shown, logged or put into the audit
log ("geändert"); a gateway address outside `knovas.ch` or without https is refused, because Anthropic sends the key
there. The Platform never grants a document of such an answer: a stored chat opens it only after the Core confirms, as
the person, that she may read it; an unsaved answer shows the title alone. One log line per answer counts the tool
calls and results by id and number only.

**«Knovas LLM»: a pseudonym in place of the person** (PMVP-26, built 29 Nov, not verified). Behind the hosted
model's address stands third-party software (LiteLLM), which keeps its own records per `user`. So that those records
never name a person, the Platform sends a pseudonym: `HMAC-SHA256` of the person's id under a secret of this
installation, as 64 hex characters. What that means:

- **One person, one pseudonym; two people, two.** Knovas can count and limit per person and cannot tell who it is.
- **The secret** is 32 random bytes made once per installation, stored encrypted with the installation's settings
  key like the provider keys, in the Platform's own database. It is no entry of the settings page: nobody sees or
  changes it there, it never leaves the Platform, it is never written to a log, and it is not replaced.
- **If the installation's settings key (`PLATFORM_SETTINGS_KEY`) changes, «Knovas LLM» stops until the old key is
  back** (the founding engineer, 30 November). The secret then no longer opens (nor does the key for the model,
  sealed with the same key): no pseudonym can be made, so nothing is sent and every answer fails with the plain
  message. **There is no way to start a new secret**, by hand or by itself: a new one would change every person's
  pseudonym, and the pseudonyms already in Knovas's records could never be turned back into people. The settings
  key therefore has to be kept as carefully as the database. What says so: the settings page marks the key for the
  model as not readable; for the pseudonyms' secret itself the Platform's log line and «Pseudonym auflösen» say that
  it does not open (the settings page has no line of its own for it).
- **The way back is for administrators only**, on «Einstellungen» («Pseudonym auflösen»). The Platform keeps no
  list of pseudonyms beside people: it computes each person's pseudonym again and compares. **Every call is in the
  audit log**: who asked, when, which pseudonym, with which result; also "not found", a refusal (not an
  administrator), an aborted call (an expired form, a text that is no pseudonym) and an error. When the audit row
  cannot be written, nothing is resolved or shown. **The row does not name the person found** (the founding
  engineer, 30 November), so the audit log does not become a list of pseudonyms beside people. A person who was
  removed can no longer be found by her pseudonym.
- **The key for the model** is the firm's own, stored encrypted like the Claude API key, entered on the settings
  page only (no environment variable, no file), never shown, logged or put into an error.
- **Without a signed-in person, a key, a pseudonym or the firm's certificate no request is made.**

**Usage counts** (PMVP-26). For every answer of «Knovas LLM» the Platform adds one request and the tokens in and out
to a table of its own (`llm_usage`): per person, day, provider and model. **Numbers only**: no question, no
answer, no passage, no chat and no pseudonym. The count does not hang on the chats (deleting a chat, by hand or
after 90 days, leaves it) and is removed with the person. A person sees her own two months; an administrator sees
the installation's sum, **not the usage of single people** (the planner's assumption; no page or function lists it
per person). An administrator with access to the database could still read the rows.

**Access rights through the Brain's search.** In the passages mode (the default) the assistant finds documents only through the person's search (FU-14).
Since the founder's decision of 22 November it also reads, for the hits that search returned and only those, the text
around each hit from the Core's document text, under five limits, each tested: only documents this question's search
just returned; the Core decides every read and any refusal keeps the search's short text; as the person, with the same
claim as the search; at most 8 documents, 3 parts and 8 seconds of wall-clock time a question, one read at a time
(`ASSISTANT_CONTEXT_DOCS` 0 to 8, `ASSISTANT_CONTEXT_SECONDS` at most 8, `ASSISTANT_PASSAGE_CHARS` at most 2,000; a
larger value is cut to the most with a log line that names the setting, never the value); nothing of the text in a
log line. The Core does not yet read the claim on this request (CR-1c): with enforcement off it reads as the search
does, under the Core's `enforcing` it reads open documents only, and under «Ein» (`brokered`) it refuses every read,
so the short texts stay; it never reads a document the search did not return.

The dossier reads one thing at a time as the person; a thing she may not see looks like one that does not exist, and a fact whose
source document was not listed for her is marked "ohne Beleg" with the document hidden. **But** the Brain's search
follows rights only where a customer's enforcement is on, and it is off for every tenant today; until then a search,
and so what goes to a provider, may hold passages beyond the person's rights (RISK-03 on the assistant's card). No
customer is switched to "Ein" before the Core's end-to-end rights test has passed twice (DEC-0082).

**No customer text in logs** (founder, 19 November). MVP items log ids, counts, durations, status and error types,
and test their lines for customer text. A sweep of the whole web application (maintenance, pull request #55) removes
questions, bodies, passages, exception messages, document names and paths and e-mail addresses from every log line.

**The Knovas client's own lines** (RB-FIX-1, FU-43, verified with notes, integrated). When a call to the Knovas Core fails, the
Platform logs which kind of call it was (`/secured/access_groups/{id}`, never the id itself: a group's id can be a
name the firm chose), the answer's status, Knovas's error code when it is a short code word, Knovas's own number for
the request (so Knovas can find its side) and how long the answer was - never its text, which can quote a role's
name, a question or a passage. The same holds for the search's diagnostic line (it counted the passages but printed
them) and for an uploaded document (its name is no longer logged). The HTTP library under the client no longer writes
each request's address at the most detailed log level (it held document addresses).

**The errors the client hands to the rest of the Platform** (RB-FIX-2, built, not yet verified; RB-FIX-1 had said
this already held, which was true only for a refused call). An error the client raises names the kind of call and,
for a refusal, the status, Knovas's short error code and Knovas's request number - never the address with its
query (when Knovas could not be reached, the error used to quote the whole address, `?q=` with a name included, and
pages that log the error's trace wrote it), and never Knovas's own text (it can quote what was sent). A page that
shows a refusal says it in its own words. The Cortex pages' error lines no longer name the id from the address
either. The HTTP library's warnings (an answer whose headers do not parse, a full connection pool) are kept, with
every address in them replaced by `<url>`.

**Finding Knovas's own message.** The Platform's log line for a failed call, and the error the client raises, carry
Knovas's request number (`request_id=…`, Knovas's `X-Request-ID`). An operator who needs Knovas's full message
looks that number up in the Knovas Core's own logs, where every line of the request carries it (`trace_id`); the
Platform keeps only the short code and the number.

**Keyed fingerprints.** Where a log line must name a document, the sweep writes a fingerprint keyed with the
installation's own secret, so nobody can test a guessed client or matter name against the logs; without a key it says
"nokey", never an unkeyed fingerprint. An operator on the installation can compute a document's fingerprint to find
its lines.

**Secrets encrypted** (as built in PMVP-25, not yet verified). The provider's key is stored encrypted by the settings
store with the installation's settings key, which comes from the deployment, not from the repository. It never goes
back to the browser, into a log, an error, a page or the audit entry (which says "geändert"), and errors from the
provider are passed on without the request that carries it. Without a saved key no call is made. Keys used for
building are kept outside the repository.

**Chats** stay in the Platform's own database, owner only; the chat store does not encrypt their text itself.
Decided on 22 November and built with PMVP-23 (built, not yet verified): a chat keeps **the passages its answers
were made from** (readable by its owner only, deleted with the chat, never sent to a provider again; a follow-up
sends the earlier questions and statements only). A chat is **deleted automatically within a day after the 90 days since its last
message**, with its messages and passages: each web worker of the Platform checks once an hour, and one database
lock and the day's audit entry make the deletion run once a day for the whole installation, also across restarts.
The audit log records how many chats it deleted (`assistant.chats.retention`), nothing else: no title, owner or
id. The owner can delete a chat at any time, and removing a person removes her chats. Another person's chat answers
exactly like one that does not exist. "90 days after the last message" is the coordinator's reading of the
founder's "90 days", so a chat in use is not cut off; the founder may correct it.

**Roles** (RB-1, RB-2). Who may do what is now decided by roles, kept in the Platform's own database like accounts.
The move to roles happens inside the installation when the new version starts: nothing leaves it, nothing is written
to the Knovas Core, and everyone keeps the functions she had (each person passes the same standard pages and buttons
as before; tested). The one gain, as intended, is that everyone becomes a member ("Fragen und suchen"): where an
installation has opened a custom view, a profile view or the editing of document fields to members, people who were
not members before now get them. The old grants stay untouched for one release as the way back. A role's Core group
is only recorded until RB-4 links it in the Core on an administrator's action, so roles do not yet change what anyone
may read. No role name, description, person's name or address is written to a log. A request is never signed with more
than 32 access groups (the Core's limit): a change that would give a 33rd is refused, and nothing is dropped silently.

**A role's data** (RB-5, verified with notes, not yet integrated). What a role may read is a folder rule or a document's own rights
at the Knovas Core naming the role's group; the Platform keeps no copy and reads them back on every page. An
administrator adds or removes them on the role page, always after a dry run that names who will gain and who will lose
sight once enforcement is «Ein»; walling an open folder or document, or opening a walled one, needs an explicit tick.
The change takes the four-eyes path of the «Zugriff» pages (with the installation's bypass on, an administrator acts
alone and it is recorded; off, a second person confirms); only an administrator carries it out. **Until «Ein»
(CR-R1, CR-R2) the rules are stored at Knovas and hide nothing.** Moving direct group grants into roles changes nobody's
groups or functions (compared inside the move) and writes nothing to Knovas. Audit rows and logs hold ids and counts
only: never a path, a document's or group's name or a person; the approval request keeps the path for the approver's
page, and its log lines and audit rows name the role by id. The approvals' bypass line in the log names the
administrator by id, no longer by address.

**Agents** (RB-6, RB-7, built, not yet verified). An agent is a member of roles that is not a person: the Knovas
Assistent, or an external agent (Claude Code, Copilot) an administrator registers.

- **One rule for every agent:** it reads what its roles allow and, acting for a person, only what she may also read; a
  person's own direct access groups reach no agent, and no agent is in Administration. The Platform signs that claim;
  the Core stays the only judge of what it shows.
- **The assistant** asks the Core with its own claim narrowed to the person who asks, so an administrator can keep it
  out of a role («Personal») even for people in that role. This narrows only once the Core enforces the claim (CR-R1,
  «Ein»); until then it is signed and logged and changes nothing.
- **External agents** read through Knovas's MCP gateway (`mcp.knovas.ch`), never through the Platform, with a key Knovas
  issues for the agent's id. **The Platform holds no agent key**: no table has a column for one. The Core receives
  signed claims with the agent's groups and keeps them at most 300 seconds; an external agent reads through the gateway
  what its claim allows, at most 20 calls a minute. With the switch on, revoking an agent on the Agenten page drops
  its claims at the Core at once. Deactivating its person on the people page reaches the Core with the next minute's
  push, which drops them; the claims the Core already holds end within 300 seconds at the latest. Deleting a person
  deletes her agent and sends the Core nothing; its claims there also end within 300 seconds.
- **On client installations agents are switched on only after «Ein»** (founder, 21 November); the switch is off by
  default and, off, nothing about agents reaches the Core.
- **Logs and audit hold ids only:** an agent's id, counts, HTTP statuses and error classes; never a claim, an agent's
  or a person's name, a group id or a question.

**«Was sieht …?»** (PMVP-41, built 22 Nov, not yet verified). On the page «Zugriff» an administrator sees what
another person, a role or an agent reads: **the names and paths of documents and folders, never their content** - no
passage, summary or excerpt, also from a search run as that person (founder, 22 November). She may so see the names
of documents she cannot read herself. Each answered question writes one audit row, and nothing is shown when the row
cannot be written: the administrator, the person,
role or agent by id, the question and counts or the yes or no (and, for the assistant, the person it acts for, by id);
never a path, a search, a name or a group. Its log lines hold ids, counts and error classes only. Until «Ein» the
answers are computed from Knovas's rules and say so; after «Ein» the yes or no and the search are Knovas's own, asked as
that person or agent. The page writes nothing to Knovas.

**Who decides who reads what** (PMVP-42, built 22 Nov, not yet verified). One administrator switches the firm's
enforcement to «Ein» or «Aus» after a confirmation (founder, 22 November: no second administrator). **The Knovas Core
holds the gate:** it puts the firm into «Ein» only when its own preconditions hold (a registered key, a complete
backfill, two green end-to-end rights runs under `brokered` for its version) and refuses otherwise; «Aus» is always
accepted. The Platform checks none of it and keeps no record of runs; it shows what the Core reports. Each attempt that
reaches the Core is in the audit log by id (who, from, to, or the Core's reason code); no name, no group.

**Demo tenant and Knovas GmbH tenant.**

| | Demo law firm tenant | Knovas GmbH tenant (Client Zero) |
|---|---|---|
| Purpose | development data: invented law-firm documents | the measured pilot |
| What the build may do | read-only searches, at most one every two seconds; nothing else | nothing; its test questions, people and rights table come with PMVP-43 |
| What reaches it | nothing | only descriptions of the new components (a domain, four components, one decision), written by the existing loader when the KnowledgeBase change is merged; no document, no card mapping |

## Where it stands

| Item | State | Approves before main |
|---|---|---|
| Log sweep, pull request #55 | verified (second verification, with notes); not on main; not in the build branch | open: no class named |
| The Knovas client's log lines (RB-FIX-1, FU-43) | verified (with notes); integrated | Siran (sensitive) |
| The client's errors and the HTTP library's warnings without addresses or Knovas text (RB-FIX-2) | built; no verification verdict yet | Siran (sensitive) |
| Second log sweep (FU-22, FU-31) | not started; waits for #55 | its web-server part is deployment: sensitive |
| Key handling (PMVP-25) | built; no verification verdict yet | management (critical) |
| «Knovas LLM» (PMVP-26): a pseudonym in place of the person towards the hosted model; a new secret (the pseudonyms', sealed, never shown or replaced) and a new key (the firm's for the model, sealed); a new table of usage counts (numbers only, per person and day, removed with the person); the way back for administrators, every call audited | built 29 Nov on `feat/pmvp-26`, against a fake server; not verified; not integrated | critical (a secret, a migration) |
| «Direkt» (PMVP-28): the language model answers without search or passages; what leaves is the instruction, the question and the chat so far (which holds earlier checked statements from documents); a direct answer is stored with the chat as every answer (no reference, no model) and deleted with it after 90 days | built 1 Dec on `feat/pmvp-28`; not verified; off by default | sensitive |
| «Brain-Werkzeuge»: Claude reads through the Knovas MCP gateway with the company's key (PMVP-20 brain-mcp) | built 22 Nov on `feat/pmvp-20-brain-mcp`; no verification verdict yet; off by default | management (critical: a secret) |
| Enforcement switch (PMVP-42); pilot rights test (PMVP-43) | PMVP-42 built 22 Nov, verified with notes; a fix round on the notes (every switch attempt recorded before it is sent): one administrator switches after a confirmation, recorded by id; Knovas switches only when its own prerequisites hold (two green rights runs under `brokered` among them); PMVP-43 not started | management (critical); Siran (sensitive) |
| «Was sieht …?» (PMVP-41): an administrator sees the names of the documents another person, a role or an agent reads, never passage text; every look audited by id | built 22 Nov; no verification verdict yet; names only, every look audited (founder, 22 Nov) | Siran (sensitive) |
| Roles: the move to roles, functions and groups read from roles, the 32-group cap (RB-1, RB-2) | built; no verification verdict yet | management (critical: a migration) |
| Agents: one signed claim for every agent; external agents' claims handed to the Core behind a switch (RB-6, RB-7) | built; no verification verdict yet; acts with the Core's CR-R1, CR-R5, CR-R6 | management (critical: a migration, signing and claims) |
| A role's data: folder rules and document rights written to Knovas after a dry run, four eyes, adopting a group, moving direct grants (RB-5) | verified (with notes); not yet integrated; hides nothing until CR-R1, CR-R2 and «Ein» | Siran (sensitive) |
| The assistant's reads of the text around each hit, under the five limits (PMVP-20 context) | verified (with notes); its three fixes built, not yet verified; reads as the person once the Core takes the claim (CR-1c) | Siran (sensitive) |

## Decisions taken

| Date | Who | What |
|---|---|---|
| 19 Nov | founder | No customer text in the logs |
| 19 Nov | founder | Pilot with enforcement on; "Ein" only after two green end-to-end runs of the Core (DEC-0082) |
| 19 Nov | founder | No formal model needed for "reads only through search" (FU-14) |
| 20 Nov | after the sweep's first verification | The log fingerprint is keyed with the installation's secret |
| 21 Nov | founder | The customer chooses the provider; the pilot's passages may go to Anthropic |
| 21 Nov | founder | The Platform signs agents' claims; external agents use only Knovas's gateway ("Core gateway only"); on client installations agents only after «Ein» |
| 22 Nov | founder | The assistant may read the Core's document text for the hits its search returned, under five limits (POST-02 amended) |
| 22 Nov | founder | «Was sieht …?» shows document names only, never content, and every look is audited (PMVP-41) |
| 22 Nov | founder | One administrator alone switches enforcement, with a confirmation and an audit row; the gate for «Ein» is the Core's (CR-R7, CR-R8); the Platform keeps no record of rights runs (PMVP-42) |
| 22 Nov | founder | A chat keeps its passages (owner only, deleted with it); chats are deleted automatically after 90 days, read by the coordinator as 90 days after the last message (PMVP-23) |
| 22 Nov | founder | «Brain-Werkzeuge»: Claude may answer through the Knovas MCP gateway with the company's key, now; only without «Ein» (PMVP-20 brain-mcp) |
| 30 Nov | founding engineer | «Knovas LLM» (PMVP-26): the audit row of a resolved pseudonym does not name the person found; a changed settings key stops the provider until the old key is back, and there is no way to start a new pseudonym secret; usage stands on «Einstellungen», in a table of numbers (`llm_usage`) |

## Known limits and open points

- **Enforcement is off for every tenant.** The Core's last real end-to-end run (10 August) showed a document to a person
  without the right; the repair is outside this plan (Jira SS-664, SS-665, SS-572). Tripwire: no green run by 1 December.
- **Provider terms (FU-33):** region, retention and what a client contract says about sending passages: open before the
  first law firm. With «Brain-Werkzeuge» Anthropic also holds the company's gateway key for each request and reads
  whole fetched documents, not only passages.
- **«Brain-Werkzeuge» read beyond the person's rights** until the gateway reads as the person (CR-R5, CR-R6): only for
  a firm whose people may all read everything, and never under «Ein».
- **Older log lines on the build branch:** a document address (FU-25), until the sweep reaches main and main is
  merged into the build branch. The two lines of FU-09 (the Knovas client) are rewritten on the build branch by
  RB-FIX-1; the sweep changes the same lines, so that merge keeps RB-FIX-1's.
- **Left after the sweep (FU-22, FU-31):** text can still reach a log outside the web application (experiments runner,
  sync agent, scripts); the web server's default error log writes document addresses; the application server's own
  error line; two unkeyed fingerprints; refusals that name a view's file.
- **Harness limit (FU-36):** names differing only by "ß"/"ss", a ligature or a Unicode form count as one document, so a
  rights question could pass on the wrong one; the pilot's real names are checked before PMVP-60.

## Depends on

The Knovas Core's rights engine and its end-to-end test; the Platform's certificate (it sets the tenant); the
installation's web secret (fingerprints) and settings key (secrets, the pseudonyms' secret among them); Anthropic,
if chosen; the language model Knovas hosts, if chosen (PMVP-26).

## Owner

No single card; the rules sit on the assistant's, Admin's and access cards (engine owner role, proposed). The logs rule
is the founder's.

**Where the detail is:** `docs/platform-mvp/follow-ups.md` (FU-09, 14, 22, 25, 31, 33, 36, 37);
`docs/platform-mvp/work-orders/PMVP-25.md` (branch `feat/pmvp-25`), `PMVP-26.md` (branch `feat/pmvp-26`), `PMVP-20-passages.md`, `PMVP-20-context.md`, `RB-6-7.md` (branch
`feat/rb-6-7`); `docs/platform-mvp/core-requests.md` (CR-1c, CR-R1, CR-R5, CR-R6); branch
`maint/platform-logs-no-customer-text`; KnowledgeBase decision DEC-0082.
