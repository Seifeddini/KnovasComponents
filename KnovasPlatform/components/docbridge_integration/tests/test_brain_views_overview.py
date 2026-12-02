"""The dossier's Ueberblick as people read it (brain_views.overview; the founder, 2026-11-30: "the dossier looks
terrible"): readable labels and values, key figures, those involved, the steps, the documents, the file paths and the
card "Kurz gesagt". Pure functions: no Flask, no Core."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS

import pytest

from brain_views.overview import (file_pointers, overview, readable_label, readable_value, summary_from,
                                  summary_request)


def _fact(label, value, source=None):
    return NS(id=f"f-{label}", label=label, value=value, source=source, passage_id=None, ref_node_id=None)


def _dossier(*facts):
    return NS(node_id="n-1", name="2024-017 Meierhans ./. Rueegg", kind="Akte", description=None, facts=facts,
              documents=())


def _kind(name, *things):
    return NS(key=f"k-{name}", name=name, things=tuple(NS(id=f"t-{n}", name=n, relation=r) for n, r in things))


RECORD = _dossier(_fact("aktenzeichen", "2024-017"), _fact("eroeffnet_am", "2024-01-15"),
                  _fact("streitwert", "184500"), _fact("stunden_total", "52"), _fact("offen_chf", "0"),
                  _fact("leistungen_chf", "21840"), _fact("verlauf", '[["entwurf","2026-11-28",null]]'),
                  _fact("status", "offen"), _fact("source", "KanzleiDB AKTEN"), _fact("provenance", '{"d":"x"}'),
                  _fact("pfad", "Kanzlei/Akten/2024-017_Klage.pdf"))
NEAR = NS(kinds=(
    _kind("Mitarbeiter", ("Dr. Baer", "verantwortlich"), ("M. Marti", "ausgeschlossen")),
    _kind("Parteien", ("Rueegg", "gegenpartei"), ("Meierhans", "mandant")),
    _kind("Prozesse", ("Weisung 3", "instance_of")),
    _kind("Prozessschritte", ("Weisung 3: Rechtsschrift: Entwurf", "in_state")),
    _kind("Frist", ("Gerichtsfrist 2024-11-30", "frist_von")),
    _kind("Dokumente", *[(f"Dok {n}", "dokument_von") for n in range(9)]),
), total=17, in_state=None, process=None)


@pytest.mark.parametrize("name, label", [
    ("eroeffnet_am", "Eröffnet am"), ("leistungen_chf", "Leistungen CHF"), ("neue_quelle", "Neue quelle"),
    ("aktuell", "Aktuell"), ("geschaeftsnummer_gericht", "Geschäftsnummer gericht")])
def test_a_stored_name_reads_as_a_label(name, label):
    assert readable_label(name) == label


@pytest.mark.parametrize("name, value, shown", [
    ("eroeffnet_am", "2024-01-15", "15.01.2024"), ("streitwert", "184500", "CHF 184'500"),
    ("verrechnet_chf", "23609.05", "CHF 23'609.05"), ("stunden_total", "52", "52"), ("plz", "8400", "8400"),
    ("aktenzeichen", "2024-017", "2024-017")])
def test_values_read_as_people_write_them(name, value, shown):
    assert readable_value(name, value) == shown


def test_bookkeeping_and_data_structures_are_left_out_and_the_rest_reads():
    view = overview(RECORD, NEAR)
    labels = [item["label"] for item in view["facts"]]
    assert "Source" not in labels and "Provenance" not in labels and "Verlauf" not in labels
    assert ("Leistungen", "CHF 21'840") in [(i["label"], i["value"]) for i in view["facts"]]   # CHF said once
    assert view["status"] == "offen" and view["record_source"] == "KanzleiDB AKTEN"


def test_key_figures_lead_with_the_value_in_dispute_and_skip_zero():
    figures = [(f["label"], f["value"]) for f in overview(RECORD, NEAR)["figures"]]
    assert figures[0] == ("Streitwert", "CHF 184'500")
    assert ("Offen", "CHF 0") not in figures and len(figures) <= 4


def test_those_involved_start_with_the_client_and_end_with_the_exclusion():
    people = overview(RECORD, NEAR)["people"]
    assert [p["name"] for p in people][:2] == ["Meierhans", "Rueegg"]
    assert people[-1]["name"] == "M. Marti" and people[-1]["warn"] is True
    assert not any(p["warn"] for p in people[:-1])


def test_a_deadline_is_recorded_with_the_thing_not_one_of_those_involved():
    view = overview(RECORD, NEAR)
    assert [a["name"] for a in view["attached"]] == ["Gerichtsfrist 2024-11-30"]
    assert "Gerichtsfrist 2024-11-30" not in [p["name"] for p in view["people"]]


def test_every_step_is_shown_split_into_process_and_state_but_only_with_a_process():
    steps = overview(RECORD, NEAR)["steps"]
    assert [(s["process"], s["state"]) for s in steps] == [("Weisung 3: Rechtsschrift", "Entwurf")]
    without = NS(kinds=tuple(k for k in NEAR.kinds if k.name != "Prozesse"), total=0, in_state=None, process=None)
    assert overview(RECORD, without)["steps"] == []


def test_documents_are_the_first_six_of_the_document_kind_with_the_total():
    view = overview(RECORD, NEAR)
    assert len(view["documents"]) == 6 and view["documents_total"] == 9


def test_a_fact_that_reads_as_a_documents_path_is_a_file_pointer():
    assert file_pointers(RECORD) == ["Kanzlei/Akten/2024-017_Klage.pdf"]
    assert file_pointers(_dossier(_fact("name", "Bau-/Planungsrecht"), _fact("x", "A ./. B"))) == []


def test_the_summary_is_asked_about_what_the_page_shows_and_only_its_line_is_shown():
    asked = summary_request(RECORD, overview(RECORD, NEAR))
    content = asked["messages"][0]["content"]
    assert "Streitwert: CHF 184'500" in content and "Ausgeschlossen: M. Marti" in content
    assert "KanzleiDB" not in content and "provenance" not in content.lower()
    assert summary_from(json.dumps({"summary": "Die Akte ist offen."})) == "Die Akte ist offen."
    assert summary_from("no json here") == "" and summary_from(json.dumps({"summary": "x" * 701})) == ""
