"""The story of <<Im Wissensgraphen>>: which part of an answer's graph each statement of the answer stands on.

``steps_for`` reads the shown graph (``assistant_routes.shown_graph``: nodes with ``id``, ``name``, ``label``,
``type``, ``cited``, ``passage``, ``kind``; edges with ``from``, ``to``, ``relation``), the answer's statements in
answer order and the question, and returns what ``static/js/ask_graph.js`` lays out and reveals step by step:

- **steps**, one per statement that lights at least one node (the others are dropped, the rest renumbered 1..k):
  its nodes are the cited node whose ``passage`` is the statement's ``ref``, then every node whose name (a count
  node's label too; case-insensitive, white space single, at least ``MIN_NAME_CHARS``, on word bounds) stands in
  the statement's title or text, in the order they stand there; its edges are the graph's edges between a node of
  this step and a node of this or an earlier step or the hub, each edge in the first step it qualifies for;
- **subject**: the node whose name stands in the question (the longest), else the first step's first node;
- **hub**: the node with the most edges (ties: a cited node first, then the one lit first, then graph order).

A node never shown by name (``name`` empty) is matched only by its passage. A pure function: no Flask, no logging,
nothing stored. ASCII-only.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

#: The shortest name that lights a node when it stands in a statement.
MIN_NAME_CHARS = 3
#: A statement without a title is headed by its text, cut to this many characters.
MAX_TITLE_CHARS = 90


def _norm(text: Any) -> str:
    """Text compared: NFC, case folded, white space single."""
    value = unicodedata.normalize("NFC", str(text if text is not None else ""))
    return " ".join(value.casefold().split())


def _cut(text: str, limit: int) -> str:
    value = " ".join(text.split())
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "\u2026"


def _find_word(haystack: str, needle: str) -> int:
    """Where ``needle`` first stands in ``haystack`` on word bounds (no letter or digit just before or after), or -1."""
    start = 0
    while True:
        at = haystack.find(needle, start)
        if at < 0:
            return -1
        before = haystack[at - 1] if at > 0 else " "
        after = haystack[at + len(needle)] if at + len(needle) < len(haystack) else " "
        if not before.isalnum() and not after.isalnum():
            return at
        start = at + 1


def _names(node: Mapping[str, Any]) -> List[str]:
    """The normalised names a node is recognised by: its name, a count's label too (never a type standing in)."""
    names = [_norm(node.get("name"))]
    if node.get("kind") == "count":
        names.append(_norm(node.get("label")))
    # A name's first word with a digit in it, five characters or more, is its number ("2008-006 Meierhans Bau AG
    # ./. Kurz" is named "2008-006" in a finding): the founder's live test, 2026-11-30.
    first = names[0].split(" ")[0] if names[0] else ""
    if len(first) >= 5 and any(char.isdigit() for char in first):
        names.append(first)
    return [n for n in dict.fromkeys(names) if len(n) >= MIN_NAME_CHARS]


def _ref(statement: Mapping[str, Any]) -> Optional[int]:
    ref = statement.get("ref")
    if isinstance(ref, int) and not isinstance(ref, bool):
        return ref
    refs = statement.get("refs")
    if isinstance(refs, (list, tuple)) and refs and isinstance(refs[0], int) and not isinstance(refs[0], bool):
        return refs[0]
    return None


def _empty() -> Dict[str, Any]:
    return {"steps": [], "subject": None, "hub": None}


def steps_for(graph: Optional[Mapping[str, Any]], statements: Sequence[Mapping[str, Any]],
              question: str) -> Dict[str, Any]:
    """``{"steps": [{"n", "title", "flag", "nodes": [ids], "edges": [[from, to, relation], ...]}], "subject": id or
    None, "hub": id or None}`` (see the module). Never raises for a malformed graph or statement."""
    if not isinstance(graph, Mapping) or not isinstance(graph.get("nodes"), list):
        return _empty()
    nodes: Dict[str, Mapping[str, Any]] = {}
    for node in graph["nodes"]:
        if isinstance(node, Mapping) and isinstance(node.get("id"), str) and node["id"] not in nodes:
            nodes[node["id"]] = node
    if not nodes:
        return _empty()
    edges: List[Tuple[str, str, str]] = []
    for edge in graph.get("edges") or []:
        if not isinstance(edge, Mapping):
            continue
        source, target, relation = edge.get("from"), edge.get("to"), edge.get("relation", "")
        if source in nodes and target in nodes and source != target:
            item = (source, target, relation if isinstance(relation, str) else "")
            if item not in edges:
                edges.append(item)
    by_passage: Dict[int, str] = {}
    for node_id, node in nodes.items():
        number = node.get("passage")
        if node.get("cited") is True and isinstance(number, int) and not isinstance(number, bool):
            by_passage.setdefault(number, node_id)
    names = {node_id: _names(node) for node_id, node in nodes.items()}

    # 1. the nodes each statement lights: its passage's node, then the names it shows, in the order they stand
    lit: List[Tuple[Mapping[str, Any], List[str]]] = []
    for statement in statements or []:
        if not isinstance(statement, Mapping):
            continue
        title = statement.get("title") if isinstance(statement.get("title"), str) else ""
        text = statement.get("text") if isinstance(statement.get("text"), str) else ""
        said = _norm(title + " " + text)
        chosen: List[str] = []
        ref_node = by_passage.get(_ref(statement)) if _ref(statement) is not None else None
        if ref_node is not None:
            chosen.append(ref_node)
        found: List[Tuple[int, int, int, str]] = []
        taken: List[Tuple[int, int]] = []
        for order, (node_id, keys) in enumerate(names.items()):
            spans = [(at, at + len(key)) for at, key in ((_find_word(said, key), key) for key in keys) if at >= 0]
            if not spans:
                continue
            span = max(spans, key=lambda s: (s[1] - s[0], -s[0]))
            if node_id in chosen:
                taken.append(span)          # the cited node's own name: nothing inside it names another node
            else:
                found.append((span[0], span[1], order, node_id))
        kept: List[Tuple[int, int, str]] = []
        for start, end, order, node_id in sorted(found, key=lambda f: (-(f[1] - f[0]), f[0], f[2])):
            if any(s <= start and end <= e and e - s > end - start for s, e in taken):
                continue                    # inside a longer name: "Bau" in "Meierhans Bau AG" names no node
            taken.append((start, end))
            kept.append((start, order, node_id))
        chosen.extend(node_id for _at, _order, node_id in sorted(kept))
        if chosen:
            lit.append((statement, chosen))
    first_lit: Dict[str, int] = {}
    for k, (_statement, chosen) in enumerate(lit):
        for node_id in chosen:
            first_lit.setdefault(node_id, k)

    # 2. the hub: the most edges, a cited node first, then the one lit first, then graph order
    degree = {node_id: 0 for node_id in nodes}
    for source, target, _relation in edges:
        degree[source] += 1
        degree[target] += 1
    order = {node_id: i for i, node_id in enumerate(nodes)}
    hub = min(nodes, key=lambda n: (-degree[n], 0 if nodes[n].get("cited") is True else 1,
                                    first_lit.get(n, len(lit) + 1), order[n]))
    if len(nodes) < 2:
        hub = None

    # 3. the steps: each edge in the first step that has one end in it and the other in it, before it, or the hub
    steps: List[Dict[str, Any]] = []
    shown: set = set()
    used: set = set()
    for k, (statement, chosen) in enumerate(lit):
        mine = set(chosen)
        shown |= mine
        reach = shown | ({hub} if hub else set())
        step_edges = []
        for item in edges:
            source, target, _relation = item
            if item in used:
                continue
            if (source in mine and target in reach) or (target in mine and source in reach):
                used.add(item)
                step_edges.append([source, target, item[2]])
        title = statement.get("title") if isinstance(statement.get("title"), str) else ""
        if not title.strip():
            text = statement.get("text") if isinstance(statement.get("text"), str) else ""
            title = _cut(text, MAX_TITLE_CHARS)
        steps.append({"n": k + 1, "title": " ".join(title.split()), "flag": statement.get("flag") is True,
                      "nodes": list(chosen), "edges": step_edges})

    # 4. the subject: the longest name the question shows, else the first step's first node
    asked = _norm(question)
    subject: Optional[str] = None
    best = 0
    for node_id in nodes:
        for key in names[node_id]:
            if len(key) > best and _find_word(asked, key) >= 0:
                subject, best = node_id, len(key)
    if subject is None and steps:
        subject = steps[0]["nodes"][0]
    return {"steps": steps, "subject": subject, "hub": hub}


__all__: Sequence[str] = ("MAX_TITLE_CHARS", "MIN_NAME_CHARS", "steps_for")
