"""The company's processes as the signed-in person reads them from the Brain (BET-2026-12-ai-center, AIC-E11:
the mini Peter's «Abläufe» in the chat shell).

Nothing about a process is kept in the Platform. Which processes there are, who answers for each, when it starts
and what every step is come from the Brain's ``Process`` and ``ProcessStep`` nodes and the ``has_step`` links
between them, read with the principal in force: a process the person may not see is not in their list, a step they
may not see is not in its process. Nothing is remembered between two requests, so one person's list never answers
another's.

Two reads, because the Brain admits a company's reads at a rate and counts a facts batch per node it names:

* ``read_processes``: the list. The facts of the ``Process`` nodes only, and how many steps each has (counted from
  the ``has_step`` links, no step is read). Five requests whatever the number of processes.
* ``read_process``: one process with its steps, and the facts of those steps only. Seven requests.

A read the Brain refuses for rate is waited out (``agents_view.people``: ``_patient``, ``_facts``).

Two shapes of steps are in use and both are read:

* the process door's and the mapping ``ablaeufe`` (``performer``, ``effect``, one sentence in the description);
* a firm's instructions held by a mapping («Weisungen»): the node name is "<process>: <step>", the description ends
  with "(Schritt n von m)", and no step names a performer, which means a person does it.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from agents_view.people import _facts, _id, _nodes_of, _patient

PROCESS_TYPE = "Process"
STEP_TYPE = "ProcessStep"
HAS_STEP = "has_step"
PERFORMERS = ("person", "agent", "agent_confirmed")
EFFECTS = ("internal", "external", "irreversible")
_STEP_OF = re.compile(r"\s*\(Schritt \d+ von \d+\)\s*$")
_LAST = 10 ** 6


def _types(client: Any) -> Dict[str, str]:
    return {str(t.get("name") or ""): str(t.get("id") or t.get("node_type_id") or "")
            for t in _patient(client.graph_node_types) or [] if isinstance(t, dict)}


def _nodes(client: Any, type_id: Optional[str]) -> List[Dict[str, Any]]:
    return _nodes_of(client, type_id) if type_id else []


def _links(client: Any, processes: set, node_id: Optional[str] = None) -> Dict[str, List[str]]:
    """process id -> the ids at the other end of its ``has_step`` links, of every process or of one (an edge keeps
    no direction, so the process is the end that is one). The Brain leaves out a link whose end the person may not
    see."""
    out: Dict[str, List[str]] = {}
    for edge in _patient(lambda: client.graph_edges(node_id=node_id, relation=HAS_STEP)) or []:
        if not isinstance(edge, dict) or edge.get("relation", HAS_STEP) != HAS_STEP:
            continue
        lo, hi = str(edge.get("node_lo") or "").lower(), str(edge.get("node_hi") or "").lower()
        for process, step in ((lo, hi), (hi, lo)):
            if process in processes and step and step not in processes and step not in out.setdefault(process, []):
                out[process].append(step)
    return out


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _order(value: Any) -> int:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else _LAST


def _process(node: Dict[str, Any], facts: Dict[str, str], step_count: int) -> Dict[str, Any]:
    return {"id": _id(node), "key": facts.get("key", ""),
            "name": _clean(node.get("name")) or facts.get("key") or "Ohne Namen",
            "description": _clean(node.get("description")), "owner": _clean(facts.get("owner_role")),
            "runnable": facts.get("runnable") == "yes",
            "starts": _clean(facts.get("ausloeser")), "basis": _clean(facts.get("weisung")),
            "step_count": step_count}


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
    """Every process the principal in force may see, without its steps: the ones Knovas carries out (``runnable``)
    first, then by name. ``[]`` when the Brain has no ``Process`` type or the person sees none. A read that fails
    raises (the caller answers with one plain sentence)."""
    types = _types(client)
    processes = _nodes(client, types.get(PROCESS_TYPE))
    if not processes:
        return []
    facts = _facts(client, [_id(n) for n in processes], types.get(PROCESS_TYPE))
    links = _links(client, {_id(n).lower() for n in processes}) if types.get(STEP_TYPE) else {}
    out = [_process(n, facts.get(_id(n), {}), len(links.get(_id(n).lower(), []))) for n in processes]
    out.sort(key=lambda p: (not p["runnable"], p["name"].lower()))
    return out


def read_process(client: Any, node_id: str) -> Optional[Dict[str, Any]]:
    """One process with its steps in order, or None when the principal in force sees no process with this node id.
    Only this process's facts and its own steps' facts are read."""
    types = _types(client)
    wanted = str(node_id or "").lower()
    node = next((n for n in _nodes(client, types.get(PROCESS_TYPE)) if _id(n).lower() == wanted), None)
    if node is None:
        return None
    facts = _facts(client, [_id(node)], types.get(PROCESS_TYPE)).get(_id(node), {})
    return _with_steps(client, types, node, facts)


def read_process_by_key(client: Any, key: str) -> Optional[Dict[str, Any]]:
    """One process named by its ``key`` fact, as ``read_process`` gives it; None when the principal in force sees no
    process with this key, or more than one. A key is a fact, so the facts of every process the person sees are
    read (one batch), then this process's own steps."""
    types = _types(client)
    nodes = _nodes(client, types.get(PROCESS_TYPE)) if key else []
    if not nodes:
        return None
    facts = _facts(client, [_id(n) for n in nodes], types.get(PROCESS_TYPE))
    found = [n for n in nodes if facts.get(_id(n), {}).get("key") == key]
    if len(found) != 1:
        return None
    return _with_steps(client, types, found[0], facts.get(_id(found[0]), {}))


def _with_steps(client: Any, types: Dict[str, str], node: Dict[str, Any], facts: Dict[str, str]) -> Dict[str, Any]:
    """The process ``node`` with its own steps in order and its ``auftrag`` (what Knovas is asked to do)."""
    wanted = _id(node).lower()
    linked = _links(client, {wanted}, _id(node)).get(wanted, []) if types.get(STEP_TYPE) else []
    steps = [n for n in _nodes(client, types.get(STEP_TYPE)) if _id(n).lower() in linked] if linked else []
    step_facts = _facts(client, [_id(n) for n in steps], types.get(STEP_TYPE)) if steps else {}
    process = _process(node, facts, len(steps))
    process["auftrag"] = str(facts.get("auftrag") or "").strip()
    mine = [_step(n, step_facts.get(_id(n), {}), process["name"], process["owner"]) for n in steps]
    mine.sort(key=lambda s: (s["order"], s["title"].lower()))
    for position, step in enumerate(mine, start=1):
        step["order"] = position
    process["steps"] = mine
    return process
