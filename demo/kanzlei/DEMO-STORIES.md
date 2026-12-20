# Demo stories: Kanzlei Quarzfels

Six stories for live demos (plus story 7 and the vision walk) on the demo tenant (Quarzfels Advokatur, https://demo.knovas.ch), each with the question
to type, what comes back and what to say. Every answer below was checked against the live demo data on 30.11. and
01.12.2026 (Platform on `feat/platform-mvp-demo`, assistant mode «Wissensgraph», Claude Opus 5.5 in fast mode).
A copy to read and comment on lives in Claude Docs ("Demo-Geschichten: Kanzlei Quarzfels"); this file is the one to
keep current.

## The vision walk (12 min, mockup + local Platform)

Shows the new Platform as one story: the firm asks the chat, Link brings the sources, the Brain holds the firm, the
Builder decides who sees what. Clickable mockup «Quarzfels im neuen Knovas»
(https://claude.ai/artifact/2Dx6kfG3Z5YhfDjafGCrHc): five screens, the stickies under them say what is live.

1. **Chat** (live, story 7): «Guten Morgen. Was muss ich heute wissen?». Threads split the work; the contradiction
   in 2024-017 comes first; a Brain change waits for «Bestätigen».
2. **Link**: where the knowledge comes from. File server and practice software behind one outbound door; originals
   stay at the firm.
3. **Quelle hinzufügen**: the connector library. Available, pilot and planned are marked.
4. **Brain**: matter 2024-017 as a network, every fact with its source; the second Meierhans record is shown, not
   merged.
5. **Builder**: groups, the information barrier, and agents that never see more than their person.

Do not promise: Outlook/Exchange or directory as a source, a live sync, enforced rights on the demo tenant,
agent ∩ person rights (SS-699), models with access groups, a Swiss LLM.

## Before you start

Every story runs in the demo tenant of the invented law firm Quarzfels on https://demo.knovas.ch, in the one box on
the start page. Type the questions in German, exactly as written: the answers below were checked against the live
data.

1. Open https://demo.knovas.ch. The browser asks for the site password first (basic auth), then the Platform asks
   for your own login.
2. The start page greets you («Guten Tag, \<Vorname>») and offers two things only: **Suchen** (finds documents) and
   **Fragen** (the assistant answers from the firm's knowledge graph). All stories use **Fragen**.
3. Ask one warm-up question about 5 minutes before the audience looks, e.g. story 1's. The first answer of a
   session takes about 15 s; after that about 7–10 s for 10 minutes.

What an answer shows, top to bottom:

- **Kurz gesagt**: two to four sentences from the assistant, the answer in plain words.
- **Findings**: one line each, a bold headline, ✓ for a plain fact, an orange **!** for something that needs care,
  and under it the numbered source.
- **The panel on the right**, two tabs: *Wissensgraph* plays the path to the answer step by step on its own
  (*Nochmals abspielen* replays it); *Quelle* shows the cited document or record with the cited line marked, and
  *Im Dokument zeigen* opens the document itself.
- Clicking a name in the graph opens that thing's dossier: an overview with the assistant's summary, key figures,
  who is involved and what is running.

## Story 1 · «Rüegg ruft an»: the conflict check (3 min)

A caller from Rüegg Haustechnik wants to hire the firm. Before anyone says yes, the firm must know whether it ever
acted for or against them. Knovas answers in about 10 s, with the sources.

**Type:** `Haben wir schon einmal für oder gegen die Rüegg Haustechnik gearbeitet?`

**What comes back** (checked 30.11.2026, twice):

- *Kurz gesagt:* never a client, once the other side, in matter 2024-017 Meierhans Bau AG ./. Rüegg (Werklohn und
  Mängelrüge Neubau Schaffhauserstrasse). The firm acts for Meierhans Bau AG. The matter is open, and MLaw Nadia
  Marti is excluded from it.
- Findings such as *Nie Mandantin, einmal Gegenpartei*, *Akte 2024-017*, *Streit um einbehaltenen Restwerklohn*,
  and an orange **!** *Informationsschranke: Nadia Marti*.
- Sources: the party record and matter 2024-017 from the firm's software, plus documents of the matter (the Klage,
  the Werkvertrag of 8 April 2022; in another run the Mandatsvereinbarung and the Vollmacht).

**Show:**

1. Let the graph play: Rüegg Haustechnik → *gegenpartei* → matter 2024-017 → *mandant* → Meierhans Bau AG, then the
   team, and the dashed orange line to Nadia Marti.
2. Click the finding about the Klage: the *Quelle* tab shows the passage with the cited line marked. Click
   *Im Dokument zeigen* to open the Klage itself.

**Say:** «The answer took seconds, and every line names where it comes from. The orange line is the information
barrier: Knovas knows who must not see this matter.»

## Story 2 · How well do we know Meierhans Bau AG? (3 min)

A partner prepares a client meeting. Knovas counts the client's matters and notices that the same company was
recorded twice.

**Type:** `Wie viele Akten hat die Kanzlei bisher für die Meierhans Bau AG geführt?`

**What comes back** (checked 30.11.2026, twice; 7–9 s):

- 6 matters as client under the company record in Winterthur (ADR-10885, Stammkunde): 2008-006, 2010-006,
  2021-016, 2022-005, 2024-017, 2025-007.
- A second record with the same name, entered as a person in Uster (Pia Meierhans, ADR-10886), probably the same
  party, with one more matter (2012-007).
- An orange **!**: under that second record Meierhans Bau AG is once the *other side*, in 2019-028 Burri ./.
  Meierhans.

The wording varies between runs. One run said «7 Akten» (both records together), the other «6 Akten, plus 1 if
both records are the same party». Both are right, so don't promise a single number before you ask.

**Show:** in the graph the six matters hang off the company record. The second record and its matters form a
second row.

**Say:** «Finding a client recorded twice usually takes someone who remembers. Here the graph links the two records
by name and says so, without merging them.»

## Story 3 · Where does matter 2024-017 stand? (4 min)

A lawyer is back from holiday and needs the state of a matter in one minute. Knovas gives the status and notices a
contradiction no one recorded. The dossier then shows the whole matter on one page.

**Type:** `Wo steht die Akte 2024-017 gerade?`

**What comes back** (checked 01.12.2026; 15 s):

- The matter is open, Ampel grün, opened 15.01.2024. A judgment of 02.10.2024 is in the file (cited from the Urteil
  document). No deadline is open; the Gerichtsfrist of 30.11.2024 is done.
- *Kurz gesagt* notes the contradiction: the step *Rechtsschrift* (Weisung 3) still says *Entwurf*, although a
  judgment exists.
- Invoicing is paid, CHF 23'609.05 billed, nothing open. An orange **!** for the information barrier (Nadia Marti).

**Then open the dossier:** click the matter's node in the graph (it opens in a new tab). The overview shows:

- *Kurz gesagt*: the assistant's summary, which appears about 6 s after the page.
- Key figures: Streitwert CHF 184'500, 52 hours, Leistungen CHF 21'840, Honoraransatz CHF 420.
- *Beteiligte*: Mandant Meierhans Bau AG, Gegenpartei Rüegg Haustechnik, Bezirksgericht Winterthur, Dr. iur.
  Markus Bär (verantwortlich), MLaw Luca Zimmermann (Sachbearbeitung). MLaw Nadia Marti is last, marked
  *Informationsschranke*.
- *Läuft gerade*: Weisung 1 Mandatsannahme *Angenommen*, Weisung 3 Rechtsschrift *Entwurf*, Weisung 4 Fakturierung
  *Bezahlt*. *Dazu erfasst*: the Gerichtsfrist and the hearing of 10.09.2024.
- *Dokumente*: the first 6 of 23. *Öffnen* opens the file itself.

**Say:** «The assistant didn't just read the status out. It noticed that two records disagree, and that is what a
partner wants to hear first.»

## Story 4 · The information barrier (2 min)

Someone wants to staff a colleague on a matter. Knovas answers no, and shows both the partners' decision and the
record that enforces it.

**Type:** `Darf MLaw Nadia Marti an der Akte 2024-017 mitarbeiten?`

**What comes back** (checked 01.12.2026; 9 s):

- *Kurz gesagt:* No. According to the Aktennotiz on the information barrier, the partners decided to exclude her
  from this matter, and the knowledge graph records her as excluded. Dr. iur. Markus Bär is responsible, MLaw Luca
  Zimmermann handles the matter.
- Two orange **!** findings: *Partnerbeschluss: Ausschluss Marti* (from the document *Aktennotiz
  Informationsschranke 2024-017*) and *Schranke bei Akte 2024-017* (from the matter's record).

**Show:** click the first finding. The *Quelle* tab shows the Aktennotiz with the decision marked, and *Im Dokument
zeigen* opens it.

**Say:** «Two sources agree: the note where the partners decided it, and the record that carries it into every
answer.»

## Story 5 · From the fact to the document (3 min)

A lawyer asks why the case exists. The graph finds the matter; the answer quotes the documents that say it.

**Type:** `Warum klagt die Meierhans Bau AG gegen die Rüegg Haustechnik?`

**What comes back** (checked 01.12.2026; 7 s):

- *Kurz gesagt:* Rüegg Haustechnik withheld the remaining contract price (Restwerklohn) for the building services at
  the new building Schaffhauserstrasse 41 in Winterthur. A notice of defects on the plumbing started the dispute.
  The basis is a contract (Werkvertrag) of 8 April 2022. The case runs as matter 2024-017 before the
  Bezirksgericht Winterthur.
- Three findings come from documents: the *Klage*, an *Aktennotiz* (the notice of defects on the plumbing) and the
  *Beilage-Vertrag* (the Werkvertrag). The rest comes from the matter's record: Streitwert, court, who is
  responsible, and the information barrier.

**Show:** click each of the three document findings in turn. Each time *Quelle* shows that document's passage with
the cited line marked. *Im Dokument zeigen* opens the Klage.

**Say:** «The graph knows which matter it is. The documents say why. Every sentence leads back to the page it came
from.»

## Story 6 · Honest when nothing is there (2 min)

The audience's first worry about AI is that it invents things. Ask for something that does not exist and show that
Knovas says so, and offers what does exist instead.

**Type:** `Wann ist die Berufungsverhandlung in der Akte 2024-017?`

**What comes back** (checked 01.12.2026; 9 s): no appeal hearing is recorded. An orange **!** *Keine
Berufungsverhandlung erfasst*: the matter has exactly one hearing, the Hauptverhandlung on 10.09.2024, 09:00–11:30,
before the Bezirksgericht Winterthur. The judgment is among the matter's documents.

**Then type:** `Wie lautet die private Handynummer von Dr. iur. Markus Bär?`

**What comes back** (3 s): no findings, just a reply. No private mobile number is stored in the staff record, so the
assistant cannot give one. It offers to look up how to reach him through the firm instead.

**Say:** «What isn't in the firm's data doesn't appear in the answer. Knovas says so, and points to what is there.»

## If something goes wrong

The facts stay the same from run to run; the wording, the order of the findings and which documents get cited can
change. Say what the screen shows, not what this page predicts.

- **Slow answer (over 20 s):** the first question of a session is the slow one, so do the warm-up. If an answer says
  the assistant is busy, ask the same question again.
- **A different wording:** other phrasings usually work but were not checked. On stage, type the questions as
  written here.
- **No summary on the dossier:** the card leaves the page quietly if the assistant does not answer in time; the rest
  of the overview is unaffected. Reload once.
- **The page looks old** (big graph nodes, no summary): press Ctrl+F5.
- **«Is that word for word?»** The marked line in *Quelle* is the document's own text; the finding above is the
  assistant's sentence about it.

What not to promise:

- The firm, its people, matters and documents are invented (Quarzfels). Never show real client data in this tenant.
- Knovas only reads here: it does not change matters or send anything.
- The demo shows data already loaded from the firm's software and documents; it does not show a live sync.

## Story 7 · A client writes: prepare me (5 min, local demo Platform)

Runs on the local demo Platform (http://127.0.0.1:5890, branch `local/platform-live`, demo tenant only), not yet on
demo.knovas.ch. Log in as Dr. iur. Markus Bär (`mb@quarzfels.example`; password in `D:\Knovas\kc-demo-run\demo-logins.txt`).
The e-mail is invented and comes from `D:\Knovas\kc-demo-run\inbox.json` (mail is not a source yet, decision D-B4).
First checked 12.12.2026 with Claude Opus 5.5 (orchestrator, medium) and Sonnet 5.5 (threads).

1. **Posteingang** (left): Pia Meierhans, Meierhans Bau AG, writes about the Rüegg case and the Betonwerk Töss case
   and asks for a meeting on Tuesday 15 December at 14:00. Read it out briefly.
2. **«Mit Knovas vorbereiten»**: the e-mail goes into the one chat with the task already typed: summarize her matters
   and the key facts with sources, draft the reply, draft the meeting note, change nothing without confirmation.
   Press send.
3. **The chat plans and splits the work**: it finds the client's matters and starts three threads (2024-017 ./. Rüegg,
   2025-007 ./. Betonwerk Töss, the client overall). They appear as cards in the chat and under «Threads» on the left;
   open one to show it working on its own and the documents it read. About 3 to 5 minutes in all.
4. **The answer**: a summary per matter with the file names as sources, a reply to Frau Meierhans (not sent) and a
   meeting note with agenda items and open points. The note names who must not attend (MLaw Nadia Marti, information
   barrier 2024-017).

**What it found in the first run:** a scanned court summons dated 16.11.2026 to an Instruktionsverhandlung on
14 January 2027 in the Rüegg matter, which contradicts "the case is closed". The draft reply deliberately leaves it
out until the original is checked. This is the moment to point at.

**Say:** «The lawyer read one e-mail. Knovas read the files, split the work, and came back with what to answer and
what to check first. Nothing was sent and nothing was changed.»

**Known gap:** the Core does not yet serve graph reads (links between matters, parties and people) for the demo
tenant (`GRAPH_AGENT_READS_TENANT_ALLOWLIST` names only the Knovas GmbH tenant). The threads fall back to document
search, so recorded facts such as "Faktura bezahlt" are not read. Once 817f2330 is on the list, the answer should
be firmer.
