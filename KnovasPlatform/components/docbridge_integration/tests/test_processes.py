"""BET-2026-12-ai-center (AIC-E11), the mini Peter's «Abläufe»: the Brain's processes, and one process with its
steps, as the signed-in person may see them (agents_view/processes.py, GET /chat/api/processes and
GET /chat/api/processes/<node id>). The Core is a fake.
"""
from __future__ import annotations

import pytest

from agents_view.processes import read_process, read_process_by_key, read_processes
from test_agents_view import ANNA, FakeApi, fact
from test_chat import chat_app


class Brain:
    """Process and ProcessStep nodes joined by ``has_step``; counts every read."""

    def __init__(self, *, types=("Process", "ProcessStep")):
        self.types = {name: "t-" + name.lower() for name in types}
        self.nodes = {name: [] for name in self.types}
        self.facts, self.edges, self.calls, self.fail, self.asked = {}, [], [], None, []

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
        assert relation == "has_step"
        seen = {n["id"] for nodes in self.nodes.values() for n in nodes}      # the Core hides a link to a hidden node
        return [e for e in self.edges if e["relation"] == relation and {e["node_lo"], e["node_hi"]} <= seen
                and (node_id is None or node_id in (e["node_lo"], e["node_hi"]))]

    def graph_facts_batch(self, ids):
        self.calls.append("facts")
        self.asked.extend(ids)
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


class TestList:
    def test_what_knovas_carries_out_comes_first_then_by_name(self):
        assert [p["name"] for p in read_processes(firm())] == ["Neues Mandat eröffnen", "Weisung 1: Mandatsannahme"]

    def test_a_process_says_who_answers_when_it_starts_and_what_it_rests_on(self):
        p = read_processes(firm())[0]
        assert p["key"] == "PROC-mandat-eroeffnen" and p["owner"] == "Partner" and p["runnable"] is True
        assert p["starts"] == "Auf Zuruf, wenn eine neue Anfrage kommt." and p["basis"] == "Weisung 1: Mandatsannahme"
        assert p["description"] == "Knovas prüft die Konflikte und bereitet die Unterlagen vor."
        assert "auftrag" not in p                      # the instruction Knovas follows is not a screen text

    def test_the_list_counts_the_steps_and_reads_none(self):
        brain = firm()
        found = read_processes(brain)
        assert [(p["name"], p["step_count"]) for p in found] == [("Neues Mandat eröffnen", 3),
                                                                 ("Weisung 1: Mandatsannahme", 2)]
        assert all("steps" not in p for p in found)
        assert set(brain.asked) == {n["id"] for n in brain.nodes["Process"]}     # no step's facts were asked for

    def test_only_what_has_step_joins_counts_as_a_step(self):
        brain = firm()
        other = brain.add("ProcessStep", "Neues Mandat eröffnen: Fremder Schritt", {"order": "1"})
        brain.link(brain.nodes["Process"][1]["id"], other, relation="transitions_to")
        assert read_processes(brain)[0]["step_count"] == 3

    def test_a_step_the_person_may_not_see_is_not_counted(self):
        brain = firm()
        brain.nodes["ProcessStep"].pop()                         # the Core leaves it, and its link, out for this person
        assert read_processes(brain)[0]["step_count"] == 2

    def test_no_process_type_or_no_process_is_an_empty_list(self):
        assert read_processes(Brain(types=())) == []
        assert read_processes(Brain()) == []

    def test_a_process_without_steps_is_listed_without_steps(self):
        brain = Brain(types=("Process",))
        brain.add("Process", "Lohnlauf", {"key": "PROC-lohnlauf"})
        assert read_processes(brain) == [{"id": "N000", "key": "PROC-lohnlauf", "name": "Lohnlauf", "description": "",
                                          "owner": "", "runnable": False, "starts": "", "basis": "",
                                          "step_count": 0}]

    def test_the_number_of_reads_does_not_grow_with_the_processes(self):
        small, large = firm(), firm()
        for i in range(40):
            large.process(f"Ablauf {i:02d}", {"runnable": "yes"}, [(f"Ablauf {i:02d}: a", {"order": "1"}, "")])
        read_processes(small), read_processes(large)
        assert large.calls == small.calls == ["types", "nodes", "schema", "facts", "edges"]

    def test_unreadable_facts_raise(self):
        brain = firm()
        brain.fail = 503
        with pytest.raises(LookupError):
            read_processes(brain)


def sheet(brain, name="Neues Mandat eröffnen"):
    return read_process(brain, next(n["id"] for n in brain.nodes["Process"] if n["name"] == name))


class TestOne:
    def test_the_sheet_says_what_the_list_says_plus_the_steps(self):
        brain = firm()
        listed = read_processes(brain)[0]
        found = sheet(brain)
        assert {k: found[k] for k in listed} == listed and len(found["steps"]) == found["step_count"] == 3

    def test_steps_in_order_with_who_does_them_and_how_far_they_reach(self):
        steps = sheet(firm())["steps"]
        assert [(s["order"], s["title"], s["performer"], s["effect"]) for s in steps] == [
            (1, "Konfliktprüfung", "agent", "internal"),
            (2, "Mandatsvereinbarung entwerfen", "agent_confirmed", "internal"),
            (3, "Unterzeichnen lassen", "person", "external")]
        assert steps[0]["text"] == "Alle Parteien gegen sämtliche Akten prüfen."
        assert steps[0]["produces"] == "Ergebnis der Konfliktprüfung"
        assert steps[0]["owner"] == "Partner" and steps[1]["owner"] == "Anwalt"     # a step without one: the process's

    def test_an_instruction_held_by_a_mapping_reads_too(self):
        p = sheet(firm(), "Weisung 1: Mandatsannahme")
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
        steps = sheet(brain, "Epic planning")["steps"]
        assert [(s["title"], s["text"]) for s in steps] == [("Shape the epic from the bet.", ""), ("approve", "")]

    def test_only_what_has_step_joins_is_a_step_of_the_process(self):
        brain = firm()
        other = brain.add("ProcessStep", "Neues Mandat eröffnen: Fremder Schritt", {"order": "1"})
        brain.link(brain.nodes["Process"][1]["id"], other, relation="transitions_to")
        assert len(sheet(brain)["steps"]) == 3

    def test_a_step_the_person_may_not_see_is_not_in_the_process(self):
        brain = firm()
        hidden = brain.nodes["ProcessStep"].pop()["id"]            # the Core leaves it out of this person's list
        found = sheet(brain)
        assert hidden not in [s["id"] for s in found["steps"]] and len(found["steps"]) == found["step_count"] == 2

    def test_unknown_values_fall_back_to_a_person_and_no_effect(self):
        brain = Brain()
        brain.process("X", {}, [("X: a", {"performer": "robot", "effect": "loud", "order": "eins"}, "")])
        step = sheet(brain, "X")["steps"][0]
        assert step["performer"] == "person" and step["effect"] == "" and step["order"] == 1

    def test_only_this_process_and_its_own_steps_are_asked_for(self):
        brain = firm()
        for i in range(40):
            brain.process(f"Ablauf {i:02d}", {"runnable": "yes"}, [(f"Ablauf {i:02d}: a", {"order": "1"}, "")])
        found = sheet(brain)
        assert sorted(brain.asked) == sorted([found["id"]] + [s["id"] for s in found["steps"]])
        assert brain.calls == ["types", "nodes", "schema", "facts", "edges", "nodes", "schema", "facts"]

    def test_a_process_without_steps_reads_no_step(self):
        brain = Brain(types=("Process",))
        pid = brain.add("Process", "Lohnlauf", {"key": "PROC-lohnlauf"})
        assert read_process(brain, pid)["steps"] == [] and brain.calls == ["types", "nodes", "schema", "facts"]

    def test_a_node_that_is_no_process_the_person_sees_is_none(self):
        brain = firm()
        step = brain.nodes["ProcessStep"][0]["id"]
        assert read_process(brain, step) is None and read_process(brain, "N999") is None
        assert read_process(brain, "") is None and brain.asked == []            # nothing is read about such a node

    def test_unreadable_facts_raise(self):
        brain = firm()
        brain.fail = 503
        with pytest.raises(LookupError):
            sheet(brain)


class TestByKey:
    def test_one_process_by_its_key_with_its_steps_and_its_auftrag(self):
        found = read_process_by_key(firm(), "PROC-mandat-eroeffnen")
        assert found["name"] == "Neues Mandat eröffnen" and found["auftrag"] == "Bereite die Annahme vor."
        titles = [s["title"] for s in found["steps"]]
        assert titles == ["Konfliktprüfung", "Mandatsvereinbarung entwerfen", "Unterzeichnen lassen"]

    def test_the_same_as_the_sheet(self):
        brain = firm()
        found = read_process_by_key(brain, "PROC-mandat-eroeffnen")
        assert found == read_process(brain, found["id"])

    def test_an_unknown_empty_or_doubled_key_is_none(self):
        brain = firm()
        assert read_process_by_key(brain, "PROC-x") is None
        assert read_process_by_key(brain, "") is None
        brain.process("Doppelt", {"key": "PROC-mandat-eroeffnen"}, [])
        assert read_process_by_key(brain, "PROC-mandat-eroeffnen") is None

    def test_only_the_processes_and_this_ones_steps_are_asked_for(self):
        brain = firm()
        found = read_process_by_key(brain, "PROC-mandat-eroeffnen")
        processes = [n["id"] for n in brain.nodes["Process"]]
        assert sorted(brain.asked) == sorted(processes + [s["id"] for s in found["steps"]])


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

    def test_one_process_with_its_steps(self):
        brain = firm()
        client = chat_app(FakeApi({}, brain), ANNA).test_client()
        listed = client.get("/chat/api/processes").get_json()["processes"][0]
        r = client.get(f"/chat/api/processes/{listed['id']}")
        assert r.status_code == 200 and r.headers["Cache-Control"] == "no-store"
        assert r.get_json()["name"] == "Neues Mandat eröffnen"
        assert [s["title"] for s in r.get_json()["steps"]] == ["Konfliktprüfung", "Mandatsvereinbarung entwerfen",
                                                               "Unterzeichnen lassen"]

    def test_a_process_the_person_does_not_see_is_404_with_a_sentence(self):
        r = chat_app(FakeApi({}, firm()), ANNA).test_client().get("/chat/api/processes/N999")
        assert r.status_code == 404 and r.get_json()["reason"] == "process_unknown" and r.get_json()["text"]

    def test_nobody_signed_in_is_404(self):
        client = chat_app(FakeApi({}, firm()), None).test_client()
        assert client.get("/chat/api/processes").status_code == 404
        assert client.get("/chat/api/processes/N000").status_code == 404

    def test_a_brain_that_does_not_answer_is_one_plain_sentence(self):
        brain = firm()
        brain.fail = 503
        client = chat_app(FakeApi({}, brain), ANNA).test_client()
        for path in ("/chat/api/processes", "/chat/api/processes/N000"):
            r = client.get(path)
            assert r.status_code == 503 and r.get_json()["reason"] == "processes_unavailable"
            assert "Abläufe" in r.get_json()["text"]

    def test_off_with_the_chat(self):
        from test_agents_view import make_app

        client = make_app(FakeApi({}, firm()), ANNA).test_client()
        assert client.get("/chat/api/processes").status_code == 404
        assert client.get("/chat/api/processes/N000").status_code == 404
