"""Appointments and deadlines for the demo day (mini Peter): ontology/demotag.yaml -> ontology/generated/demotag.json.

    python build_demotag.py <brain folder> --today 2026-12-21

The practice database of a demo firm stands still; the people's Morgenbrief needs a day to show. `demotag.yaml`
holds a few Termine and Fristen with a day offset (`tag: 0` is the demo day); this writes them with real dates.
Mapping `demotag` loads the file. Their keys (TE-90xx, FR-90xx) lie above the practice database's numbers.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys

import yaml


def build(folder: pathlib.Path, today: dt.date) -> dict:
    src = yaml.safe_load((folder / "ontology" / "demotag.yaml").read_text(encoding="utf-8"))
    def day(n) -> str:
        """``n`` working days after the demo day (a day back is a calendar day)."""
        d, n = today, int(n)
        if n < 0:
            return (today + dt.timedelta(days=n)).isoformat()
        while n > 0:
            d += dt.timedelta(days=1)
            n -= d.weekday() < 5
        return d.isoformat()

    termine, fristen, seen = [], [], set()
    for t in src.get("termine") or []:
        if t["key"] in seen or not t["key"].startswith("TE-90"):
            sys.exit(f"{t['key']}: Termin keys are TE-90xx and unique")
        seen.add(t["key"])
        termine.append({"key": t["key"], "name": t["betreff"], "beginn": day(t["tag"]), "zeit": t["zeit"],
                        "ende": t["ende"], "terminart": t["art"], "betreff": t["betreff"], "ort": t.get("ort") or "",
                        "akte": t.get("akte") or "", "teilnehmer": [f"MA-{k}" for k in t["teilnehmer"]]})
    for f in src.get("fristen") or []:
        if f["key"] in seen or not f["key"].startswith("FR-90"):
            sys.exit(f"{f['key']}: Frist keys are FR-90xx and unique")
        seen.add(f["key"])
        datum = day(f["tag"])
        fristen.append({"key": f["key"], "name": f"{f['art']} {datum}: {f['text']}", "datum": datum,
                        "fristart": f["art"], "text": f["text"], "erfasst_am": day(f.get("erfasst", -12)),
                        "akte": f["akte"], "verantwortlich": f"MA-{f['verantwortlich']}"})
    return {"version": 1, "source": "ontology/demotag.yaml", "today": today.isoformat(),
            "termine": termine, "fristen": fristen}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=pathlib.Path)
    ap.add_argument("--today", required=True, type=dt.date.fromisoformat)
    a = ap.parse_args()
    out = a.folder / "ontology" / "generated" / "demotag.json"
    out.write_text(json.dumps(build(a.folder, a.today), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}")
