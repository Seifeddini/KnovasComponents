"""Cortex-Quelle auf Basis der Knovas Knowledge Graph API.

Erfuellt denselben Vertrag wie ontology_store.OntologyStore (summary,
entities_for_type, entity_detail, corpus), holt die Daten aber aus
/secured/graph statt aus einer Fixture. Damit bleibt alles darueber -
Routen, JSON-Vertrag, Oberflaeche - unveraendert.

Abbildung (Knowledge_Graph_API.md):
    Typ                  -> node-type
    Entitaet             -> node
    Verbundene Entitaet  -> edge (node_lo/node_hi + relation)
    Beleg                -> Zuordnung (pointer) + lokal aufgeloester Wortlaut

Feldnamen werden tolerant gelesen: die Spezifikation zeigt die
Listen-Antworten nicht im Detail, deshalb akzeptiert jeder Zugriff mehrere
plausible Schreibweisen, statt bei der ersten Abweichung zu brechen.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 60
DEFAULT_MAX_CACHE_SUBJECTS = 64

#: The most nodes one type lists when it is opened in the star view (BB-01). A larger type says so (``cut``,
#: ``total``); the view grows from the nodes one opens, never from the whole type at once.
ENTITIES_PER_TYPE = 500

#: Marker whose mtime is the graph's generation, shared by every gunicorn
#: worker in this container.
#:
#: The cache below lives in one process. gunicorn runs several (--workers, 2 by
#: default), so a delete handled by worker A cleared A's cache and left B
#: serving its own copy for up to the TTL. The visible result was a graph that
#: disagreed with itself between reloads: a new type missing, a deleted node
#: still there, then gone, then back -- depending on which worker answered.
#:
#: The workers share a filesystem, so one file settles it without a second
#: service. Writes touch it; reads compare the mtime they cached against the
#: current one and refetch when it moved. One stat() per Cortex request, against
#: an export call over mTLS.
GENERATION_MARKER = os.environ.get(
    "ONTOLOGY_CACHE_MARKER", "/app/data/.cortex_graph_generation"
)


def _first(mapping: Dict[str, Any], *keys: str, default: Any = "") -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return default


def _node_id(node: Dict[str, Any]) -> str:
    return str(_first(node, "id", "node_id", "uuid"))


def _node_label(node: Dict[str, Any]) -> str:
    return str(_first(node, "name", "label", "title"))


def _node_type_id(node: Dict[str, Any]) -> str:
    value = _first(node, "node_type_id", "type_id", "node_type", "type")
    if isinstance(value, dict):                 # eingebettetes Typ-Objekt
        return str(_first(value, "id", "node_type_id", "uuid"))
    return str(value)


def _type_id(node_type: Dict[str, Any]) -> str:
    return str(_first(node_type, "id", "node_type_id", "uuid"))


def _type_label(node_type: Dict[str, Any]) -> str:
    return str(_first(node_type, "name", "label", "title"))


def _edge_ends(edge: Dict[str, Any]) -> Optional[tuple]:
    """(src, dst, predicate) einer Kante; None wenn unbrauchbar."""
    src = str(_first(edge, "node_lo", "source", "src", "from_node_id"))
    dst = str(_first(edge, "node_hi", "target", "dst", "to_node_id"))
    predicate = str(_first(edge, "relation", "predicate", "label", "type"))
    if not src or not dst or not predicate:
        return None
    return src, dst, predicate


def _name_edges(edges: List[Dict[str, Any]],
                relation_types: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Kanten ohne Relationsnamen den Namen ihres Relationstyps geben.

    Kanten, die schon einen Namen tragen, bleiben unveraendert; eine Kante,
    deren Typ unbekannt ist, bleibt namenlos (und faellt in _edge_ends weg).
    """
    names: Dict[str, str] = {}
    for rt in relation_types or []:
        if not isinstance(rt, dict):
            continue
        rid = str(_first(rt, "id", "relation_type_id"))
        name = str(_first(rt, "name", "label", "inverse_name"))
        if rid and name:
            names[rid] = name
    out: List[Dict[str, Any]] = []
    for edge in edges or []:
        if not isinstance(edge, dict):
            continue
        if _first(edge, "relation", "predicate", "label", "type"):
            out.append(edge)
            continue
        name = names.get(str(edge.get("relation_type_id") or ""))
        out.append({**edge, "relation": name} if name else edge)
    return out


def _pointers_of(node_detail: Dict[str, Any]) -> List[str]:
    """Dokument-Pointer eines Knotens aus seinen Zuordnungen."""
    out: List[str] = []
    for key in ("assignments", "knowledge", "documents", "pointers"):
        value = node_detail.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, str):
                pointer = item
            elif isinstance(item, dict):
                pointer = str(_first(item, "pointer", "identifier", "document_id"))
            else:
                continue
            if pointer and pointer not in out:
                out.append(pointer)
        if out:
            break
    return out


def _map_count(value: Any) -> tuple:
    """(number, text) of a map count: the Core writes counts above 1,000 as ">1000"."""
    if isinstance(value, bool):
        return 0, None
    if isinstance(value, int):
        return value, None
    text = str(value or "").strip()
    if text.startswith(">"):
        try:
            return int(text[1:]) + 1, text
        except ValueError:
            return 0, text
    try:
        return int(text), None
    except ValueError:
        return 0, None


def _map_names(value: Any) -> List[str]:
    """A map relation's from or to types: a list of names, or the same comma-separated."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [str(item).strip() for item in items if str(item).strip()]


def _map_rows(answer: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    """One table of a map answer as objects, whether the Core sent objects or the compact ``cols``/``rows``."""
    table = answer.get(key)
    if isinstance(table, list):
        return [row for row in table if isinstance(row, dict)]
    if isinstance(table, dict) and isinstance(table.get("cols"), list) and isinstance(table.get("rows"), list):
        cols = table["cols"]
        return [dict(zip(cols, row)) for row in table["rows"] if isinstance(row, list)]
    return []


def summary_from_map(answer: Any) -> Optional[Dict[str, Any]]:
    """The star view's summary from ``GET /secured/graph/map?counts=1`` (BB-01): the ontology's types with their
    counts, and its relation definitions as type pairs. Reads no node and no edge. None when there is no map."""
    if not isinstance(answer, dict):
        return None
    rows = _map_rows(answer, "types")
    if not rows:
        return None
    types: List[Dict[str, Any]] = []
    id_by_name: Dict[str, str] = {}
    for row in rows:
        tid = str(_first(row, "id"))
        name = str(_first(row, "name")) or tid
        if not tid:
            continue
        count, text = _map_count(row.get("count"))
        entry: Dict[str, Any] = {"id": tid, "label": name, "count": count}
        if text:
            entry["count_text"] = text
        types.append(entry)
        id_by_name.setdefault(name, tid)
    relations: Dict[tuple, int] = {}
    for row in _map_rows(answer, "relations"):
        predicate = str(_first(row, "name"))
        if not predicate:
            continue
        count, _text = _map_count(row.get("count"))
        for src_name in _map_names(row.get("from_types")):
            for dst_name in _map_names(row.get("to_types")):
                src, dst = id_by_name.get(src_name), id_by_name.get(dst_name)
                if src and dst:
                    relations[(src, predicate, dst)] = count
    return {"types": types,
            "relations": [{"src": s, "predicate": p, "dst": d, "count": c}
                          for (s, p, d), c in sorted(relations.items())]}


class GraphOntologySource:
    """Lesende Cortex-Quelle gegen /secured/graph.

    Der Topologie-Export traegt Typen, Knoten und Kanten in einem Aufruf und
    wird kurz zwischengespeichert - das haelt die Zahl der Anfragen klein
    (die Secure-API begrenzt sie deutlich).
    """

    #: How long a failed whole-graph export keeps the source on the list routes.
    EXPORT_RETRY_SECONDS = 600

    def __init__(self, client: Any,
                 text_resolver: Any = None,
                 ttl_seconds: int = DEFAULT_TTL_SECONDS,
                 max_cache_subjects: int = DEFAULT_MAX_CACHE_SUBJECTS,
                 now: Optional[Callable[[], float]] = None,
                 marker_path: Optional[str] = None):
        self._client = client
        self._text = text_resolver
        # A client that offers the map reads the Brain in parts (BB-01): the map for the types, one type's nodes
        # when it is opened, one node's neighbours when it is clicked. Without it, the whole-graph export as before.
        self._light = callable(getattr(client, "graph_map", None))
        self._ttl = max(0, int(ttl_seconds))
        self._max_cache_subjects = max(1, int(max_cache_subjects))
        self._now = now or time.time
        # Keyed by subject id when a principal broker is present; "" is the
        # identity-off / no-broker slot (one cache for the worker, as before).
        # (cached_at, last_access, payload) — expiry uses cached_at; LRU uses last_access
        # (cached_at, last_access, payload, generation)
        self._export_by_subject: Dict[str, tuple[float, float, Dict[str, Any], int]] = {}
        self._export_lock = threading.Lock()
        self._marker = marker_path or GENERATION_MARKER
        # When the export route last failed, the lists are read instead until
        # this moment (EXPORT_RETRY_SECONDS after the failure).
        self._export_unavailable_until: float = 0.0
        self.warnings: List[str] = []

    # -- Topologie ------------------------------------------------------

    def _export_cache_key(self) -> Optional[str]:
        """Cache slot for this request, or None to skip caching.

        Identity-off / no broker keeps a single worker-wide slot (""). With a
        broker, the slot is the authenticated subject's id so User B cannot
        be served User A's brokered graph. A configured broker with no user
        skips the cache entirely — there is no subject to key, and sharing
        another user's payload would be the bug this exists to close.
        """
        broker = getattr(self._client, "_principal_broker", None)
        if broker is None:
            return ""
        current_user = getattr(broker, "current_user", None)
        user = current_user() if callable(current_user) else None
        if user is None:
            return None
        return str(user.id)

    def _generation(self) -> int:
        """Current generation, or 0 when the marker does not exist yet.

        Never raises: a missing or unreadable marker means "cannot tell", and
        the honest answer to that is to refetch rather than to serve something
        possibly stale.
        """
        try:
            return os.stat(self._marker).st_mtime_ns
        except OSError:
            return 0

    def _bump_generation(self) -> None:
        """Announce a write to the other workers.

        Best effort on purpose. If the marker cannot be written -- a read-only
        volume, a missing directory -- the cache simply behaves as it did
        before, which is stale for at most the TTL. That is worth a warning,
        not a failed deletion: the write against Knovas has already happened.
        """
        try:
            os.makedirs(os.path.dirname(self._marker) or ".", exist_ok=True)
            with open(self._marker, "a"):
                pass
            os.utime(self._marker, None)
        except OSError as exc:
            logger.warning(
                "Cortex-Cachemarke %s nicht schreibbar (%s). Andere Worker sehen "
                "die Aenderung erst nach Ablauf der TTL.", self._marker, exc,
            )

    def _evict_stale_export_cache(self, now: float) -> None:
        """Drop expired entries and enforce a small LRU cap.

        Caller holds ``_export_lock``. Snapshot ``.items()`` and ``pop(..., None)``
        so a concurrent Cortex request cannot KeyError or raise RuntimeError
        mid-iteration.
        """
        if not self._export_by_subject:
            return
        if self._ttl > 0:
            stale = [
                key
                for key, entry in list(self._export_by_subject.items())
                if now - entry[0] >= self._ttl
            ]
            for key in stale:
                self._export_by_subject.pop(key, None)
        while len(self._export_by_subject) > self._max_cache_subjects:
            snapshot = list(self._export_by_subject.items())
            if not snapshot:
                break
            oldest_key = min(snapshot, key=lambda item: item[1][1])[0]
            self._export_by_subject.pop(oldest_key, None)

    def _export(self) -> Dict[str, Any]:
        key = self._export_cache_key()
        now = self._now()
        generation = self._generation()
        if key is not None and self._ttl > 0:
            with self._export_lock:
                self._evict_stale_export_cache(now)
                hit = self._export_by_subject.get(key)
                # Fresh enough AND from the generation still current. The second
                # half is what another worker's write invalidates: without it
                # this branch happily served a graph that no longer exists.
                if hit is not None and now - hit[0] < self._ttl and hit[3] == generation:
                    self._export_by_subject[key] = (hit[0], now, hit[2], hit[3])
                    return hit[2]
        from knovas_client import GraphError, _graph_payload_list

        # The whole-graph export fails on a large tenant (the Knovas tenant
        # answers 500 on GET /secured/graph, 2026-11-05). The three list routes
        # carry the same topology, as the views read it; so a failed export is
        # not the end of the page but the start of the slower path, and it is
        # not asked again for a while: every miss would otherwise wait for the
        # same 500 before reading the lists.
        raw: Dict[str, Any] = {}
        if now >= self._export_unavailable_until:
            try:
                raw = self._client.graph_export() or {}
            except (GraphError, requests.exceptions.RequestException) as exc:
                self._export_unavailable_until = now + self.EXPORT_RETRY_SECONDS
                logger.warning(
                    "Cortex: Topologie-Export /secured/graph nicht verfuegbar (%s). Typen, Knoten "
                    "und Kanten werden einzeln gelesen; der Export wird in %d s wieder versucht.",
                    exc, self.EXPORT_RETRY_SECONDS,
                )
        node_types = _graph_payload_list(raw.get("node_types") or raw,
                                         "node_types", "nodeTypes", "types")
        nodes = _graph_payload_list(raw.get("nodes") or raw, "nodes")
        edges = _graph_payload_list(raw.get("edges") or raw, "edges")
        # Der Export ist nicht in jeder Ausbaustufe vollstaendig - fehlende
        # Teile einzeln nachholen, statt mit einem leeren Graphen dazustehen.
        if not node_types:
            node_types = self._client.graph_node_types()
        if not nodes:
            nodes = self._client.graph_nodes()
        if not edges:
            edges = self._client.graph_edges()
        # Der Graph-Store-Export (seit 2026-10-24) traegt an einer Kante nur
        # relation_type_id, keinen Namen; der Name steht in relation_types.
        # Ohne Namen wuerde _edge_ends jede Kante verwerfen - also hier
        # aufloesen, und wenn das nicht reicht, die Kantenroute fragen, die
        # den Namen weiterhin liefert.
        edges = _name_edges(edges, _graph_payload_list(raw.get("relation_types") or [], "relation_types"))
        if edges and not any(_edge_ends(e) for e in edges):
            edges = self._client.graph_edges()
        data = {"node_types": node_types, "nodes": nodes, "edges": edges}
        if key is not None and self._ttl > 0:
            with self._export_lock:
                # Store the generation read *before* the fetch. A write that
                # lands while the export is in flight then bumps past it, and
                # the next read refetches instead of trusting a payload that
                # may predate that write.
                self._export_by_subject[key] = (now, now, data, generation)
                self._evict_stale_export_cache(now)
        return data

    def summary(self) -> Dict[str, Any]:
        if self._light:
            from knovas_client import GraphError

            try:
                mapped = summary_from_map(self._client.graph_map(counts=True))
            except (GraphError, requests.exceptions.RequestException) as exc:
                mapped = None
                logger.warning("Cortex: the Brain's map /secured/graph/map did not answer (%s); the summary reads "
                               "the topology instead.", exc)
            if mapped is not None:
                return mapped
        data = self._export()
        nodes = data["nodes"]
        type_by_node = {_node_id(n): _node_type_id(n) for n in nodes}

        counts: Dict[str, int] = {}
        for node in nodes:
            counts[_node_type_id(node)] = counts.get(_node_type_id(node), 0) + 1

        types = []
        for node_type in data["node_types"]:
            tid = _type_id(node_type)
            if not tid:
                continue
            entry = {"id": tid, "label": _type_label(node_type) or tid,
                     "count": counts.get(tid, 0)}
            icon = str(node_type.get("icon") or "").strip().lower()
            if icon:
                entry["icon"] = icon
            types.append(entry)

        # Typ-Ebene: Kanten zwischen Instanzen zu Typ-Paaren verdichten.
        known = {t["id"] for t in types}
        aggregated: Dict[tuple, int] = {}
        for edge in data["edges"]:
            ends = _edge_ends(edge)
            if ends is None:
                continue
            src, dst, predicate = ends
            src_type, dst_type = type_by_node.get(src), type_by_node.get(dst)
            if src_type not in known or dst_type not in known:
                continue
            key = (src_type, predicate, dst_type)
            aggregated[key] = aggregated.get(key, 0) + 1

        relations = [{"src": s, "predicate": p, "dst": d, "count": c}
                     for (s, p, d), c in sorted(aggregated.items())]
        return {"types": types, "relations": relations}

    def entities_for_type(self, type_id: str) -> Dict[str, Any]:
        want = str(type_id or "").strip()
        if self._light and want:
            nodes = [n for n in self._client.graph_nodes(node_type_id=want) if _node_type_id(n) == want]
            nodes.sort(key=lambda n: (_node_label(n) or _node_id(n)).casefold())
            entities = [{"id": _node_id(n), "label": _node_label(n) or _node_id(n), "type": want,
                         "doc_count": self._doc_count(n)} for n in nodes[:ENTITIES_PER_TYPE]]
            return {"entities": entities, "total": len(nodes), "cut": len(nodes) > ENTITIES_PER_TYPE}
        entities = []
        for node in self._export()["nodes"]:
            if want and _node_type_id(node) != want:
                continue
            entities.append({
                "id": _node_id(node),
                "label": _node_label(node) or _node_id(node),
                "type": _node_type_id(node),
                "doc_count": self._doc_count(node),
            })
        return {"entities": entities}

    @staticmethod
    def _doc_count(node: Dict[str, Any]) -> int:
        for key in ("document_count", "doc_count", "assignment_count"):
            if isinstance(node.get(key), int):
                return int(node[key])
        pointers = _pointers_of(node)
        return len(pointers)

    # -- Detail ---------------------------------------------------------

    def entity_detail(self, entity_id: str) -> Optional[Dict[str, Any]]:
        detail = self._client.graph_node(entity_id)
        if not detail:
            return None
        node = detail.get("node") if isinstance(detail.get("node"), dict) else detail
        entity = {
            "id": _node_id(node) or str(entity_id),
            "label": _node_label(node) or str(entity_id),
            "type": _node_type_id(node),
            "description": str(node.get("description") or "").strip(),
            "doc_count": self._doc_count(node) or self._doc_count(detail),
        }

        if self._light:
            return {"entity": entity, "relations": self._neighbour_relations(entity["id"]),
                    "evidence": self._evidence(detail, node, entity["label"])}

        data = self._export()
        label_by_id = {_node_id(n): _node_label(n) for n in data["nodes"]}
        type_by_id = {_node_id(n): _node_type_id(n) for n in data["nodes"]}
        relations = []
        for edge in data["edges"]:
            ends = _edge_ends(edge)
            if ends is None:
                continue
            src, dst, predicate = ends
            if src == entity["id"]:
                other, direction = dst, "out"
            elif dst == entity["id"]:
                other, direction = src, "in"
            else:
                continue
            if other not in label_by_id:
                continue
            relations.append({
                "predicate": predicate,
                "direction": direction,
                "target": {"id": other, "label": label_by_id[other] or other,
                           "type": type_by_id.get(other, "")},
            })

        return {"entity": entity, "relations": relations,
                "evidence": self._evidence(detail, node, entity["label"])}

    def _neighbour_relations(self, entity_id: str) -> List[Dict[str, Any]]:
        """One node's relations from its neighbours (``GET /secured/graph/nodes/<id>/neighbors``, one hop, with
        edges): what the star view grows by when a node is clicked (BB-01)."""
        answer = self._client.graph_neighbors(entity_id, depth=1, include_edges=True) or {}
        by_id = {_node_id(n): n for n in answer.get("neighbors") or [] if isinstance(n, dict)}
        relations = []
        for edge in answer.get("edges") or []:
            ends = _edge_ends(edge) if isinstance(edge, dict) else None
            if ends is None:
                continue
            src, dst, predicate = ends
            if src == entity_id:
                other, direction = dst, "out"
            elif dst == entity_id:
                other, direction = src, "in"
            else:
                continue
            neighbour = by_id.get(other)
            if neighbour is None:
                continue
            relations.append({
                "predicate": predicate,
                "direction": direction,
                "target": {"id": other, "label": _node_label(neighbour) or other,
                           "type": _node_type_id(neighbour)},
            })
        return relations

    def _evidence(self, detail: Dict[str, Any], node: Dict[str, Any],
                  label: str) -> List[Dict[str, Any]]:
        """Belege aus den zugeordneten Dokumenten.

        Die API nennt nur den Pointer. Seite und Wortlaut kommen aus der
        lokalen Aufloesung; findet sie keine woertliche Erwaehnung, bleibt
        das Zitat leer - erfunden wird nichts.
        """
        pointers = _pointers_of(detail) or _pointers_of(node)
        evidence = []
        for pointer in pointers:
            page, quote = 1, ""
            if self._text is not None:
                found = self._text.find_mention(pointer, label)
                if found:
                    page, quote = found
            evidence.append({
                "document": {"path": pointer, "title": _title_for(pointer)},
                "page": page,
                "quote": quote,
            })
        return evidence

    # -- Kuratieren -----------------------------------------------------
    # Der Graph ist client-kuratiert: Knovas leitet Knoten und Relationen
    # nicht selbst ab, wir legen sie an. Darauf setzen die automatischen
    # Teile (Filter, Identifiers) erst auf.

    def _invalidate(self) -> None:
        """Drop this worker's copy and tell the others to drop theirs.

        The bump comes first and is unconditional: it must happen even when
        this process has nothing cached (key is None for a brokered client
        without a signed-in user), because the stale copy that matters is in
        another worker.
        """
        self._bump_generation()
        key = self._export_cache_key()
        if key is None:
            return
        with self._export_lock:
            self._export_by_subject.pop(key, None)

    def create_type(self, label: str) -> Optional[Dict[str, Any]]:
        """POST /secured/graph/node-types - Typ-Vokabular erweitern."""
        label = " ".join(str(label or "").split())
        if not label:
            return None
        for existing in self._export()["node_types"]:
            if _type_label(existing).lower() == label.lower():
                return {"id": _type_id(existing), "label": _type_label(existing),
                        "count": 0}
        created = self._client.graph_create_node_type(label)
        if not created:
            return None
        node_type = (created.get("node_type") if isinstance(created.get("node_type"), dict)
                     else created)
        self._invalidate()
        return {"id": _type_id(node_type), "label": _type_label(node_type) or label,
                "count": 0}

    def create_entity(self, label: str, type_id: str) -> Optional[Dict[str, Any]]:
        label = " ".join(str(label or "").split())
        if not label:
            return None
        created = self._client.graph_create_node(label, node_type_id=str(type_id or "") or None)
        if not created:
            return None
        node = created.get("node") if isinstance(created.get("node"), dict) else created
        self._invalidate()
        return {"id": _node_id(node), "label": _node_label(node) or label,
                "type": _node_type_id(node) or str(type_id or ""), "doc_count": 0}

    def create_relation(self, src: str, predicate: str,
                        dst: str) -> Optional[Dict[str, Any]]:
        predicate = " ".join(str(predicate or "").split())
        src, dst = str(src or "").strip(), str(dst or "").strip()
        if not predicate or not src or not dst or src == dst:
            return None
        created = self._client.graph_create_edge(node_lo=src, node_hi=dst,
                                                 relation=predicate)
        if not created:
            return None
        self._invalidate()
        return {"src": src, "predicate": predicate, "dst": dst}

    def create_type_relation(self, src: str, predicate: str,
                             dst: str) -> Optional[Dict[str, Any]]:
        """Vorgabe auf Typebene: in dieser Ansicht bewusst weiterhin nicht.

        Die API kennt keine Kante zwischen Typen. Naheliegend waere ein
        Schema-Attribut vom Typ entity_ref auf dem Quelltyp; mit
        target_node_type_id traegt es inzwischen auch den Zieltyp - dieses
        Feld ist serverseitig aber noch nicht ausgerollt. summary() baut
        relations ausserdem ausschliesslich aus verdichteten Kanten, also nie
        mit count 0. Eine Linie, die beim naechsten Laden verschwindet, waere
        ein gebrochenes Versprechen - deshalb None, die Route antwortet mit
        400 und die Oberflaeche zeichnet nichts.

        Abgeloest wird das nicht hier, sondern von der Typ-Werkstatt der
        Werkbank (Task E4): sie legt die Vorgabe ueber den Schema-Endpunkt an
        und zeigt sie auch an. Diese Methode bleibt nur bestehen, weil
        ontology.js die Route noch aufruft.
        """
        return None

    def delete_type_relation(self, src: str, predicate: str, dst: str) -> bool:
        """Attribut anhand seines Namens auf dem Quelltyp suchen und loeschen.

        Der Zieltyp (dst) laesst sich im Schema nicht hinterlegen und damit
        auch nicht pruefen - eine bekannte Grenze der API, siehe
        create_type_relation. Gleichnamige Attribute verschiedener Zieltypen
        sind hier also nicht unterscheidbar.
        """
        predicate = " ".join(str(predicate or "").split())
        for node_type in self._export()["node_types"]:
            if _type_id(node_type) != str(src):
                continue
            for attribut in node_type.get("schema") or node_type.get("attributes") or []:
                if not isinstance(attribut, dict):
                    continue
                if str(_first(attribut, "name", "label")) != predicate:
                    continue
                attribut_id = str(_first(attribut, "id", "attribute_id"))
                if not attribut_id:
                    return False        # keine leere Kennung an die API
                ok = self._client.graph_deprecate_schema_attribute(
                    src, attribut_id) is not None
                if ok:
                    self._invalidate()
                return ok
        return False

    def delete_relation(self, src: str, predicate: str, dst: str) -> bool:
        """Passende Kante suchen und loeschen.

        Gerichtet wie gezeichnet: nur die Kante von src nach dst wird
        getroffen, nicht die Gegenrichtung. Sonst loeschte ein Klick auf
        eine Linie eine andere als die gezeigte.
        """
        predicate = " ".join(str(predicate or "").split())
        for edge in self._export()["edges"]:
            enden = _edge_ends(edge)
            if enden is None:
                continue
            e_src, e_dst, e_pred = enden
            passt = (e_pred == predicate
                     and e_src == str(src) and e_dst == str(dst))
            if not passt:
                continue
            edge_id = str(_first(edge, "id", "edge_id", "uuid"))
            if not edge_id:
                return False
            ok = self._client.graph_delete_edge(edge_id) is not None
            if ok:
                self._invalidate()
            return ok
        return False

    def update_type(self, type_id: str, label: str) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/node-types/<id> — Name des Typs."""
        label = " ".join(str(label or "").split())
        type_id = str(type_id or "").strip()
        if not label or not type_id:
            return None
        updated = self._client.graph_update_node_type(type_id, name=label)
        if not updated:
            return None
        node_type = (updated.get("node_type") if isinstance(updated.get("node_type"), dict)
                     else updated)
        self._invalidate()
        return {"id": _type_id(node_type) or type_id,
                "label": _type_label(node_type) or label}

    def update_entity(self, entity_id: str, label: Optional[str] = None,
                      description: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """PATCH /secured/graph/nodes/<id> — Name und Beschreibung."""
        entity_id = str(entity_id or "").strip()
        fields: Dict[str, Any] = {}
        if label is not None:
            label = " ".join(str(label).split())
            if not label:
                return None
            fields["name"] = label
        if description is not None:
            fields["description"] = " ".join(str(description).split())
        if not entity_id or not fields:
            return None
        updated = self._client.graph_update_node(entity_id, **fields)
        if not updated:
            return None
        node = updated.get("node") if isinstance(updated.get("node"), dict) else updated
        self._invalidate()
        return {
            "id": _node_id(node) or entity_id,
            "label": _node_label(node) or fields.get("name") or "",
            "type": _node_type_id(node),
            "description": str(node.get("description") or fields.get("description") or ""),
            "doc_count": self._doc_count(node),
        }

    def delete_entity(self, entity_id: str) -> bool:
        """DELETE auf den Knoten; die API kaskadiert Zuordnungen und Kanten."""
        if not str(entity_id or "").strip():
            return False
        ok = self._client.graph_delete_node(entity_id) is not None
        if ok:
            self._invalidate()
        return ok

    def delete_type(self, type_id: str) -> bool:
        if not str(type_id or "").strip():
            return False
        ok = self._client.graph_delete_node_type(type_id) is not None
        if ok:
            self._invalidate()
        return ok

    def corpus(self) -> Dict[str, Any]:
        """Anzahl unterschiedlicher Dokumente ueber alle Knoten."""
        pointers = set()
        for node in self._export()["nodes"]:
            pointers.update(_pointers_of(node))
        return {"documents": len(pointers)} if pointers else {}


def _title_for(pointer: str) -> str:
    """Lesbarer Titel aus einem Pointer (Dateiname ohne Endung)."""
    base = str(pointer or "").replace("\\", "/").rstrip("/").split("/")[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return stem or str(pointer)
