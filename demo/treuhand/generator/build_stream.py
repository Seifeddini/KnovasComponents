"""Build the invented Treuhand firm «Arvenhof Treuhand AG» as one record stream (connector protocol 2.0) for
brain-runner, plus the demo feed (calendar, overnight mail) for the local Agents service.

Everything is invented (Siran, 13 Dec 2026: a Treuhand demo next to Quarzfels). Deterministic (seed 7), so a
rebuild writes the same keys and only changed facts. Dates are relative to --today, so the Brain fits the demo
day it was loaded on; the planted catches (below) are what the five demo moments find.

Planted catches:
  K1 Sandra Keller (SK), Mandatsleiterin of 22 mandates: three e-mails in the files promise a closing date that no
     order records («Abschluss bis zur GV am ...»).
  K2 Three closing orders still say «Unterlagen angefordert» although an Eingangsmeldung shows the documents came
     in two weeks ago.
  K3 Four Pauschal mandates lose money: hours at rate exceed the flat fee; the cause is in a note (receipts in four
     batches, re-bookings, extra payroll runs); unbilled work older than 60 days on three more.
  K4 Schreinerei Ammann GmbH: Privatanteil Fahrzeug handled differently in the last two closings with no note; the
     owner (61) asked about Nachfolge by e-mail in May; no advisory mandate exists.
  K5 MWST: twelve quarterly clients have not delivered last quarter's documents; reminders already sent to five.
  K6 Daniel Weber (DW) left the firm but is still named Sachbearbeiter on four mandates.

    python build_stream.py --today 2026-12-13 --out stream.jsonl --feed demo-feed.json
    python build_stream.py --today 2026-12-21 --tag <day shown> --out /dev/null \
        --tagesstand <brain>/ontology/generated/tagesstand.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import random
from pathlib import Path

SOURCE = "treuhanddb"
FIRM = "FIRMA"
R = random.Random(7)

STAFF = [  # kuerzel, name, funktion, rolle, aktiv, ansatz
    ("BS", "lic. oec. HSG Beat Steiner", "Partner, dipl. Treuhandexperte", "Partner", "ja", 240),
    ("CW", "Claudia Wyss", "Partnerin, dipl. Steuerexpertin", "Partner", "ja", 250),
    ("SK", "Sandra Keller", "Mandatsleiterin, Fachfrau Finanz- und Rechnungswesen", "Mandatsleitung", "ja", 180),
    ("MH", "Marco Hess", "Mandatsleiter, Treuhänder mit eidg. FA", "Mandatsleitung", "ja", 180),
    ("LB", "Lea Brunner", "Mandatsleiterin, dipl. Treuhandexpertin", "Mandatsleitung", "ja", 190),
    ("TG", "Tim Graf", "Sachbearbeiter Buchhaltung", "Sachbearbeitung", "ja", 130),
    ("NM", "Nina Meier", "Sachbearbeiterin Buchhaltung und MWST", "Sachbearbeitung", "ja", 130),
    ("JR", "Jonas Roth", "Sachbearbeiter Steuern", "Sachbearbeitung", "ja", 140),
    ("SF", "Sara Fischer", "Sachbearbeiterin Buchhaltung", "Sachbearbeitung", "ja", 125),
    ("PK", "Petra Koch", "Lohnbuchhalterin", "Lohn", "ja", 130),
    ("EZ", "Eva Zürcher", "Administration und Empfang", "Administration", "ja", 90),
    ("DW", "Daniel Weber", "Sachbearbeiter Buchhaltung", "Sachbearbeitung", "nein", 125),
    ("AM", "Anna Moser", "Mandatsleiterin", "Mandatsleitung", "nein", 180),
    ("RS", "Roman Suter", "Sachbearbeiter Steuern", "Sachbearbeitung", "nein", 140),
]
ML = ["SK", "MH", "LB", "BS", "CW"]
SB = ["TG", "NM", "JR", "SF"]

BRANCHEN = ["Schreinerei", "Malergeschäft", "Sanitär", "Elektro", "Gartenbau", "Bäckerei", "Coiffeur", "Arztpraxis",
            "Zahnarztpraxis", "Architekturbüro", "Ingenieurbüro", "Physiotherapie", "Restaurant", "Velowerkstatt",
            "Fahrschule", "Druckerei", "Metallbau", "Immobilien", "IT-Dienstleistungen", "Werbeagentur",
            "Kosmetikstudio", "Getränkehandel", "Hofladen", "Carrosserie", "Bodenbeläge"]
NACHNAMEN = ["Ammann", "Baumann", "Bühler", "Frei", "Gerber", "Hofer", "Huber", "Kaufmann", "Keller", "Kunz",
             "Lehmann", "Marti", "Meier", "Moser", "Müller", "Schmid", "Schneider", "Steiner", "Studer", "Vogel",
             "Weber", "Widmer", "Wyss", "Zimmermann", "Brändli", "Egli", "Fehr", "Gasser", "Graf", "Hug", "Imhof",
             "Jäggi", "Kälin", "Lüthi", "Meili", "Nef", "Rüegg", "Sigrist", "Tanner", "Ulrich", "Walder", "Zingg"]
VORNAMEN = ["Hans", "Peter", "Urs", "Daniel", "Thomas", "Markus", "Reto", "Andreas", "Monika", "Ursula", "Sandra",
            "Barbara", "Claudia", "Nicole", "Sabine", "Martin", "Stefan", "Beat", "Esther", "Ruth"]
ORTE = [("8400", "Winterthur"), ("8404", "Winterthur"), ("8406", "Winterthur"), ("8408", "Winterthur"),
        ("8472", "Seuzach"), ("8352", "Elsau"), ("8311", "Brütten"), ("8307", "Effretikon"), ("8442", "Hettlingen"),
        ("8545", "Rickenbach"), ("8500", "Frauenfeld"), ("8303", "Bassersdorf")]
STEPS_ABSCHLUSS = ["Unterlagen angefordert", "Unterlagen eingegangen", "In Bearbeitung", "Review Mandatsleitung",
                   "Besprechung Kunde", "Abgeschlossen"]


def d(x: dt.date) -> str:
    return x.isoformat()


def chf(x: float) -> str:
    return f"{x:.2f}"


class Stream:
    def __init__(self):
        self.recs: list[dict] = []

    def rec(self, kind, key, fields, links=()):
        fields = {k: (v if isinstance(v, str) else str(v)) for k, v in fields.items() if v not in (None, "")}
        links = sorted({(r, e) for r, e in links if e})
        body = json.dumps([kind, fields, links], sort_keys=True, ensure_ascii=False)
        self.recs.append({"type": "record", "source": SOURCE, "external_id": key,
                          "version": hashlib.sha256(body.encode()).hexdigest()[:16],
                          "payload": {"record_kind": kind, "fields": fields,
                                      **({"links": [{"relation": r, "external_id": e} for r, e in links]}
                                         if links else {})}})


def workday(start: dt.date, n: int) -> dt.date:
    """The n-th working day after ``start``."""
    day = start
    while n > 0:
        day += dt.timedelta(days=1)
        n -= day.weekday() < 5
    return day


def build(today: dt.date, tag: dt.date | None = None):
    tag = tag or today
    s = Stream()
    Y = today.year if today.month >= 10 else today.year - 1        # the closing year now in season
    q_now = (today.month - 1) // 3 + 1
    q_last, qy = (q_now - 1, today.year) if q_now > 1 else (4, today.year - 1)

    s.rec("firma", FIRM, {"name": "Arvenhof Treuhand AG", "adresse": "Technikumstrasse 38, 8400 Winterthur",
                          "beschreibung": "Treuhandbüro mit 11 Mitarbeitenden: Buchhaltung, Abschlüsse, Steuern, "
                                          "MWST und Lohn für KMU und Privatpersonen in der Region Winterthur."})
    exits = {"DW": today - dt.timedelta(days=95), "AM": today - dt.timedelta(days=400),
             "RS": today - dt.timedelta(days=210)}
    for k, name, fn, rolle, aktiv, ansatz in STAFF:
        s.rec("mitarbeiter", f"MA-{k}", {"name": name, "kuerzel": k, "funktion": fn, "rolle": rolle, "aktiv": aktiv,
                                         "stundenansatz": ansatz, "austritt": d(exits[k]) if k in exits else None,
                                         "email": f"{k.lower()}@arvenhof.example"},
              [("gehoert_zu", FIRM)])
        # The Platform finds its user as a Person (PERS-*, with email): one per staff member, linked to the record.
        s.rec("person", f"PERS-{k.lower()}", {"name": name, "email": f"{k.lower()}@arvenhof.example"},
              [("ist_mitarbeiter", f"MA-{k}")])

    weisungen = [
        ("W-01", "Weisung 01 Mandatsannahme",
         "Vor jeder Mandatsannahme: Identifikation und GwG-Abklärung, wo das Mandat dem GwG untersteht "
         "(Domizil, Vermögensverwaltung, Zahlungsverkehr); schriftliche Mandatsvereinbarung mit Leistungen, "
         "Honorarform und Pauschale; Freigabe durch einen Partner."),
        ("W-02", "Weisung 02 Jahresabschluss",
         "Unterlagen bis Ende Februar anfordern, Eingang innert 3 Arbeitstagen im Auftrag erfassen. Abweichungen "
         "von der Vorjahrespraxis (z.B. Privatanteile, Abschreibungen, Rückstellungen) in der Abschlussnotiz "
         "begründen. Review durch die Mandatsleitung vor der Besprechung mit dem Kunden."),
        ("W-03", "Weisung 03 MWST-Abrechnung",
         "Unterlagen bis 20 Tage nach Quartalsende anfordern; erste Erinnerung nach 30 Tagen, zweite nach 45 Tagen "
         "mit Hinweis auf den Verzugszins der ESTV; Abrechnung spätestens 60 Tage nach Quartalsende einreichen."),
        ("W-04", "Weisung 04 Fakturierung und Nachkalkulation",
         "Aufwand monatlich fakturieren, spätestens nach 60 Tagen. Bei Pauschalmandaten jährlich nachkalkulieren: "
         "liegt der Aufwand zum Ansatz mehr als 15 % über der Pauschale, die Pauschale mit dem Kunden anpassen "
         "(Mandatsvereinbarung Ziffer 4)."),
        ("W-05", "Weisung 05 Stellvertretung und Übergabe",
         "Bei Abwesenheit über zwei Wochen übernimmt, wer im laufenden Jahr am meisten Stunden im Mandat erfasst "
         "hat; die Mandatsleitung schreibt eine Übergabenotiz: Stand je Auftrag, nächste Termine, Zusagen an den "
         "Kunden. Austretende Mitarbeitende werden am Austrittstag in allen Mandaten ersetzt."),
    ]
    for key, name, text in weisungen:
        s.rec("weisung", key, {"name": name, "inhalt": text}, [("weisung_von", FIRM)])

    mandanten, mandate = [], []
    used = set()
    # fixed ones first: the planted catches need them
    fixed = [("Schreinerei Ammann GmbH", "Hans Ammann", 61, "Pauschal", 9600, "SK", "TG"),
             ("Malergeschäft Brändli AG", "Urs Brändli", 54, "Pauschal", 7200, "SK", "NM"),
             ("Gartenbau Fehr GmbH", "Monika Fehr", 47, "Pauschal", 6000, "MH", "SF"),
             ("Bäckerei Lüthi AG", "Peter Lüthi", 58, "Pauschal", 8400, "LB", "TG"),
             ("Physiotherapie Meili GmbH", "Sabine Meili", 44, "Pauschal", 5400, "SK", "DW")]
    for i in range(180):
        if i < len(fixed):
            firma, inhaber, alter, form, pausch, ml, sb = fixed[i]
        else:
            while True:
                nn = R.choice(NACHNAMEN); br = R.choice(BRANCHEN)
                firma = (f"{br} {nn} " + R.choice(["GmbH", "AG", "GmbH", "Einzelfirma"])) if R.random() < .8 \
                    else f"{R.choice(VORNAMEN)} und {R.choice(VORNAMEN)} {nn} (privat)"
                if firma not in used:
                    break
            inhaber = f"{R.choice(VORNAMEN)} {firma.split()[1] if '(privat)' not in firma else firma.split()[-2]}"
            alter = R.randint(32, 70)
            form = "Pauschal" if R.random() < .45 else "Aufwand"
            pausch = R.choice([3600, 4800, 6000, 7200, 9600, 12000]) if form == "Pauschal" else None
            ml = "SK" if i < 22 else R.choice(["MH", "LB", "MH", "LB", "BS", "CW"])
            sb = "DW" if i in (31, 47, 88) else R.choice(SB)
        used.add(firma)
        plz, ort = R.choice(ORTE)
        mk = f"MDT-{1001 + i}"
        mnk = f"KD-{2001 + i}"
        privat = "(privat)" in firma
        mwst = None if privat else ("quartalsweise" if R.random() < .7 else "halbjährlich")
        lohn = (not privat) and R.random() < .5
        leistungen = ["Steuererklärung"] if privat else (["Buchhaltung", "Jahresabschluss", "Steuern"]
                                                          + (["MWST"] if mwst else []) + (["Lohn"] if lohn else []))
        if mk == "MDT-1001":
            mwst, lohn, leistungen = "quartalsweise", True, ["Buchhaltung", "Jahresabschluss", "Steuern", "MWST", "Lohn"]
        seit = today.replace(year=today.year - R.randint(1, 18))
        s.rec("mandant", mnk, {"name": firma, "art": "Privatperson" if privat else "Unternehmen",
                               "inhaber": inhaber, "inhaber_alter": alter, "plz": plz, "ort": ort,
                               "email": f"info@{firma.split()[0].lower()}-{firma.split()[1].lower()}.example",
                               "kunde_seit": d(seit)}, [])
        mandanten.append(mnk)
        mandate.append(dict(key=mk, kunde=mnk, firma=firma, inhaber=inhaber, alter=alter, form=form, pausch=pausch,
                            ml=ml, sb=sb, mwst=mwst, lohn=lohn, privat=privat, i=i,
                            fields={"name": f"{firma}: {', '.join(leistungen)}", "leistungen": ", ".join(leistungen),
                                    "honorarform": form, "pauschale_chf": chf(pausch) if pausch else None,
                                    "mwst_periode": mwst, "status": "aktiv", "seit": d(seit),
                                    "mandatsvereinbarung_vom": d(seit + dt.timedelta(days=20))}))

    docs = []

    def doc(key, mk, name, art, datum, text, von=None):
        docs.append(key)
        s.rec("dokument", key, {"name": name, "art": art, "datum": d(datum), "inhalt": text,
                                "pfad": f"\\\\arvenhof-fs\\Mandate\\{mk}\\{name}"},
              [("dokument_von", mk), ("erstellt_von", f"MA-{von}" if von else None)])

    orders = []
    mwst_open_day = []                 # open MWST orders, written with the day's work
    R2 = random.Random(11)             # their own dice, so the stream's stay as they are
    loss = {"MDT-1001": "Die Belege kamen in vier Tranchen, zuletzt im Juni; jede Tranche verlangte Umbuchungen.",
            "MDT-1002": "Zwei zusätzliche Lohnläufe für Aushilfen und eine Nachdeklaration der AHV.",
            "MDT-1003": "Kunde wechselte im März die Bank; 900 Buchungen doppelt importiert und korrigiert.",
            "MDT-1004": "Inventar zweimal neu erfasst, weil die Filiale Seuzach eine eigene Liste führte."}
    for m in mandate:
        mk, ml, sb = m["key"], m["ml"], m["sb"]
        ansatz = dict((k, a) for k, _, _, _, _, a in STAFF)
        jahr_stunden = 0.0
        kinds = []
        if not m["privat"]:
            kinds.append(("Jahresabschluss", Y, dt.date(Y + 1, 4, 30)))
        kinds.append(("Steuererklärung", Y, dt.date(Y + 1, 9, 30)))
        if m["mwst"] == "quartalsweise":
            kinds.append((f"MWST Q{q_last}", qy, dt.date(qy, q_last * 3, 1) + dt.timedelta(days=90)))
        if m["lohn"]:
            kinds.append(("Lohn", Y, dt.date(Y + 1, 1, 31)))
        for art, jahr, ziel in kinds:
            ok = f"AUF-{mk[4:]}-{art.replace(' ', '').replace('ä', 'ae')}-{jahr}"
            if art == "Jahresabschluss":
                if today.month >= 10 or today.month <= 2:
                    stp = R.choices(STEPS_ABSCHLUSS[:3], [6, 3, 1])[0]
                else:
                    stp = R.choice(STEPS_ABSCHLUSS)
            elif art.startswith("MWST"):
                stp = R.choices(["Unterlagen angefordert", "Unterlagen eingegangen", "Abgerechnet"], [3, 2, 5])[0]
            else:
                stp = R.choice(["Unterlagen angefordert", "In Bearbeitung", "Eingereicht"])
            if m["i"] in (5, 9, 14):                      # K2: status stale, the documents came in
                stp = "Unterlagen angefordert" if art == "Jahresabschluss" else stp
            if mk == "MDT-1001" and art.startswith("MWST"):
                stp = "Unterlagen angefordert"
            std = round(R.uniform(4, 26), 1) if art == "Jahresabschluss" else round(R.uniform(1, 8), 1)
            if mk in loss:
                std *= 2.4
            angefordert = ziel - dt.timedelta(days=R.randint(150, 200)) if art != "Jahresabschluss" \
                else today - dt.timedelta(days=R.randint(20, 45))
            if art.startswith("MWST"):
                angefordert = dt.date(qy, q_last * 3, 1) + dt.timedelta(days=50)
            angefordert = min(angefordert, today - dt.timedelta(days=14))      # never asked for in the future
            if art.startswith("MWST") and stp != "Abgerechnet":
                # Open MWST work follows the day shown (mapping `demotag`): asked for 50 days ago, so the
                # reminders of Weisung 03 are due, and to be filed within the extended deadline next week.
                got = None if stp == "Unterlagen angefordert" else d(tag - dt.timedelta(days=R2.randint(4, 20)))
                if got:
                    R.randint(5, 30)           # the draw the stream's record made, so nothing after it shifts
                mwst_open_day.append({"key": ok, "name": f"{art} {jahr} {m['firma']}", "art": "MWST",
                                      "jahr": str(jahr), "periode": art.split(" ")[1], "schritt": stp,
                                      "zieltermin": d(workday(tag, 6)), "stunden_bisher": f"{std:.1f}",
                                      "mandat": mk, "verantwortlich": f"MA-{sb}",
                                      "unterlagen_angefordert_am": d(tag - dt.timedelta(days=50)),
                                      "unterlagen_eingegangen_am": got or ""})
            else:
              s.rec("auftrag", ok, {"name": f"{art} {jahr} {m['firma']}", "art": art.split(" ")[0], "jahr": jahr,
                                    "periode": art.split(" ")[1] if art.startswith("MWST") else None,
                                    "schritt": stp, "zieltermin": d(ziel),
                                    "unterlagen_angefordert_am": d(angefordert),
                                    "unterlagen_eingegangen_am": None if stp == "Unterlagen angefordert" else
                                    d(min(angefordert + dt.timedelta(days=R.randint(5, 30)),
                                          today - dt.timedelta(days=2))),      # never received in the future
                                    "stunden_bisher": f"{std:.1f}"},
                    [("auftrag_von", mk), ("verantwortlich", f"MA-{sb if sb != 'DW' else sb}")])
            orders.append((ok, m, art, stp))
            # time per person on the order (aggregated time entries)
            people = [sb, ml] + ([R.choice(SB)] if R.random() < .5 else [])
            if ml == "SK" and R.random() < .6:
                people.append(R.choice(["MH", "LB"]))
            people = list(dict.fromkeys(people))
            shares = [R.uniform(.2, 1) for _ in people]
            for who, sh in zip(people, shares):
                h = round(std * sh / sum(shares), 1)
                if h <= 0:
                    continue
                jahr_stunden += h * ansatz[who]
                s.rec("zeitaufwand", f"ZA-{ok[4:]}-{who}",
                      {"name": f"{who}: {h:.1f} h auf {art} {jahr} {m['firma']}", "stunden": f"{h:.1f}",
                       "wert_chf": chf(h * ansatz[who]), "letzte_erfassung": d(today - dt.timedelta(days=R.randint(1, 90)))},
                      [("aufwand_fuer", ok), ("erfasst_von", f"MA-{who}")])
        # money per mandate and year
        wert = jahr_stunden
        if m["form"] == "Pauschal":
            fakt = m["pausch"] * (today.month / 12 if today.year == Y else 1)
        else:
            fakt = wert * R.uniform(.55, .95)
        unbilled_old = 0.0
        if m["i"] in (21, 34, 57):
            unbilled_old = round(R.uniform(2400, 5200), -1)
        m["fields"].update({"wert_zum_ansatz_chf": chf(wert),
                                    "fakturiert_chf": chf(fakt), "nicht_fakturiert_ueber_60_tage_chf": chf(unbilled_old),
                                    "nachkalkulation": (f"Aufwand zum Ansatz CHF {wert:,.0f} gegenüber Pauschale "
                                                        f"CHF {m['pausch']:,.0f}".replace(",", "'"))
                                    if m["form"] == "Pauschal" else None})
        # invoices
        for n in range(R.randint(2, 4)):
            rd = today - dt.timedelta(days=R.randint(10, 330))
            betrag = (m["pausch"] / 4 if m["pausch"] else max(400, wert / 3)) * R.uniform(.8, 1.1)
            offen = R.random() < .15
            s.rec("rechnung", f"RE-{mk[4:]}-{n + 1}",
                  {"name": f"Rechnung {mk[4:]}-{n + 1} {m['firma']}", "datum": d(rd), "betrag_chf": chf(betrag),
                   "status": "offen" if offen else "bezahlt",
                   "faellig_am": d(rd + dt.timedelta(days=30))}, [("rechnung_von", mk)])
        if mk in loss:
            doc(f"DOK-{mk[4:]}-NK", mk, f"Aktennotiz Nachkalkulation {Y}.txt", "Aktennotiz",
                today - dt.timedelta(days=R.randint(10, 40)),
                f"Nachkalkulation {Y}, {m['firma']}. {loss[mk]} Mehraufwand bisher nicht mit dem Kunden besprochen. "
                f"Pauschale gemäss Mandatsvereinbarung Ziffer 4 anpassbar.", ml)
        if m["form"] == "Pauschal" and m["i"] < 60:
            doc(f"DOK-{mk[4:]}-MV", mk, "Mandatsvereinbarung.pdf", "Mandatsvereinbarung",
                today - dt.timedelta(days=R.randint(400, 3000)),
                f"Mandatsvereinbarung zwischen {m['firma']} und Arvenhof Treuhand AG. Ziffer 2 Leistungen: "
                f"Buchhaltung, Jahresabschluss, Steuern. Ziffer 4 Honorar: Pauschale CHF {m['pausch']:,.0f} pro Jahr; "
                f"übersteigt der Aufwand zum Ansatz die Pauschale um mehr als 15 %, kann die Pauschale für das "
                f"Folgejahr angepasst werden.".replace(",", "'"), ml)

    # K1 Keller's promises by e-mail
    gv = today + dt.timedelta(days=95)
    for i, mk in ((1, "MDT-1007"), (7, "MDT-1009"), (12, "MDT-1013")):
        m = mandate[int(mk[4:]) - 1001]
        doc(f"DOK-{mk[4:]}-MAIL-GV", mk, "E-Mail an Kunde (abgelegt).msg", "E-Mail",
            today - dt.timedelta(days=20 + i),
            f"Von: Sandra Keller. An: {m['inhaber']}. Betreff: Abschluss {Y}. Guten Tag, wir stellen Ihnen den "
            f"Abschluss {Y} bis zur Generalversammlung am {gv:%d.%m.%Y} sicher fertig, inkl. Antrag zur "
            f"Gewinnverwendung. Freundliche Grüsse, Sandra Keller", "SK")
    # K2 documents arrived although the order says requested
    for i in (5, 9, 14):
        m = mandate[i]
        doc(f"DOK-{m['key'][4:]}-EING", m["key"], "Eingangsmeldung Unterlagen.txt", "Eingangsmeldung",
            today - dt.timedelta(days=14),
            f"Eingang am Empfang: Bundesordner Belege {Y}, Kontoauszüge und Inventarliste von {m['firma']}. "
            f"Erfasst von Eva Zürcher.", "EZ")
    # K4 Ammann: Privatanteil and Nachfolge
    doc("DOK-1001-AN-1", "MDT-1001", f"Abschlussnotiz {Y - 2}.txt", "Abschlussnotiz", dt.date(Y - 1, 4, 12),
        f"Abschluss {Y - 2} Schreinerei Ammann GmbH. Privatanteil Fahrzeug (VW Transporter) 0,9 % pro Monat vom "
        f"Kaufpreis, gemäss Merkblatt N1/2007 ESTV. Abschreibungen wie Vorjahr.", "SK")
    doc("DOK-1001-AN-2", "MDT-1001", f"Abschlussnotiz {Y - 1}.txt", "Abschlussnotiz", dt.date(Y, 4, 9),
        f"Abschluss {Y - 1} Schreinerei Ammann GmbH. Privatanteil Fahrzeug nach effektiven Privatkilometern "
        f"(Fahrtenbuch) erfasst. Abschreibungen wie Vorjahr.", "TG")
    doc("DOK-1001-MAIL-NF", "MDT-1001", "E-Mail Hans Ammann Nachfolge.msg", "E-Mail", dt.date(Y, 5, 22),
        "Von: Hans Ammann. An: Sandra Keller. Betreff: Frage. Grüezi Frau Keller, ich werde bald 62 und mache mir "
        "Gedanken, wie es mit der Schreinerei weitergeht. Mein Sohn will nicht übernehmen, vielleicht ein "
        "Mitarbeiter. Können wir das einmal anschauen? Gruss Hans Ammann", None)
    # K5 MWST reminders already sent to five
    mwst_open = [ok for ok, m, art, stp in orders if art.startswith("MWST") and stp == "Unterlagen angefordert"]
    for ok in mwst_open[:5]:
        mk = "MDT-" + ok.split("-")[1]
        doc(f"DOK-{mk[4:]}-MWST-ER1", mk, f"Erinnerung MWST Q{q_last}.msg", "E-Mail",
            today - dt.timedelta(days=20),
            f"Erste Erinnerung: Bitte senden Sie uns die Unterlagen für die MWST-Abrechnung Q{q_last} {qy}.", "NM")

    # The day's work (mapping `demotag`, not this stream, so it can follow the day shown in a minute): the budget
    # for next year, two mandates per Mandatsleitung, one of the two waiting for the Mandatsleitung's review; and
    # for each partner two decisions on a new Pauschale after the Nachkalkulation of the loss mandates (Weisung 04).
    # Due on the coming working days. Chosen without the random generator, so nothing else shifts.
    tagesstand = list(mwst_open_day)

    def day_order(key, name, art, schritt, due, mk, who, stunden, eingegangen=True):
        tagesstand.append({"key": key, "name": name, "art": art, "jahr": str(tag.year + 1), "schritt": schritt,
                           "zieltermin": d(workday(tag, due)), "stunden_bisher": stunden, "mandat": mk,
                           "verantwortlich": f"MA-{who}",
                           "unterlagen_angefordert_am": d(tag - dt.timedelta(days=28)) if eingegangen else "",
                           "unterlagen_eingegangen_am": d(tag - dt.timedelta(days=12)) if eingegangen else ""})

    leads = ("BS", "CW", "MH", "LB", "SK")
    for ml in leads:
        own = [m for m in mandate if m["ml"] == ml and m["sb"] not in exits and "(privat)" not in m["firma"]][:2]
        for n, m in enumerate(own):
            day_order(f"AUF-{m['key'][4:]}-Budget-{tag.year + 1}", f"Budget {tag.year + 1} {m['firma']}", "Budget",
                      "Review Mandatsleitung" if n else "In Bearbeitung", 1 + (n + leads.index(ml)) % 3, m["key"],
                      m["sb"], "3.5" if n else "1.5")
    for n, mk in enumerate(("MDT-1001", "MDT-1003", "MDT-1002", "MDT-1004")):
        m = mandate[int(mk[4:]) - 1001]
        day_order(f"AUF-{mk[4:]}-Honoraranpassung-{tag.year + 1}", f"Honoraranpassung {tag.year + 1} {m['firma']}",
                  "Honoraranpassung", "Entscheid Partner", 1 + n, mk, ("BS", "CW")[n % 2], "1.0", eingegangen=False)

    for m in mandate:
        s.rec("mandat", m["key"], m["fields"], [("mandat_von", m["kunde"]), ("mandatsleitung", f"MA-{m['ml']}"),
                                                ("sachbearbeitung", f"MA-{m['sb']}")])
    return s.recs, dict(Y=Y, q_last=q_last, qy=qy), tagesstand


def feed(today: dt.date, info: dict) -> dict:
    Y = info["Y"]
    return {
        "_note": "INVENTED demo data for the Treuhand demo (Arvenhof Treuhand AG). Days relative to today, times "
                 "Europe/Zurich; no weekday or month names in the texts.",
        "person": "bs@arvenhof.example",
        "calendar": [
            {"day": 0, "start": "08:30", "end": "09:00", "title": "Wochenstart Team", "where": "Sitzungszimmer Eulach",
             "with": ["Claudia Wyss", "Marco Hess", "Lea Brunner"]},
            {"day": 0, "start": "10:00", "end": "10:45", "title": "Übergabe Mandate Sandra Keller (Ausfall ab morgen)",
             "where": "Büro Steiner", "with": ["Sandra Keller"]},
            {"day": 0, "start": "14:00", "end": "15:00", "title": "Gespräch Schreinerei Ammann GmbH",
             "where": "Sitzungszimmer Eulach", "with": ["Hans Ammann"], "matter": "MDT-1001"},
            {"day": 0, "start": "16:30", "end": "17:00", "title": f"Stand Abschlüsse {Y} mit den Mandatsleitern",
             "where": "Teams", "with": ["Marco Hess", "Lea Brunner"]},
            {"day": 1, "start": "09:00", "end": "10:00", "title": "Nachkalkulation Pauschalmandate",
             "where": "Büro Steiner", "with": ["Claudia Wyss"]},
            {"day": 1, "start": "13:30", "end": "14:30", "title": "Bäckerei Lüthi AG: Inventur und Abschluss",
             "where": "Seuzach", "with": ["Peter Lüthi", "Lea Brunner"], "matter": "MDT-1004"},
            {"day": 2, "start": "11:00", "end": "11:30", "title": "MWST-Fristen letztes Quartal",
             "where": "Büro Steiner", "with": ["Nina Meier"]},
        ],
        "mail": [
            {"received": {"day": -1, "time": "21:12"}, "from": "Sandra Keller <sk@arvenhof.example>",
             "subject": "Ab morgen abwesend",
             "body": "Hoi Beat\n\nwie besprochen bin ich ab morgen für sechs Wochen weg (Operation). Meine Mandate "
                     "liegen alle im System. Bitte schau, wer was übernimmt.\n\nLiebe Grüsse\nSandra"},
            {"received": {"day": 0, "time": "06:58"}, "from": "Hans Ammann <info@schreinerei-ammann.example>",
             "subject": "Termin heute 14 Uhr",
             "body": "Grüezi Herr Steiner\n\nich komme heute um 14 Uhr. Ich möchte auch kurz über die Zukunft der "
                     "Schreinerei reden, das habe ich Frau Keller schon einmal geschrieben.\n\nGruss Hans Ammann"},
            {"received": {"day": 0, "time": "05:40"}, "from": "Peter Lüthi <info@baeckerei-luethi.example>",
             "subject": "Rechnung zu hoch?",
             "body": "Guten Tag\n\nwir haben doch eine Pauschale vereinbart. Warum kommt jetzt noch eine Rechnung für "
                     "Zusatzaufwand?\n\nPeter Lüthi"},
            {"received": {"day": 0, "time": "07:20"}, "from": "Nina Meier <nm@arvenhof.example>",
             "subject": "MWST letztes Quartal: Unterlagen fehlen",
             "body": "Hallo Beat\n\nbei einigen Kunden fehlen die Unterlagen für das letzte Quartal noch. Soll ich "
                     "die zweite Erinnerung schicken?\n\nGruss Nina"},
            {"received": {"day": -1, "time": "18:05"}, "from": "Claudia Wyss <cw@arvenhof.example>",
             "subject": "Abschlüsse: wo brennt es?",
             "body": "Beat, kannst du morgen sagen, wo wir bei den Abschlüssen stehen? Ich habe das Gefühl, bei "
                     "einigen warten wir auf Unterlagen, die schon längst da sind.\n\nClaudia"},
        ],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--today", default=dt.date.today().isoformat())
    ap.add_argument("--out", required=True)
    ap.add_argument("--feed")
    ap.add_argument("--tag", help="the day shown (default: --today); moves only the day's work")
    ap.add_argument("--tagesstand", help="write the day's work here (brain/ontology/generated/tagesstand.json)")
    a = ap.parse_args()
    today = dt.date.fromisoformat(a.today)
    tag = dt.date.fromisoformat(a.tag) if a.tag else today
    recs, info, tagesstand = build(today, tag)
    if a.tagesstand:
        Path(a.tagesstand).write_text(json.dumps({"version": 1, "tag": str(tag), "auftraege": tagesstand},
                                                 ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    import hashlib, datetime as _dt
    gen_id = hashlib.sha256("\n".join(sorted(f"{r['external_id']}@{r['version']}" for r in recs)).encode()).hexdigest()[:24]
    msgs = recs + [
        {"type": "generation", "source": SOURCE, "payload": {"id": gen_id, "complete": True, "counts": {"records": len(recs), "tombstones": 0}}},
        {"type": "state", "source": SOURCE, "state": {"read_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "today": str(today), "generation": gen_id}},
    ]
    Path(a.out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in msgs), encoding="utf-8")
    kinds = {}
    for r in recs:
        kinds[r["payload"]["record_kind"]] = kinds.get(r["payload"]["record_kind"], 0) + 1
    print(json.dumps({"records": len(recs), "by_kind": kinds, **info}))
    if a.feed:
        Path(a.feed).write_text(json.dumps(feed(today, info), ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
