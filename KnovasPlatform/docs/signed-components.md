# Signierte Komponenten

**Stand: Vorschlag (BB-01), standardmässig aus.** Eigener Code meldet jeden Aufruf mit seiner eigenen Signatur an die
Plattform. Unter «Link» steht er auf der Karte um das Brain: links, was Daten hineinbringt, rechts, was Daten daraus bekommt.

## Einschalten

`BUILDER_SIGNED_COMPONENTS=true` in der Umgebung der Plattform. Migration `0031` legt vier neue Tabellen an. Ohne den
Schalter antworten alle Adressen dieser Funktion mit 404 und die Oberfläche zeigt nichts davon.

## Eine Komponente anlegen

Beide Wege brauchen die Berechtigung «Zugänge verwalten».

- **Unter «Link»:** «+ Input hinzufügen» oder «+ Output hinzufügen», dann «Eigenes Modul, hier anlegen». Sie erhalten
  Signatur, Einmal-Token (24 h) und Code.
- **Über MCP:** «Über MCP» gibt Ihnen einen persönlichen Schlüssel (90 Tage) und den Eintrag für Ihre
  Entwicklungsumgebung. Der Agent ruft `create_component` auf. Das Einmal-Token bekommt das Modell nicht zu sehen.

```js
import { component } from "@knovas/sdk";

const sync = component({
  name: "bexio-invoice-sync",
  signature: "knv_sig_0123-4567-89AB-CDEF",
  from: "bexio",
  to: "ingest-worker",          // «knovas» steht für Knovas selbst
});

const result = await sync.run(payload, async (data) => {
  // die eigentliche Arbeit
});
await sync.flush();             // nur nötig vor process.exit()
```

Beim Anlegen wählen Sie **Frontend** (wird von Menschen bedient) oder **Backend** (läuft im Hintergrund). Auf welcher Seite
das Modul steht, sagt sein Traffic: `to: "knovas"` ist Input, `from: "knovas"` ist Output. Vor dem ersten Aufruf gilt die Seite,
auf der es angelegt wurde. Ein Modul, dessen Traffic Knovas nicht nennt, steht ohne Linie da. Das Siegel erscheint, sobald
der Schlüssel registriert ist.

Die eigenen Module der Plattform (Eingabe im Chat, Mindmap, Verlaufsprotokoll) stehen ohne Siegel auf der Karte. Upload im
Dokumenten-Tab, Upload in der Admin-Ansicht und Sprachaufnahme sind als «geplant» eingezeichnet; es gibt sie noch nicht.

`@knovas/sdk` liegt unter [`component-sdk/js`](../component-sdk/js) (Node 20 oder neuer, ohne Abhängigkeiten) und ist
nicht auf npm veröffentlicht: `npm install /PFAD/ZU/KnovasPlatform/component-sdk/js`.

| Variable | Bedeutung |
|---|---|
| `KNOVAS_PLATFORM_URL` | Adresse der Plattform, nur `https://` (lokal auch `http://`) |
| `KNOVAS_COMPONENT_TOKEN` | Einmal-Token für den ersten Start, wenn die Komponente im Builder angelegt wurde |
| `KNOVAS_KEY_DIR` | Ordner des privaten Schlüssels, sonst `./.knovas`; er muss Neustarts überdauern |
| `KNOVAS_MCP_KEY` | nur für den MCP-Server |

## Was die Signatur belegt

- `knv_sig_…` ist eine öffentliche Kennung, kein Geheimnis. Es zählt der private Ed25519-Schlüssel, den die Komponente
  bei sich erzeugt und der den Rechner nie verlässt.
- Eine Meldung gilt 5 Minuten und zählt einmal; ein veränderter Inhalt wird abgelehnt.
- **Quelle, Ziel, Volumen und Dauer sind Angaben der Komponente.** Die Plattform sieht die Daten selbst nicht. Code, der
  das SDK nicht benutzt, erscheint nicht.
- Gesendet werden nur kurze Schlüssel und Zahlen, nie der Inhalt. Dokument- oder Personennamen gehören nicht in `from`
  und `to`.
- Einzelne Aufrufe bleiben einen Tag, die Summen je Gegenstelle bleiben, bis die Komponente entfernt wird.
- Schlägt eine Meldung fehl, läuft die Arbeit weiter; diese Meldung fehlt dann in den Zahlen.

Der genaue Vertrag (Adressen, Kopfzeilen, signierte Bytes) steht in
[`builder/signed.py`](../components/docbridge_integration/src/builder/signed.py).
