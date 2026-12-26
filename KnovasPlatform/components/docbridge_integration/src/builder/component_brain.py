"""The components that move data into and out of Knovas, written into the Brain (SS-1718, Siran 20 Dec 2026).

Brain first (Siran, 17 Dec 2026): what the Platform knows about its components becomes Brain nodes the Link page and
«Alle Komponenten» read, with the self-map's types and relations only (no new type, relation or attribute):

- each signed component (BB-01) is a ``Service`` (key ``SVC-signed-<name>``); the Knovas Connector is the ``Service``
  ``SVC-knovas-connector`` that ``executes`` the Component ``MOD-KNOVAS-CONNECTOR`` when the Brain has it;
- each source or target a component named is one ``DataFlow`` hop (key ``FLOW-signed-<name>-<in|out>-<peer>``):
  ``flows_to`` the component for a source, ``flows_from`` it for a target; a ``Service`` or ``System`` of the peer's
  name is joined on the other side;
- the connector has one hop per source folder (``Ordner <n>``, never the path) and one hop on to Knovas;
- health: the Service carries ``in_source`` (false once revoked) and ``last_seen``; each hop carries ``status``
  (live, planned, retired), ``last_seen`` and ``notes`` with its counts.

DEC-0092: source-owned. The Platform's registry and call ledger are the system of record; every node says
``source`` ``platform:components``, and a later write follows them. A fact is written only when its value changed.
Names are short keys (``builder.signed.KEY``) or fixed words, never a document name or a person.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

from builder.link_map import _facts, _id, _type_ids

SOURCE = "platform:components"
CONNECTOR_KEY = "SVC-knovas-connector"
CONNECTOR_MODULE = "MOD-KNOVAS-CONNECTOR"


class BrainWriteRefused(Exception):
    """The Brain lacks a type or refused a write; the message is a code, never content."""


def _schema(client: Any, type_id: str) -> Dict[str, str]:
    return {str(a["name"]): str(a.get("id") or a.get("attribute_id") or "")
            for a in client.graph_schema(type_id) or [] if isinstance(a, dict) and a.get("name")}


def _created_id(answer: Any) -> str:
    body = answer or {}
    inner = body.get("node") or (body.get("data") or {}).get("node") or body
    return str(inner.get("id") or inner.get("node_id") or "")


def _day(moment: Any) -> Optional[str]:
    text = str(moment or "")
    return text[:10] if len(text) >= 10 and text[4] == "-" else None


class _Writer:
    def __init__(self, client: Any):
        self.client = client
        types = _type_ids(client)
        for needed in ("Service", "DataFlow"):
            if not types.get(needed):
                raise BrainWriteRefused(f"type_missing:{needed}")
        self.types = types
        self.attrs = {t: _schema(client, types[t]) for t in ("Service", "DataFlow")}
        if not all(self.attrs[t].get("key") for t in self.attrs):
            raise BrainWriteRefused("key_attribute_missing")
        self.nodes: Dict[str, Dict[str, str]] = {}   # type -> lowered name -> id
        for t in ("Service", "DataFlow", "System"):
            self.nodes[t] = {}
            if types.get(t):
                for n in self.client.graph_nodes(node_type_id=types[t]) or []:
                    if isinstance(n, dict) and n.get("name") and _id(n):
                        self.nodes[t].setdefault(str(n["name"]).lower(), _id(n))
        self.edges: Dict[str, set] = {}
        self.done = {"created": 0, "facts": 0, "edges": 0, "kept": 0}

    def _facts_of(self, typ: str, node_id: str) -> Dict[str, str]:
        return _facts(self.client, [node_id], self.types[typ]).get(node_id.lower(), {})

    def node(self, typ: str, name: str, key: str, facts: Mapping[str, Any]) -> str:
        """The node of ``key`` (found by its name, its key checked), created when missing; changed facts written."""
        node_id = self.nodes[typ].get(name.lower())
        current = self._facts_of(typ, node_id) if node_id else {}
        if node_id and current.get("key") not in (None, key):
            raise BrainWriteRefused("name_taken")   # a node of this name that is someone else's: never overwrite it
        if not node_id:
            node_id = _created_id(self.client.graph_create_node(name, node_type_id=self.types[typ]))
            if not node_id:
                raise BrainWriteRefused("node_refused")
            self.nodes[typ][name.lower()] = node_id
            self.done["created"] += 1
        wanted = {"key": key, "source": SOURCE, **{k: v for k, v in facts.items() if v is not None}}
        for label, value in wanted.items():
            attribute = self.attrs[typ].get(label)
            if not attribute or current.get(label) == str(value):
                continue
            if self.client.graph_add_fact(node_id, attribute_id=attribute, value=str(value)) is None:
                raise BrainWriteRefused("fact_refused")
            self.done["facts"] += 1
        return node_id

    def edge(self, flow_id: str, other_id: str, relation: str) -> None:
        if flow_id not in self.edges:
            answer = self.client.graph_neighbors(flow_id, depth=1, include_edges=True) or {}
            self.edges[flow_id] = {(str(e.get("node_lo", "")).lower(), str(e.get("node_hi", "")).lower(),
                                    e.get("relation")) for e in answer.get("edges") or [] if isinstance(e, dict)}
        here = (flow_id.lower(), other_id.lower(), relation)
        if here in self.edges[flow_id]:
            self.done["kept"] += 1
            return
        if self.client.graph_create_edge(flow_id, other_id, relation) is None:
            raise BrainWriteRefused("edge_refused")
        self.edges[flow_id].add(here)
        self.done["edges"] += 1

    def peer(self, name: str) -> Optional[str]:
        return self.nodes["Service"].get(name.lower()) or self.nodes["System"].get(name.lower())

    def module(self, key: str) -> Optional[str]:
        if not self.types.get("Component"):
            return None
        for n in self.client.graph_nodes(node_type_id=self.types["Component"], q=key) or []:
            if isinstance(n, dict) and str(n.get("name") or "").split(" — ", 1)[0].strip() == key:
                return _id(n)
        return None


def _signed(w: _Writer, c: Mapping[str, Any]) -> None:
    name = str(c["name"])
    revoked = c.get("state") == "revoked"
    sid = w.node("Service", name, f"SVC-signed-{name}",
                 {"in_source": "false" if revoked else "true", "last_seen": _day(c.get("last_seen_at"))})
    for hop in c.get("hops") or ():
        peer, direction = str(hop.get("peer") or ""), hop.get("direction")
        if not peer or direction not in ("in", "out"):
            continue
        label = f"{peer} → {name}" if direction == "in" else f"{name} → {peer}"
        fid = w.node("DataFlow", label, f"FLOW-signed-{name}-{direction}-{peer}", {
            "status": "retired" if revoked else "live", "transport": "https, signiert",
            "last_seen": _day(hop.get("last_seen_at")),
            "notes": f"{int(hop.get('requests') or 0)} Aufrufe, {int(hop.get('bytes') or 0)} Bytes "
                     f"(Komponente gesamt: {int(c.get('errors') or 0)} Fehler)."})
        w.edge(fid, sid, "flows_to" if direction == "in" else "flows_from")
        other = w.peer(peer)
        if other and other != sid:
            w.edge(fid, other, "flows_from" if direction == "in" else "flows_to")


def _connector(w: _Writer, summary: Mapping[str, Any], today: str) -> None:
    name = "Knovas Connector"
    alive = bool((summary.get("run") or {}).get("worker_alive"))
    sid = w.node("Service", name, CONNECTOR_KEY, {"in_source": "true", "last_seen": today if alive else None})
    module = w.module(CONNECTOR_MODULE)
    if module:
        w.edge(sid, module, "executes")
    cov = summary.get("coverage") or {}
    for s in cov.get("sources") or []:
        n = int(s.get("index", 0)) + 1
        fid = w.node("DataFlow", f"Ordner {n} → {name}", f"FLOW-knovas-connector-in-{n}", {
            "status": "live", "transport": "Dateifreigabe", "last_seen": today,
            "notes": f"{s.get('synced', 0)} von {s.get('total', 0)} Dateien indexiert, {s.get('waiting', 0)} warten."})
        w.edge(fid, sid, "flows_to")
    tempo = summary.get("throughput") or {}
    fid = w.node("DataFlow", f"{name} → Knovas", "FLOW-knovas-connector-out", {
        "status": "live" if alive else "planned", "transport": "https, mTLS", "last_seen": today if alive else None,
        "notes": f"{cov.get('synced', 0)} von {cov.get('total', 0)} Dateien indexiert, "
                 f"{tempo.get('per_minute', 0)} Dateien pro Minute."})
    w.edge(fid, sid, "flows_from")


def write_components(client: Any, signed_rows: Iterable[Mapping[str, Any]], *, connector: Optional[Mapping] = None,
                     today: str) -> Dict[str, int]:
    """Write every signed component (pending ones excepted: they have not said what they are yet) and, when given,
    the connector's summary. Returns counts; raises BrainWriteRefused (a code) when the Brain refused."""
    w = _Writer(client)
    written = 0
    for c in signed_rows:
        if c.get("state") == "pending":
            continue
        _signed(w, c)
        written += 1
    if connector is not None:
        _connector(w, connector, today)
        written += 1
    return {"components": written, **w.done}


def brain_names(client: Any) -> List[str]:
    """The names of the Services this module wrote (``source`` ``platform:components``) — for «Im Brain»."""
    types = _type_ids(client)
    if not types.get("Service"):
        return []
    rows = [n for n in client.graph_nodes(node_type_id=types["Service"]) or [] if isinstance(n, dict) and _id(n)]
    facts = _facts(client, [_id(n) for n in rows], types["Service"]) if rows else {}
    return sorted(str(n.get("name") or "") for n in rows if facts.get(_id(n).lower(), {}).get("source") == SOURCE)
