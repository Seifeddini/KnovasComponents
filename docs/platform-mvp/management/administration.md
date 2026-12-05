# Administration (Verwaltung) and settings

State on 22 November 2026. Overview and status words: [README.md](README.md).

## What it is

The area where a firm's administrator manages the people who use the Platform, their roles and access groups, the
folder rules and document rights, and where a second person confirms risky actions. The installation's settings page,
where an administrator switches features on and chooses the assistant's provider, belongs here too, although a person
reaches it through her own block at the foot of the menu. Most of the console exists already on main; the MVP gives it
the new navigation and look and adds the assistant's and the views' settings.

## What a person can do with it

**Exists today (on main):**

- **People:** create an account, deactivate and activate it, reset a password, sign a person out everywhere, set roles
  and access groups. Sign-in is with e-mail address and password only.
- **Access:** access groups as a tree, folder rules, a document's access groups, the document list.
- **Approvals:** a guarded action (a document's access groups, a folder rule, erasing all documents) waits for a second
  person to confirm or reject it; an administrator acting alone is recorded as a bypass, and only an administrator
  switches the bypass.
- Ingestion, document fields and system checks (pages without a component card yet).

**New in the MVP:**

- The "Verwaltung" link and menu show each person exactly the Admin pages she may open (PMVP-11, integrated).
- **Settings page** (built, not yet verified): the assistant on or off (off by default), the provider (the Knovas Core
  or Anthropic), the model (Opus 5.5 by default, Sonnet 5.5, Haiku 5.5), the provider's key, and "Verbindung testen",
  which answers "funktioniert" or a plain reason ("Schlüssel abgelehnt", "ausgelastet", "keine Verbindung"); the Brain
  views switch (PMVP-30a). A value set in the deployment wins over the page; changes apply without a restart.
- **The new look (PMVP-40, in build):** Personen, Zugriffsgruppen and Dokumente as one column of the shared parts, the
  main action beside the title, roles in plain words, the group tree drawn as a tree, and marks only for exceptions
  (deactivated, locked, password change pending, a document that is not active).

- **«Was sieht …?» on the new page «Zugriff» (PMVP-41, built 22 Nov, not yet verified):** what a person, a role, the
  Knovas Assistent or an external agent reads; one document yes or no with the reason; a search as that person or
  agent, names only. Section below.

- **The enforcement position on «Zugriff» (PMVP-42, built 22 Nov, not yet verified):** one sentence for the position
  Knovas reports, and one administrator switching it after a confirmation. Section below. Until the Knovas Core has
  its two new routes (CR-R1a, CR-R8) the page says «unbekannt» and the switch waits for Knovas.

**Planned:** the pilot's rights test set (PMVP-43).

## Roles (the role builder, RB-1 and RB-2)

**What a role is.** A bundle with a name and a description: **functions** (what its members may do, from the ten the
Platform knows, such as "Freigaben bestätigen" or "Einlesen"), at most one **Core group** (what its members may read)
and **members** (people, and agents: the Knovas Assistent and external agents, RB-6 and RB-7). A person may do
everything any of her roles allows. The Rollen page (RB-3, RB-4) is described below under «Rollen bearbeiten».

**The two roles.** Every installation has exactly «Administration» and «Mitglied», and neither can be deleted.
Administration alone holds "Verwaltung" (the old administrator key), so an administrator is exactly a member of
Administration. Mitglied holds "Fragen und suchen". A new installation starts with these two only; its first
administrator joins Administration at the first start. Every other role is the firm's own.

**The move of an existing installation.** When the new version starts, the database is moved once, inside the
installation: everyone joins Mitglied; every administrator joins Administration; and for each combination of the other
functions that people hold, one role is made, named after its functions (for example «Freigaben bestätigen» or
«Experimente + Experimente verwalten»), and exactly those people join it. Nobody loses a function. The one change, as
intended, is that everyone gains "Fragen und suchen" (`member`), because everyone joins Mitglied. No standard page
checks it: every person passes exactly the console, Builder and Experimente pages and buttons they passed before (tested
for each function and for a sample firm). But an installation can make `member` count where it configures it: a
custom view or a profile view open to `member` (`views.profile_roles`), or editing document fields
(`web.doc_fields.edit_roles`). There, someone who held other functions but not `member` before the move now sees or
edits what members do. An installation that uses these settings should check them before the move. A very long
combination keeps its first words and a number, so every name is unique and at most 80 characters. The old grants
table stays untouched for one release as the way back: going back to the previous version restores everyone's
functions as they were at the move, but changes made after the move are lost.

**Safety rules built now.**

- **The last administrator stays.** Removing the last active person from Administration, on the Rollen page or the
  people page, or deactivating her, is refused with a plain message and nothing changes. Removals and deactivations
  wait for each other, so two at the same moment cannot both pass (RB-4 closed the last gap: a deactivation now takes
  the same lock as a removal).
- **At most 32 access groups per person**, directly and through her roles together, because the Knovas Core refuses a
  longer list. A change that would give a 33rd is refused with a plain message and nothing is written; the Platform
  never signs a request with more than 32 and never silently drops any.
- **Granting oneself a role needs no second administrator** (founder, 21 November).
- **Nothing reaches the Core on its own.** The Core is written only when an administrator saves a form on the Rollen
  page (below), never at start-up and never by opening a page.
- No role name, description, person's name or address is written to a log.
- **Bad input is answered with the page, never an error page** (RB-FIX-1): a role's name or description, or an
  agent's name, holding an invalid character (a NUL byte, which no browser form sends) is refused with a plain message
  before Knovas is asked; deactivating or activating a person the installation does not know is refused and nothing
  changes. One's own account is recognised however its id is spelled, so it cannot be deactivated by a spelling trick.

## Rollen bearbeiten (RB-3, RB-4)

**The page.** Verwaltung › «Rollen», right after «Personen», for administrators only. It shows the roles as a row of
tabs (each with its number of people) and one role at a time: its name and description, «Darf tun» (its functions in
words, never the technical keys), «Darf lesen» (the folders and documents the role reads, as Knovas holds them; see
«Was eine Rolle lesen darf» below, RB-5) and «Mitglieder» (the people in it). Under the card: "Eine Rolle gibt nie
mehr, als Sie selbst dürfen. Jede Änderung steht im Protokoll."

**What an administrator can do there.**

- **«+ Rolle anlegen»:** a name (1 to 80 characters, unique regardless of upper and lower case), an optional
  description and the functions. Knovas first creates a group of the same name for the role; only when Knovas answers
  is the role saved. If Knovas refuses, no role is made and the page says so. The description is set once, when the
  role is created.
- **«Umbenennen»:** Knovas renames the role's group first (its id stays, so nothing that points to it breaks); if Knovas
  refuses, the role keeps its old name. A role without a group (one the move of an existing installation made) is
  renamed in the Platform alone.
- **«Darf tun» › «Ändern»:** tick the functions. "Verwaltung" belongs to Administration alone and is never offered;
  Administration keeps it. A change counts from each member's next click.
- **«+ Mitglied hinzufügen» and «Entfernen»:** people join and leave a role; it counts from their next click. No
  second administrator is needed, also not for giving oneself a role. A person can hold at most 32 access groups
  through her roles and directly together; a change that would give a 33rd is refused.
- **«Rolle löschen»:** first every member leaves the role, then Knovas deletes its group, then the role is deleted. If
  Knovas no longer knows the group (it was removed there directly), the role is deleted and the log says so. If Knovas
  keeps the group, for example because data still name it, the role stays, without its members, and the page says so;
  delete it again once Knovas lets the group go.
- **The people page offers roles.** Each person's form shows every role with a tick box (a new installation: exactly
  Administration and Mitglied; the firm's own roles as they are made). Saving makes the person's roles exactly the
  ticked ones, all at once or not at all. «Person anlegen» still puts the new person into Mitglied only.

**The two roles.** Administration and Mitglied keep their names and cannot be deleted. They get their groups at
Knovas when an administrator presses «Mit Knovas verbinden» (shown while either has none): Administration gets the
firm's administrator group at Knovas (it must be exactly one; otherwise nothing is linked and the page says so), and
Mitglied a new group «Mitglied». A second press changes nothing. If Knovas already has a group «Mitglied», Mitglied
adopts it instead («Gruppe übernehmen», RB-5).

**What a Knovas refusal means.** Knovas decides about its groups. When it refuses (it is not reachable, or keeps a
group that data still name), the Platform keeps what it had and the page names Knovas as the reason; nothing is half
done, except deleting, where the members have already left (as the design orders it).

**The last administrator** keeps her role on every path: the remove button, the people page, the functions of
Administration (it keeps "Verwaltung"), deleting (Administration cannot be deleted) and deactivating (refused when she
is the last active one; two administrators who act at the same moment wait for each other).

**Everything is in the log.** Every change writes its row in the audit log in the same step as the change: who did
it, which role or person (by id), and the functions before and after (by their technical keys). Never a role's name,
description, a person's name or address. If the row cannot be written, the change is not kept and the page says so.

## Was eine Rolle lesen darf (RB-5)

**What the part «Darf lesen» shows.** The folders and sources whose folder rule at Knovas names the role's group, and
the documents whose own rights name it, each in a row («Ordner» or «Dokument»). The page reads them from Knovas every
time it is opened: the Platform keeps no copy, so a rule changed at Knovas directly shows as Knovas holds it. Opening
the page changes nothing anywhere.

**Adding and removing data.** «+ Daten hinzufügen»: choose «Ordner», «Quelle» or «Dokument» and give its path at
Knovas (a folder or source usually ends with «/»). Each row has «Entfernen …». **Every change starts with a dry run**
(«Probelauf») that says how many people will see the folder or document afterwards and how many will no longer see
it, with their names on request; only its button carries the change out, and the change is planned again from what
Knovas holds at that moment (what the browser shows is never trusted).

- **Adding a walled folder** (it has a rule with a group) adds the role's group to that rule; nobody loses sight.
- **A folder without a rule of its own** gets a new rule with the groups that govern it today plus the role's group,
  so again nobody loses sight. If documents are already read in under it, the dry run says that the new rule reaches
  them only after Knovas has re-applied the rules to them (CR-R3); until then their present rule stays.
- **Adding an open folder or document** (no group) would wall it off for everyone outside the role once «Ein» is on:
  the dry run warns and names everyone who would lose sight, and the change needs a tick («Ich habe die Warnung
  gelesen …»); without it, nothing is sent.
- **A document** keeps its present groups and gains the role's group; it leaves its folder rule (later changes to the
  folder's rule no longer reach it), and the dry run says so.
- **Removing** takes the role's group out of a rule or a document's own rights. When the role's group is the rule's
  only group, the rule is deleted instead of being emptied, and the rule of the folder above governs again; if nothing
  above is walled, the folder becomes open for everyone, and the dry run warns and asks for the tick. A rule is never
  sent to Knovas with no group.
- **No deny** (founder): a role only grants; a wall is a rule that leaves a role out.
- Administration has no data (its group is the firm's administrator group, which may change rights but reads nothing
  walled). A role without a group at Knovas (Mitglied before «Mit Knovas verbinden») gets data once it has one.

**Four eyes.** Adding and removing data are rights changes and take the same path as the «Zugriff» pages
(`acl_change`): while the installation's setting "administrators act alone" is on (the default since 14 August), an
administrator's change is made at once and the approvals page records that she acted alone; with the setting off,
the change waits under «Freigaben» for a second person, and nothing reaches Knovas until then. Nobody confirms her own
change. **Only an administrator carries a data change out**: an approver who is not an administrator may confirm it,
and an administrator then presses «Ausführen». When it is carried out, the change is planned again; if a folder has
become open meanwhile and the request carries no tick, nothing is sent (plan it again). The founder may tighten this
(four eyes even with the setting on); then a firm with one administrator could not change a role's data at all.

**Before «Ein».** Data changes are written to Knovas at once, but they **hide nothing until enforcement is «Ein»**:
while a firm's enforcement is off, Knovas stores rules and rights and shows every document to everyone. The part says
"… wirkt mit «Ein»" until the Platform knows that the firm's Knovas checks the signed claims (`brokered`); today
Knovas has no way to tell it, so the words always show (the coordinator adds a posture read to CR-R1). What waits is
the effect, not the write: every data change acts only with CR-R1 and CR-R2; a new folder over documents already read
in only with CR-R3; and in the short time a firm is switched to `brokered` before CR-R2 is built, Knovas refuses the
folder-rule changes and the page says so.

**Adopting an existing Knovas group** («Gruppe übernehmen», on Mitglied and the firm's own roles). A role takes over a
group Knovas already has as its group, with everything that group may read; a dry run first names the members who
gain it. This is the way out when «Mit Knovas verbinden» cannot create the group «Mitglied» because Knovas already has
one (FU-45): Mitglied adopts it, and «Mit Knovas verbinden» then links Administration alone. Refused: the
administrator group, a group another role has (one role, one group), a group Knovas does not list, Administration, a
role whose present group still has data (remove them first, each with its dry run), and a change that would give a
person a 33rd group. Knovas creates no group; the role's previous group is deleted at Knovas afterwards (if Knovas
keeps it, the page says so and the log has it). No second person is needed: adopting only grants sight, like adding a
member.

**Moving direct group grants into roles** (FU-41). With «Ein» the Knovas Assistent reads only what a person's roles
give, not the groups she holds directly. While anyone holds a group directly without an end date, the page offers «In
Rollen übernehmen …». Its dry run shows the new roles, what goes and what stays; the move then makes **one role per
directly held group** (no functions, named like the group at Knovas, «… (2)» when the name is taken), puts the
holders into it and removes their direct grants; a direct grant of a group a role of hers already gives goes too.
**Stay direct:** grants with an end date (an access window; a role membership has none), the administrator group, a
group Knovas does not list, and the group of a role the person is not in (joining would give her that role's
functions). Everyone's groups and functions are compared before and after, and any difference undoes the whole move;
nothing is written to Knovas, so nobody's sight changes today. A second move changes nothing. The people page can still
grant groups directly; the role page then offers the move again. **Open:** whether the people who keep direct grants
must be handled before «Ein» (the assistant will not read through those grants) is for the founder or coordinator.

**Everything in the log, by id.** Each data change writes its row after Knovas answers (outcome "error" when Knovas
refused): the role, its group, the rule's or document's id, the kind and how many people gain or lose sight; never the
path, a document's name, a role's or group's name or a person. Adopting writes the role and both group ids; the move
writes the new roles, the people (by id) and how many grants moved and stayed. The approvals' rows name the role
(`role:<id>`), never the folder; the approvals page shows the folder to the approver (a page, not a log).

## Agents (the role builder, RB-6 and RB-7)

**What an agent is.** A member of roles that is not a person. Every agent reads what its roles allow; when it acts for a
person, only what that person may also read. No agent joins Administration, and a person's own direct access groups
reach no agent: only roles give an agent data. The Platform signs each agent's claim (its id, its roles' groups and
functions); the Knovas Core accepts it as it accepts a person's.

- **The Knovas Assistent** is a member of every role but Administration, also of roles made later. An administrator
  takes it out of a role on the role page, under «Mitglieder» («darf nicht von KI genutzt werden», for example
  «Personal»). It always acts
  for the person who asks: every call it makes to the Core for an answer carries its own claim, narrowed to that
  person, and says "the assistant, for this person". It is switched off in the settings, not revoked.
- **External agents** (Claude Code, Copilot …) are registered on the new page **Verwaltung → Agenten**: a name, and
  either a person they act for (fixed for good; deactivating her stops the agent) or none («selbständig», then at most
  32 access groups). A new agent has no role; it joins roles on the role page («Mitglieder» › «+ Agent hinzufügen»). The page shows each agent's id; Knovas
  issues the agent's key for its gateway (`mcp.knovas.ch`) with that id. **The Platform holds no agent key** and never
  sees it. How to connect Claude Code is in `KnovasPlatform/docs/agents.md` (German).
- **Revoke** an external agent on the Agenten page: from that moment it has no claim; with the switch on, the Core
  drops its claims in the same request.
- **The switch «Agenten über das Knovas-Gateway»** (settings; `AGENTS_CORE_GATEWAY` pins it), **off** by default. On,
  the Platform hands the Core every minute, and at once after a change on the agent pages, 20 signed claims per live
  external agent, each valid at most 300 seconds (so an agent makes at most 20 calls a minute); a revoked agent, one
  whose person is inactive and one over 32 groups get theirs dropped. Changes made on the role or people page reach the
  Core at the next minute. Founder, 21 November: **on a client's installation agents are switched on only once
  enforcement is «Ein»**; the Knovas GmbH pilot may use them before, as it uses Claude Code today.
- **Every change is in the log by id**: agent created, revoked, added to or taken out of a role, with the acting
  administrator; never a name.


## Was sieht …? (PMVP-41)

**Where.** Verwaltung › **Zugriff** (`/admin/access`), for administrators only. An administrator picks a person, a
role, the Knovas Assistent (with the person it acts for: it never acts alone) or an external agent, and asks one of
three questions:

- **Darf … dieses Dokument lesen?** Yes or no, with the reason: the folder rule that gives the document its groups,
  or the document's own rights, the groups by name, and through which of her groups the person reads it.
- **Was findet … bei einer Suche?** The search runs as that person or agent. The page shows each hit by its name and
  path only, never a passage, a summary or an excerpt; at most 25.
- **Was liest …?** Every folder rule with a group the subject reads, and every document with rights of its own the
  subject reads: at most 25 rows, the rest a count («38 weitere») that opens the list, 50 rows at a time. One sentence
  adds that everything open is read too (no rule, or a rule without a group, and no rights of its own).

**Whose groups.** Exactly what Knovas would receive in the subject's signed claim: a person's own groups and her
roles' groups; a role's group; an agent's roles' groups, narrowed to the person it acts for (never a person's own
direct grant). A deactivated person, a revoked agent, an agent whose person is not active and a claim over 32 groups
read nothing: the Platform signs nothing for them, and the page says so. A document a group reads is also read by
whoever holds a group above it in Knovas's tree.

**Before «Ein» (today, for every firm).** Every answer is computed from Knovas's groups, folder rules and document
rights, and says that it acts with «Ein» and that while Knovas is on «Aus» everyone reads everything. A search shows
what Knovas finds today (everything), each hit marked: would the subject read it with «Ein».

**After «Ein».** Once the Platform can read that the firm's Knovas is `brokered` (CR-R1a; the client call comes with
PMVP-42), the yes or no and the search are Knovas's own answers, asked as that person or agent; where Knovas and the
computation differ, Knovas counts and the page says so. «Was liest …?» stays computed (Knovas has no such question),
and so does every answer about a role (a role has no claim of its own).

**What it reads.** One thing at a time: the subject's groups, the folder rules, the documents of each of the
subject's groups and the groups below them (at most 5 pages of 200 a group; a longer list says it may be incomplete),
one document's rights. Never the whole firm. It writes nothing to Knovas.

**In the log, by id, or not at all.** Every answered question writes one row (`access.what_sees`) before it is shown;
if the row cannot be written, the page shows nothing but «Die Abfrage konnte nicht protokolliert werden» (every look is
audited, founder, 22 Nov). The row holds the administrator, the subject
(person, role or agent) by id, the question, before or after «Ein», the counts or the yes or no, and for the assistant
the person it acts for, by id. Never a path, a search, a document's name, a group or a person's name. A refused
question writes nothing. The Builder's «Zugriff erklären» stays until a later clean-up (it reads only a person's
direct grants, not her roles').

## The enforcement position and its switch (PMVP-42)

**What it shows.** At the top of «Zugriff», one sentence for the position the firm's Knovas reports:

| Knovas reports | The page says |
|---|---|
| `brokered` | **«Ein»**: Knovas shows each person, the assistant and every agent only what their roles allow |
| `disabled` | **«Aus»**: Knovas hides nothing from anyone; roles and rules act once «Ein» is on |
| `enforcing` | **Teilweise** (marked as an exception): Knovas filters by groups but does not check the Platform's requests, so every search on the Platform sees only what is open |
| nothing, an error, anything else | **Unbekannt**: Knovas does not report the position yet |

While Knovas reports why «Ein» is not possible yet, the page says it in plain words, one sentence per reason: Knovas
does not know the Platform's key yet; the rights of documents already read in are not complete; the two green rights
runs Knovas requires for its version are missing; or a reason the page does not know. «Probe» is not shown or offered
(it needs the Core's CR-R4).

**Who switches.** **One administrator**, alone (founder, 22 November). Under the sentence, «Auf «Ein» schalten» (or
«Aus», or both while the position is «teilweise» or unknown) opens a short form: what the switch does («Ein»: from
then on every person, the assistant and every agent read only what their roles allow, and a document no role reaches
is hidden from everyone; «Aus»: everyone reads everything again), a tick «Ich habe gelesen, was das bewirkt» and one
button. Without the tick nothing is sent. No second administrator, no approval and no bypass setting take part.

**Knovas decides.** The Platform asks Knovas once; Knovas switches or refuses. Knovas alone checks whether «Ein» is
allowed: a registered key, a complete backfill, two green end-to-end rights runs under `brokered` for its version
(CR-R7). The Platform checks none of it and keeps no record of runs. A refusal is shown in the page's words;
«Aus» is always accepted (switching off must never be blocked). Afterwards the page shows the position Knovas reports,
never one it assumes.

**Before the Core changes (today).** Knovas has neither route yet: the page says «unbekannt», the switch is shown
disabled with «wartet auf Knovas», and nothing is sent. After CR-R1a the real position shows (and why «Ein» is not
possible yet); the switch stays disabled until Knovas says it offers it (`tenant_switch`). After CR-R8 the switch
works; «Ein» is refused with «die zwei grünen Rechteläufe fehlen» until CR-R7's runs are on Knovas's record. The same
read makes RB-5's «wirkt mit «Ein»» and «Was sieht …?»'s answers switch to Knovas's own by themselves.

**In the log, by id: every attempt, before it is sent.** Before the Platform asks Knovas, it writes a row
`enforcement.switch_attempted` (from, to); if that row cannot be written, nothing is sent and the page says so. The
request is sent **once**, never repeated. Afterwards a second row records the outcome: `enforcement.switched` (from,
to), `enforcement.switch_refused` (to, Knovas's code; `no_route` when Knovas has no route yet),
`enforcement.switch_failed` (Knovas answered with an error) or `enforcement.switch_unknown` (Knovas's answer was lost,
so it may have switched). When the outcome is unknown the page says «Ob umgeschaltet wurde, ist unbekannt» and shows
the position Knovas reports when it reads it again. Each row holds the administrator and the firm's tenant id; never a
name.

**The Builder's old request** (a second administrator approving `enforcing`) is retired: its two routes answer that
the switch is under Verwaltung › Zugriff and record nothing; the Builder's «Durchsetzung» shows the position read only.

## The Brain follows people and roles (DEC-0094, WS6; built 5 Dec, not yet verified)

When an administrator creates, deactivates or activates a person, changes a role, its functions, its Core group or its
people, or registers, revokes or moves an agent, the Platform tells the knowledge base on its own, and the Brain's
sync reads the change. Nobody has to click anything (DEC-0094 point 4).

- **When it tells.** Every such change writes its audit row in the same transaction; a row that cannot be written
  undoes the change. Since WS6 that holds for creating, deactivating and activating a person too: the account, its role
  Mitglied (or the end of its sessions) and the row are one transaction, and the row of a new person holds the role's
  id, no longer the address. Every row goes through one place, `identity/audit.py`; a row of a people change hands
  its id to `identity/people_changes.py`, which sends one GitHub `repository_dispatch` `platform-people-changed` per
  burst of changes, five seconds after the first, and only for rows a connection of its own can see, that is changes
  whose transaction committed. A refused or undone change sends nothing. The message carries the newest change's
  audit action and time, never a name or an address. It never slows down or fails the page: a broken connection to
  GitHub is logged with its status and tried again, at most three times.
- **What the Brain reads.** `GET /internal/brain/people-export` answers the people, agents, roles and memberships as
  a record stream (JSON Lines, the brain-runner's `records` format): ids, kinds (person or agent), active or not, a
  role's kind, function keys and Core group id, and who is a member of which role. No name, address or role name.
  It takes its own token (`Authorization: Bearer`), compared in constant time; without the token set it answers 404,
  with a wrong one 401; it reads no session and writes nothing.
- **The settings** (settings page, or the deployment's variables, which win):

  | Setting | Variable | What |
  |---|---|---|
  | Repository für die Brain-Synchronisation (`brain_sync.dispatch_repository`) | `BRAIN_SYNC_DISPATCH_REPO` | `<owner>/<name>` of the knowledge base; no product default (V1-G4): each tenant names its own in its deployment (the Knovas tenant: `KnovasPlatform/docs/deployment/knovas-tenant.md`) |
  | Token für die Brain-Synchronisation (`brain_sync.dispatch_token`) | `BRAIN_SYNC_DISPATCH_TOKEN` | a fine-grained GitHub token for that repository only, Contents read and write (what GitHub asks for a dispatch) |
  | Token für den Personen-Export (`brain_sync.people_export_token`) | `BRAIN_PEOPLE_EXPORT_TOKEN` | a long random value; the same value is the knowledge base's secret `PLATFORM_PEOPLE_EXPORT_TOKEN` |

  Without the repository or its token nothing is sent; without the export token the export does not exist.
- **What it does not do.** It does not tell the Brain about a password reset, a sign-out, a person's direct access
  groups or a role's data at the Core: none of them is in the export. Each gunicorn worker sends for its own requests,
  so two workers may send one message each in the same five seconds; the knowledge base queues its runs. A person in
  the Brain is linked to her Platform account by the account id on her Person entry (`platform_user_id`), copied once
  from this page; until then the roles reach the Brain and hold nobody.
- **Component card:** `docs/components/L2-platform-brain-people.card.yaml`.

## How it protects data and access

- **Each page checks on the server.** Every Admin route has its own role gate; the menu only reflects it. Signed out
  means the sign-in page; a wrong role is refused; a form without its security token is refused and nothing changes.
- **Gate tests for every route** of the three pages, the console's entry and System (signed out, member, administrator)
  are on PMVP-40's branch; on the build branch eight routes' gates are still seen in the code only (FU-17).
- **Two people for risky actions**, as above; a bypass is recorded.
- **Secrets** on the settings page are stored encrypted, never sent back to the browser and never logged. Only
  administrators may change installation settings or test the connection.
- **PMVP-40 changes no gate, route, rule or message**: look only.

## Where it stands

| Item | What | State | Approves before main |
|---|---|---|---|
| (existing) | the console | on main | |
| PMVP-11 | navigation of the area; the old tab row removed | verified 21 Nov (with notes); integrated | Siran (sensitive) |
| PMVP-25 | the assistant's settings and connection test | built; no verification verdict yet | management (critical) |
| PMVP-30a | the Brain views switch | built; no verification verdict yet | Jannik or Siran (routine) |
| PMVP-40 | the three pages in the new look; gate tests; the Admin card split in two (a new card "Zugriff" for the access pages) | in build (work pushed, builder's notes not written) | Jannik or Siran (routine) |
| PMVP-41 | "Was sieht …?" in Admin: what a person, a role, the Knovas Assistent or an external agent reads; one document yes or no with the reason; a search as that person (names only) | built 22 Nov (branch `feat/pmvp-41`); no verification verdict yet; computed until «Ein», Knovas's own answer after (CR-R1a, with PMVP-42's client call) | Siran (sensitive) |
| PMVP-42 | enforcement position and switch | built 22 Nov (branch `feat/pmvp-42`, on top of PMVP-41); no verification verdict yet: one administrator switches after a confirmation; the Core decides whether «Ein» is allowed and the page shows its reason; the Builder's request retired; no migration. Shows «unbekannt» and waits until the Core has CR-R1a and CR-R8 (and CR-R7's runs for «Ein») | management (critical) |
| PMVP-43 | the pilot's rights test set | not started | Siran (sensitive) |
| RB-1, RB-2 | roles: tables, the two roles, the move of an existing installation; functions and groups read from roles; the last-administrator rule and the 32-group cap | built; no verification verdict yet | management (critical: a migration) |
| RB-3, RB-4 | the Rollen page; creating, renaming and deleting roles, their functions and people; the people page offers roles; deactivating waits for removals (the last-administrator race) | verified (with notes); integrated | Siran (sensitive) |
| RB-6 | one claim for every agent; the Knovas Assistent a member of every role but Administration, answering with its own claim | verified (with notes); not yet integrated | management (critical: a migration, with RB-7) |
| RB-7 | external agents: the Agenten page, agents on the role page («Mitglieder»), their signed claims handed to the Core behind a switch (off) | verified (with notes); the agent rows on the role page added after RB-3/RB-4 were integrated; not yet integrated | management (critical: a migration, signing and claims) |
| RB-5 | a role's data («Darf lesen»): adding and removing folders, sources and documents with a dry run and four eyes; adopting an existing Knovas group; moving direct group grants into roles | verified (with notes); two fixes after it (F1, the adopt under its lock); RB-FIX-1 merged in; not yet integrated; acts with the Core's CR-R1, CR-R2 (and CR-R3 for folders already read in) | Siran (sensitive) |
| RB-FIX-1 | clean-up after the role builder: who holds a group counts her roles' groups (FU-42); the Rollen and Agenten pages get cards of their own (FU-44); a role or agent name with an invalid character and an unknown person on «Deaktivieren»/«Aktivieren» answer with the page and change nothing | verified (with notes); integrated | Siran (sensitive) |

## Decisions taken

| Date | Who | What |
|---|---|---|
| 19 Nov | founder | The Admin pages belong to the new domain "Workspace"; Admin may move later if it grows (DEC-0083) |
| 19 Nov | founder | The pilot runs with enforcement on; "Ein" only after two green end-to-end runs of the Core, so PMVP-42 is on the MVP's path and never cut (DEC-0082) |
| 20 Nov | founder | "Hide, place later": Einstellungen has no menu entry; the person's block leads there |
| 21 Nov | coordinator | The menu reads the roles each Admin gate lets in; as a result an ingestion manager now sees "Verwaltung", leading to Ingestion only |
| 21 Nov | coordinator | The assistant's key has no setting in the deployment files; it is entered on the settings page only |
| 21 Nov | founder | Roles: a new installation has only Administration and Mitglied; granting oneself a role needs no second administrator; the last-administrator rule stays; no deny |
| 21 Nov | founder | Agents: the Platform signs agents' claims; external agents are in the pilot and enforced like the assistant; **"Core gateway only"** (the Platform gets no agent endpoint, RB-8 dropped); **"only after «Ein»"** on client installations |
| 21 Nov | coordinator (RB-6, RB-7 work order) | A pool of 20 claims a minute per external agent, each at most 300 seconds; Knovas issues the gateway key with the agent's id; the assistant joins every role but Administration and its claim rides on every Core call of an answer; the switch is off by default |
| 21 Nov | coordinator (RB-1, RB-2 work order) | "Verwaltung" belongs to Administration alone; Administration's and Mitglied's Core groups are linked by an administrator in RB-4, not at start-up; a new account joins no role until the console makes it a member |
| 21 Nov | coordinator (RB-3, RB-4 work order) | Linking Administration and Mitglied to Knovas is its own button; the two keep their names; a role's description is set when it is created; adopting an existing Knovas group as a role's group moves to RB-5 (it brings data); a group Knovas no longer knows counts as deleted; no second administrator for role changes |
| 21 Nov | coordinator (RB-5 work order) | A role's data changes follow the existing four-eyes path and its bypass setting (founder told; may tighten it); only an administrator carries one out; adopting a group and moving direct grants need no second person; data are written to Knovas before «Ein» and read back, never kept in the Platform; one role per directly held group; a removal never empties a rule (it deletes it) |

## Known limits and open points

- **Phone width (FU-23):** the five Admin pages and the settings page scroll sideways; PMVP-40 reworks the Admin ones.
- **Contrast of the old green tints (FU-28)** below 4.5 to 1; PMVP-40 replaces them with the brand's.
- **The Admin card was over its size budget (FU-17)**; PMVP-40 split it. After the role builder it was over again
  (FU-44); RB-FIX-1 gives the Rollen page and the Agenten page a card each («Rollen», «Agenten»), because one card for
  both would still have been over the budget. RB-5's part of the Rollen page (a role's data) has a card of its own
  («Rollendaten») for the same reason.
- **"Was sieht …?" and the enforcement position** were the Builder's files (FU-20). «Was sieht …?» is now on «Zugriff»
  (PMVP-41, built); the Builder's «Zugriff erklären» stays until a clean-up retires it. The enforcement position is
  on «Zugriff» too (PMVP-42, built); the Builder only shows it. Decided by the founder on 22 Nov: one administrator
  switches enforcement, the Core holds the gate (two green rights runs under `brokered` are its own precondition), and
  «Was sieht …?» shows names only, every look audited.
- **The switch acts only once Knovas has CR-R1a and CR-R8** (and «Ein» only with CR-R7's two green runs); until then
  the page says «unbekannt» and «wartet auf Knovas». The Builder's table of old switch requests stays in the database,
  unused.
- **«Was sieht …?» before «Ein»** is a computation of Knovas's rule, not Knovas's answer; it may differ from what
  Knovas will do (for example while a new folder rule has not yet reached documents already read in, CR-R3). Whether
  Knovas lists other groups' documents for an administrator once «Ein» is on is to be checked on the demo tenant
  (work order PMVP-41, "Found while drafting").
- Ingestion, document fields and System have no card; their domain is open.
- Small findings: an approver who is also an ingestion manager lands on Ingestion; malformed roles give an error page;
  a signed-out call to the Builder's data routes is redirected to sign-in instead of refused (FU-24).
- The settings page's section title "Ansichten und Wissensbasis" now also holds the assistant's entries.
- **Roles and reading:** a role's group decides what its members may read only once enforcement is on («Ein»,
  PMVP-42, with the Core's CR-R1 and CR-R2) and data are attached to it (RB-5). Until then roles decide what a person
  may do; the part «Darf lesen» says "wirkt mit «Ein»".
- **A role's data, open points (RB-5):** a new folder rule reaches documents already read in only after Knovas
  re-applies the rules (CR-R3); a firm with many documents may see a note that not every document with its own rights
  is listed (the page reads a bounded number of pages from Knovas); the rows show no document counts per folder (one
  more Knovas call per row); the approvals page names the folder but not the role's name; people who keep direct
  grants after the move (end dates, the administrator group, unknown groups, groups of roles they are not in) are not
  handled yet (founder or coordinator).
- **Three readers of groups** (the Experimente search's "missing group" hint, the Builder's list of who holds a group,
  one check of viewers without groups) read only a person's direct groups until RB-FIX-1 (verified with notes, integrated):
  now each counts a group she holds through a role, and a direct group whose end date has passed no longer counts,
  as for what Knovas lets her read (FU-42).
- **Agents act only as far as the Core does.** Today the assistant's claim is signed and logged and narrows nothing
  (enforcement is off); agents are registered and members of roles, and the switch stays off. With CR-R1 («Ein»
  possible) the assistant reads only what its roles and the person hold; with CR-R5 the Core takes the external
  agents' claims; with CR-R6 an agent's own gateway key works. Until then the Knovas GmbH pilot keeps today's access
  for Claude Code (the internal MCP server, or a company key of the gateway).
- **At most 20 calls a minute per external agent** (the Core's pool maximum); more needs a higher maximum at the Core.
- **A deleted person's agent** disappears with her; the Core keeps its claims until they end (at most 300 seconds).

## Depends on

The Platform's identity store (accounts, roles, sessions, audit, approval queue) in the Platform's database; the
Knovas Core's access routes (groups, folder rules, document access, erasing); the Core's rights engine for enforcement;
the shell (navigation, look, page parts).

## Owner

The engine owner role, proposed on the cards (Verwaltung, "Zugriff", «Rollen», «Agenten», «Rollendaten» and
«Zugriff prüfen»);
a person has still to confirm it.

**Where the detail is:** `docs/platform-mvp/work-orders/PMVP-11.md`, `PMVP-40.md` (branch `feat/pmvp-40`), `PMVP-25.md`
(branch `feat/pmvp-25`), `RB-1-2.md` (branch `feat/rb-1-2`), `RB-3-4.md` (branch `feat/rb-3-4`), `RB-6-7.md`
(branch `feat/rb-6-7`), `RB-FIX-1.md` (branch `maint/rb-fix-1`), `RB-5.md` (branch `feat/rb-5`), `PMVP-41.md` (branch `feat/pmvp-41`),
`PMVP-42.md` (branch `feat/pmvp-42`); `docs/platform-mvp/core-requests.md` (CR-R1a, CR-R7, CR-R8); `KnovasPlatform/docs/agents.md`;
`docs/platform-mvp/design/role-builder.md`; `docs/components/L2-platform-admin.md`, `L2-platform-roles.md`,
`L2-platform-role-data.md`, `L2-platform-agents.md`; `docs/platform-mvp/follow-ups.md`.
