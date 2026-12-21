#!/usr/bin/env python3
"""<brain>/ontology/ablaeufe.yaml (written for people) -> <brain>/ontology/generated/ablaeufe.json (what the mapping
`ablaeufe` reads): the jobs the firm's assistant does along the firm's own steps (the mini Peter demo, 20 Dec 2026).

    python build_ablaeufe.py <brain folder> [--check]

Checks what the process rules of KnowledgeBase ask of a runnable process (scripts/brain_runner/process_rules.py),
so a definition that loads here also passes the process door later: every step names performer and effect, a step
done by the assistant alone has an internal effect, the last step is a person's internal step, steps are reached
in order. Adds each step's order and key (STEP-<slug>-<id>) and the transitions (one step after the other unless
the file names them). A top-level `regeln` text is appended to every process's `auftrag` except the morning brief's.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

PERFORMERS = ("person", "agent_confirmed", "agent")
EFFECTS = ("irreversible", "external", "internal")
KEY = re.compile(r"^PROC-[a-z-]+$")
STEP = re.compile(r"^[a-z-]+$")
DAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def build(brain: Path) -> dict:
    doc = yaml.safe_load((brain / "ontology/ablaeufe.yaml").read_text(encoding="utf-8"))
    regeln = " ".join(str(doc.get("regeln") or "").split())
    out, seen = [], set()
    for p in doc["ablaeufe"]:
        key = p["key"]
        if not KEY.match(key) or key in seen:
            sys.exit(f"{key}: key must match PROC-<a-z and dashes> and be unique")
        seen.add(key)
        slug = key[len("PROC-"):]
        steps, ids = [], []
        for i, s in enumerate(p["steps"], start=1):
            sid = s["id"]
            if not STEP.match(sid) or sid in ids:
                sys.exit(f"{key}: step id {sid!r} must be a-z and dashes, and unique")
            if s.get("performer") not in PERFORMERS or s.get("effect") not in EFFECTS:
                sys.exit(f"{key}/{sid}: performer and effect must be declared")
            if s["performer"] == "agent" and s["effect"] != "internal":
                sys.exit(f"{key}/{sid}: a step the assistant does alone must have an internal effect")
            ids.append(sid)
            steps.append({"id": sid, "key": f"STEP-{slug}-{sid}", "order": i, "name": s["name"],
                          "description": " ".join(str(s.get("description") or s["name"]).split()),
                          "owner_role": s.get("owner_role") or p["owner_role"],
                          "performer": s["performer"], "effect": s["effect"],
                          "produces": " ".join(str(s.get("produces") or "").split()),
                          "resting": bool(s.get("resting", False))})
        last = steps[-1]
        if last["performer"] != "person" or last["effect"] != "internal":
            sys.exit(f"{key}: the last step must be a person's internal step")
        trans = [{"from": a, "to": b} for a, b in zip(ids, ids[1:])]
        for t in p.get("rework", []):
            if t[0] not in ids or t[1] not in ids or ids.index(t[1]) >= ids.index(t[0]):
                sys.exit(f"{key}: rework {t} must go back to an earlier step")
            trans.append({"from": t[0], "to": t[1], "rework": True})
        trigger = p.get("trigger") or {}
        if trigger:
            if trigger.get("art") not in ("zeitplan", "ereignis"):
                sys.exit(f"{key}: trigger.art must be zeitplan or ereignis")
            if trigger["art"] == "zeitplan" and (not TIME.match(str(trigger.get("zeit", "")))
                                                 or not set(trigger.get("tage") or []) <= set(DAYS)
                                                 or not trigger.get("tage")):
                sys.exit(f"{key}: a zeitplan needs tage (Mo..So) and zeit (HH:MM)")
        auftrag = str(p.get("auftrag") or "").strip()
        if regeln and auftrag and key != "PROC-morgenbrief":
            auftrag = f"{auftrag}\n{regeln}"
        if len(auftrag) > 1900:
            sys.exit(f"{key}: auftrag has more than 1900 characters (the Brain holds a fact of at most 2000)")
        out.append({"key": key, "name": p["name"], "description": " ".join(str(p["description"]).split()),
                    "owner_role": p["owner_role"], "runnable": bool(p.get("runnable", True)),
                    "weisung": p.get("weisung") or "",
                    "ausloeser": " ".join(str(p.get("ausloeser") or "").split()),
                    "trigger": trigger, "auftrag": auftrag,
                    "steps": steps, "transitions": trans, "final": [ids[-1]]})
    return {"version": 1, "source": "ontology/ablaeufe.yaml", "processes": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("brain", type=Path)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    target = a.brain / "ontology/generated/ablaeufe.json"
    text = json.dumps(build(a.brain), ensure_ascii=False, indent=1) + "\n"
    if a.check:
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            print("ablaeufe.json is not what ablaeufe.yaml gives: run build_ablaeufe.py")
            return 1
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
