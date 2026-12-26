"""SS-1599 (AI center E15) S3, DEC-0104: the Platform writes an approved change set as the person.

agents_view/approved_writes.py (plan, all or nothing, refusals, brain_native marks) and the answer route of
web_interface/agents_view_routes.py (re-read the card, digest check, outcome relayed). The Core and the Agents
service are fakes: nothing leaves the process. Test plan: KnowledgeBase docs/epics/SS-1599/README.md (T-E15-EXEC-*).
"""
from __future__ import annotations

import itertools
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlparse

import pytest
import requests
import tenacity
from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable

from agents_view.approved_writes import UNDO_WAIT_SECONDS, WAIT_SECONDS, ApprovedWrites, CoreGraph, card_changes
from web_interface.agents_view_routes import approving, write_text_de

needs_db = pytest.mark.skipif(not platform_db_reachable(), reason="no platform database")

PERSON = "PERS-anna"


class CoreError(Exception):
    def __init__(self, status, code=None):
        super().__init__(code or status)
        self.status, self.error_code = status, code


class FakeCore:
    """An in-memory /secured/graph: types, schema, nodes, facts, edges. ``fail_on`` makes one call fail."""

    def __init__(self):
        self.ids = (f"id-{n}" for n in itertools.count(1))
        self.types = {"Flow": "t-flow", "Project": "t-proj", "Process": "t-proc"}
        self.schema = {"t-flow": {}, "t-proj": {}, "t-proc": {}}
        self.nodes, self.facts, self.edges = {}, {}, {}
        self.calls, self.fail_on, self.forbid = [], None, set()
        self.type_meta, self.attr_meta = {}, {}          # type id -> {description, parent_type_id}; attr id -> row

    def add_node(self, type_name, key, **facts):
        nid = next(self.ids)
        self.nodes[nid] = {"id": nid, "node_type_id": self.types[type_name], "name": key, "description": None}
        for label, value in {"key": key, **facts}.items():
            fid = next(self.ids)
            self.facts[fid] = {"id": fid, "node": nid, "label": label, "value": value, "valid_to": None}
        return nid

    def open_facts(self, nid):
        return {f["label"]: f["value"] for f in self.facts.values() if f["node"] == nid and not f["valid_to"]}

    def node_by_key(self, key):
        return next((n for n in self.nodes if self.open_facts(n).get("key") == key), None)

    def _graph_request(self, method, path, data=None, params=None, once=False):
        self.calls.append((method, path))
        if self.fail_on and self.fail_on(method, path):
            raise CoreError(500)
        if method != "GET" and any(path.startswith(p) for p in self.forbid):
            raise CoreError(403, "agent_cannot_administer")
        parts = path.strip("/").split("/")
        if method == "GET" and path == "/node-types":
            return {"node_types": [{"id": i, "name": n, **self.type_meta.get(i, {})} for n, i in self.types.items()]}
        if parts[0] == "node-types" and len(parts) == 3:
            if method == "GET":
                return {"attributes": [{"id": a, "name": n, **self.attr_meta.get(a, {})}
                                       for n, a in self.schema[parts[1]].items()]}
            aid = next(self.ids)
            self.schema[parts[1]][data["name"]] = aid
            self.attr_meta[aid] = {k: v for k, v in data.items() if k != "name"}
            return {"attribute": {"id": aid}}
        if parts[0] == "node-types" and len(parts) == 4 and method == "PATCH":
            self.attr_meta.setdefault(parts[3], {}).update(data)
            return {"attribute": {"id": parts[3]}}
        if parts[0] == "node-types" and len(parts) == 2 and method == "PATCH":
            if "parent_type_id" in data and len(data) > 1:
                raise CoreError(400, "reparent_alone")
            self.type_meta.setdefault(parts[1], {}).update(data)
            return {"node_type": {"id": parts[1]}}
        if parts[0] == "node-types" and len(parts) == 4 and method == "DELETE":
            self.schema[parts[1]] = {n: a for n, a in self.schema[parts[1]].items() if a != parts[3]}
            return {"status": "success"}
        if path == "/node-types" and method == "POST":
            tid = next(self.ids)
            self.types[data["name"]] = tid
            self.schema[tid] = {}
            self.type_meta[tid] = {k: v for k, v in data.items() if k != "name"}
            return {"node_type": {"id": tid}}
        if parts[0] == "node-types" and method == "DELETE":
            self.types = {n: i for n, i in self.types.items() if i != parts[1]}
            return {"status": "success"}
        if path == "/nodes" and method == "GET":
            return {"nodes": [n for n in self.nodes.values() if n["node_type_id"] == params["node_type_id"]]}
        if path == "/nodes" and method == "POST":
            nid = next(self.ids)
            self.nodes[nid] = {"id": nid, "node_type_id": data["node_type_id"], "name": data["name"],
                               "description": data.get("description")}
            return {"node": {"id": nid}}
        if path == "/facts/batch":
            return {"facts_by_node": {n: [f for f in self.facts.values() if f["node"] == n] for n in data["node_ids"]}}
        if parts[0] == "nodes" and len(parts) == 3:
            if method == "GET":
                return {"facts": [f for f in self.facts.values() if f["node"] == parts[1]]}
            fid = next(self.ids)
            self.facts[fid] = {"id": fid, "node": parts[1], "label": data["label"], "value": data["value"],
                               "valid_to": None}
            return {"fact": {"id": fid}}
        if parts[0] == "nodes" and len(parts) == 2:
            if method == "GET":
                return {"node": self.nodes.get(parts[1])}
            if method == "PATCH":
                self.nodes[parts[1]].update(data)
                return {"node": self.nodes[parts[1]]}
            self.nodes.pop(parts[1], None)
            self.facts = {k: f for k, f in self.facts.items() if f["node"] != parts[1]}
            return {"status": "success"}
        if parts[0] == "facts":
            if method == "PATCH":
                self.facts[parts[1]].update(data)
            else:
                self.facts.pop(parts[1], None)
            return {"status": "success"}
        if path == "/edges" and method == "GET":
            return {"edges": [e for e in self.edges.values() if params["node_id"] in (e["node_lo"], e["node_hi"])]}
        if path == "/edges" and method == "POST":
            eid = next(self.ids)
            self.edges[eid] = {"id": eid, **data}
            return {"edge": {"id": eid}}
        if parts[0] == "edges" and method == "DELETE":
            self.edges.pop(parts[1], None)
            return {"status": "success"}
        raise AssertionError(f"unexpected {method} {path}")

    def state(self):
        return json.dumps([self.types, self.schema, self.nodes,
                           {k: dict(v) for k, v in self.facts.items()}, self.edges], sort_keys=True, default=str)


def run(core, changes, writer=PERSON):
    return ApprovedWrites(CoreGraph(core), writer=writer, change_id="chg-1", clock=lambda: "2026-12-10T15:00:00Z") \
        .apply(changes)


class TestApply:
    def test_a_set_is_written_in_order_and_marked_with_the_person(self):  # T-E15-EXEC-1
        core = FakeCore()
        proj = core.add_node("Project", "PROJ-sales")
        out = run(core, [
            {"op": "create_type", "type": "Contract"},
            {"op": "add_attribute", "type": "Contract", "fact": "signed_on", "datatype": "date"},
            {"op": "create_node", "key": "CTR-acme", "type": "Contract", "name": "ACME"},
            {"op": "set_fact", "key": "CTR-acme", "fact": "signed_on", "value": "2026-12-01"},
            {"op": "link", "key": "CTR-acme", "relation": "part_of", "target": "PROJ-sales", "target_type": "Project"},
        ])
        assert out == {"status": "applied", "change_id": "chg-1", "steps_applied": 5}
        nid = core.node_by_key("CTR-acme")
        facts = core.open_facts(nid)
        assert facts["signed_on"] == "2026-12-01" and "Contract" in core.types
        assert any(e["node_lo"] == nid and e["node_hi"] == proj and e["relation"] == "part_of"
                   for e in core.edges.values())
        mark = json.loads(facts["brain_native"])
        assert mark["n"] == [PERSON, "2026-12-10T15:00:00Z", "chg-1"]
        assert mark["f"]["signed_on"][1:] == [PERSON, "2026-12-10T15:00:00Z", "chg-1"]
        assert list(mark["e"]["part_of"].values()) == [[PERSON, "2026-12-10T15:00:00Z", "chg-1"]]

    def test_a_new_value_closes_the_old_one(self):  # T-E15-EXEC-2: history kept
        core = FakeCore()
        nid = core.add_node("Flow", "FLOW-a", status="draft")
        assert run(core, [{"op": "set_fact", "key": "FLOW-a", "type": "Flow", "fact": "status",
                           "value": "live"}])["status"] == "applied"
        rows = [f for f in core.facts.values() if f["node"] == nid and f["label"] == "status"]
        assert sorted((f["value"], bool(f["valid_to"])) for f in rows) == [("draft", True), ("live", False)]

    def test_a_failure_undoes_every_step_before_it(self):  # T-E15-EXEC-3: all or nothing
        core = FakeCore()
        core.add_node("Flow", "FLOW-a", status="draft")
        before = core.state()
        core.add_node("Project", "PROJ-x")
        before = core.state()
        core.fail_on = lambda m, p: m == "POST" and p == "/edges"
        out = run(core, [
            {"op": "set_fact", "key": "FLOW-a", "type": "Flow", "fact": "status", "value": "live"},
            {"op": "create_node", "key": "FLOW-b", "type": "Flow"},
            {"op": "link", "key": "FLOW-b", "relation": "part_of", "target": "PROJ-x", "target_type": "Project"},
        ])
        assert out == {"status": "failed", "reason": "core_unavailable", "steps_applied": 0, "at_change": 2}
        core.fail_on = None
        assert core.state() == before

    def test_an_unfinished_rollback_is_said(self):  # T-E15-EXEC-4
        core = FakeCore()
        core.add_node("Project", "PROJ-x")
        core.fail_on = lambda m, p: (m == "POST" and p == "/edges") or m == "DELETE"
        out = run(core, [{"op": "create_node", "key": "FLOW-b", "type": "Flow"},
                         {"op": "link", "key": "FLOW-b", "relation": "part_of", "target": "PROJ-x",
                          "target_type": "Project"}])
        assert out["status"] == "failed" and out["reason"] == "rollback_incomplete" and out["steps_applied"] == 1

    @pytest.mark.parametrize("changes, reason", [
        ([{"op": "set_fact", "key": "FLOW-m", "type": "Flow", "fact": "x", "value": "1"}], "source_owned"),
        ([{"op": "create_node", "key": "PROC-a", "type": "Process"}], "use_process_door"),
        ([{"op": "add_attribute", "type": "ProcessStep", "fact": "x"}], "use_process_door"),
        ([{"op": "set_fact", "key": "FLOW-a", "type": "Flow", "fact": "mapping", "value": "x"}], "bookkeeping"),
        ([{"op": "set_fact", "key": "FLOW-zz", "type": "Flow", "fact": "x", "value": "1"}], "node_missing"),
        ([{"op": "create_node", "key": "FLOW-a", "type": "Flow"}], "node_exists"),
        ([{"op": "create_node", "key": "X-a", "type": "Unknown"}], "type_missing"),
        ([{"op": "set_fact", "key": "FLOW-a", "fact": "x", "value": "1"}], "type_missing"),
    ])
    def test_refused_sets_write_nothing(self, changes, reason):  # T-E15-EXEC-5
        core = FakeCore()
        core.add_node("Flow", "FLOW-a")
        core.add_node("Flow", "FLOW-m", mapping="jira")
        before = core.state()
        out = run(core, changes)
        assert out["status"] == "refused" and out["reason"] == reason and out["steps_applied"] == 0
        assert core.state() == before
        assert all(m in ("GET",) or p == "/facts/batch" for m, p in core.calls)       # planning only reads

    def test_a_new_node_may_link_to_one_a_mapping_holds(self):  # 20 Dec 2026: a new Role held_by a seed Person
        core = FakeCore()
        person = core.add_node("Project", "PROJ-seed", mapping="register-seed")
        out = run(core, [
            {"op": "create_node", "key": "FLOW-new", "type": "Flow"},
            {"op": "link", "key": "FLOW-new", "relation": "part_of", "target": "PROJ-seed", "target_type": "Project"},
        ])
        assert out["status"] == "applied"
        assert [e for e in core.edges.values() if person in (e["node_lo"], e["node_hi"])]

    def test_a_held_link_end_cannot_be_changed_later_in_the_set(self):
        core = FakeCore()
        core.add_node("Project", "PROJ-seed", mapping="register-seed")
        before = core.state()
        out = run(core, [
            {"op": "create_node", "key": "FLOW-new", "type": "Flow"},
            {"op": "link", "key": "FLOW-new", "relation": "part_of", "target": "PROJ-seed", "target_type": "Project"},
            {"op": "set_fact", "key": "PROJ-seed", "type": "Project", "fact": "x", "value": "1"},
        ])
        assert out["status"] == "refused" and out["reason"] == "source_owned" and core.state() == before

    def test_a_link_from_a_node_a_mapping_holds_is_still_refused(self):
        core = FakeCore()
        core.add_node("Flow", "FLOW-m", mapping="jira")
        core.add_node("Project", "PROJ-x")
        before = core.state()
        out = run(core, [{"op": "link", "key": "FLOW-m", "type": "Flow", "relation": "part_of", "target": "PROJ-x",
                          "target_type": "Project"}])
        assert out["status"] == "refused" and out["reason"] == "source_owned"
        assert core.state() == before

    def test_a_right_the_person_lacks_is_the_cores_refusal(self):  # T-E15-EXEC-6: the person's rights apply
        core = FakeCore()
        core.forbid = {"/node-types"}
        before = core.state()
        out = run(core, [{"op": "create_type", "type": "Contract"}])
        assert out == {"status": "failed", "reason": "agent_cannot_administer", "steps_applied": 0, "at_change": 0}
        assert core.state() == before

    def test_retire_unlink_remove_and_update(self):  # T-E15-EXEC-7
        core = FakeCore()
        a = core.add_node("Flow", "FLOW-a", owner="x")
        p = core.add_node("Project", "PROJ-x")
        core.edges["e1"] = {"id": "e1", "node_lo": a, "node_hi": p, "relation": "part_of"}
        out = run(core, [
            {"op": "update_node", "key": "FLOW-a", "type": "Flow", "description": "Orders"},
            {"op": "remove_fact", "key": "FLOW-a", "type": "Flow", "fact": "owner"},
            {"op": "unlink", "key": "FLOW-a", "type": "Flow", "relation": "part_of", "target": "PROJ-x",
             "target_type": "Project"},
            {"op": "retire_node", "key": "FLOW-a", "type": "Flow"},
        ])
        assert out["status"] == "applied"
        assert core.nodes[a]["description"] == "Orders" and core.edges == {}
        facts = core.open_facts(a)
        assert "owner" not in facts and facts["in_source"] == "false"

    def test_only_a_person_writes(self):  # T-E15-EXEC-8, I2
        with pytest.raises(ValueError):
            ApprovedWrites(CoreGraph(FakeCore()), writer="AGENT-knovas-orchestrator")


class TestCardCheck:
    def test_only_the_approved_card(self):  # T-E15-EXEC-9, I1
        q = str(uuid.uuid4())
        view = {"open_question": {"kind": "confirm_write", "question_id": q, "digest": "sha256:a",
                                  "changes": [{"op": "create_node", "key": "FLOW-a", "type": "Flow"}]}}
        assert card_changes(view, q, "sha256:a") == view["open_question"]["changes"]
        assert card_changes(view, q, "sha256:b") is None
        assert card_changes(view, str(uuid.uuid4()), "sha256:a") is None
        assert card_changes({"open_question": {**view["open_question"], "kind": "choice"}}, q, "sha256:a") is None


# ── the answer route (S3: digest check, write as the person, outcome relayed) ─────────────────────────────────

class BrainAndCore(FakeCore):
    """The people lookup of test_agents_view's FakeBrain and the graph writes of FakeCore, in one fake."""

    def __init__(self):
        super().__init__()
        from test_agents_view import FakeBrain

        self.people = FakeBrain([("anna@firma.ch", PERSON)], [("PROJ-a", PERSON, "active")])

    def graph_node_types(self):
        return self.people.graph_node_types()

    def graph_nodes(self, node_type_id=None, q=None):
        return self.people.graph_nodes(node_type_id, q)

    def graph_facts_batch(self, ids):
        return self.people.graph_facts_batch(ids)


def _route_app(view, answer=(200, {"state": "queued"}), connect=None):
    from test_agents_view import ANNA, THREAD, FakeApi, make_app

    core = BrainAndCore()
    api = FakeApi({("GET", f"/threads/{THREAD}"): (200, view), ("POST", f"/threads/{THREAD}/answer"): answer}, core)
    return make_app(api, ANNA, connect=connect).test_client(), api, core, THREAD


class TestRoute:
    Q = str(uuid.uuid4())
    CHANGES = [{"op": "create_node", "key": "FLOW-new", "type": "Flow", "name": "New"}]

    def view(self, digest="sha256:d"):
        return {"open_question": {"kind": "confirm_write", "question_id": self.Q, "digest": digest,
                                  "changes": self.CHANGES}}

    def test_an_approval_writes_and_relays_the_outcome(self):  # T-E15-EXEC-10
        c, api, core, t = _route_app(self.view())
        r = c.post(f"/ki-threads/api/threads/{t}/answer", json={"question_id": self.Q, "confirm": True,
                                                                "digest": "sha256:d"})
        assert r.status_code == 200, r.get_data(as_text=True)
        assert core.node_by_key("FLOW-new") is not None
        sent = [kw["json"] for m, _, kw in api.sent if m == "POST"][0]
        assert sent["outcome"]["status"] == "applied" and sent["digest"] == "sha256:d"
        assert r.get_json()["write"]["text"] == "1 Änderungen im Brain übernommen."

    def test_another_digest_writes_nothing(self):  # T-E15-EXEC-11, I1
        c, api, core, t = _route_app(self.view(digest="sha256:changed"))
        r = c.post(f"/ki-threads/api/threads/{t}/answer", json={"question_id": self.Q, "confirm": True,
                                                                "digest": "sha256:d"})
        assert r.status_code == 409 and r.get_json()["reason"] == "digest_mismatch"
        assert core.node_by_key("FLOW-new") is None and not [s for s in api.sent if s[0] == "POST"]

    def test_a_decline_writes_nothing(self):  # T-E15-EXEC-12
        c, api, core, t = _route_app(self.view())
        r = c.post(f"/ki-threads/api/threads/{t}/answer", json={"question_id": self.Q, "confirm": False})
        assert r.status_code == 200 and core.node_by_key("FLOW-new") is None
        assert "outcome" not in [kw["json"] for m, _, kw in api.sent if m == "POST"][0]

    def test_a_refusal_is_relayed_too(self):  # T-E15-EXEC-13: the thread learns why
        TestRoute.CHANGES = [{"op": "create_node", "key": "PROC-x", "type": "Process"}]
        try:
            c, api, core, t = _route_app(self.view())
            r = c.post(f"/ki-threads/api/threads/{t}/answer", json={"question_id": self.Q, "confirm": True,
                                                                    "digest": "sha256:d"})
        finally:
            TestRoute.CHANGES = [{"op": "create_node", "key": "FLOW-new", "type": "Flow", "name": "New"}]
        sent = [kw["json"] for m, _, kw in api.sent if m == "POST"][0]
        assert sent["outcome"] == {"status": "refused", "reason": "use_process_door", "steps_applied": 0,
                                   "at_change": 0}
        assert r.get_json()["write"]["text"].startswith("Nichts geschrieben.")


class TestOntology:
    """DEC-0105: the ontology from chat. Types with parents, attributes, relation types, each with its glossary term."""

    @staticmethod
    def core():
        c = FakeCore()
        c.types["GlossaryTerm"] = "t-term"
        c.schema["t-term"] = {}
        return c

    def term(self, core, key):
        nid = core.node_by_key(key)
        return nid, (core.open_facts(nid) if nid else {})

    def test_a_type_with_parent_attributes_and_a_relation(self):  # T-E15-EXEC-ONTO-1
        core = self.core()
        changes = [
            {"op": "create_type", "type": "Contract", "parent": "Project", "display_de": "Vertrag",
             "display_en": "Contract", "description": "A signed agreement."},
            {"op": "add_attribute", "type": "Contract", "fact": "kind", "datatype": "enum",
             "enum_values": ["frame", "single"], "display_de": "Art", "display_en": "Kind"},
            {"op": "create_relation", "relation": "signed_for", "from_types": ["Contract"], "to_types": ["Project"],
             "inverse": "has_contract", "display_de": "unterzeichnet für", "display_en": "signed for",
             "description": "Contract signed_for Project."},
        ]
        out = run(core, changes)
        assert out == {"status": "applied", "change_id": "chg-1", "steps_applied": 3}
        tid = core.types["Contract"]
        assert core.type_meta[tid]["parent_type_id"] == "t-proj"
        assert core.type_meta[tid]["description"] == \
            "[level=knovas; parent=Project; iri=-; meta=false; state=-] Contract / Vertrag — A signed agreement."
        assert core.attr_meta[core.schema[tid]["kind"]]["enum_values"] == ["frame", "single"]
        nid, facts = self.term(core, "TERM-type-Contract")
        assert facts["display_de"] == "Vertrag" and facts["term_kind"] == "type"
        assert core.nodes[nid]["description"] == "A signed agreement."
        rec = json.loads(facts["brain_native"])
        assert rec["n"] == [PERSON, "2026-12-10T15:00:00Z", "chg-1"]
        _nid, rel = self.term(core, "TERM-relation-signed_for")
        assert (rel["relation_from"], rel["relation_to"], rel["relation_inverse"]) == ("Contract", "Project", "has_contract")
        assert json.loads(rel["brain_native"])["n"][0] == PERSON
        _nid, attr = self.term(core, "TERM-attribute-Contract.kind")
        assert attr["display_en"] == "Kind"

    def test_update_type_moves_alone_and_keeps_the_header(self):  # T-E15-EXEC-ONTO-2
        core = self.core()
        core.type_meta["t-flow"] = {"description": "[level=pack; parent=-; iri=x:Flow; meta=false; state=-] Flow / Fluss — A flow."}
        core.add_node("GlossaryTerm", "TERM-type-Flow", term_kind="type", technical_name="Flow", display_de="Fluss",
                      display_en="Flow", mapping="glossary-terms")       # the glossary mapping wrote it
        out = run(core, [{"op": "update_type", "type": "Flow", "parent": "Project", "display_de": "Datenfluss"}])
        assert out["status"] == "applied"
        assert core.type_meta["t-flow"]["parent_type_id"] == "t-proj"
        assert core.type_meta["t-flow"]["description"] == \
            "[level=pack; parent=Project; iri=x:Flow; meta=false; state=-] Flow / Datenfluss — A flow."
        _nid, facts = self.term(core, "TERM-type-Flow")
        assert facts["display_de"] == "Datenfluss" and json.loads(facts["brain_native"])["f"]["display_de"][1] == PERSON

    def test_update_and_retire_an_attribute(self):  # T-E15-EXEC-ONTO-3
        core = self.core()
        core.schema["t-flow"]["kind"] = "a-kind"
        core.attr_meta["a-kind"] = {"datatype": "enum", "enum_values": ["batch"]}
        core.schema["t-flow"]["old"] = "a-old"
        out = run(core, [{"op": "retire_attribute", "type": "Flow", "fact": "old"},
                         {"op": "update_attribute", "type": "Flow", "fact": "kind", "enum_values": ["stream", "batch"],
                          "description": "How it moves."}])
        assert out["status"] == "applied"
        assert core.attr_meta["a-kind"]["enum_values"] == ["batch", "stream"]          # a union, never a drop
        assert "old" not in core.schema["t-flow"]
        order = [c for c in core.calls if c[0] != "GET"]
        assert order.index(("DELETE", "/node-types/t-flow/schema/a-old")) > \
            order.index(("PATCH", "/node-types/t-flow/schema/a-kind"))                # the retire goes last

    @pytest.mark.parametrize("change, reason", [
        ({"op": "update_type", "type": "Nope", "display_de": "x"}, "type_missing"),
        ({"op": "create_type", "type": "Contract", "parent": "Nope"}, "parent_missing"),
        ({"op": "update_attribute", "type": "Flow", "fact": "nope", "description": "x"}, "attribute_missing"),
        ({"op": "retire_attribute", "type": "Flow", "fact": "key"}, "bookkeeping"),
        ({"op": "create_relation", "relation": "r", "from_types": ["Flow"], "to_types": ["Nope"]}, "type_missing"),
        ({"op": "create_type", "type": "ProcessStep"}, "use_process_door"),
    ])
    def test_refusals_write_nothing(self, change, reason):  # T-E15-EXEC-ONTO-PRE
        core = self.core()
        before = core.state()
        out = run(core, [change])
        assert out["status"] == "refused" and out["reason"] == reason and core.state() == before

    def test_an_existing_relation_is_not_created_twice(self):
        core = self.core()
        core.add_node("GlossaryTerm", "TERM-relation-part_of", term_kind="relation", technical_name="part_of")
        out = run(core, [{"op": "create_relation", "relation": "part_of", "from_types": ["Flow"], "to_types": ["Project"]}])
        assert out == {"status": "refused", "reason": "relation_exists", "steps_applied": 0, "at_change": 0}

    def test_a_failure_rolls_the_ontology_back(self):  # T-E15-EXEC-ONTO-4
        core = self.core()
        before = core.state()
        core.fail_on = lambda m, p: m == "POST" and p.endswith("/schema")
        out = run(core, [{"op": "create_type", "type": "Contract", "display_en": "Contract"},
                         {"op": "add_attribute", "type": "Contract", "fact": "kind"}])
        assert out["status"] == "failed" and out["at_change"] == 1
        core.fail_on = None
        assert "Contract" not in core.types and core.node_by_key("TERM-type-Contract") is None


class TestRateLimitIsWaitedOut:
    """SS-1599, 23 Dec 2026: an approved card with 36 changes ended ``core_429``; the Core refuses a 429 before it runs."""

    CHANGES = [{"op": "create_node", "type": "Flow", "key": f"FLOW-{i}", "name": f"F{i}"} for i in range(3)]

    def _busy(self, core, when, times, retry_after=2.0):
        real, left, waits = core._graph_request, {"n": times}, []

        def request(method, path, data=None, params=None, once=False):
            if left["n"] and when(method, path):
                left["n"] -= 1
                exc = CoreError(429)
                exc.retry_after = retry_after
                raise exc
            return real(method, path, data=data, params=params)

        core._graph_request = request
        return ApprovedWrites(CoreGraph(core, sleep=waits.append), writer=PERSON), waits

    def test_a_busy_read_and_a_busy_write_are_sent_again_and_nothing_is_written_twice(self):
        for busy in (lambda m, p: p == "/facts/batch", lambda m, p: (m, p) == ("POST", "/nodes")):
            core = FakeCore()
            core.add_node("Flow", "FLOW-old")
            writes, waits = self._busy(core, busy, 2)
            assert writes.apply(self.CHANGES)["status"] == "applied"
            assert waits == [2.0, 2.0] and len(core.nodes) == 4

    def test_the_wait_is_bounded_and_the_reason_stays(self):
        core = FakeCore()
        writes, waits = self._busy(core, lambda m, p: (m, p) == ("POST", "/nodes"), 10_000, retry_after=600)
        out = writes.apply(self.CHANGES)
        assert out == {"status": "failed", "reason": "core_429", "steps_applied": 0, "at_change": 0}
        assert sum(waits) <= WAIT_SECONDS and core.nodes == {}

    def test_an_undo_waits_too_so_no_half_change_set_stays(self):
        core = FakeCore()
        seen = {"posts": 0}

        def busy(method, path):
            seen["posts"] += (method, path) == ("POST", "/nodes")
            return seen["posts"] >= 3 and (method, path) == ("POST", "/nodes")

        writes, waits = self._busy(core, busy, 10_000, retry_after=10)
        real = core._graph_request
        undo = {"n": 2}

        def request(method, path, data=None, params=None, once=False):
            if method == "DELETE" and undo["n"]:
                undo["n"] -= 1
                raise CoreError(429)
            return real(method, path, data=data, params=params)

        core._graph_request = request
        out = writes.apply(self.CHANGES)
        assert (out["status"], out["reason"], out["steps_applied"]) == ("failed", "core_429", 0)
        assert core.nodes == {} and sum(waits) <= WAIT_SECONDS + UNDO_WAIT_SECONDS

    def test_no_other_failure_is_sent_again(self):
        core = FakeCore()
        core.fail_on = lambda m, p: (m, p) == ("POST", "/nodes")
        waits = []
        out = ApprovedWrites(CoreGraph(core, sleep=waits.append), writer=PERSON).apply(self.CHANGES)
        assert out["reason"] == "core_unavailable" and waits == []
        assert core.calls.count(("POST", "/nodes")) == 1

    def test_the_client_hands_on_the_retry_after(self):
        import requests

        from knovas_client import GraphError, KnovasAPIClient

        response = requests.Response()
        response.status_code, response._content = 429, b'{"error": "too_many_requests", "status": 429}'
        response.headers["Retry-After"] = "4"
        client = object.__new__(KnovasAPIClient)

        def make(**_kwargs):
            raise requests.exceptions.HTTPError(response=response)

        client._make_request = make
        with pytest.raises(GraphError) as caught:
            client._graph_request("POST", "/nodes", data={})
        assert (caught.value.status, caught.value.retry_after) == (429, 4.0)


class TestAWriteIsSentOnce:
    """SS-1599, check of KnovasComponents PR 123: a write without an answer may have happened. It is not repeated, and
    nobody is told that nothing was written."""

    CREATE = [{"op": "create_node", "type": "Flow", "key": "FLOW-new", "name": "New"}]

    @staticmethod
    def lost(core, when, exc=None, written=True, times=1):
        """The Core writes, its answer is lost (or, with ``written=False``, the call never arrives)."""
        real, left = core._graph_request, {"n": times}

        def request(method, path, data=None, params=None, once=False):
            if method != "GET" and path != "/facts/batch":
                assert once, "a write must ask the client not to repeat it"
            if left["n"] and when(method, path):
                left["n"] -= 1
                if written:
                    real(method, path, data=data, params=params)
                raise exc or requests.exceptions.ReadTimeout("no answer")
            return real(method, path, data=data, params=params)

        core._graph_request = request
        return core

    def test_the_real_client_sends_a_timed_out_write_once_and_repeats_a_read(self):
        from knovas_client import KnovasAPIClient

        core, sent = FakeCore(), []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _any(self):
                url = urlparse(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = url.path[len("/secured/graph"):]
                sent.append((self.command, path))
                body = json.dumps(core._graph_request(self.command, path, data=json.loads(raw or b"null"),
                                                      params=dict(parse_qsl(url.query)))).encode()
                if sent.count((self.command, path)) == 1 and (self.command, path) in slow:
                    time.sleep(1.2)                                  # done, but answered too late
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            do_GET = do_POST = do_PATCH = do_DELETE = _any

        slow = {("POST", "/nodes"), ("GET", "/node-types")}
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        config = SimpleNamespace(
            get=lambda key, default=None: f"http://127.0.0.1:{server.server_port}" if key == "api.base_url" else default,
            get_int=lambda key, default=0: default, get_bool=lambda key, default=False: default)
        try:
            api = KnovasAPIClient(config)
            api.http_read_timeout = 0.6
            out = ApprovedWrites(CoreGraph(api), writer=PERSON).apply(self.CREATE)
        finally:
            server.shutdown()
            server.server_close()
        assert sent.count(("GET", "/node-types")) == 2
        assert sent.count(("POST", "/nodes")) == 1 and len(core.nodes) == 1
        assert out["reason"] == "rollback_incomplete" and out["unanswered"] is True

    @pytest.mark.parametrize("exc", [requests.exceptions.ReadTimeout("x"), requests.exceptions.ConnectionError("x"),
                                     requests.exceptions.ChunkedEncodingError("x"), CoreError(502), CoreError(503),
                                     CoreError(504)])
    def test_an_unanswered_write_is_never_reported_as_not_written(self, exc):
        core = self.lost(FakeCore(), lambda m, p: (m, p) == ("POST", "/nodes"), exc)
        out = run(core, self.CREATE)
        assert out == {"status": "failed", "reason": "rollback_incomplete", "steps_applied": 1, "unanswered": True,
                       "at_change": 0}
        assert "Nichts geschrieben" not in write_text_de(out) and "nicht geantwortet" in write_text_de(out)
        assert core.calls.count(("POST", "/nodes")) == 1

    def test_the_steps_before_it_are_undone(self):
        core = self.lost(FakeCore(), lambda m, p: (m, p) == ("POST", "/nodes") and len(core.nodes) == 1)
        out = run(core, self.CREATE + [{"op": "create_node", "type": "Flow", "key": "FLOW-2", "name": "Second"}])
        assert (out["reason"], out["steps_applied"], out["at_change"]) == ("rollback_incomplete", 1, 1)
        assert core.node_by_key("FLOW-new") is None
        assert [n["name"] for n in core.nodes.values()] == ["Second"]       # the one nobody can know about

    def test_a_lost_mark_is_unanswered_too(self):
        core = self.lost(FakeCore(), lambda m, p: m == "POST" and p.endswith("/facts") and any(
            core.open_facts(n).get("key") for n in core.nodes))
        out = run(core, self.CREATE)
        assert out["unanswered"] is True and "at_change" not in out and out["steps_applied"] == 1

    @pytest.mark.parametrize("make", [
        lambda: requests.exceptions.ConnectTimeout("x"), lambda: PermissionError("nobody signed in"),
        lambda: setattr(e := requests.exceptions.ConnectionError("x"), "knovas_never_sent", True) or e])
    def test_a_write_that_never_left_wrote_nothing(self, make):
        core = self.lost(FakeCore(), lambda m, p: (m, p) == ("POST", "/nodes"), make(), written=False)
        out = run(core, self.CREATE)
        assert out == {"status": "failed", "reason": "core_unavailable", "steps_applied": 0, "at_change": 0}
        assert write_text_de(out).startswith("Nichts geschrieben.")

    def _undo_after_a_failed_link(self, when, times):
        core = FakeCore()
        real = core._graph_request

        def gone_is_404(method, path, **kwargs):                 # as the client answers for a node that is gone: None
            if method == "DELETE" and path.startswith("/nodes/") and path.split("/")[2] not in core.nodes:
                return None
            return real(method, path, **kwargs)

        core._graph_request = gone_is_404
        core.add_node("Project", "PROJ-x")
        core.fail_on = lambda m, p: (m, p) == ("POST", "/edges")
        self.lost(core, when, times=times)
        out = run(core, self.CREATE + [{"op": "link", "type": "Flow", "key": "FLOW-new", "relation": "part_of",
                                        "target": "PROJ-x", "target_type": "Project"}])
        return core, out

    def test_an_undo_whose_answer_is_lost_is_sent_once_more(self):
        core, out = self._undo_after_a_failed_link(lambda m, p: m == "DELETE" and p.startswith("/nodes/"), 1)
        assert out == {"status": "failed", "reason": "core_unavailable", "steps_applied": 0, "at_change": 1}
        assert core.node_by_key("FLOW-new") is None

    def test_an_undo_that_stays_unanswered_is_reported(self):
        _core, out = self._undo_after_a_failed_link(lambda m, p: m == "DELETE", 99)
        assert out["reason"] == "rollback_incomplete" and out["steps_applied"] == 1

    REMOVE_LINK = {"op": "unlink", "type": "Flow", "key": "FLOW-a", "relation": "part_of", "target": "PROJ-x",
                   "target_type": "Project"}

    def _linked(self):
        core = FakeCore()
        core.add_node("Flow", "FLOW-a")
        core.add_node("Project", "PROJ-x")
        assert run(core, [{**self.REMOVE_LINK, "op": "link"}])["status"] == "applied"
        return core

    @staticmethod
    def _sent(core, method, start):
        return [c for c in core.calls if c[0] == method and c[1].startswith(start)]

    def test_a_lost_delete_that_is_a_change_is_not_repeated(self):
        core = self._linked()
        self.lost(core, lambda m, p: m == "DELETE" and p.startswith("/edges/"))
        out = run(core, [self.REMOVE_LINK])
        assert out["unanswered"] is True and len(self._sent(core, "DELETE", "/edges/")) == 1

    def test_after_an_undo_the_next_change_set_is_sent_once_again(self):
        core = self._linked()
        core.fail_on = lambda m, p: (m, p) == ("POST", "/edges")
        first = ApprovedWrites(CoreGraph(core, sleep=lambda _s: None), writer=PERSON)
        assert first.apply(self.CREATE + [{**self.REMOVE_LINK, "op": "link", "key": "FLOW-new"}])["status"] == "failed"
        core.fail_on = None
        self.lost(core, lambda m, p: m == "DELETE" and p.startswith("/edges/"))
        assert first.again().apply([self.REMOVE_LINK])["unanswered"] is True
        assert len(self._sent(core, "DELETE", "/edges/")) == 1

    def test_an_undo_that_would_write_twice_is_not_repeated(self):
        core = self._linked()                                        # taking an unlink back writes the edge again
        core.fail_on = lambda m, p: (m, p) == ("POST", "/nodes")
        self.lost(core, lambda m, p: (m, p) == ("POST", "/edges"))
        before = len(self._sent(core, "POST", "/edges"))
        out = run(core, [self.REMOVE_LINK] + self.CREATE)
        assert out["reason"] == "rollback_incomplete"
        assert len(self._sent(core, "POST", "/edges")) == before + 1 and len(core.edges) == 1

    def test_a_read_that_fails_wrote_nothing(self):
        core = self.lost(FakeCore(), lambda m, p: p == "/facts/batch", tenacity.RetryError(None), written=False)
        core.add_node("Flow", "FLOW-old")
        out = run(core, self.CREATE)
        assert out == {"status": "failed", "reason": "core_unavailable", "steps_applied": 0}


class TestOneBudgetOfWaits:
    def test_change_sets_of_one_request_share_the_waits(self):
        core, waits = FakeCore(), []
        real = core._graph_request

        def request(method, path, data=None, params=None, once=False):
            if (method, path) == ("POST", "/nodes"):
                exc = CoreError(429)
                exc.retry_after = 10
                raise exc
            return real(method, path, data=data, params=params)

        core._graph_request = request
        first = ApprovedWrites(CoreGraph(core, sleep=waits.append), writer=PERSON)
        for writes in (first, first.again(), first.again().again()):
            assert writes.apply(TestAWriteIsSentOnce.CREATE)["reason"] == "core_429"
        assert sum(waits) == WAIT_SECONDS and first.again().change_id != first.change_id

    def test_a_key_scan_reads_fewer_nodes_at_once_than_the_burst(self):
        core, sizes = FakeCore(), []
        for i in range(250):
            core.add_node("Flow", f"FLOW-{i}")
        real = core._graph_request

        def request(method, path, data=None, params=None, once=False):
            if path == "/facts/batch":
                sizes.append(len(data["node_ids"]))
            return real(method, path, data=data, params=params)

        core._graph_request = request
        assert run(core, [{"op": "create_node", "type": "Flow", "key": "FLOW-249"}])["reason"] == "node_exists"
        assert sizes == [100, 100, 50]


def test_a_busy_brain_has_its_own_text():
    text = write_text_de({"status": "failed", "reason": "core_429", "steps_applied": 0})
    assert text.startswith("Nichts geschrieben.") and "ausgelastet" in text and "nochmals" in text


@needs_db
class TestOneApprovalAtATime:
    """Two workers of the web server share the database, not their memory: each app here has its own connections."""

    Q = str(uuid.uuid4())

    @staticmethod
    def connect():
        import psycopg

        return psycopg.connect(PLATFORM_DB_TEST_DSN, autocommit=True)

    def _post(self, client, thread):
        return client.post(f"/ki-threads/api/threads/{thread}/answer",
                           json={"question_id": self.Q, "confirm": True, "digest": "sha256:d"})

    def _view(self):
        return {"open_question": {"kind": "confirm_write", "question_id": self.Q, "digest": "sha256:d",
                                  "changes": TestAWriteIsSentOnce.CREATE}}

    @pytest.mark.parametrize("moment", ["while the first one writes", "written, the card not yet answered"])
    def test_a_second_approval_in_another_worker_writes_nothing(self, moment):
        one, api_1, core_1, thread = _route_app(self._view(), connect=self.connect)
        two, _api_2, core_2, _ = _route_app(self._view(), connect=self.connect)
        second = []
        owner, name, hit = (core_1, "_graph_request", ("POST", "/nodes")) if moment.startswith("while") else \
            (api_1, "_send", ("POST", "/agents/v1/threads/{id}/answer"))
        real = getattr(owner, name)

        def call(method, path, **kwargs):
            if (method, path) == hit:
                second.append(self._post(two, thread))
            return real(method, path, **kwargs)

        setattr(owner, name, call)
        assert self._post(one, thread).status_code == 200
        assert second[0].status_code == 409 and second[0].get_json()["reason"] == "already_used"
        assert core_2.nodes == {} and core_1.node_by_key("FLOW-new") is not None
        assert self._post(two, thread).status_code == 200                                   # the lock is free again

    def test_the_lock_is_the_threads_own_and_its_connection_is_closed(self):
        opened = []

        def connect():
            opened.append(self.connect())
            return opened[-1]

        with approving(connect, "thread-a") as a, approving(connect, "thread-b") as b, \
                approving(connect, "thread-a") as again:
            assert (a, b, again) == (True, True, False)
        assert len(opened) == 3 and all(conn.closed for conn in opened)

    def test_a_page_save_is_refused_while_another_approval_runs(self):
        client, api, _core, thread = _route_app(self._view(), connect=self.connect)
        with approving(self.connect, thread) as held:
            assert held
            r = client.post(f"/ki-threads/api/threads/{thread}/answer",
                            json={"question_id": self.Q, "save": True, "digest": "sha256:d"})
        assert r.status_code == 409 and r.get_json()["reason"] == "already_used"
