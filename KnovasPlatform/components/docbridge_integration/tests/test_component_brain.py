"""SS-1718: signed components and the Knovas Connector written into the Brain (Service + one DataFlow per hop)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from builder.component_brain import SOURCE, BrainWriteRefused, brain_names, write_components  # noqa: E402

TYPES = {"Service": "t-svc", "DataFlow": "t-flow", "System": "t-sys", "Component": "t-comp"}
ATTRS = {t: ["key", "source", "in_source", "last_seen", "status", "transport", "notes"] for t in TYPES.values()}


class FakeBrain:
    def __init__(self, types=TYPES):
        self.types = dict(types)
        self.nodes = {}       # id -> {name, type}
        self.facts = {}       # id -> list of (label, value)
        self.edges = []
        self.calls = 0
        self.add_node("bexio", "t-sys")
        self.add_node("MOD-KNOVAS-CONNECTOR — Knovas Connector", "t-comp")

    def add_node(self, name, type_id):
        nid = f"n{len(self.nodes) + 1}"
        self.nodes[nid] = {"name": name, "type": type_id}
        self.facts[nid] = []
        return nid

    def graph_node_types(self):
        return [{"id": v, "name": k} for k, v in self.types.items()]

    def graph_schema(self, type_id):
        return [{"id": f"{type_id}:{a}", "name": a} for a in ATTRS.get(type_id, [])]

    def graph_nodes(self, node_type_id=None, q=None):
        return [{"id": i, "name": n["name"], "node_type_id": n["type"]} for i, n in self.nodes.items()
                if n["type"] == node_type_id and (q is None or q in n["name"])]

    def graph_create_node(self, name, node_type_id=None):
        return {"node": {"id": self.add_node(name, node_type_id)}}

    def graph_add_fact(self, node_id, *, attribute_id, value):
        self.calls += 1
        self.facts[node_id].append((attribute_id.split(":", 1)[1], value))
        return {"ok": True}

    def graph_facts_batch(self, ids):
        out = {}
        for nid in ids:
            out[nid] = [{"label": label, "value": value, "valid_from": f"{k:05d}"}
                        for k, (label, value) in enumerate(self.facts.get(nid, []))]
        return 200, {"data": {"facts_by_node": out}}

    def graph_neighbors(self, node_id, depth=1, include_edges=True):
        return {"neighbors": [], "edges": [{"node_lo": a, "node_hi": b, "relation": r}
                                           for a, b, r in self.edges if node_id in (a, b)]}

    def graph_create_edge(self, a, b, relation):
        self.edges.append((a, b, relation))
        return {"ok": True}

    def by_name(self, name):
        return next(i for i, n in self.nodes.items() if n["name"] == name)

    def latest(self, nid):
        out = {}
        for label, value in self.facts[nid]:
            out[label] = value
        return out


SIGNED = [{"name": "bexio-invoice-sync", "state": "live", "errors": 1, "last_seen_at": "2026-12-20T14:00:00+00:00",
           "hops": [{"direction": "in", "peer": "bexio", "requests": 7, "bytes": 900, "last_seen_at": "2026-12-20T14:00:00+00:00"},
                    {"direction": "out", "peer": "knovas", "requests": 7, "bytes": 900, "last_seen_at": None}]},
          {"name": "waiting-one", "state": "pending", "hops": []}]
CONNECTOR = {"run": {"worker_alive": True}, "throughput": {"per_minute": 12},
             "coverage": {"total": 100, "synced": 80, "sources": [{"index": 0, "total": 100, "synced": 80, "waiting": 20}]}}


def test_writes_service_flows_and_health():
    b = FakeBrain()
    done = write_components(b, SIGNED, connector=CONNECTOR, today="2026-12-20")
    assert done["components"] == 2                       # the pending one is left out
    svc = b.by_name("bexio-invoice-sync")
    assert b.latest(svc) == {"key": "SVC-signed-bexio-invoice-sync", "source": SOURCE, "in_source": "true",
                             "last_seen": "2026-12-20"}
    flow_in = b.by_name("bexio → bexio-invoice-sync")
    assert b.latest(flow_in)["status"] == "live" and "7 Aufrufe" in b.latest(flow_in)["notes"]
    assert (flow_in, svc, "flows_to") in b.edges
    assert (flow_in, b.by_name("bexio"), "flows_from") in b.edges      # the peer's System is joined
    assert (b.by_name("bexio-invoice-sync → knovas"), svc, "flows_from") in b.edges
    conn = b.by_name("Knovas Connector")
    assert (conn, b.by_name("MOD-KNOVAS-CONNECTOR — Knovas Connector"), "executes") in b.edges
    assert "80 von 100" in b.latest(b.by_name("Ordner 1 → Knovas Connector"))["notes"]
    assert brain_names(b) == ["Knovas Connector", "bexio-invoice-sync"]


def test_second_write_changes_nothing():
    b = FakeBrain()
    write_components(b, SIGNED, connector=CONNECTOR, today="2026-12-20")
    nodes, edges, facts = len(b.nodes), len(b.edges), b.calls
    done = write_components(b, SIGNED, connector=CONNECTOR, today="2026-12-20")
    assert (len(b.nodes), len(b.edges), b.calls) == (nodes, edges, facts)
    assert done["created"] == done["facts"] == done["edges"] == 0


def test_revoked_retires_its_flows():
    b = FakeBrain()
    write_components(b, SIGNED, today="2026-12-20")
    write_components(b, [{**SIGNED[0], "state": "revoked"}], today="2026-12-20")
    assert b.latest(b.by_name("bexio-invoice-sync"))["in_source"] == "false"
    assert b.latest(b.by_name("bexio → bexio-invoice-sync"))["status"] == "retired"


def test_never_takes_over_someone_elses_node():
    b = FakeBrain()
    other = b.add_node("bexio-invoice-sync", "t-svc")
    b.facts[other].append(("key", "SVC-from-the-self-map"))
    with pytest.raises(BrainWriteRefused):
        write_components(b, SIGNED, today="2026-12-20")


def test_missing_type_is_refused():
    with pytest.raises(BrainWriteRefused):
        write_components(FakeBrain(types={"Service": "t-svc"}), SIGNED, today="2026-12-20")
