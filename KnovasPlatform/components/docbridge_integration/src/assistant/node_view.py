"""The read-only node view (SS-963 NS-4).

One node, read as the person the client is signing for: ``GET
/secured/graph/nodes/<id>`` with ``include_retired``, then its neighbours one
hop out as links only. Neighbour text is not read. A missing node and a node
this person may not see are the same NotFound. Nothing here logs a name, a
key or a fact.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Optional, Sequence, Tuple

_NODE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


class NotFound(Exception):
    """No such node, or one this person may not see."""


class Unavailable(Exception):
    """The node read failed. The message is the error's type name only."""


@dataclass(frozen=True)
class FactLine:
    """One visible fact: its text, and whether that text is a draft."""

    text: str
    draft: bool


@dataclass(frozen=True)
class NeighbourLink:
    """A neighbour as a link: its id and its name. No text of its own."""

    node_id: str
    name: str


@dataclass(frozen=True)
class NodePage:
    """What the page shows of one node."""

    node_id: str
    name: str
    type_name: str
    key: str
    status: str
    retired_since: str
    description: str
    facts: Tuple[FactLine, ...]
    neighbours: Tuple[NeighbourLink, ...]


def valid_node_id(node_id: Any) -> bool:
    return isinstance(node_id, str) and bool(_NODE_ID.fullmatch(node_id))


def read_node(client: Any, node_id: str) -> NodePage:
    """The node as this person may see it.

    Raises NotFound for a malformed id, an unknown node, a hidden node, or a
    graph that is switched off (the client answers None for all of those).
    Raises Unavailable when the read itself fails.
    """
    if not valid_node_id(node_id):
        raise NotFound()
    payload = _load(client, node_id)
    if payload is None:
        raise NotFound()
    node = payload.get("node") if isinstance(payload, Mapping) else None
    if not isinstance(node, Mapping):
        node = payload if isinstance(payload, Mapping) else None
    if not isinstance(node, Mapping):
        raise Unavailable("no node in the answer")
    facts = _facts(payload if isinstance(payload, Mapping) else {}, node)
    retired, since = _retirement(node)
    if retired:
        status = "retired"
    elif any(fact.draft for fact in facts):
        status = "draft"
    else:
        status = "accepted"
    return NodePage(
        node_id=node_id,
        name=_clean(node.get("name")) or "Ohne Namen",
        type_name=_type_name(payload if isinstance(payload, Mapping) else {}, node),
        key=_key(node, facts_of(payload if isinstance(payload, Mapping) else {}, node)),
        status=status,
        retired_since=since,
        description=_clean(node.get("description")),
        facts=tuple(facts),
        neighbours=_neighbours(client, node_id),
    )


def _load(client: Any, node_id: str) -> Optional[Mapping[str, Any]]:
    read = getattr(client, "graph_node", None)
    if not callable(read):
        raise Unavailable("no client")
    try:
        payload = read(node_id, include_retired=True)
    except TypeError:
        try:
            payload = read(node_id)
        except Exception as exc:  # noqa: BLE001 - one plain failure
            raise Unavailable(type(exc).__name__) from None
    except Exception as exc:  # noqa: BLE001 - one plain failure
        raise Unavailable(type(exc).__name__) from None
    if payload is None:
        return None
    if not isinstance(payload, Mapping):
        raise Unavailable("no node in the answer")
    return payload


def _type_name(payload: Mapping[str, Any], node: Mapping[str, Any]) -> str:
    for candidate in (node.get("type"), node.get("type_name")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    wrapped = payload.get("node_type")
    if isinstance(wrapped, Mapping):
        name = wrapped.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return ""


def _key(node: Mapping[str, Any], raw_facts: Sequence[Mapping[str, Any]]) -> str:
    key = node.get("key")
    if isinstance(key, str) and key.strip():
        return key.strip()
    for fact in raw_facts:
        if _fact_name(fact) == "key":
            return _fact_text(fact)
    return ""


def facts_of(payload: Mapping[str, Any], node: Mapping[str, Any]) -> Tuple[Mapping[str, Any], ...]:
    raw = payload.get("facts")
    if not isinstance(raw, list):
        raw = node.get("facts")
    if not isinstance(raw, list):
        return ()
    return tuple(item for item in raw if isinstance(item, Mapping))


def _facts(payload: Mapping[str, Any], node: Mapping[str, Any]) -> Tuple[FactLine, ...]:
    out = []
    for fact in facts_of(payload, node):
        if str(fact.get("curation_status") or "").strip().lower() == "rejected":
            continue
        text = _fact_text(fact)
        if not text:
            continue
        out.append(FactLine(text=text, draft=_fact_draft(fact)))
    return tuple(out)


def _fact_name(fact: Mapping[str, Any]) -> str:
    for key in ("attribute", "label", "name"):
        value = fact.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _fact_text(fact: Mapping[str, Any]) -> str:
    for key in ("value", "text"):
        value = fact.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return ""


def _fact_draft(fact: Mapping[str, Any]) -> bool:
    if fact.get("draft") is True:
        return True
    if fact.get("draft") is False:
        return False
    return _fact_name(fact) == "draft_text"


def _retirement(node: Mapping[str, Any]) -> Tuple[bool, str]:
    """``(retired, since)``. ``since`` is a date the page can show, or ""."""
    marked = (node.get("retired") is True
              or str(node.get("status") or "").strip().lower() == "retired"
              or node.get("in_source") is False
              or (isinstance(node.get("in_source"), str) and node.get("in_source").strip().lower() == "false"))
    when = _as_date(node.get("valid_to"))
    if when is not None and when > date.today():
        return False, ""
    has_end = _present(node.get("valid_to"))
    if not marked and not has_end:
        return False, ""
    return True, _date_text(node.get("valid_to")) if has_end else ""


def _present(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().lower() not in {"none", "null"}
    return True


def _as_date(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    match = _DAY.match(value.strip())
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _date_text(value: Any) -> str:
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    match = _DAY.match(value.strip())
    if match is None:
        return value.strip()[:32]
    return f"{match.group(3)}.{match.group(2)}.{match.group(1)}"


def _clean(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())


def _neighbours(client: Any, node_id: str) -> Tuple[NeighbourLink, ...]:
    read = getattr(client, "graph_neighbors", None)
    if not callable(read):
        return ()
    try:
        payload = read(node_id, depth=1, include_edges=False)
    except Exception:  # noqa: BLE001 - the node still opens without its links
        return ()
    items = payload.get("neighbors") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        return ()
    out = []
    seen = {node_id}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        other = item.get("id") if isinstance(item.get("id"), str) else item.get("node_id")
        if not valid_node_id(other) or other in seen:
            continue
        seen.add(other)
        out.append(NeighbourLink(node_id=other, name=_clean(item.get("name")) or "Ohne Namen"))
    return tuple(out)
