"""BET-2026-12-ai-center (AIC-E11), the mini Peter's «Abläufe»: the Brain's processes with their steps, as the
signed-in person may see them (agents_view/processes.py and GET /chat/api/processes). The Core is a fake.
"""
from __future__ import annotations

import pytest

from agents_view.processes import read_processes
from test_agents_view import ANNA, FakeApi, fact
from test_chat import chat_app


class Brain:
    """Process and ProcessStep nodes joined by ``has_step``; counts every read."""

    def __init__(self, *, types=("Process", "ProcessStep")):
        self.types = {name: "t-" + name.lower() for name in types}
        self.nodes = {name: [] for name in self.types}
        self.facts, self.edges, self.calls, self.fail = {}, [], [], None

    def add(self, type_name, name, facts, description=""):
        nid = f"N{len(self.facts):03d}"
        self.nodes[type_name].append({"id": nid, "name": name, "description": description})
        self.facts[nid] = [fact(k, v) for k, v in facts.items()]
        return nid

    def link(self, a, b, relation="has_step"):
        lo, hi = sorted((a, b))
        self.edges.append({"id": f"e{len(self.edges)}", "relation": relation, "node_lo": lo, "node_hi": hi})

    def process(self, name, facts, steps, description=""):
        pid = self.add("Process", name, facts, description)
        for step_name, step_facts, step_description in steps:
            self.link(pid, self.add("ProcessStep", step_name, step_facts, step_description))
        return pid

    def graph_node_types(self):
        self.calls.append("types")
        return [{"id": i, "name": n} for n, i in self.types.items()]

    def graph_nodes(self, node_type_id=None, q=None):
        self.calls.append("nodes")
        return list(self.nodes[{i: n for n, i in self.types.items()}[node_type_id]])

    def graph_schema(self, type_id):
        self.calls.append("schema")
        return []

    def graph_edges(self, node_id=None, relation=None):
        self.calls.append("edges")
        assert node_id is None and relation == "has_step"
        return [e for e in self.edges if e["relation"] == relation]

    def graph_facts_batch(self, ids):
        self.calls.append("facts")
        if self.fail:
            return self.fail, {}
        return 200, {"data": {"facts_by_node": {i: self.facts.get(i) for i in ids}}}


def firm():
    brain = Brain()
    brain.process("Weisung 1: Mandatsannahme", {"key": "PROC-mandatsannahme", "owner_role": "Partner"}, [
        ("Weisung 1: Mandatsannahme: Vollmacht", {"order": "2", "owner_role": "Anwalt", "resting": "no"},
         "Die unterzeichnete Vollmacht liegt in der Akte. (Schritt 2 von 2)"),
        ("Weisung 1: Mandatsannahme: Konfliktprüfung", {"order": "1", "owner_role": "Partner"},
         "Die Konfliktprüfung ist dokumentiert. (Schritt 1 von 2)"),
    ], "Kein Mandat ohne Konfliktprüfung.")
    brain.process("Neues Mandat eröffnen", {
        "key": "PROC-mandat-eroeffnen", "owner_role": "Partner", "runnable": "yes",
        "ausloeser": "Auf Zuruf, wenn eine neue Anfrage kommt.", "weisung": "Weisung 1: Mandatsannahme",
        "auftrag": "Bereite die Annahme vor."}, [
        ("Neues Mandat eröffnen: Unterzeichnen lassen",
         {"key": "STEP-mandat-eroeffnen-unterschrift", "order": "3", "owner_role": "Anwalt", "performer": "person",
          "effect": "external"}, "Vollmacht senden und unterzeichnet zurückerhalten."),
        ("Neues Mandat eröffnen: Konfliktprüfung",
         {"key": "STEP-mandat-eroeffnen-konfliktpruefung", "order": "1", "performer": "agent", "effect": "internal",
          "produces": "Ergebnis der Konfliktprüfung"}, "Alle Parteien gegen sämtliche Akten prüfen."),
        ("Neues Mandat eröffnen: Mandatsvereinbarung entwerfen",
         {"key": "STEP-mandat-eroeffnen-mv", "order": "2", "owner_role": "Anwalt", "performer": "agent_confirmed",
          "effect": "internal", "resting": "no"}, "Mandatsvereinbarung nach Vorlage entwerfen."),
    ], "Knovas prüft die Konflikte und bereitet die Unterlagen vor.")
    return brain


class TestRead:
    def test_what_knovas_carries_out_comes_first_then_by_name(self):
        assert [p["name"] for p in read_processes(firm())] == ["Neues Mandat eröffnen", "Weisung 1: Mandatsannahme"]

    def test_a_process_says_who_answers_when_it_starts_and_what_it_rests_on(self):
        p = read_processes(firm())[0]
        assert p["key"] == "PROC-mandat-eroeffnen" and p["owner"] == "Partner" and p["runnable"] is True
        assert p["starts"] == "Auf Zuruf, wenn eine neue Anfrage kommt." and p["basis"] == "Weisung 1: Mandatsannahme"
        assert p["description"] == "Knovas prüft die Konflikte und bereitet die Unterlagen vor."
        assert "auftrag" not in p                      # the instruction Knovas follows is not a screen text

    def test_steps_in_order_with_who_does_them_and_how_far_they_reach(self):
        steps = read_processes(firm())[0]["steps"]
        assert [(s["order"], s["title"], s["performer"], s["effect"]) for s in steps] == [
            (1, "Konfliktprüfung", "agent", "internal"),
            (2, "Mandatsvereinbarung entwerfen", "agent_confirmed", "internal"),
            (3, "Unterzeichnen lassen", "person", "external")]
        assert steps[0]["text"] == "Alle Parteien gegen sämtliche Akten prüfen."
        assert steps[0]["produces"] == "Ergebnis der Konfliktprüfung"
        assert steps[0]["owner"] == "Partner" and steps[1]["owner"] == "Anwalt"     # a step without one: the process's

    def test_an_instruction_held_by_a_mapping_reads_too(self):
        p = read_processes(firm())[1]
        assert p["runnable"] is False and p["starts"] == "" and p["basis"] == ""
        assert [(s["title"], s["text"], s["performer"]) for s in p["steps"]] == [
            ("Konfliktprüfung", "Die Konfliktprüfung ist dokumentiert.", "person"),
            ("Vollmacht", "Die unterzeichnete Vollmacht liegt in der Akte.", "person")]

    def test_a_step_named_by_its_id_shows_its_sentence(self):
        brain = Brain()
        brain.process("Epic planning", {"key": "PROC-epic-planning", "runnable": "yes"}, [
            ("Epic planning: shape", {"step_id": "shape", "order": "1", "performer": "agent"},
             "Shape the epic from the bet."),
            ("Epic planning: approve", {"step_id": "approve", "order": "2"}, "")])
        steps = read_processes(brain)[0]["steps"]
        assert [(s["title"], s["text"]) for s in steps] == [("Shape the epic from the bet.", ""), ("approve", "")]

    def test_only_what_has_step_joins_is_a_step_of_the_process(self):
        brain = firm()
        other = brain.add("ProcessStep", "Neues Mandat eröffnen: Fremder Schritt", {"order": "1"})
        brain.link(brain.nodes["Process"][1]["id"], other, relation="transitions_to")
        assert len(read_processes(brain)[0]["steps"]) == 3

    def test_a_step_the_person_may_not_see_is_not_in_the_process(self):
        brain = firm()
        hidden = brain.nodes["ProcessStep"].pop()["id"]            # the Core leaves it out of this person's list
        assert hidden not in [s["id"] for p in read_processes(brain) for s in p["steps"]]
        assert len(read_processes(brain)[0]["steps"]) == 2

    def test_unknown_values_fall_back_to_a_person_and_no_effect(self):
        brain = Brain()
        brain.process("X", {}, [("X: a", {"performer": "robot", "effect": "loud", "order": "eins"}, "")])
        step = read_processes(brain)[0]["steps"][0]
        assert step["performer"] == "person" and step["effect"] == "" and step["order"] == 1

    def test_no_process_type_or_no_process_is_an_empty_list(self):
        assert read_processes(Brain(types=())) == []
        assert read_processes(Brain()) == []

    def test_a_process_without_steps_is_listed_without_steps(self):
        brain = Brain(types=("Process",))
        brain.add("Process", "Lohnlauf", {"key": "PROC-lohnlauf"})
        assert read_processes(brain) == [{"id": "N000", "key": "PROC-lohnlauf", "name": "Lohnlauf", "description": "",
                                          "owner": "", "runnable": False, "starts": "", "basis": "", "steps": []}]

    def test_the_number_of_reads_does_not_grow_with_the_processes(self):
        small, large = firm(), firm()
        for i in range(40):
            large.process(f"Ablauf {i:02d}", {"runnable": "yes"}, [(f"Ablauf {i:02d}: a", {"order": "1"}, "")])
        read_processes(small), read_processes(large)
        assert len(large.calls) == len(small.calls) == 8      # types, 2 x nodes, 2 x schema, 2 x facts, edges

    def test_unreadable_facts_raise(self):
        brain = firm()
        brain.fail = 503
        with pytest.raises(LookupError):
            read_processes(brain)


class TestRoute:
    def test_the_list_is_the_persons_and_never_stored(self):
        r = chat_app(FakeApi({}, firm()), ANNA).test_client().get("/chat/api/processes")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        assert [p["name"] for p in r.get_json()["processes"]] == ["Neues Mandat eröffnen", "Weisung 1: Mandatsannahme"]

    def test_each_request_reads_the_brain_again(self):
        brain = firm()
        client = chat_app(FakeApi({}, brain), ANNA).test_client()
        client.get("/chat/api/processes")
        first = len(brain.calls)
        client.get("/chat/api/processes")
        assert len(brain.calls) == 2 * first                 # no list kept between two people or two requests

    def test_nobody_signed_in_is_404(self):
        assert chat_app(FakeApi({}, firm()), None).test_client().get("/chat/api/processes").status_code == 404

    def test_a_brain_that_does_not_answer_is_one_plain_sentence(self):
        brain = firm()
        brain.fail = 503
        r = chat_app(FakeApi({}, brain), ANNA).test_client().get("/chat/api/processes")
        assert r.status_code == 503 and r.get_json()["reason"] == "processes_unavailable"
        assert "Abläufe" in r.get_json()["text"]

    def test_off_with_the_chat(self):
        from test_agents_view import make_app

        assert make_app(FakeApi({}, firm()), ANNA).test_client().get("/chat/api/processes").status_code == 404
