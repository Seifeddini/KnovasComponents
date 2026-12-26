# Running the connector from the Platform

Under [connector protocol v1](../../KnovasPlatform/docs/connector-protocol-v1.md) the connector is set up with one line and run from the Platform. It calls out only: no port is opened, and nobody can start a transfer from outside.

## A new connector

1. **In the Platform:** Builder → *Verbinden* → *Komponente anmelden* → *Dokumente aus Dateiablage / DMS*. The last step shows the line, with a one-time token (24 hours).
2. **At the company:** replace `/PFAD/ZUR/ABLAGE` and run it. It makes its own key and enrols; its certificate and the Brain's address come from the enrolment.
3. **In the Platform:** create a source *Dateiablage / DMS* on it: the folder under `/sources`, and its access groups, or `alle` for the whole tenant. A folder without that choice is refused. Its page says whether it can read each source.
4. **Probelauf, then Jetzt anwenden.** A dry run counts what it would send; an apply sends exactly that list, once.

## An installation that already runs

Add `RC_PLATFORM_URL` and `RC_ENROL_TOKEN` to its settings and restart. It keeps its own certificate, Brain address and saved folder list, with their access groups.

What changes: it no longer starts sending by itself (`RC_SYNC_AUTO_START_CONTINUOUS` is switched off). Its schedule in the Platform runs dry runs only, and a person applies. The inbound routes keep working if `KNOVAS_INTERNAL_API_URL` and `RC_INSTANCE_TOKEN` stay set, so the Ingestion tab still reaches it; a person can then still start a continuous sync from there, without a dry run. To rule that out, unset those two and publish no port.

## Behind Knovas Link

At a site with Knovas Link the connector talks to Link only (`RC_LINK_URL`, instead of `RC_PLATFORM_URL`): no enrolment, no Knovas certificate, no published port. Uploads and removals pass Link's relay to the Brain; status, commands and reports pass Link to the Platform. `deploy/docker-compose.documents.yml` runs it beside the site's package.

- **The sync stays as it is configured.** The saved folder list, its access groups and `RC_SYNC_AUTO_START_CONTINUOUS` are kept. It starts with Link's first answer; *Pausieren* in the Platform stops it, *Fortsetzen* starts it again. *Jetzt anwenden* starts its next cycle at once.
- **Every cycle that sent, removed or held something is reported** as a run: counts only. Held removals are approved in the Platform; the next cycle removes exactly the set that was shown.
- **Originals.** With a source *Dateiablage / DMS* on this connector, each upload records which source its original belongs to, and Link can fetch it once *Agenten dürfen Originale abrufen* is on. Documents sent before have no such reference until they are sent again. Not for Microsoft 365 folders read directly (`M365_FOLDER_URL`).
- **The folder list of an existing installation wins** over the source's folder. A new connector without a saved list uses the source, with *Probelauf* and *Jetzt anwenden*.
- **The Platform's Ingestion tab does not reach it**, as nothing calls in.

## Removals

A dry run lists the documents a complete scan no longer finds, as `retired`; an apply removes exactly those after its uploads. When the deletion guard holds them (more than 20 % and at least 3 of the tracked documents, or a source that came back empty), the dry run and the apply report `held`, and a person who may publish approves the held plan with a reason or rejects it on the connector's page. Details: [operations.md](operations.md#stop-sync). Until 2026-11-30 (SS-1184) this mode removed nothing.

## What it does not do yet

- **Send continuously:** new documents arrive when a person applies.
- **Work with the Platform's Ingestion tab, folder browser or Microsoft 365 preview** when it has no inbound route: those call the connector, which a one-line connector does not accept. Its folders and access groups are set on the source instead.
- **Renew its certificate by itself:** it holds for 365 days; *Token erneuern* gives a new one. Put the new token in `RC_ENROL_TOKEN` and restart.

## Settings

The top of `src/platform_link/bootstrap.py`; behind Knovas Link, of `src/platform_link/knovas_link.py`.
