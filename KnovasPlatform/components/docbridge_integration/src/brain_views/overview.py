"""The dossier's overview as people read it (the founder, 2026-11-30: "the dossier looks terrible").

``overview(dossier, related)`` turns what the Brain holds about one thing into what the page's Ueberblick shows:

- ``facts``: the thing's facts without the loader's bookkeeping (``BOOKKEEPING``) and without values that are data
  structures (a history written as JSON); each label readable ("eroeffnet_am" reads "Eroeffnet am" with its umlaut,
  "leistungen_chf" reads "Leistungen CHF"), dates as 15.01.2024, amounts with thousands marks ("CHF 184'500").
- ``figures``: up to ``MAX_FIGURES`` of those facts that are amounts, hours or counts, as tiles.
- ``people``: the related things of the small kinds (parties, people; a kind of more than ``MAX_PER_KIND`` things,
  documents and processes stay in their tabs), each with its relation read as a label; a relation that means an
  exclusion is marked ``warn``. ``attached``: those of a relation read from the far side (``_von``, ``_zu``: a
  deadline, a hearing), named by their kind.
- ``steps``: every process step the thing is in (relation ``in_state``), not only one, each split into its
  ``process`` and its ``state`` at the last ": " of its name; none while the thing has no process (relation
  ``instance_of``), as the card "Laeuft gerade" of PMVP-32a.
- ``record_source``: the record the facts were loaded from (the bookkeeping fact ``source``), or "".
- ``status``: the value of a fact named ``status``, if any.
- ``documents``: the related things of a kind named like a document (``_DOCUMENT_KIND``), the first
  ``MAX_DOCUMENTS``, and ``documents_total``.

``file_pointers(dossier)``: the values of the thing's facts that read as a document's path (a folder and a file
name with an extension), which the dossier's route offers to open as the file itself.

``summary_request(dossier, view)`` and ``summary_from(text)``: what Claude is asked for the card "Kurz gesagt" and
what of its answer is shown (``check.summary_of``: Latin, at most 700 characters, never "nothing found").

Generic: no type, relation or fact name of any tenant is written here except the loader's own bookkeeping and the
words that mark an amount, an hour, a count or an exclusion. Plain values only: the template escapes them. This
module imports neither Flask nor the app. It is ASCII-only: umlauts are made with chr().
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

#: The loader's bookkeeping facts (brain-runner): never shown.
BOOKKEEPING = frozenset({"source", "source_key", "mapping", "in_source", "last_seen", "source_version", "provenance",
                         "key", "elektronisch"})
MAX_FIGURES = 4
MAX_PER_KIND = 8
#: The bookkeeping fact that names the record a thing was loaded from (brain-runner): shown once, as the source.
RECORD_SOURCE = "source"
#: The relation that joins a thing to the process step it is in.
STEP_RELATION = "in_state"
#: The relation that joins a thing to its process: without one, its steps have no line to show (PMVP-32a).
PROCESS_RELATION = "instance_of"
#: Kinds that stay in their tabs (lists of many things, or the process machinery shown as steps).
_TAB_KINDS = ("dokument", "prozess", "rechnung")
_DOCUMENT_KIND = "dokument"
MAX_DOCUMENTS = 6
_FILE_PATH = re.compile(r"^[^\s<>\"|?*]+/[^/<>\"|?*]+\.[A-Za-z0-9]{2,5}$")
_EXCLUSION = ("ausgeschlossen", "schranke", "exclude")
_MONEY_WORDS = ("chf", "wert", "betrag", "honorar", "saldo")
_FIGURE_WORDS = _MONEY_WORDS + ("stunden", "anzahl")
#: The order key figures are shown in: the most telling first.
_FIGURE_ORDER = ("streitwert", "wert", "stunden", "leistungen", "honorar", "betrag", "saldo", "anzahl", "chf")
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_UMLAUTS = (("ae", chr(0xE4)), ("oe", chr(0xF6)), ("ue", chr(0xFC)))
_ABBREVIATIONS = {"chf": "CHF", "id": "ID", "adr": "ADR", "uid": "UID", "mwst": "MWST"}


def readable_label(name: Any) -> str:
    """A fact's or relation's stored name as a label: underscores as spaces, the first letter capital, known
    abbreviations in capitals, and "ae", "oe", "ue" as umlauts where German writes them (never after a vowel or a q:
    "neue", "Quelle", "Feuer" stay)."""
    words = []
    for word in str(name or "").replace("-", " ").replace("_", " ").split():
        lower = word.lower()
        if lower in _ABBREVIATIONS:
            words.append(_ABBREVIATIONS[lower])
            continue
        for plain, umlaut in _UMLAUTS:
            lower = re.sub(r"(?<![aeiouyq])" + plain + (r"(?!ll)" if plain == "ue" else ""), umlaut, lower)
        words.append(lower)
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _grouped(digits: str) -> str:
    whole, _, cents = digits.partition(".")
    sign = "-" if whole.startswith("-") else ""
    whole = whole.lstrip("-")
    grouped = "'".join([whole[max(i - 3, 0):i] for i in range(len(whole), 0, -3)][::-1])
    if cents and cents.strip("0"):
        return f"{sign}{grouped}.{cents[:2].ljust(2, '0')}"
    return sign + grouped


def readable_value(name: Any, value: Any) -> str:
    """A fact's value as people read it: a date as 15.01.2024, an amount with thousands marks and "CHF" when its
    name says so, everything else as it is."""
    text = str(value if value is not None else "").strip()
    date = _DATE.match(text)
    if date:
        return f"{date.group(3)}.{date.group(2)}.{date.group(1)}"
    lower = str(name or "").lower()
    if _NUMBER.match(text):
        if any(word in lower for word in _MONEY_WORDS):
            return "CHF " + _grouped(text)
        if len(text.split(".")[0].lstrip("-")) > 4:
            return _grouped(text)
    return text


def _structured(value: Any) -> bool:
    text = str(value if value is not None else "").strip()
    if not text or text[0] not in "[{":
        return False
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def overview(dossier: Any, related: Any) -> Dict[str, Any]:
    """The Ueberblick's values (see the module): ``facts``, ``figures``, ``people``, ``steps`` and ``status``."""
    facts: List[Dict[str, Any]] = []
    seen = set()
    status: Optional[str] = None
    for fact in getattr(dossier, "facts", ()) or ():
        name = str(getattr(fact, "label", "") or "")
        twice = (name, str(getattr(fact, "value", "")))      # the same fact twice; a field of many values stays
        if not name or name in BOOKKEEPING or twice in seen or _structured(getattr(fact, "value", "")):
            continue
        seen.add(twice)
        value = readable_value(name, getattr(fact, "value", ""))
        if not value:
            continue
        if name.lower() == "status":
            status = value
        # A stored name ("eroeffnet_am") is made readable; a field's own label ("Erster Vertrag") stays.
        label = readable_label(name) if ("_" in name or name == name.lower()) else name
        if value.startswith("CHF ") and " CHF" in f" {label} ":   # "Leistungen CHF": the value says CHF already
            label = " ".join(word for word in label.split() if word != "CHF") or label
        facts.append({"fact": fact, "name": name, "label": label, "value": value,
                      "figure": any(word in name.lower() for word in _FIGURE_WORDS) and bool(
                          _NUMBER.match(str(getattr(fact, "value", "")).strip()))})
    def rank(item: Dict[str, Any]) -> int:
        lower = item["name"].lower()
        return next((i for i, word in enumerate(_FIGURE_ORDER) if word in lower), len(_FIGURE_ORDER))

    figures = sorted((item for item in facts if item["figure"] and float(str(item["fact"].value).strip()) != 0),
                     key=rank)[:MAX_FIGURES]

    people: List[Dict[str, Any]] = []
    steps: List[Dict[str, Any]] = []
    attached: List[Dict[str, Any]] = []
    in_process = any(str(getattr(thing, "relation", "") or "") == PROCESS_RELATION
                     for kind in getattr(related, "kinds", ()) or () for thing in getattr(kind, "things", ()) or ())
    for kind in getattr(related, "kinds", ()) or ():
        things = list(getattr(kind, "things", ()) or ())
        tab_kind = any(word in str(getattr(kind, "name", "")).lower() for word in _TAB_KINDS)
        for thing in things:
            relation = str(getattr(thing, "relation", "") or "")
            if relation == STEP_RELATION:
                if not in_process:
                    continue
                process, _, state = str(thing.name).rpartition(": ")
                steps.append({"name": thing.name, "id": thing.id, "process": process or thing.name,
                              "state": state if process else ""})
            elif not tab_kind and len(things) <= MAX_PER_KIND:
                # A relation read from the far side ("frist_von", "termin_zu"): a thing recorded with this one (a
                # deadline, a hearing), named by its kind, not one of those involved.
                if relation.lower().endswith(("_von", "_zu")):
                    attached.append({"name": thing.name, "id": thing.id,
                                     "relation": readable_label(getattr(kind, "name", ""))})
                    continue
                people.append({"name": thing.name, "id": thing.id,
                               "relation": readable_label(relation or getattr(kind, "name", "")),
                               "warn": any(word in relation.lower() for word in _EXCLUSION)})
    people.sort(key=lambda person: (person["warn"], _role_rank(person["relation"]), person["relation"].lower()))
    documents: List[Dict[str, Any]] = []
    for kind in getattr(related, "kinds", ()) or ():
        if _DOCUMENT_KIND in str(getattr(kind, "name", "")).lower():
            documents += [{"name": thing.name, "id": thing.id} for thing in getattr(kind, "things", ()) or ()]
    record_source = next((str(getattr(fact, "value", "") or "").strip() for fact in getattr(dossier, "facts", ()) or ()
                          if getattr(fact, "label", "") == RECORD_SOURCE), "")
    return {"facts": facts, "figures": figures, "people": people, "steps": steps, "status": status,
            "record_source": record_source, "attached": attached,
            "documents": documents[:MAX_DOCUMENTS], "documents_total": len(documents)}


#: The roles read first among those involved: the client, the other side, the court, who is in charge.
_ROLE_ORDER = (("mandant", "klient", "kunde", "client"), ("gegenpartei", "gegner"), ("gericht", "beh"),
               ("verantwortlich", "leitung", "owner"))


def _role_rank(relation: str) -> int:
    lower = relation.lower()
    return next((i for i, words in enumerate(_ROLE_ORDER) if any(word in lower for word in words)), len(_ROLE_ORDER))


def file_pointers(dossier: Any) -> List[str]:
    """The thing's fact values that read as a document's path, in the facts' order, each once."""
    found: List[str] = []
    for fact in getattr(dossier, "facts", ()) or ():
        value = str(getattr(fact, "value", "") or "").strip()
        if _FILE_PATH.match(value) and value not in found:
            found.append(value)
    return found


def summary_input(dossier: Any, view: Dict[str, Any]) -> str:
    """What the AI summary may use: the thing's name and kind, its readable facts, the people and parties with their
    relations and the steps it is in, as plain lines."""
    lines = [f"{getattr(dossier, 'kind', '') or 'Eintrag'}: {getattr(dossier, 'name', '')}"]
    lines += [f"{item['label']}: {item['value']}" for item in view["facts"]]
    lines += [f"{person['relation']}: {person['name']}" for person in view["people"]]
    lines += [f"Prozessschritt: {step['name']}" for step in view["steps"]]
    return "\n".join(lines)


#: What Claude is told for the card "Kurz gesagt" (the founder, 2026-11-30: "typical AI text ... so one could also read
#: this"). Only the lines given; no fact, name or number of its own.
SUMMARY_INSTRUCTION = (
    "You write the short summary at the top of one entry of a company's knowledge graph, for the people who work "
    "there. You get the entry's facts as lines. Answer with exactly one line of JSON: {\"summary\": \"...\"}, in "
    "German (Swiss spelling, ss instead of the sharp s): two to four plain sentences a knowledgeable colleague would "
    "say first: what it is, where it stands, who is involved, and anything that needs care (a person excluded, an "
    "open amount, a deadline). Use only what the lines say: no fact, name, number or date they do not hold, no "
    "guess. Dates as 15.01.2024. No list, no heading, no markdown."
)
SUMMARY_MAX_TOKENS = 400


def summary_request(dossier: Any, view: Dict[str, Any]) -> Dict[str, Any]:
    """The request for the card "Kurz gesagt": ``system_instruction``, ``messages`` and ``max_tokens`` of a
    ``generate`` call (assistant.providers), built from what the page itself shows."""
    return {"system_instruction": SUMMARY_INSTRUCTION,
            "messages": [{"role": "user", "content": summary_input(dossier, view)}],
            "max_tokens": SUMMARY_MAX_TOKENS}


def summary_from(text: Any) -> str:
    """What of Claude's answer the card shows: the summary line's text, or "" (``assistant.check.summary_of``)."""
    from assistant.check import summary_of

    return summary_of(str(text or ""))
