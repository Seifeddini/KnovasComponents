"""The «Link» page's sites as the Brain describes them (builder/link_map.py, Siran 17 Dec 2026).

A fake graph holds the shape the KnowledgeBase self-map round 4 writes for site knovas-hq: one Link Service behind
which a sync component and a Jira connector sit, the flows between them and the systems they read, and Link's own
flow to the team Platform. The read must put both components *behind* the Link, never beside it.
"""
import json

import pytest

from builder.link_map import LinkMapUnavailable, read_link_map
from builder_harness import StandInUser, make_app

T = {"Component": "t-comp", "Service": "t-svc", "Environment": "t-env", "DataFlow": "t-flow", "System": "t-sys",
     "DataSet": "t-data"}

NODES = {
    "m-link": ("MOD-KNOVAS-LINK — Knovas Link", "Component"),
    "m-sync": ("MOD-SYNC-COMPONENT — Sync component", "Component"),
    "m-jira": ("MOD-JIRA-CONNECTOR — Jira connector", "Component"),
    "env-hq": ("Standort knovas-hq (server01)", "Environment"),
    "s-link": ("Knovas Link · knovas-hq", "Service"),
    "s-sync": ("Sync-Komponente · knovas-hq", "Service"),
    "s-jira": ("Jira-Connector · knovas-hq", "Service"),
    "s-plat": ("Knovas Platform · team.knovas.ch", "Service"),
    "sys-gh": ("GitHub", "System"),
    "sys-jira": ("Jira Cloud", "System"),
    "f1": ("Knovas Link knovas-hq reports to the team Platform", "DataFlow"),
    "f2": ("The sync component registers with Knovas Link", "DataFlow"),
    "f3": ("The Jira connector registers with Knovas Link", "DataFlow"),
    "f4": ("The sync component reads GitHub", "DataFlow"),
    "f6": ("The Jira connector reads Jira SS", "DataFlow"),
}
EDGES = [
    ("s-link", "m-link", "executes"), ("s-sync", "m-sync", "executes"), ("s-jira", "m-jira", "executes"),
    ("s-link", "env-hq", "deployed_in"), ("s-sync", "env-hq", "deployed_in"), ("s-jira", "env-hq", "deployed_in"),
    ("f1", "s-link", "flows_from"), ("f1", "s-plat", "flows_to"),
    ("f2", "s-sync", "flows_from"), ("f2", "s-link", "flows_to"),
    ("f3", "s-jira", "flows_from"), ("f3", "s-link", "flows_to"),
    ("f4", "sys-gh", "flows_from"), ("f4", "s-sync", "flows_to"),
    ("f6", "sys-jira", "flows_from"), ("f6", "s-jira", "flows_to"),
]
FACTS = {"f1": {"status": "live", "notes": "heartbeat"}, "f2": {"status": "live"}, "f3": {"status": "live"},
         "f4": {"status": "planned", "notes": "no source"}, "f6": {"status": "planned"}}


class FakeGraph:
    def __init__(self, nodes=NODES, edges=EDGES, facts=FACTS, fail=None):
        self.nodes, self.edges, self.facts, self.fail, self.calls = nodes, edges, facts, fail, []

    def graph_node_types(self):
        return [{"id": v, "name": k} for k, v in T.items()]

    def graph_nodes(self, node_type_id=None, q=None):
        self.calls.append(("nodes", q))
        return [{"id": i, "name": n, "node_type_id": T[t]} for i, (n, t) in self.nodes.items()
                if T[t] == node_type_id and (not q or q.lower() in n.lower())]

    def graph_neighbors(self, node_id, depth=1, include_edges=False):
        self.calls.append(("neighbors", node_id, depth))
        if self.fail == "neighbors":
            raise ConnectionError("down")
        hops, frontier = {node_id: 0}, {node_id}
        for d in range(1, depth + 1):
            nxt = set()
            for a, b, _ in self.edges:
                for x, y in ((a, b), (b, a)):
                    if x in frontier and y not in hops:
                        hops[y] = d
                        nxt.add(y)
            frontier = nxt
        rows = [{"id": i, "name": self.nodes[i][0], "node_type_id": T[self.nodes[i][1]], "hop": h}
                for i, h in hops.items() if i != node_id]
        edges = [{"node_lo": min(a, b), "node_hi": max(a, b), "relation": r} for a, b, r in self.edges
                 if a in hops and b in hops]
        return {"neighbors": rows, "edges": edges if include_edges else []}

    def graph_edges(self, node_id=None, relation=None):
        self.calls.append(("edges", relation))
        if self.fail == "neighbors":
            raise ConnectionError("down")
        return [{"node_lo": min(a, b), "node_hi": max(a, b), "relation": r} for a, b, r in self.edges
                if (relation is None or r == relation) and (node_id is None or node_id in (a, b))]

    def graph_schema(self, type_id):
        return [{"id": "a-status", "name": "status"}, {"id": "a-notes", "name": "notes"}]

    def graph_facts_batch(self, ids):
        if self.fail == "facts":
            return 503, None
        return 200, {"data": {"facts_by_node": {
            i: [{"attribute_id": f"a-{k}", "value": v, "valid_from": "2026-12-17"} for k, v in self.facts.get(i, {}).items()]
            for i in ids}}}


class TestTheSite:
    def test_both_components_sit_behind_the_one_link(self):
        sites = read_link_map(FakeGraph())["sites"]
        assert [s["site"] for s in sites] == ["knovas-hq"]
        site = sites[0]
        assert site["name"] == "Standort knovas-hq (server01)"
        assert site["link"]["name"] == "Knovas Link · knovas-hq"
        assert [(b["name"], b["module"], b["kind"]) for b in site["behind"]] == [
            ("Jira-Connector · knovas-hq", "MOD-JIRA-CONNECTOR", "jira"),
            ("Sync-Komponente · knovas-hq", "MOD-SYNC-COMPONENT", "sync_component")]

    def test_what_each_component_reads_and_sends_comes_with_its_status(self):
        behind = {b["kind"]: b for b in read_link_map(FakeGraph())["sites"][0]["behind"]}
        assert [(f["peer"], f["status"], f["notes"]) for f in behind["sync_component"]["reads"]] == [
            ("GitHub", "planned", "no source")]
        assert [(f["peer"], f["status"]) for f in behind["jira"]["reads"]] == [("Jira Cloud", "planned")]
        assert [(f["peer"], f["status"]) for f in behind["jira"]["to_link"]] == [("Knovas Link · knovas-hq", "live")]

    def test_each_flow_names_its_systems_one_by_one(self):
        # The page draws each system once, as a node of its own: it needs the names apart, not the joined text.
        nodes = {**NODES, "sys-ks": ("Kanzleisoftware, Version 7", "System"), "f7": ("Akten", "DataFlow"),
                 "f8": ("Fristen", "DataFlow")}
        edges = EDGES + [("f7", "sys-ks", "flows_from"), ("f7", "s-sync", "flows_to"),
                         ("f8", "sys-ks", "flows_from"), ("f8", "sys-gh", "flows_from"), ("f8", "s-sync", "flows_to")]
        sync = {b["kind"]: b for b in read_link_map(FakeGraph(nodes, edges))["sites"][0]["behind"]}["sync_component"]
        assert {f["name"]: f["peers"] for f in sync["reads"]} == {
            "The sync component reads GitHub": ["GitHub"], "Akten": ["Kanzleisoftware, Version 7"],
            "Fristen": ["GitHub", "Kanzleisoftware, Version 7"]}
        assert sync["to_link"][0]["peers"] == ["Knovas Link · knovas-hq"]

    def test_what_the_link_sends_on(self):
        sends = read_link_map(FakeGraph())["sites"][0]["sends"]
        assert [(f["peer"], f["status"], f["notes"]) for f in sends] == [
            ("Knovas Platform · team.knovas.ch", "live", "heartbeat")]

    def test_an_unknown_status_is_said_as_such(self):
        graph = FakeGraph(facts={**FACTS, "f1": {"status": "maybe"}})
        assert read_link_map(graph)["sites"][0]["sends"][0]["status"] == "unknown"


class TestNothingToDraw:
    def test_no_link_module_in_the_brain_is_no_site(self):
        nodes = {k: v for k, v in NODES.items() if k != "m-link"}
        assert read_link_map(FakeGraph(nodes=nodes, edges=[e for e in EDGES if "m-link" not in e])) == {"sites": []}

    def test_a_module_whose_key_only_contains_the_link_key_is_not_it(self):
        nodes = {**{k: v for k, v in NODES.items() if k != "m-link"},
                 "m-x": ("MOD-KNOVAS-LINK-TOOLS — Tools", "Component")}
        assert read_link_map(FakeGraph(nodes=nodes, edges=[e for e in EDGES if "m-link" not in e])) == {"sites": []}

    @pytest.mark.parametrize("fail", ["neighbors", "facts"])
    def test_a_brain_that_does_not_answer_is_one_error(self, fail):
        with pytest.raises(LinkMapUnavailable):
            read_link_map(FakeGraph(fail=fail))


class _Backend:
    def __init__(self, client):
        self.client = client


class TestTheRoute:
    def _get(self, access):
        app = make_app(StandInUser({"admin"}), access=access)
        response = app.test_client().get("/builder/api/link-map")
        return response.status_code, json.loads(response.get_data(as_text=True))

    def test_it_answers_the_sites(self):
        status, body = self._get(_Backend(FakeGraph()))
        assert status == 200 and body["brain"] is True
        assert [b["kind"] for b in body["sites"][0]["behind"]] == ["jira", "sync_component"]

    def test_without_a_brain_it_says_so(self):
        status, body = self._get(None)
        assert status == 200 and body == {"brain": False, "sites": []}

    def test_a_brain_that_does_not_answer_is_a_plain_line(self):
        status, body = self._get(_Backend(FakeGraph(fail="neighbors")))
        assert status == 200 and body["sites"] == [] and "nicht aus dem Brain" in body["error"]

    def test_a_person_without_a_builder_role_is_refused(self):
        app = make_app(StandInUser({"member"}), access=_Backend(FakeGraph()))
        assert app.test_client().get("/builder/api/link-map").status_code == 403

    def test_a_second_open_does_not_ask_the_brain_again_unless_read_anew(self):
        graph = _Backend(FakeGraph())
        app = make_app(StandInUser({"admin"}), access=graph)
        c = app.test_client()
        first = c.get("/builder/api/link-map").get_data(as_text=True)
        asked = len(graph.client.calls)
        assert c.get("/builder/api/link-map").get_data(as_text=True) == first
        assert len(graph.client.calls) == asked
        c.get("/builder/api/link-map?neu=1")
        assert len(graph.client.calls) == 2 * asked

    def test_a_failed_read_is_not_kept(self):
        down = FakeGraph(fail="neighbors")
        app = make_app(StandInUser({"admin"}), access=_Backend(down))
        c = app.test_client()
        assert "error" in json.loads(c.get("/builder/api/link-map").get_data(as_text=True))
        down.fail = None
        assert "error" not in json.loads(c.get("/builder/api/link-map").get_data(as_text=True))


def test_the_map_never_walks_and_asks_a_fixed_number_of_times():
    graph = FakeGraph()
    read_link_map(graph)
    assert not [c for c in graph.calls if c[0] == "neighbors"]
    assert len(graph.calls) <= 4 + 5 + 4
