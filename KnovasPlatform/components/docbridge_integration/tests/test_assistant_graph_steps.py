"""<<Im Wissensgraphen>> as a story (assistant.graph_steps.steps_for): which nodes and edges each statement of the
answer stands on, the subject and the hub the drawing lays out around (static/js/ask_graph.js).

The demo case is the demo tenant's real conflict-check answer (2026-11-30); the rest are edge cases. Pure function:
no app, no Core. This file is ASCII-only.
"""
from __future__ import annotations

import inspect

from assistant import graph_steps
from assistant.graph_steps import steps_for

AKTE = "akte-17"
RUEEGG, MEIER, BAER, ZIMM, MARTI = "p-rueegg", "p-meier", "ma-baer", "ma-zimm", "ma-marti"
AKTE_NAME = ("2024-017 Meierhans Bau AG ./. R\u00fcegg, Werklohn und M\u00e4ngelr\u00fcge Neubau "
             "Schaffhauserstrasse")

DEMO_GRAPH = {
    "nodes": [
        {"id": RUEEGG, "name": "R\u00fcegg Haustechnik", "label": "R\u00fcegg Haustechnik", "type": "Partei",
         "cited": True, "passage": 1, "href": ""},
        {"id": AKTE, "name": AKTE_NAME, "label": AKTE_NAME, "type": "Akte", "cited": True, "passage": 2, "href": ""},
        {"id": MEIER, "name": "Meierhans Bau AG", "label": "Meierhans Bau AG", "type": "Partei", "cited": False},
        {"id": BAER, "name": "Dr. iur. Markus B\u00e4r", "label": "Dr. iur. Markus B\u00e4r", "type": "Mitarbeiter",
         "cited": False},
        {"id": ZIMM, "name": "MLaw Luca Zimmermann", "label": "MLaw Luca Zimmermann", "type": "Mitarbeiter",
         "cited": False},
        {"id": MARTI, "name": "MLaw Nadia Marti", "label": "MLaw Nadia Marti", "type": "Mitarbeiter",
         "cited": False},
    ],
    "edges": [
        {"from": AKTE, "to": MEIER, "relation": "mandant"},
        {"from": AKTE, "to": RUEEGG, "relation": "gegenpartei"},
        {"from": AKTE, "to": BAER, "relation": "verantwortlich"},
        {"from": AKTE, "to": ZIMM, "relation": "sachbearbeitung"},
        {"from": AKTE, "to": MARTI, "relation": "ausgeschlossen"},
    ],
}
DEMO_QUESTION = "Haben wir schon einmal f\u00fcr oder gegen die R\u00fcegg Haustechnik gearbeitet?"
DEMO_STATEMENTS = [
    {"n": 1, "title": "Nie Mandantin, einmal Gegenpartei",
     "text": "Die R\u00fcegg Haustechnik aus R\u00fcti kommt in einer einzigen Akte vor, und dort als Gegenpartei.",
     "ref": 1, "flag": False},
    {"n": 2, "title": "Akte 2024-017 f\u00fcr die Meierhans Bau AG",
     "text": "Werklohn und M\u00e4ngelr\u00fcge, Neubau Schaffhauserstrasse.", "ref": 2, "flag": False},
    {"n": 3, "title": "Verantwortlich: Dr. iur. Markus B\u00e4r",
     "text": "Die Sachbearbeitung macht MLaw Luca Zimmermann.", "ref": 2, "flag": False},
    {"n": 4, "title": "Informationsschranke: MLaw Nadia Marti",
     "text": "Sie ist von der Akte 2024-017 ausgeschlossen.", "ref": 2, "flag": True},
]


def test_the_demo_answer_reads_as_four_steps_from_the_party_through_the_matter_to_the_people():
    story = steps_for(DEMO_GRAPH, DEMO_STATEMENTS, DEMO_QUESTION)
    assert story["subject"] == RUEEGG and story["hub"] == AKTE
    assert [(s["n"], s["title"], s["flag"]) for s in story["steps"]] == [
        (1, "Nie Mandantin, einmal Gegenpartei", False),
        (2, "Akte 2024-017 f\u00fcr die Meierhans Bau AG", False),
        (3, "Verantwortlich: Dr. iur. Markus B\u00e4r", False),
        (4, "Informationsschranke: MLaw Nadia Marti", True)]
    assert [s["nodes"] for s in story["steps"]] == [[RUEEGG], [AKTE, MEIER], [AKTE, BAER, ZIMM], [AKTE, MARTI]]
    assert [s["edges"] for s in story["steps"]] == [
        [[AKTE, RUEEGG, "gegenpartei"]],                 # the hub is reachable from step 1
        [[AKTE, MEIER, "mandant"]],                      # gegenpartei stays with step 1
        [[AKTE, BAER, "verantwortlich"], [AKTE, ZIMM, "sachbearbeitung"]],
        [[AKTE, MARTI, "ausgeschlossen"]]]


def test_no_graph_or_a_malformed_one_is_an_empty_story():
    empty = {"steps": [], "subject": None, "hub": None}
    for graph in (None, {}, {"nodes": "x"}, {"nodes": [{"name": "x"}, 3]}, "graph"):
        assert steps_for(graph, DEMO_STATEMENTS, DEMO_QUESTION) == empty, graph
    assert steps_for(DEMO_GRAPH, [], "") == {"steps": [], "subject": None, "hub": AKTE}


def test_without_names_only_the_cited_passages_light_nodes_and_empty_steps_are_dropped_and_renumbered():
    unnamed = {"nodes": [dict(n, name="", label=n["type"]) for n in DEMO_GRAPH["nodes"]], "edges": DEMO_GRAPH["edges"]}
    statements = [{"n": 1, "title": "", "text": "Ein Satz ohne Quelle im Graphen.", "ref": 9, "flag": False},
                  {"n": 2, "title": "", "text": "Die Akte und die Partei: " + "x" * 120, "ref": 2, "flag": False},
                  {"n": 3, "title": "Zur Partei", "text": "", "ref": 1, "flag": True}]
    story = steps_for(unnamed, statements, DEMO_QUESTION)
    assert [(s["n"], s["nodes"], s["flag"]) for s in story["steps"]] == [(1, [AKTE], False), (2, [RUEEGG], True)]
    # a type standing in for a name ("Partei", "Akte") never lights a node; an untitled step is headed by its text
    assert story["steps"][0]["title"].startswith("Die Akte und die Partei: ") and len(story["steps"][0]["title"]) == 90
    assert story["subject"] == AKTE                      # no name in the question: the first step's first node
    assert story["steps"][1]["edges"] == [[AKTE, RUEEGG, "gegenpartei"]]


def test_names_match_case_and_space_insensitively_on_word_bounds_and_short_names_never():
    graph = {"nodes": [{"id": "a", "name": "MLaw  Nadia MARTI", "type": "T", "cited": True, "passage": 1},
                       {"id": "b", "name": "Marti", "type": "T", "cited": False},
                       {"id": "c", "name": "AB", "type": "T", "cited": False},
                       {"id": "d", "name": "Martina", "type": "T", "cited": False}],
             "edges": [{"from": "a", "to": "b", "relation": "r"}]}
    statement = {"n": 1, "title": "", "text": "mlaw nadia\nmarti ab Martinas", "ref": None, "flag": False}
    story = steps_for(graph, [statement], "Wer ist marti?")
    # "b" stands inside "a"'s name, so it names no node of its own (the founder's live test, 2026-11-30: "Bau"
    # inside "Meierhans Bau AG"); not "AB" (short), not "Martina"
    assert story["steps"][0]["nodes"] == ["a"]
    assert story["subject"] == "b"


def test_a_count_node_is_lit_by_its_passage_or_its_label():
    graph = {"nodes": [{"id": "abfrage:1", "name": "97 \u00d7 Akte", "label": "97 \u00d7 Akte", "type": "Akte",
                        "cited": True, "passage": 1, "kind": "count"},
                       {"id": "ma-1", "name": "Dr. Markus Baer", "type": "Mitarbeiter", "cited": False}],
             "edges": [{"from": "ma-1", "to": "abfrage:1", "relation": "verantwortlich"}]}
    statements = [{"n": 1, "title": "Dr. Markus Baer", "text": "Er leitet 97 \u00d7 Akte.", "ref": None, "flag": False},
                  {"n": 2, "title": "", "text": "Gez\u00e4hlt.", "ref": 1, "flag": False}]
    story = steps_for(graph, statements, "Wie viele Akten?")
    assert [s["nodes"] for s in story["steps"]] == [["ma-1", "abfrage:1"], ["abfrage:1"]]
    assert story["steps"][0]["edges"] == [["ma-1", "abfrage:1", "verantwortlich"]] and story["steps"][1]["edges"] == []
    assert story["hub"] == "abfrage:1"                   # a tie of edges: the cited node first


def test_an_exclusion_edge_keeps_its_relation_for_the_drawing():
    story = steps_for(DEMO_GRAPH, DEMO_STATEMENTS[3:], DEMO_QUESTION)
    assert story["steps"] == [{"n": 1, "title": "Informationsschranke: MLaw Nadia Marti", "flag": True,
                               "nodes": [AKTE, MARTI], "edges": [[AKTE, MARTI, "ausgeschlossen"]]}]
    assert story["subject"] == RUEEGG                    # named in the question, though lit by no step


def test_the_module_is_pure_ascii_and_logs_nothing():
    source = inspect.getsource(graph_steps)
    source.encode("ascii")
    for word in ("import logging", "getlogger", "import flask", "from flask", "print("):
        assert word not in source.lower(), word


def test_a_matter_is_named_by_its_number_and_a_short_name_inside_a_longer_one_names_nothing():
    # The founder's live test, 2026-11-30: "Die Akten reichen von 2008-006 bis 2025-007" lights both matters;
    # the Rechtsgebiet "Bau" inside "Meierhans Bau AG" lights nothing.
    graph = {"nodes": [{"id": "p", "name": "Meierhans Bau AG", "type": "Partei", "cited": True, "passage": 1},
                       {"id": "a1", "name": "2008-006 Meierhans Bau AG ./. Kurz, Liquidation", "type": "Akte",
                        "cited": False},
                       {"id": "a2", "name": "2025-007 Meierhans Bau AG ./. Betonwerk Toess", "type": "Akte",
                        "cited": False},
                       {"id": "r", "name": "Bau", "type": "Rechtsgebiet", "cited": False}],
             "edges": [{"from": "a1", "to": "p", "relation": "mandant"}, {"from": "a2", "to": "p", "relation": "mandant"},
                       {"from": "a1", "to": "r", "relation": "rechtsgebiet"}]}
    statements = [{"n": 1, "title": "Akten von 2008 bis 2025",
                   "text": "Die Akten der Meierhans Bau AG reichen von 2008-006 bis 2025-007.", "ref": 1, "flag": False}]
    story = steps_for(graph, statements, "Wie viele Akten hat die Meierhans Bau AG?")
    assert story["steps"][0]["nodes"] == ["p", "a1", "a2"]
