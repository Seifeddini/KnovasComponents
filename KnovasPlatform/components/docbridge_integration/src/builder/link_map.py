"""Knovas Link as the Brain describes it: the sites, the Link at each, the components behind it and their data flows.

Siran (17 Dec 2026): anything new in the architecture is first written correctly into the Brain; the Link page then
draws it from there instead of drawing every registered component as an input of its own. No new type or relation
(KnowledgeBase self-map round 4, SS-1672):

- a **site** is the ``Environment`` a ``Service`` that ``executes`` the Component ``MOD-KNOVAS-LINK`` is
  ``deployed_in``; that Service is the site's Link;
- a component **behind** the Link is a ``Service`` a ``DataFlow`` ``flows_from`` while it ``flows_to`` the Link;
- what a component **reads** are the DataFlows that ``flows_to`` it from something that is no Service;
- what the Link **sends on** are the DataFlows that ``flows_from`` it.

Reads, as the principal the client signs for: the Component by its key (``graph_nodes``), its neighbours, two hops
around each Link Service and each component behind it (``graph_neighbors`` with edges), and the facts of every
DataFlow found (``graph_facts_batch``, ``status`` and ``notes``). About ``3 + 2 × components`` requests.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

LINK_MODULE = "MOD-KNOVAS-LINK"

#: The Builder's kind for the module a Service executes, so the page can put a component's live state (from the
#: Platform's registry) beside what the Brain says about it.
KIND_OF_MODULE = {"MOD-KNOVAS-LINK": "knovas_link", "MOD-SYNC-COMPONENT": "sync_component",
                  "MOD-JIRA-CONNECTOR": "jira", "MOD-KNOVAS-CONNECTOR": "knovas_connector"}

STATUSES = ("live", "planned", "retired")


class LinkMapUnavailable(Exception):
    """The Brain could not be read; the message is a type name, never content."""


def _id(row: Any) -> str:
    return str(row.get("id") or row.get("node_id") or "") if isinstance(row, dict) else ""


def _key(name: str) -> str:
    """``MOD-X — Name`` (how the Software Map names a module) -> ``MOD-X``; any other name as it is."""
    return name.split(" — ", 1)[0].strip()


def _type_ids(client: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for t in client.graph_node_types() or []:
        if isinstance(t, dict) and t.get("name"):
            out[str(t["name"])] = str(t.get("id") or t.get("node_type_id") or "")
    return out


class _Hood:
    """The nodes and edges around a node, as ``graph_neighbors`` gives them; edges as (a, b, relation), ids lowered."""

    def __init__(self) -> None:
        self.nodes: Dict[str, Dict[str, str]] = {}
        self.edges: Set[Tuple[str, str, str]] = set()

    def add(self, client: Any, node_id: str, depth: int, types: Dict[str, str]) -> None:
        answer = client.graph_neighbors(node_id, depth=depth, include_edges=True) or {}
        names = {v.lower(): k for k, v in types.items() if v}
        for row in answer.get("neighbors") or []:
            nid = _id(row).lower()
            if nid:
                self.nodes[nid] = {"id": _id(row), "name": str(row.get("name") or ""),
                                   "type": names.get(str(row.get("node_type_id") or "").lower(), "")}
        for e in answer.get("edges") or []:
            if not isinstance(e, dict):
                continue
            a, b, rel = e.get("node_lo"), e.get("node_hi"), e.get("relation")
            if isinstance(a, str) and isinstance(b, str) and isinstance(rel, str):
                self.edges.add((a.lower(), b.lower(), rel))
                self.edges.add((b.lower(), a.lower(), rel))

    def linked(self, nid: str, relation: str, typ: Optional[str] = None) -> List[str]:
        """The ids joined to ``nid`` over ``relation`` (either way round), of ``typ`` when given."""
        nid = nid.lower()
        found = sorted({b for a, b, r in self.edges if a == nid and r == relation})
        return [b for b in found if typ is None or self.nodes.get(b, {}).get("type") == typ]


def _attribute_names(client: Any, type_id: str) -> Dict[str, str]:
    try:
        return {str(a.get("id") or a.get("attribute_id") or ""): str(a["name"])
                for a in client.graph_schema(type_id) or [] if isinstance(a, dict) and a.get("name")}
    except Exception:  # noqa: BLE001 - without names only labelled facts count
        return {}


def _facts(client: Any, ids: List[str], type_id: str) -> Dict[str, Dict[str, str]]:
    if not ids:
        return {}
    names = _attribute_names(client, type_id)
    out: Dict[str, Dict[str, str]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        status, payload = client.graph_facts_batch(chunk)
        if status >= 400 or not isinstance(payload, dict):
            raise LinkMapUnavailable(f"facts {status}")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        by_node = data.get("facts_by_node") if isinstance(data.get("facts_by_node"), dict) else {}
        for nid in chunk:
            rows = [f for f in by_node.get(nid) or [] if isinstance(f, dict) and not f.get("valid_to")
                    and f.get("curation_status") != "rejected"]
            rows.sort(key=lambda f: str(f.get("valid_from") or f.get("created_at") or ""), reverse=True)
            mine: Dict[str, str] = {}
            for f in rows:
                label = str(f.get("label") or names.get(str(f.get("attribute_id") or "")) or "")
                if label and label not in mine and f.get("value") is not None:
                    mine[label] = str(f["value"])
            out[nid.lower()] = mine
    return out


def _site_name(link_name: str, env_name: str) -> str:
    """«Knovas Link · knovas-hq» -> ``knovas-hq``; the Environment's name when the Link's has no ``·``."""
    return link_name.rsplit(" · ", 1)[1].strip() if " · " in link_name else env_name


def read_link_map(client: Any) -> Dict[str, Any]:
    """``{"sites": [...]}`` as the module docstring describes; raises LinkMapUnavailable when the Brain did not answer."""
    try:
        return _read(client)
    except LinkMapUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - one plain line on the page, no content
        raise LinkMapUnavailable(type(exc).__name__) from None


def _read(client: Any) -> Dict[str, Any]:
    types = _type_ids(client)
    if not types.get("Component") or not types.get("Service"):
        return {"sites": []}
    module = next((n for n in client.graph_nodes(node_type_id=types["Component"], q=LINK_MODULE) or []
                   if isinstance(n, dict) and _key(str(n.get("name") or "")) == LINK_MODULE), None)
    if module is None:
        return {"sites": []}
    around = _Hood()
    around.add(client, _id(module), 1, types)
    hood = _Hood()
    links = around.linked(_id(module), "executes", "Service")
    for lid in links:
        hood.nodes[lid] = around.nodes[lid]
        hood.add(client, around.nodes[lid]["id"], 2, types)
    behind: Dict[str, List[str]] = {}
    for lid in links:
        for flow in hood.linked(lid, "flows_to", "DataFlow"):
            for src in hood.linked(flow, "flows_from", "Service"):
                if src != lid and src not in behind.get(lid, []):
                    behind.setdefault(lid, []).append(src)
    for comps in behind.values():
        for cid in comps:
            hood.add(client, hood.nodes[cid]["id"], 2, types)
    flow_ids = sorted({b for a, b, r in hood.edges if r in ("flows_from", "flows_to")
                       and hood.nodes.get(b, {}).get("type") == "DataFlow"})
    facts = _facts(client, [hood.nodes[f]["id"] for f in flow_ids], types.get("DataFlow", ""))

    def flow(fid: str, peer_rel: str) -> Dict[str, Any]:
        f = facts.get(fid, {})
        peers = [hood.nodes[p]["name"] for p in hood.linked(fid, peer_rel) if p in hood.nodes]
        status = f.get("status", "")
        return {"id": hood.nodes[fid]["id"], "name": hood.nodes[fid]["name"],
                "status": status if status in STATUSES else "unknown", "peer": ", ".join(peers),
                "notes": f.get("notes", "")}

    def module_of(sid: str) -> str:
        mods = [_key(hood.nodes[m]["name"]) for m in hood.linked(sid, "executes", "Component")]
        return mods[0] if mods else ""

    sites = []
    for lid in links:
        link = hood.nodes[lid]
        envs = hood.linked(lid, "deployed_in", "Environment")
        env = hood.nodes[envs[0]] if envs else {"id": "", "name": ""}
        comps = []
        for cid in behind.get(lid, []):
            c = hood.nodes[cid]
            to_link = [f for f in hood.linked(cid, "flows_from", "DataFlow") if lid in hood.linked(f, "flows_to")]
            reads = [f for f in hood.linked(cid, "flows_to", "DataFlow")
                     if not hood.linked(f, "flows_from", "Service")]
            mod = module_of(cid)
            comps.append({"id": c["id"], "name": c["name"], "module": mod, "kind": KIND_OF_MODULE.get(mod, ""),
                          "reads": [flow(f, "flows_from") for f in reads],
                          "to_link": [flow(f, "flows_to") for f in to_link]})
        comps.sort(key=lambda c: c["name"].lower())
        out_flows = [flow(f, "flows_to") for f in hood.linked(lid, "flows_from", "DataFlow")]
        sites.append({"id": env["id"], "name": env["name"], "site": _site_name(link["name"], env["name"]),
                      "link": {"id": link["id"], "name": link["name"], "module": LINK_MODULE, "kind": "knovas_link"},
                      "behind": comps, "sends": out_flows})
    sites.sort(key=lambda s: s["site"].lower())
    return {"sites": sites}
