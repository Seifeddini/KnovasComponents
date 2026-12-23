"""Approved Brain writes (SS-1599 E15 S3, DEC-0104): the Platform writes a change set an agent proposed and the person
approved, as that person.

An agent never writes. It asks with a ``confirm_write`` card (card protocol v1.1); the person approves exactly that
card (its digest). The route re-reads the open card from the Agents service, checks the digest the person approved
against it, and only then calls ``ApprovedWrites.apply``. Every Core call here goes through the Platform's own client
in the person's request, so it carries the person's signed principal note and names **no agent**: the Core applies
the person's own rights (GI-GRAPH-11), and an ontology change succeeds only if the person may administer.

The rules follow ``brain_runner.direct_write`` (DEC-0094):

* **Plan first, read only.** Every node is found by its type and ``key`` fact before anything is written. Refused as
  a whole, nothing written: a node a mapping holds (``source_owned``; only as a link's far end it may be one), Process/ProcessStep/ProcessInstance (only E3's
  process door writes them: ``use_process_door``), a bookkeeping fact (``bookkeeping``), a node the set names but the
  Brain does not have or has twice (``node_missing``, ``node_ambiguous``), a type the ontology lacks
  (``type_missing``).
* **In order, all or nothing.** Each step keeps what it needs to be undone; the first failure undoes the steps
  already applied, in reverse. A rollback that does not finish is reported as ``rollback_incomplete`` with the count.
* **A write is sent once.** One that gets no answer (a timeout, a lost connection, a gateway's 502, 503 or 504) may
  have happened all the same. It is not sent again, the steps before it are undone, and the outcome is
  ``rollback_incomplete`` with ``unanswered``: nobody is told that nothing was written.
* **Marked.** Each node written on carries the ``brain_native`` record (``brain_runner/brain_native.py`` v1): the
  person's ``PERS-`` key as writer, the UTC time and the change id, per node, fact and edge.

The ontology (DEC-0105: brain-native). ``create_type``/``update_type`` (parent, texts), ``add_attribute``,
``update_attribute``, ``retire_attribute``, ``create_relation``/``update_relation``. Types, parents and attributes go
to the Core's schema; each op also writes the term's ``GlossaryTerm`` node (``TERM-<kind>-<name>``: German and
English name, description, example, not-to-confuse; a relation's from and to types and inverse), marked like any
node. That mark is what keeps ``brain_runner ontology apply`` from overwriting the change (its ``held``). A
glossary term the glossary mapping wrote may be changed here (the mapping then reports drift); no other node a mapping
holds. ``retire_attribute`` runs after every other step of the set, as the Core cannot take a deprecation back.

Nothing of the change's content is logged: the log line and the audit carry ids, counts and fixed reasons.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from knovas_client import _never_sent

logger = logging.getLogger(__name__)

NODE_OPS = ("create_node", "update_node", "set_fact", "remove_fact", "link", "unlink", "retire_node")
TYPE_OPS = ("create_type", "update_type", "add_attribute", "update_attribute", "retire_attribute")
RELATION_OPS = ("create_relation", "update_relation")
GLOSSARY = "GlossaryTerm"
#: card field -> GlossaryTerm fact (the node's description takes ``description``)
TERM_FACTS = (("display_de", "display_de"), ("display_en", "display_en"), ("example", "example"),
              ("not_to_confuse", "not_to_confuse"), ("inverse", "relation_inverse"))
#: the type description's header, as brain_runner's manifest template writes it (runner.ontology.type_description)
TYPE_HEADER = "[level={level}; parent={parent}; iri={iri}; meta={meta}; state={state}]"
#: Only E3's process door writes these (SS-1234 plan rev 3 §00); E10 owns ProcessInstance.
PROCESS_TYPES = frozenset({"Process", "ProcessStep", "ProcessInstance"})
#: Facts the runner and the mappings keep; a change set never writes them (brain_runner writers.BOOKKEEPING + key).
BOOKKEEPING = frozenset({"key", "mapping", "source_key", "in_source", "last_seen", "source_version", "provenance",
                         "brain_native"})
BN_FACT = "brain_native"
FACT_VALUE_MAX = 2000

Ref = Tuple[str, str]          # (type, key)


class Refused(Exception):
    """The set is not written at all (planning found it). ``reason`` is a fixed word; ``at`` the change's index."""

    def __init__(self, reason: str, at: Optional[int] = None) -> None:
        super().__init__(reason)
        self.reason, self.at = reason, at


class _StepFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Unanswered(Exception):
    """A write went out and no answer came back: the Core may have written it."""


def _never_answered(exc: Exception) -> bool:
    """Whether a failed write may have happened: it left, and the Core itself did not say how it ended. A gateway
    answers 502 to 504 for a Core it no longer hears; the Core's own 503 can follow a finished write (its usage
    row). A 4xx is a refusal, and a 500 the Core's own report that the write failed."""
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return status in (502, 503, 504)
    return isinstance(exc, OSError) and not _never_sent(exc)     # requests' errors and TimeoutError are OSErrors


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _value_hash(value: Any) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def _end_tag(end_type: str, end_key: str) -> str:
    return f"{end_type}#{_value_hash(end_key)[:10]}"


def _reason_of(exc: Exception) -> str:
    """A fixed word for a failed Core call: its error code when it is one, else the status class."""
    code = getattr(exc, "error_code", None)
    status = getattr(exc, "status", None)
    if isinstance(code, str) and code.replace("_", "").isalnum() and code.islower() and len(code) <= 64:
        return code
    if status == 403:
        return "forbidden"
    if status == 409:
        return "conflict"
    if isinstance(status, int) and status >= 500:
        return "core_unavailable"
    if isinstance(status, int):
        return f"core_{status}"
    if isinstance(exc, (OSError, TimeoutError)) or \
            type(exc).__module__.startswith(("requests", "urllib3", "tenacity")):
        return "core_unavailable"
    return "platform_error"                 # a fault here, not the Core's answer


#: How long one approval may wait for the Core's rate limit in all, and one wait at most. The web worker gives a request
#: 180 s (DOCBRIDGE_WEB_TIMEOUT); undoing gets its own share, as a refused undo would leave half a change set.
WAIT_SECONDS, UNDO_WAIT_SECONDS, WAIT_AT_MOST = 80.0, 40.0, 10.0
#: Nodes per bulk fact read. The Core counts each node against the tenant's burst (160 calls).
FACTS_BATCH = 100


class CoreGraph:
    """The few graph calls the executor needs, over the Platform's client (the person's note rides on each).

    **A 429 is waited out** (23 Dec 2026: an approved card with 36 changes ended ``core_429`` with nothing written).
    The Core counts a bulk fact read once per node, so finding the keys of a type with some hundred nodes uses up the
    tenant's allowance by itself. The Core refuses such a call before it runs, so the same call, a write too, is sent
    again after its ``Retry-After`` and never written twice. After any other failure a write is not repeated: it goes
    out once (``once``), and one without an answer raises ``_Unanswered``, as it may have happened. Only an undo that
    can be repeated without harm (a DELETE or a PATCH back to the old value) is sent a second time. Reads are
    repeated by the client after a lost connection.

    The waits are counted per instance, so change sets written over one instance share them (``ApprovedWrites.again``).
    """

    def __init__(self, api: Any, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._api, self._sleep = api, sleep
        self._left = {False: WAIT_SECONDS, True: UNDO_WAIT_SECONDS}
        self._undoing = False

    def undoing(self) -> None:
        self._undoing = True

    def writing(self) -> None:
        self._undoing = False

    def _request(self, method: str, path: str, **kwargs: Any) -> Optional[Dict[str, Any]]:
        while True:
            try:
                return self._api._graph_request(method, path, **kwargs)
            except Exception as exc:  # noqa: BLE001 - only a 429 is handled here
                if getattr(exc, "status", None) != 429:
                    raise
                wait = min(max(float(getattr(exc, "retry_after", None) or 1.0), 0.5), WAIT_AT_MOST)
                if wait > self._left[self._undoing]:
                    raise
                self._left[self._undoing] -= wait
                self._sleep(wait)

    def get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        return self._request("GET", path, params=params)

    def read(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """A read the Core takes as a POST."""
        out = self._request("POST", path, data=body)
        if out is None:
            raise _StepFailed("not_found")
        return out

    def _write(self, method: str, path: str, body: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        try:
            return self._request(method, path, data=body, once=True)
        except Exception as exc:  # noqa: BLE001 - sorted into "refused" and "nobody knows"
            if _never_answered(exc):
                raise _Unanswered() from exc
            raise

    def send(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """One write, sent once."""
        try:
            out = self._write(method, path, body)
        except _Unanswered:
            if not self._undoing or method not in ("DELETE", "PATCH"):
                raise
            out = self._write(method, path, body)
            if out is None and method == "DELETE":        # the first one did delete it
                return {}
        if out is None:                       # 404 on a write: nothing was written
            raise _StepFailed("not_found")
        return out


@dataclass
class _Node:
    ref: Ref
    id: Optional[str] = None             # None until created
    created: bool = False
    facts: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)    # name -> open fact rows
    record: Dict[str, Any] = field(default_factory=lambda: {"v": 1, "f": {}, "e": {}})
    record_fact_id: Optional[str] = None
    touched: bool = False
    held: bool = False                   # a mapping holds it: only a link's far end


class ApprovedWrites:
    """Plans and applies one approved change set. One instance per approval."""

    def __init__(self, graph: Any, *, writer: str, change_id: Optional[str] = None,
                 clock: Callable[[], str] = _now) -> None:
        if not isinstance(writer, str) or not writer.startswith("PERS-"):
            raise ValueError("an approved write is a person's: the writer is a PERS- key")
        self.g, self.writer = graph, writer
        self.change_id = change_id or f"chg-{uuid.uuid4().hex[:20]}"
        self.at = clock()
        self.today = self.at[:10]
        self._types: Optional[Dict[str, str]] = None
        self._type_rows: Dict[str, Dict[str, Any]] = {}
        self._attr_rows: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._keys: Dict[str, Dict[str, List[str]]] = {}
        self._deferred: List[Tuple[int, Dict[str, Any]]] = []
        self._attrs: Dict[str, Dict[str, str]] = {}
        self._nodes: Dict[Ref, _Node] = {}
        self._new_types: Dict[str, bool] = {}
        self._undo: List[Callable[[], None]] = []
        self.applied = 0

    def again(self) -> "ApprovedWrites":
        """A fresh instance for the next change set of the same request: same person, and one budget of waits."""
        self.g.writing()
        return ApprovedWrites(self.g, writer=self.writer)

    # -- reading ----------------------------------------------------------------------------------------------------

    def _type_ids(self) -> Dict[str, str]:
        if self._types is None:
            payload = self.g.get("/node-types") or {}
            rows = payload.get("node_types") or payload.get("nodeTypes") or payload.get("types") or []
            self._types = {str(t["name"]): str(t["id"]) for t in rows if isinstance(t, dict) and t.get("id")}
            self._type_rows = {str(t["name"]): t for t in rows if isinstance(t, dict) and t.get("id")}
        return self._types

    def _attr_ids(self, type_name: str) -> Dict[str, str]:
        if type_name not in self._attrs:
            tid = self._type_ids().get(type_name)
            rows = ((self.g.get(f"/node-types/{quote(tid, safe='')}/schema") or {}).get("attributes") or []) if tid else []
            self._attrs[type_name] = {str(a["name"]): str(a["id"]) for a in rows
                                      if isinstance(a, dict) and a.get("name") and a.get("id")}
            self._attr_rows[type_name] = {str(a["name"]): a for a in rows if isinstance(a, dict) and a.get("name")}
        return self._attrs[type_name]

    def _open_facts(self, node_id: str, type_name: str) -> Dict[str, List[Dict[str, Any]]]:
        names = {v: k for k, v in self._attr_ids(type_name).items()}
        rows = (self.g.get(f"/nodes/{quote(node_id, safe='')}/facts") or {}).get("facts") or []
        out: Dict[str, List[Dict[str, Any]]] = {}
        for f in rows:
            if not isinstance(f, dict) or f.get("valid_to"):
                continue
            name = names.get(str(f.get("attribute_id"))) if f.get("attribute_id") else f.get("label")
            if name:
                out.setdefault(str(name), []).append(f)
        return out

    def _find(self, type_name: str, key: str, at: int) -> Optional[str]:
        tid = self._type_ids().get(type_name)
        if tid is None:
            raise Refused("type_missing", at)
        if type_name not in self._keys:                 # one scan per type, whatever the set names
            nodes = [n for n in ((self.g.get("/nodes", {"node_type_id": tid}) or {}).get("nodes") or [])
                     if isinstance(n, dict) and n.get("id")]
            ids = [str(n["id"]) for n in nodes]
            names = {v: k for k, v in self._attr_ids(type_name).items()}
            keys: Dict[str, List[str]] = {}
            for start in range(0, len(ids), FACTS_BATCH):
                payload = self.g.read("/facts/batch", {"node_ids": ids[start:start + FACTS_BATCH]})
                data = payload.get("data", payload) if isinstance(payload, dict) else {}
                for nid, facts in (data.get("facts_by_node") or {}).items():
                    for f in facts or []:
                        name = names.get(str(f.get("attribute_id"))) if f.get("attribute_id") else f.get("label")
                        if name == "key" and not f.get("valid_to") and f.get("value"):
                            hits = keys.setdefault(str(f["value"]), [])
                            if str(nid) not in hits:
                                hits.append(str(nid))
                            break
            self._keys[type_name] = keys
        hits = sorted(self._keys[type_name].get(key) or [])
        if len(hits) > 1:
            raise Refused("node_ambiguous", at)
        return hits[0] if hits else None

    # -- planning (reads only) --------------------------------------------------------------------------------------

    def _node(self, ref: Ref, at: int, *, must_exist: bool = True, glossary: bool = False,
              link_end: bool = False) -> _Node:
        if ref in self._nodes:
            if self._nodes[ref].held and not link_end:
                raise Refused("source_owned", at)
            return self._nodes[ref]
        type_name, key = ref
        if type_name in PROCESS_TYPES:
            raise Refused("use_process_door", at)
        nid = self._find(type_name, key, at)
        if nid is None:
            if must_exist:
                raise Refused("node_missing", at)
            node = _Node(ref)
        else:
            node = _Node(ref, id=nid)
            node.facts = self._open_facts(nid, type_name)
            # A link's far end may be a node a mapping holds: the edge is marked on its start node only, which the
            # set must own (20 Dec 2026: a new Role held_by a seed Person). Its facts and fields stay refused.
            node.held = not glossary and any(str(r.get("value") or "").strip() for r in node.facts.get("mapping", []))
            if node.held and not link_end:
                raise Refused("source_owned", at)        # a mapping holds it: change it in its source
            raw = (node.facts.get(BN_FACT) or [{}])[-1]
            node.record = _parse_record(raw.get("value"))
            node.record_fact_id = str(raw["id"]) if raw.get("id") else None
        self._nodes[ref] = node
        return node

    def _type_of(self, c: Dict[str, Any], at: int, key: str, given: Optional[str]) -> str:
        if given:
            return given
        for (t, k) in self._nodes:
            if k == key:
                return t
        raise Refused("type_missing", at)

    def plan(self, changes: List[Dict[str, Any]]) -> None:
        """Check the whole set before any write. Raises ``Refused``."""
        self._planned: List[Dict[str, Any]] = []
        for at, c in enumerate(changes):
            self._planned.append(c)
            op = c.get("op")
            if op in TYPE_OPS or op in RELATION_OPS:
                self._plan_ontology(at, c)
                continue
            if op not in NODE_OPS:
                raise Refused("op_unknown", at)
            key = c.get("key")
            t = self._type_of(c, at, key, c.get("type"))
            if t in PROCESS_TYPES:
                raise Refused("use_process_door", at)
            if t not in self._type_ids() and not self._new_types.get(t):
                raise Refused("type_missing", at)
            c["_type"] = t
            if op == "create_node":
                node = self._node((t, key), at, must_exist=False) if not self._new_types.get(t) else \
                    self._nodes.setdefault((t, key), _Node((t, key)))
                if node.id is not None:
                    raise Refused("node_exists", at)
                node.created = True
                continue
            ref = (t, key)
            if ref not in self._nodes or not self._nodes[ref].created:
                self._node(ref, at)
            if op in ("set_fact", "remove_fact") and c.get("fact") in BOOKKEEPING:
                raise Refused("bookkeeping", at)
            if op in ("link", "unlink"):
                target = c.get("target")
                tt = self._type_of(c, at, target, c.get("target_type"))
                if tt not in self._type_ids() and not self._new_types.get(tt):
                    raise Refused("type_missing", at)
                if (tt, target) not in self._nodes or not self._nodes[(tt, target)].created:
                    self._node((tt, target), at, link_end=True)
                c["_target_type"] = tt
            c["_type"] = t

    def _type_known(self, t: Any) -> bool:
        return isinstance(t, str) and (t in self._type_ids() or bool(self._new_types.get(t)))

    def _plan_ontology(self, at: int, c: Dict[str, Any]) -> None:
        op = c["op"]
        if op in TYPE_OPS:
            t = c.get("type")
            if not t or t in PROCESS_TYPES:
                raise Refused("use_process_door" if t in PROCESS_TYPES else "type_missing", at)
            if op == "create_type":
                self._new_types[t] = t not in self._type_ids()
            elif not self._type_known(t):
                raise Refused("type_missing", at)
            if c.get("parent") is not None and (c["parent"] == t or not self._type_known(c["parent"])):
                raise Refused("parent_missing", at)
            if op in ("add_attribute", "update_attribute", "retire_attribute") and c.get("fact") in BOOKKEEPING:
                raise Refused("bookkeeping", at)
            if c.get("target_type") is not None and not self._type_known(c["target_type"]):
                raise Refused("type_missing", at)
            if op in ("update_attribute", "retire_attribute") and c.get("fact") not in self._attr_ids(t) \
                    and not any(x.get("op") == "add_attribute" and x.get("type") == t and x.get("fact") == c.get("fact")
                                for x in self._planned):
                raise Refused("attribute_missing", at)
            kind, tech = ("type", t) if op in ("create_type", "update_type") else ("attribute", f"{t}.{c['fact']}")
        else:
            for t in (c.get("from_types") or []) + (c.get("to_types") or []):
                if t in PROCESS_TYPES or not self._type_known(t):
                    raise Refused("type_missing", at)
            kind, tech = "relation", c["relation"]
        if GLOSSARY not in self._type_ids():
            # a tenant without the glossary type: the schema change alone (no terms file is applied there either);
            # a relation type lives only in its term, so it needs the type
            if op in RELATION_OPS:
                raise Refused("type_missing", at)
            c["_term"], c["_kind"], c["_tech"] = None, kind, tech
            return
        ref = (GLOSSARY, f"TERM-{kind}-{tech}")
        node = self._nodes.get(ref) or self._node(ref, at, must_exist=False, glossary=True)
        if op == "create_relation" and node.id is not None:
            raise Refused("relation_exists", at)
        if node.id is None and not node.created:
            node.created = True
            c["_term_new"] = True
        c["_term"], c["_kind"], c["_tech"] = ref, kind, tech

    # -- applying (in order, each step undoable) --------------------------------------------------------------------

    def apply(self, changes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Plan, then write. Returns the card's ``outcome`` (Agents service S2)."""
        changes = [dict(c) for c in changes]
        try:
            self.plan(changes)
        except Refused as exc:
            return {"status": "refused", "reason": exc.reason, "steps_applied": 0,
                    **({"at_change": exc.at} if exc.at is not None else {})}
        except Exception as exc:  # noqa: BLE001 - a read failed: nothing written
            return {"status": "failed", "reason": _reason_of(exc), "steps_applied": 0}
        order = [(at, c) for at, c in enumerate(changes) if c["op"] != "retire_attribute"]
        order += [(at, c) for at, c in enumerate(changes) if c["op"] == "retire_attribute"]
        for at, c in order:
            try:
                getattr(self, "_" + c["op"])(c)
                self.applied += 1
            except Exception as exc:  # noqa: BLE001 - the change is rolled back whatever stopped it
                return {**self._undone(exc), "at_change": at}
        try:
            self._write_marks()
        except Exception as exc:  # noqa: BLE001
            return self._undone(exc)
        return {"status": "applied", "change_id": self.change_id, "steps_applied": len(changes)}

    def _undone(self, exc: Exception) -> Dict[str, Any]:
        """Undo what was applied and say how the set ended. "Nothing written" only when that is known."""
        unanswered = isinstance(exc, _Unanswered)
        left = self._rollback()
        if not left and not unanswered:
            return {"status": "failed", "reason": exc.reason if isinstance(exc, _StepFailed) else _reason_of(exc),
                    "steps_applied": 0}
        logger.error("Approved write %s: rollback incomplete (%d steps left, %s)", self.change_id, left,
                     "one write unanswered" if unanswered else "every write answered")
        return {"status": "failed", "reason": "rollback_incomplete",
                "steps_applied": max(self.applied if left else 0, 1),        # how many changes may still be there
                **({"unanswered": True} if unanswered else {})}

    def _rollback(self) -> int:
        left = 0
        if self._undo:
            self.g.undoing()
        for undo in reversed(self._undo):
            try:
                undo()
            except Exception:  # noqa: BLE001 - keep undoing the rest
                left += 1
        self._undo.clear()
        return left

    def _mark(self, node: _Node) -> List[Any]:
        node.touched = True
        return [self.writer, self.at, self.change_id]

    def _fact_body(self, type_name: str, name: str, value: Any) -> Dict[str, Any]:
        body: Dict[str, Any] = {"label": name, "value": value, "valid_from": self.today}
        aid = self._attr_ids(type_name).get(name)
        if aid:
            body["attribute_id"] = aid
        return body

    # -- the ontology (DEC-0105) ----------------------------------------------------------------------------------

    @staticmethod
    def _created_id(created: Dict[str, Any], what: str) -> str:
        row = created.get(what) or (created.get("data") or {}).get(what) or created
        return str(row.get("id") or "") if isinstance(row, dict) else ""

    def _texts(self, c: Dict[str, Any]) -> Tuple[str, str, str]:
        """(en, de, text) for a type's description: the card's, else what its glossary term holds now."""
        node = self._nodes.get(c["_term"]) if c.get("_term") else None
        held = {k: str((node.facts.get(k) or [{}])[-1].get("value") or "") for k in ("display_en", "display_de")} \
            if node is not None else {}
        return (c.get("display_en") or held.get("display_en") or c["type"], c.get("display_de") or held.get("display_de") or "",
                c.get("description") or "")

    def _type_description(self, c: Dict[str, Any], old: str = "") -> str:
        fields = {"level": "knovas", "parent": "-", "iri": "-", "meta": "false", "state": "-"}
        text_before = old
        if old.startswith("[") and "]" in old:
            head, text_before = old[1:old.index("]")], old[old.index("]") + 1:].strip()
            for part in head.split(";"):
                k, _, v = part.strip().partition("=")
                if k in fields and v:
                    fields[k] = v
        if c.get("parent"):
            fields["parent"] = c["parent"]
        en, de, text = self._texts(c)
        if not (c.get("display_en") or c.get("display_de") or c.get("description")) and text_before:
            body = text_before
        else:
            if not text and " — " in text_before:
                text = text_before.split(" — ", 1)[1]
            body = f"{en} / {de} — {text}".strip(" —/")
        return f"{TYPE_HEADER.format(**fields)} {body}"[:FACT_VALUE_MAX]

    def _write_term(self, c: Dict[str, Any]) -> None:
        """The op's GlossaryTerm: created when missing, its texts set, marked (the guard of ontology apply)."""
        ref, tech = c["_term"], c["_tech"]
        if ref is None:
            return
        node = self._nodes[ref]
        if node.id is None:
            self._create_node({"_type": GLOSSARY, "key": ref[1],
                               "name": f"{c.get('display_en') or tech} ({tech})"[:500],
                               **({"description": c["description"]} if c.get("description") else {})})
            for name, value in (("term_kind", c["_kind"]), ("technical_name", tech)):
                self._set_fact({"_type": GLOSSARY, "key": ref[1], "fact": name, "value": value})
        elif c.get("description") or c.get("display_en"):
            fields = {**({"description": c["description"]} if c.get("description") else {}),
                      **({"name": f"{c['display_en']} ({tech})"[:500]} if c.get("display_en") else {})}
            self._update_node({"_type": GLOSSARY, "key": ref[1], **fields})
        for field_name, fact in TERM_FACTS:
            if c.get(field_name):
                self._set_fact({"_type": GLOSSARY, "key": ref[1], "fact": fact, "value": c[field_name]})
        for field_name, fact in (("from_types", "relation_from"), ("to_types", "relation_to")):
            if c.get(field_name):
                self._set_fact({"_type": GLOSSARY, "key": ref[1], "fact": fact, "value": ", ".join(c[field_name])})
        self._mark(node)

    def _create_type(self, c: Dict[str, Any]) -> None:
        name = c["type"]
        if self._new_types.get(name):
            body: Dict[str, Any] = {"name": name, "description": self._type_description(c)}
            if c.get("parent"):
                body["parent_type_id"] = self._type_ids()[c["parent"]]
            tid = self._created_id(self.g.send("POST", "/node-types", body), "node_type")
            if not tid:
                raise _StepFailed("type_not_created")
            self._type_ids()[name] = tid
            self._type_rows[name] = {"id": tid, "name": name, "description": body["description"],
                                     "parent_type_id": body.get("parent_type_id")}
            self._attrs[name], self._attr_rows[name] = {}, {}
            self._undo.append(lambda: self.g.send("DELETE", f"/node-types/{quote(tid, safe='')}"))
        self._write_term(c)

    def _update_type(self, c: Dict[str, Any]) -> None:
        name = c["type"]
        self._type_ids()
        tid = self._type_ids()[name]
        row = self._type_rows.get(name) or {}
        if c.get("parent"):
            pid = self._type_ids()[c["parent"]]
            old_pid = row.get("parent_type_id")
            if old_pid != pid:
                # a move goes alone: the Core refuses a reparent with any other field
                self.g.send("PATCH", f"/node-types/{quote(tid, safe='')}", {"parent_type_id": pid})
                if old_pid:
                    self._undo.append(lambda: self.g.send("PATCH", f"/node-types/{quote(tid, safe='')}",
                                                          {"parent_type_id": old_pid}))
                row["parent_type_id"] = pid
        old = str(row.get("description") or "")
        new = self._type_description(c, old)
        if new != old:
            self.g.send("PATCH", f"/node-types/{quote(tid, safe='')}", {"description": new})
            self._undo.append(lambda: self.g.send("PATCH", f"/node-types/{quote(tid, safe='')}", {"description": old}))
            row["description"] = new
        self._write_term(c)

    def _add_attribute(self, c: Dict[str, Any]) -> None:
        t = c["type"]
        if c["fact"] not in self._attr_ids(t):
            tid = self._type_ids()[t]
            body: Dict[str, Any] = {"name": c["fact"], "datatype": c.get("datatype") or "text", "required": False}
            if c.get("description"):
                body["description"] = c["description"]
            if c.get("enum_values"):
                body["enum_values"] = list(c["enum_values"])
            if c.get("target_type"):
                body["target_node_type_id"] = self._type_ids()[c["target_type"]]
            aid = self._created_id(self.g.send("POST", f"/node-types/{quote(tid, safe='')}/schema", body), "attribute")
            if not aid:
                raise _StepFailed("attribute_not_created")
            self._attrs[t][c["fact"]] = aid
            self._attr_rows.setdefault(t, {})[c["fact"]] = {"id": aid, **body}
            self._undo.append(lambda: self.g.send("DELETE", f"/node-types/{quote(tid, safe='')}/schema/{quote(aid, safe='')}"))
        self._write_term(c)

    def _update_attribute(self, c: Dict[str, Any]) -> None:
        t = c["type"]
        tid, aid = self._type_ids()[t], self._attr_ids(t)[c["fact"]]
        row = (self._attr_rows.get(t) or {}).get(c["fact"]) or {}
        change: Dict[str, Any] = {}
        if c.get("description") and c["description"] != row.get("description"):
            change["description"] = c["description"]
        if c.get("enum_values"):
            held = [str(v) for v in row.get("enum_values") or []]
            new = [v for v in c["enum_values"] if v not in held]
            if new:
                change["enum_values"] = held + new          # union: a value facts may hold is never dropped
        if change:
            old = {k: row.get(k) for k in change}
            path = f"/node-types/{quote(tid, safe='')}/schema/{quote(aid, safe='')}"
            self.g.send("PATCH", path, change)
            self._undo.append(lambda: self.g.send("PATCH", path, old))
            row.update(change)
        self._write_term(c)

    def _retire_attribute(self, c: Dict[str, Any]) -> None:
        """The Core deprecates the attribute (its facts stay); runs last in the set, as it cannot be taken back."""
        t = c["type"]
        tid, aid = self._type_ids()[t], self._attr_ids(t)[c["fact"]]
        self._write_term(c)
        self.g.send("DELETE", f"/node-types/{quote(tid, safe='')}/schema/{quote(aid, safe='')}")
        self._attrs[t].pop(c["fact"], None)

    def _create_relation(self, c: Dict[str, Any]) -> None:
        self._write_term(c)

    def _update_relation(self, c: Dict[str, Any]) -> None:
        self._write_term(c)

    def _create_node(self, c: Dict[str, Any]) -> None:
        t, key = c["_type"], c["key"]
        node = self._nodes[(t, key)]
        body = {"name": c.get("name") or key, "node_type_id": self._type_ids()[t]}
        if c.get("description"):
            body["description"] = c["description"]
        created = self.g.send("POST", "/nodes", body)
        nid = str((created.get("node") or created.get("data", {}).get("node") or {}).get("id") or "")
        if not nid:
            raise _StepFailed("node_not_created")
        node.id = nid
        self._undo.append(lambda: self.g.send("DELETE", f"/nodes/{quote(nid, safe='')}"))
        row = self.g.send("POST", f"/nodes/{quote(nid, safe='')}/facts", self._fact_body(t, "key", key))
        node.facts["key"] = [(row.get("fact") or row)]
        node.record["n"] = self._mark(node)

    def _update_node(self, c: Dict[str, Any]) -> None:
        node = self._nodes[(c["_type"], c["key"])]
        before = self.g.get(f"/nodes/{quote(node.id, safe='')}") or {}
        before = before.get("node", before)
        fields = {k: c[k] for k in ("name", "description") if c.get(k) is not None}
        old = {k: before.get(k) for k in fields}
        self.g.send("PATCH", f"/nodes/{quote(node.id, safe='')}", fields)
        nid = node.id
        self._undo.append(lambda: self.g.send("PATCH", f"/nodes/{quote(nid, safe='')}", old))
        self._mark(node)

    def _close(self, row: Dict[str, Any]) -> None:
        fid = str(row["id"])
        self.g.send("PATCH", f"/facts/{quote(fid, safe='')}", {"valid_to": self.today})
        self._undo.append(lambda: self.g.send("PATCH", f"/facts/{quote(fid, safe='')}", {"valid_to": None}))

    def _set_fact(self, c: Dict[str, Any]) -> None:
        t, node = c["_type"], self._nodes[(c["_type"], c["key"])]
        name, value = c["fact"], str(c["value"])
        rows = node.facts.get(name, [])
        if any(str(r.get("value")) == value for r in rows):
            return                                          # it reads so already
        created = self.g.send("POST", f"/nodes/{quote(node.id, safe='')}/facts", self._fact_body(t, name, value))
        row = created.get("fact") or created.get("data", {}).get("fact") or created
        fid = str(row.get("id") or "")
        if fid:
            self._undo.append(lambda: self.g.send("DELETE", f"/facts/{quote(fid, safe='')}"))
        for r in rows:                                       # the value before is closed, its history kept
            self._close(r)
        node.facts[name] = [row]
        node.record["f"][name] = [_value_hash(value)] + self._mark(node)

    def _remove_fact(self, c: Dict[str, Any]) -> None:
        node = self._nodes[(c["_type"], c["key"])]
        rows = node.facts.pop(c["fact"], [])
        for r in rows:
            self._close(r)
        if rows:
            node.record["f"].pop(c["fact"], None)
            self._mark(node)

    def _edges(self, node_id: str) -> List[Dict[str, Any]]:
        rows = (self.g.get("/edges", {"node_id": node_id}) or {}).get("edges") or []
        return [e for e in rows if isinstance(e, dict)]

    def _link(self, c: Dict[str, Any]) -> None:
        node = self._nodes[(c["_type"], c["key"])]
        other = self._nodes[(c["_target_type"], c["target"])]
        rel = c["relation"]
        if any(str(e.get("node_lo")) == node.id and str(e.get("node_hi")) == other.id and e.get("relation") == rel
               for e in self._edges(node.id)):
            return
        created = self.g.send("POST", "/edges", {"node_lo": node.id, "node_hi": other.id, "relation": rel})
        eid = str((created.get("edge") or created.get("data", {}).get("edge") or created).get("id") or "")
        if eid:
            self._undo.append(lambda: self.g.send("DELETE", f"/edges/{quote(eid, safe='')}"))
        node.record["e"].setdefault(rel, {})[_end_tag(other.ref[0], other.ref[1])] = self._mark(node)

    def _unlink(self, c: Dict[str, Any]) -> None:
        node = self._nodes[(c["_type"], c["key"])]
        other = self._nodes[(c["_target_type"], c["target"])]
        rel = c["relation"]
        for e in self._edges(node.id):
            if str(e.get("node_lo")) == node.id and str(e.get("node_hi")) == other.id and e.get("relation") == rel:
                self.g.send("DELETE", f"/edges/{quote(str(e['id']), safe='')}")
                lo, hi = node.id, other.id
                self._undo.append(lambda lo=lo, hi=hi: self.g.send("POST", "/edges",
                                                                   {"node_lo": lo, "node_hi": hi, "relation": rel}))
        ends = node.record["e"].get(rel, {})
        ends.pop(_end_tag(other.ref[0], other.ref[1]), None)
        self._mark(node)

    def _retire_node(self, c: Dict[str, Any]) -> None:
        """``in_source`` false: the node stays, with its history (direct_write's retire)."""
        node = self._nodes[(c["_type"], c["key"])]
        rows = node.facts.get("in_source", [])
        if any(str(r.get("value")) == "false" for r in rows):
            return
        created = self.g.send("POST", f"/nodes/{quote(node.id, safe='')}/facts",
                              self._fact_body(c["_type"], "in_source", "false"))
        fid = str((created.get("fact") or created).get("id") or "")
        if fid:
            self._undo.append(lambda: self.g.send("DELETE", f"/facts/{quote(fid, safe='')}"))
        for r in rows:
            self._close(r)
        self._mark(node)

    def _write_marks(self) -> None:
        for node in self._nodes.values():
            if not node.touched or node.id is None:
                continue
            text = _dump_record(node.record)
            nid = node.id
            if node.record_fact_id:
                fid = node.record_fact_id
                old = (node.facts.get(BN_FACT) or [{}])[-1].get("value")
                self.g.send("PATCH", f"/facts/{quote(fid, safe='')}", {"value": text})
                self._undo.append(lambda fid=fid, old=old: self.g.send("PATCH", f"/facts/{quote(fid, safe='')}",
                                                                      {"value": old}))
            else:
                created = self.g.send("POST", f"/nodes/{quote(nid, safe='')}/facts",
                                      self._fact_body(node.ref[0], BN_FACT, text))
                fid = str((created.get("fact") or created).get("id") or "")
                if fid:
                    self._undo.append(lambda fid=fid: self.g.send("DELETE", f"/facts/{quote(fid, safe='')}"))


def _parse_record(raw: Any) -> Dict[str, Any]:
    try:
        rec = raw if isinstance(raw, dict) else json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        rec = {}
    out: Dict[str, Any] = {"v": 1, "f": {}, "e": {}}
    if isinstance(rec, dict):
        for part in ("n", "u"):
            if rec.get(part):
                out[part] = rec[part]
        if isinstance(rec.get("f"), dict):
            out["f"] = dict(rec["f"])
        if isinstance(rec.get("e"), dict):
            out["e"] = {r: dict(v) for r, v in rec["e"].items() if isinstance(v, dict)}
    return out


def _dump_record(rec: Dict[str, Any]) -> str:
    out: Dict[str, Any] = {"v": 1}
    for part in ("n", "f", "u"):
        if rec.get(part):
            out[part] = rec[part]
    edges = {r: ends for r, ends in (rec.get("e") or {}).items() if ends}
    if edges:
        out["e"] = edges
    text = json.dumps(out, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if len(text) > FACT_VALUE_MAX:
        raise _StepFailed("brain_native_too_large")
    return text


def card_changes(view: Any, question_id: str, digest: str) -> Optional[List[Dict[str, Any]]]:
    """The open ``confirm_write`` card's changes, only if it is still the card the person approved: same question
    and the same digest. None otherwise (the route then writes nothing)."""
    if not isinstance(view, dict):
        return None
    q = view.get("open_question") or {}
    if not isinstance(q, dict) or q.get("kind") != "confirm_write":
        return None
    if str(q.get("question_id") or "") != str(question_id) or q.get("digest") != digest:
        return None
    changes = q.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 50:
        return None
    return changes
