"""The company's processes as the signed-in person reads them from the Brain (BET-2026-12-ai-center, AIC-E11:
the mini Peter's «Abläufe» in the chat shell).

Nothing about a process is kept in the Platform. Which processes there are, who answers for each, when it starts
and what every step is come from the Brain's ``Process`` and ``ProcessStep`` nodes and the ``has_step`` links
between them, read with the principal in force: a process the person may not see is not in their list, a step they
may not see is not in its process. Nothing is remembered between two requests, so one person's list never answers
another's.

The number of requests does not grow with the number of processes: the node types, the nodes of both types, the
``has_step`` links, and per type its schema (a fact written by attribute id comes back without a label) and its
facts in batches of 500 nodes.

Two shapes of steps are in use and both are read:

* the process door's and the mapping ``ablaeufe`` (``performer``, ``effect``, one sentence in the description);
* a firm's instructions held by a mapping («Weisungen»): the node name is "<process>: <step>", the description ends
  with "(Schritt n von m)", and no step names a performer, which means a person does it.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from agents_view.people import _facts, _id

PROCESS_TYPE = "Process"
STEP_TYPE = "ProcessStep"
HAS_STEP = "has_step"
PERFORMERS = ("person", "agent", "agent_confirmed")
EFFECTS = ("internal", "external", "irreversible")
_STEP_OF = re.compile(r"\s*\(Schritt \d+ von \d+\)\s*$")
_LAST = 10 ** 6


def _types(client: Any) -> Dict[str, str]:
    return {str(t.get("name") or ""): str(t.get("id") or t.get("node_type_id") or "")
            for t in client.graph_node_types() or [] if isinstance(t, dict)}


def _nodes(client: Any, type_id: Optional[str]) -> List[Dict[str, Any]]:
    if not type_id:
        return []
    return [n for n in client.graph_nodes(node_type_id=type_id) or [] if isinstance(n, dict) and _id(n)]


def _links(client: Any, processes: set, steps: set) -> Dict[str, List[str]]:
    """process id -> its step ids, from the ``has_step`` links whose two ends the person sees (an edge keeps no
    direction, so the ends are told apart by their kind)."""
    out: Dict[str, List[str]] = {}
    for edge in client.graph_edges(relation=HAS_STEP) or []:
        if not isinstance(edge, dict) or edge.get("relation", HAS_STEP) != HAS_STEP:
            continue
        lo, hi = str(edge.get("node_lo") or "").lower(), str(edge.get("node_hi") or "").lower()
        for process, step in ((lo, hi), (hi, lo)):
            if process in processes and step in steps and step not in out.setdefault(process, []):
                out[process].append(step)
    return out


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _order(value: Any) -> int:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else _LAST


def _step(node: Dict[str, Any], facts: Dict[str, str], process_name: str, process_owner: str) -> Dict[str, Any]:
    name = _clean(node.get("name"))
    prefix = process_name + ": "
    title = name[len(prefix):] if process_name and name.startswith(prefix) else name
    text = _STEP_OF.sub("", _clean(node.get("description")))
    if text and title and title == facts.get("step_id"):       # the door names a step by its id: say the sentence
        title, text = text, ""
    performer = facts.get("performer", "")
    effect = facts.get("effect", "")
    return {"id": _id(node), "title": title or "Ohne Namen", "text": "" if text == title else text,
            "order": _order(facts.get("order")),
            "owner": _clean(facts.get("owner_role")) or process_owner,
            "performer": performer if performer in PERFORMERS else "person",
            "effect": effect if effect in EFFECTS else "",
            "resting": facts.get("resting") == "yes",
            "produces": _clean(facts.get("produces"))}


def read_processes(client: Any) -> List[Dict[str, Any]]:
    """Every process the principal in force may see, each with its steps in order: the ones Knovas carries out
    (``runnable``) first, then by name. ``[]`` when the Brain has no ``Process`` type or the person sees none.
    A read that fails raises (the caller answers with one plain sentence)."""
    types = _types(client)
    processes = _nodes(client, types.get(PROCESS_TYPE))
    if not processes:
        return []
    steps = _nodes(client, types.get(STEP_TYPE))
    process_facts = _facts(client, [_id(n) for n in processes], types.get(PROCESS_TYPE))
    step_facts = _facts(client, [_id(n) for n in steps], types.get(STEP_TYPE)) if steps else {}
    step_by_id = {_id(n).lower(): n for n in steps}
    links = _links(client, {_id(n).lower() for n in processes}, set(step_by_id)) if steps else {}
    out = []
    for node in processes:
        facts = process_facts.get(_id(node), {})
        name = _clean(node.get("name")) or facts.get("key") or "Ohne Namen"
        owner = _clean(facts.get("owner_role"))
        mine = [_step(step_by_id[s], step_facts.get(_id(step_by_id[s]), {}), name, owner)
                for s in links.get(_id(node).lower(), [])]
        mine.sort(key=lambda s: (s["order"], s["title"].lower()))
        for position, step in enumerate(mine, start=1):
            step["order"] = position
        out.append({"id": _id(node), "key": facts.get("key", ""), "name": name,
                    "description": _clean(node.get("description")), "owner": owner,
                    "runnable": facts.get("runnable") == "yes",
                    "starts": _clean(facts.get("ausloeser")), "basis": _clean(facts.get("weisung")),
                    "steps": mine})
    out.sort(key=lambda p: (not p["runnable"], p["name"].lower()))
    return out
