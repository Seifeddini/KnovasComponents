"""BB-01: the Brain view never reads the whole Brain (Siran, 16 Dec 2026).

The star view starts from the ontology: the types and how they connect, read from ``GET /secured/graph/map``
with counts. A type's nodes are listed when it is opened (``GET /secured/graph/nodes?node_type_id=``), and a
node's neighbours when it is clicked (``GET /secured/graph/nodes/<id>/neighbors``). The whole-graph export is
asked only where the map is not offered.
"""
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ontology_graph import ENTITIES_PER_TYPE, GraphOntologySource  # noqa: E402

MAP = {
    "status": "success", "view": "summary", "counts": True,
    "domains": [{"id": "t-party", "name": "Partei", "types": 2}],
    "types": [
        {"id": "t-mandant", "name": "Mandant", "parent": "Partei", "count": 1200},
        {"id": "t-dossier", "name": "Dossier", "parent": None, "count": ">1000"},
        {"id": "t-leer", "name": "Leer", "parent": None, "count": 0},
    ],
    "relations": [
        {"name": "hat_Dossier", "from_types": ["Mandant"], "to_types": ["Dossier"], "count": 40},
        {"name": "verweist", "from_types": "Dossier, Mandant", "to_types": "Dossier", "count": 3},
        {"name": "fremd", "from_types": ["Unbekannt"], "to_types": ["Dossier"], "count": 1},
    ],
}


class MapClient:
    """A client with the map: every read the light path makes is recorded; the export is refused."""

    def __init__(self, map_answer=MAP, nodes=None, neighbors=None):
        self.map_answer = map_answer
        self.nodes = nodes if nodes is not None else [
            {"id": "n-1", "name": "Müller Bau AG", "node_type_id": "t-mandant"},
            {"id": "n-2", "name": "Dossier 2024-001", "node_type_id": "t-dossier"},
        ]
        self.neighbors = neighbors if neighbors is not None else {
            "neighbors": [{"id": "n-2", "name": "Dossier 2024-001", "node_type_id": "t-dossier"}],
            "edges": [{"node_lo": "n-1", "node_hi": "n-2", "relation": "hat_Dossier"}],
        }
        self.calls = []

    def graph_map(self, counts=False):
        self.calls.append(("map", counts))
        return self.map_answer

    def graph_nodes(self, node_type_id=None, q=None):
        self.calls.append(("nodes", node_type_id))
        return [n for n in self.nodes if not node_type_id or n["node_type_id"] == node_type_id]

    def graph_node(self, node_id):
        self.calls.append(("node", node_id))
        for node in self.nodes:
            if node["id"] == node_id:
                return {"status": "success", "node": node}
        return None

    def graph_neighbors(self, node_id, depth=1, include_edges=False):
        self.calls.append(("neighbors", node_id, depth, include_edges))
        return self.neighbors

    def graph_export(self):
        raise AssertionError("the whole Brain is never read while the map answers")

    graph_edges = graph_node_types = graph_export


def _source(client):
    return GraphOntologySource(client, ttl_seconds=0, marker_path="/tmp/bb01-light-marker")


def test_the_summary_is_the_map_with_counts():
    client = MapClient()
    summary = _source(client).summary()
    assert client.calls == [("map", True)]
    assert summary["types"] == [
        {"id": "t-mandant", "label": "Mandant", "count": 1200},
        {"id": "t-dossier", "label": "Dossier", "count": 1001, "count_text": ">1000"},
        {"id": "t-leer", "label": "Leer", "count": 0},
    ]


def test_relations_between_types_come_from_the_ontology_by_name():
    relations = _source(MapClient()).summary()["relations"]
    assert {(r["src"], r["predicate"], r["dst"]) for r in relations} == {
        ("t-mandant", "hat_Dossier", "t-dossier"),
        ("t-dossier", "verweist", "t-dossier"),
        ("t-mandant", "verweist", "t-dossier"),
    }                                                    # "fremd" names a type nobody may see: left out
    assert next(r for r in relations if r["predicate"] == "hat_Dossier")["count"] == 40


def test_a_type_lists_only_its_own_nodes():
    client = MapClient()
    answer = _source(client).entities_for_type("t-dossier")
    assert client.calls == [("nodes", "t-dossier")]
    assert [e["id"] for e in answer["entities"]] == ["n-2"]
    assert answer["total"] == 1


def test_a_large_type_is_cut_and_says_so():
    many = [{"id": f"n-{i}", "name": f"Dossier {i:05d}", "node_type_id": "t-dossier"}
            for i in range(ENTITIES_PER_TYPE + 25)]
    answer = _source(MapClient(nodes=many)).entities_for_type("t-dossier")
    assert len(answer["entities"]) == ENTITIES_PER_TYPE
    assert answer["total"] == ENTITIES_PER_TYPE + 25
    assert answer["cut"] is True


def test_a_node_grows_by_its_neighbours():
    client = MapClient()
    detail = _source(client).entity_detail("n-1")
    assert ("neighbors", "n-1", 1, True) in client.calls
    assert detail["entity"]["label"] == "Müller Bau AG"
    assert detail["relations"] == [{
        "predicate": "hat_Dossier", "direction": "out",
        "target": {"id": "n-2", "label": "Dossier 2024-001", "type": "t-dossier"},
    }]


def test_an_incoming_edge_reads_as_in():
    client = MapClient(neighbors={
        "neighbors": [{"id": "n-1", "name": "Müller Bau AG", "node_type_id": "t-mandant"}],
        "edges": [{"node_lo": "n-1", "node_hi": "n-2", "relation": "hat_Dossier"}],
    })
    relations = _source(client).entity_detail("n-2")["relations"]
    assert relations == [{"predicate": "hat_Dossier", "direction": "in",
                          "target": {"id": "n-1", "label": "Müller Bau AG", "type": "t-mandant"}}]


class NoMapClient(MapClient):
    """The map is switched off for the tenant: the Core answers 404, which the client reads as None."""

    def __init__(self):
        super().__init__(map_answer=None)

    def graph_export(self):
        self.calls.append(("export",))
        return {"node_types": [{"id": "t-mandant", "name": "Mandant"}],
                "nodes": [{"id": "n-1", "name": "Müller Bau AG", "node_type_id": "t-mandant"}],
                "edges": []}

    def graph_edges(self):
        return []


def test_without_the_map_the_summary_reads_the_export_as_before():
    client = NoMapClient()
    summary = _source(client).summary()
    assert ("export",) in client.calls
    assert summary["types"] == [{"id": "t-mandant", "label": "Mandant", "count": 1}]


class FailingMapClient(NoMapClient):
    def graph_map(self, counts=False):
        from knovas_client import GraphError

        raise GraphError(503, "busy")


def test_a_failing_map_falls_back_to_the_export():
    client = FailingMapClient()
    assert _source(client).summary()["types"] == [{"id": "t-mandant", "label": "Mandant", "count": 1}]
    assert ("export",) in client.calls
