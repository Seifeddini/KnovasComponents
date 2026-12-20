"""demo_access.py against an in-process stand-in for the Core routes it uses (no network, no certificate)."""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import demo_access as da  # noqa: E402

TENANT = "11111111-2222-4333-8444-555555555555"


def uid(n: int) -> str:
    return str(uuid.UUID(int=n))


class Response:
    def __init__(self, status: int, data=None, headers=None):
        self.status_code, self._data, self.headers = status, data, headers or {}

    def json(self):
        if self._data is None:
            raise ValueError("no body")
        return self._data


class Crash(BaseException):
    """The tool's process dies here (not an Exception: nothing in the tool may catch it)."""


class FakeCore:
    """The routes of the secure API the tool uses, over plain dicts. `fail` holds answers to give first:
    (method, path part, status, error_code, times). With `patch_supported = False` it is a Brain on the graph
    store: the groups of an existing node cannot be changed, only given at its creation. Deleting a node takes its
    facts, edges and filings with it. `crash_at` = (method, path part, n, "before" | "after") raises Crash at the
    n-th such call, before it runs or after it ran (its answer is lost)."""

    def __init__(self):
        self.n = 1000
        self.groups: dict[str, dict] = {}
        self.types: dict[str, str] = {}
        self.attrs: dict[str, dict[str, str]] = {}         # type id -> attribute id -> name
        self.nodes: dict[str, dict] = {}
        self.facts: dict[str, list[dict]] = {}
        self.edges: list[dict] = []
        self.assignments: dict[str, list[str]] = {}
        self.documents: dict[str, dict] = {}
        self.fail: list[list] = []
        self.calls: list[tuple[str, str]] = []
        self.patch_supported = True
        self.delete_link_limit: int | None = None        # the graph store: a node with more facts than this is not deleted
        self.identifiers: dict[str, list[dict]] = {}
        self.filters: dict[str, list[dict]] = {}
        self.write_rules: dict[str, list[str]] = {}
        self.evidence: dict[str, list[dict]] = {}          # fact id -> links
        self.proposals: list[dict] = []
        self.refusing_attributes: set[str] = set()         # attribute ids that answer 400 to any value
        self.crash_at: list | None = None
        self.clock = 0
        self.admin = self.group("tenant-admin", None, is_admin=True)
        self.everyone = self.group("everyone", None, is_everyone=True)

    # -- building the tenant ---------------------------------------------------------------------------------------
    def new_id(self) -> str:
        self.n += 1
        return uid(self.n)

    def group(self, name, parent, **flags) -> str:
        gid = self.new_id()
        self.groups[gid] = {"group_id": gid, "name": name, "parent": parent, "is_admin": False, "is_everyone": False,
                            **flags}
        return gid

    def node_type(self, name: str) -> str:
        tid = self.new_id()
        self.types[name] = tid
        self.attrs[tid] = {self.new_id(): "key"}
        return tid

    def node(self, type_name: str, key: str, name: str | None = None, facts: dict | None = None,
             label: bool = True) -> str:
        nid = self.new_id()
        tid = self.types[type_name]
        self.nodes[nid] = self.node_row(nid, name or key, tid)
        key_attr = next(a for a, n in self.attrs[tid].items() if n == "key")
        self.facts[nid] = [self.fact_row(nid, key, attribute_id=key_attr, label="key" if label else None)]
        for fact, value in (facts or {}).items():
            self.facts[nid].append(self.fact_row(nid, value, label=fact))
        return nid

    def tick(self) -> str:
        self.clock += 1
        return f"2026-12-01T10:00:00.{self.clock:06d}+00:00"

    def node_row(self, nid, name, tid, description=None, groups=()) -> dict:
        return {"id": nid, "name": name, "node_type_id": tid, "description": description, "valid_to": None,
                "derived_from_filter_id": None, "access_group_ids": sorted(groups), "created_at": self.tick()}

    def fact_row(self, nid, value, attribute_id=None, label=None, **more) -> dict:
        return {"id": self.new_id(), "node_id": nid, "attribute_id": attribute_id, "label": label, "value": value,
                "curation_status": "manual", "confidence": None, "valid_from": None, "valid_to": None,
                "provenance_pointer": None, "provenance_chunk_id": None, "access_group_ids": [],
                "created_at": self.tick(), **more}

    def fact(self, nid: str, label: str, value, **more) -> dict:
        row = self.fact_row(nid, value, label=label, **more)
        self.facts[nid].append(row)
        return row

    def edge(self, src: str, relation: str, dst: str, groups=()) -> str:
        eid = self.new_id()
        self.edges.append({"id": eid, "node_lo": src, "node_hi": dst, "relation": relation, "edge_source": "manual",
                           "source_fact_id": None, "source_filter_id": None, "access_group_ids": sorted(groups)})
        return eid

    def by_key(self, key: str) -> str:
        """The id of the node whose key fact is `key`."""
        return next(nid for nid, rows in self.facts.items() if nid in self.nodes
                    and any((r["label"] == "key" or r["attribute_id"]) and r["value"] == key for r in rows))

    def picture(self, node_id: str) -> dict:
        """A node as a reader sees it, without ids: what a re-creation must leave the same."""
        node = self.nodes[node_id]
        key_of = lambda nid: next(r["value"] for r in self.facts[nid] if r["label"] == "key" or r["attribute_id"])  # noqa: E731
        return {"name": node["name"], "type": node["node_type_id"], "description": node["description"],
                "valid_to": node["valid_to"],
                "facts": [(r["attribute_id"], r["label"], r["value"], r["valid_from"], r["valid_to"], r["curation_status"],
                           r["provenance_pointer"], tuple(r["access_group_ids"])) for r in self.facts[node_id]],
                "edges": sorted((e["relation"], key_of(e["node_lo"]), key_of(e["node_hi"]), tuple(e["access_group_ids"]))
                                for e in self.edges if node_id in (e["node_lo"], e["node_hi"])),
                "filings": sorted(self.assignments.get(node_id, [])),
                "write_rule": self.write_rules.get(node_id, [])}

    def document(self, pointer: str, groups=(), folder: str = "__acl_folder_none__") -> None:
        self.documents[pointer] = {"pointer": pointer, "pointers": [pointer], "document_uuid": self.new_id(),
                                   "access_groups": list(groups), "acl_folder_id": folder}

    # -- the session the tool talks to -----------------------------------------------------------------------------
    def request(self, method, url, params=None, json=None, timeout=None):  # noqa: A002 - requests' own name
        path = urlparse(url).path.lstrip("/")
        self.calls.append((method, path))
        crash = self.crash_at
        if crash and crash[0] == method and crash[1] in path:
            crash[2] -= 1
            if crash[2] == 0:
                self.crash_at = None
                if crash[3] == "after":
                    self.route(method, path, params or {}, json or {})
                raise Crash()
        for rule in self.fail:
            if rule[0] == method and rule[1] in path and rule[4] > 0:
                rule[4] -= 1
                if rule[2] == "drop":
                    raise ConnectionError("dropped")
                return Response(rule[2], {"status": "error", "error_code": rule[3]}, {"Retry-After": "0"})
        return self.route(method, path, params or {}, json or {})

    def tree(self, parent=None):
        return [{"group_id": g["group_id"], "name": g["name"], "is_admin": g["is_admin"],
                 "is_everyone": g["is_everyone"], "children": self.tree(g["group_id"])}
                for g in self.groups.values() if g["parent"] == parent]

    def resolve_groups(self, raw):
        by_name = {g["name"].casefold(): gid for gid, g in self.groups.items()}
        out = []
        for g in raw:
            gid = g if g in self.groups else by_name.get(str(g).casefold())
            if gid is None:
                return None
            out.append(gid)
        return sorted(set(out))

    def route(self, method, path, params, body):
        parts = path.split("/")
        if path == "secured/access_groups" and method == "GET":
            return Response(200, {"status": "success", "groups": self.tree(), "epoch": 1})
        if path == "secured/access_groups" and method == "POST":
            if any(g["name"].casefold() == body["name"].casefold() for g in self.groups.values()):
                return Response(409, {"error_code": "duplicate_group_name"})
            parent = body.get("parent")
            if parent is not None and parent not in self.groups:
                return Response(404, {"error_code": "unknown_group"})
            gid = self.group(body["name"], parent)
            return Response(201, {"status": "success", "group_id": gid, "name": body["name"], "parent_id": parent})
        if path.startswith("secured/access_groups/") and method == "DELETE":
            gid = parts[-1]
            if any(g["parent"] == gid for g in self.groups.values()):
                return Response(409, {"error_code": "group_not_empty"})
            del self.groups[gid]
            return Response(204)
        if path == "secured/graph/node-types" and method == "POST":
            ids = self.resolve_groups(body.get("required_groups") or [])
            tid = self.node_type(body["name"])
            self.attrs[tid] = {}
            self.type_groups = {**getattr(self, "type_groups", {}), tid: ids}
            return Response(201, {"node_type": {"id": tid, "name": body["name"], "access_group_ids": ids}})
        if path == "secured/graph/node-types":
            return Response(200, {"node_types": [{"id": tid, "name": name,
                                                  "access_group_ids": getattr(self, "type_groups", {}).get(tid, [])}
                                                 for name, tid in self.types.items()]})
        if path.startswith("secured/graph/node-types/") and path.endswith("/schema") and method == "POST":
            aid = self.new_id()
            self.attrs[parts[-2]][aid] = body["name"]
            return Response(201, {"attribute": {"id": aid, "name": body["name"]}})
        if path.startswith("secured/graph/node-types/") and path.endswith("/schema"):
            return Response(200, {"attributes": [{"id": a, "name": n} for a, n in self.attrs[parts[-2]].items()]})
        if path == "secured/graph/nodes" and method == "GET":
            retired = params.get("include_retired") == "true"
            rows = [n for n in self.nodes.values()
                    if params.get("node_type_id") in (None, n["node_type_id"])
                    and (not params.get("q") or params["q"].lower() in n["name"].lower())
                    and (retired or not n["valid_to"] or n["valid_to"] > "2026-12-20")]
            return Response(200, {"nodes": [dict(n) for n in rows]})
        if path == "secured/graph/nodes" and method == "POST":
            ids = self.resolve_groups(body.get("required_groups") or [])
            if ids is None or body.get("node_type_id") not in self.attrs or not (body.get("name") or "").strip():
                return Response(404, {"error_code": "not_found"})
            nid = self.new_id()
            self.nodes[nid] = self.node_row(nid, body["name"].strip(), body["node_type_id"], body.get("description"), ids)
            self.facts[nid] = []
            return Response(201, {"node": dict(self.nodes[nid])})
        if path.startswith("secured/graph/nodes/") and len(parts) == 5:
            nid, what = parts[3], parts[4]
            if nid not in self.nodes:
                return Response(404, {"error_code": "not_found"})
            if what == "facts" and method == "GET":
                return Response(200, {"facts": [dict(f) for f in self.facts[nid]]})
            if what == "facts" and method == "POST":
                if "value" not in body or not (body.get("label") or body.get("attribute_id")):
                    return Response(400, {"error_code": "validation_error"})
                if body.get("attribute_id") in self.refusing_attributes:
                    return Response(400, {"error_code": "fact_validation"})
                ids = self.resolve_groups(body.get("required_groups") or [])
                row = self.fact_row(nid, body["value"], body.get("attribute_id"), body.get("label"),
                                    valid_from=body.get("valid_from"), valid_to=body.get("valid_to"),
                                    provenance_pointer=body.get("provenance_pointer"),
                                    provenance_chunk_id=body.get("provenance_chunk_id"), access_group_ids=ids)
                self.facts[nid].append(row)
                return Response(201, {"fact": dict(row)})
            if what == "trust":
                raise AssertionError("the trust of a node's facts is read at .../facts/trust")
            if what == "knowledge" and method == "POST":
                if body["pointer"] not in self.assignments.setdefault(nid, []):
                    self.assignments[nid].append(body["pointer"])
                return Response(201, {"assignment": {"pointer": body["pointer"], "status": "active"}})
            if what == "identifiers" and method == "GET":
                return Response(200, {"identifiers": self.identifiers.get(nid, [])})
            if what == "filters" and method == "GET":
                return Response(200, {"filters": self.filters.get(nid, [])})
            if what == "write-rule" and method == "GET":
                return Response(200, {"required_write_groups": self.write_rules.get(nid, [])})
            if what == "write-rule" and method == "PUT":
                self.write_rules[nid] = self.resolve_groups(body["required_write_groups"])
                return Response(200, {"required_write_groups": self.write_rules[nid]})
        if path.startswith("secured/graph/nodes/") and path.endswith("/facts/trust") and method == "GET":
            rows = []
            for f in self.facts.get(parts[3], []):
                links = self.evidence.get(f["id"], [])
                rows.append({"fact_id": f["id"], "tier": "unverified", "signals": {
                    "supporting_links": len(links), "contradiction_pressure": 0, "mention_links": 0}})
            return Response(200, {"trust": rows})
        if path.startswith("secured/graph/facts/") and path.endswith("/evidence") and method == "GET":
            return Response(200, {"evidence": self.evidence.get(parts[3], [])})
        if path.startswith("secured/graph/facts/") and path.endswith("/reject") and method == "POST":
            row = next((f for rows in self.facts.values() for f in rows if f["id"] == parts[3]), None)
            if row is None:
                return Response(404, {"error_code": "not_found"})
            row["curation_status"] = "rejected"
            return Response(200, {"fact": dict(row)})
        if path == "secured/graph/proposals":
            return Response(200, {"proposals": self.proposals})
        if path.startswith("secured/graph/nodes/") and method == "GET":
            node = self.nodes.get(parts[-1])
            if node is None:
                return Response(404, {"error_code": "not_found"})
            return Response(200, {"node": dict(node), "facts": [dict(f) for f in self.facts.get(parts[-1], [])],
                                  "sections": [],
                                  "assignments": [{"pointer": p, "status": "active", "chunk_id": None, "section_id": None,
                                                   "rank": 0.0, "assignment_source": "manual", "source_filter_id": None}
                                                  for p in self.assignments.get(parts[-1], [])]})
        if path.startswith("secured/graph/edges/") and method == "DELETE":
            left = [e for e in self.edges if e["id"] != parts[-1]]
            found, self.edges = len(left) != len(self.edges), left
            return Response(200 if found else 404, {"status": "success"})
        if path.startswith("secured/graph/facts/") and method == "DELETE":
            for nid, rows in self.facts.items():
                if any(f["id"] == parts[-1] for f in rows):
                    self.facts[nid] = [f for f in rows if f["id"] != parts[-1]]
                    return Response(200, {"status": "success"})
            return Response(404, {"error_code": "not_found"})
        if path.startswith("secured/graph/nodes/") and "/knowledge/" in path and method == "DELETE":
            nid, pointer = parts[3], path.split("/knowledge/", 1)[1]
            if pointer not in self.assignments.get(nid, []):
                return Response(404, {"error_code": "not_found"})
            self.assignments[nid].remove(pointer)
            return Response(200, {"status": "success"})
        if path.startswith("secured/graph/nodes/") and method == "DELETE":
            nid = parts[-1]
            if nid not in self.nodes:
                return Response(404, {"error_code": "not_found"})
            if self.delete_link_limit is not None and len(self.facts.get(nid, [])) > self.delete_link_limit:
                return Response(500, {"status": "error", "error_code": "INTERNAL_ERROR"})
            del self.nodes[nid]                                             # DETACH DELETE: everything on it goes
            self.facts.pop(nid, None)
            self.assignments.pop(nid, None)
            self.write_rules.pop(nid, None)
            self.edges = [e for e in self.edges if nid not in (e["node_lo"], e["node_hi"])]
            return Response(200, {"status": "success"})
        if path.startswith("secured/graph/nodes/") and method == "PATCH":
            node = self.nodes.get(parts[-1])
            if node is None:
                return Response(404, {"error_code": "not_found"})
            if "required_groups" in body:
                if not self.patch_supported:
                    return Response(503, {"status": "error", "error_code": "brain_cutover_in_progress"},
                                    {"Retry-After": "0"})
                ids = self.resolve_groups(body.get("required_groups") or [])
                if ids is None:
                    return Response(404, {"error_code": "unknown_group"})
                node["access_group_ids"] = ids
            if "valid_to" in body:
                node["valid_to"] = body["valid_to"]
            return Response(200, {"node": dict(node)})
        if path == "secured/graph/facts/batch":
            assert len(body["node_ids"]) <= 500
            return Response(200, {"facts_by_node": {n: self.facts[n] for n in body["node_ids"] if n in self.facts}})
        if path == "secured/graph/edges" and method == "GET":
            nid = params.get("node_id")
            return Response(200, {"edges": [dict(e) for e in self.edges if nid is None or nid in (e["node_lo"], e["node_hi"])]})
        if path == "secured/graph/edges" and method == "POST":
            lo, hi, relation = body.get("node_lo"), body.get("node_hi"), body.get("relation")
            if lo not in self.nodes or hi not in self.nodes:
                return Response(404, {"error_code": "not_found"})
            for e in self.edges:
                if e["relation"] == relation and (e["node_lo"], e["node_hi"]) == (lo, hi):
                    return Response(409, {"error_code": "conflict"})
                if e["relation"] == relation and (e["node_lo"], e["node_hi"]) == (hi, lo):
                    return Response(409, {"error_code": "mutual_edge"})
            eid = self.edge(lo, relation, hi, self.resolve_groups(body.get("required_groups") or []))
            return Response(201, {"edge": dict(next(e for e in self.edges if e["id"] == eid))})
        if path == "secured/documents":
            docs = sorted(self.documents.values(), key=lambda d: d["pointer"])
            start = int(params.get("after") or 0)
            page = docs[start:start + 2]                                   # tiny pages: the walk must follow the cursor
            nxt = start + 2 if start + 2 < len(docs) else None
            return Response(200, {"documents": [dict(d) for d in page], "next_after": nxt})
        if path == "secured/document_access" and method == "PUT":
            doc = self.documents.get(body.get("pointer"))
            ids = self.resolve_groups(body.get("access_groups") or [])
            if doc is None or ids is None:
                return Response(404, {"error_code": "unknown_pointer"})
            doc["access_groups"] = ids
            return Response(200, {"pointer": doc["pointer"], "access_groups": ids, "acl_epoch": 1})
        raise AssertionError(f"the tool called a route the stand-in does not know: {method} {path}")

    def writes(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] in ("POST", "PATCH", "PUT", "DELETE") and "facts/batch" not in c[1]]


PLAN = {
    "tenant": TENANT,
    "groups": [{"name": "Partner", "parent": "admin"}, {"name": "Anwaltschaft", "parent": "Partner"},
               {"name": "Buchhaltung", "parent": "admin"}, {"name": "Akte 2024-017", "parent": "admin"}],
    "documents": {"node_types": ["Dokument"], "assignments": True, "path_fact": "pfad"},
    "rules": [
        {"name": "Akte 17", "groups": ["Akte 2024-017"], "select": {"type": "Akte", "key": "2024-017"},
         "include": [{"type": "Frist"}, {"type": "Rechnung"},
                     {"type": "Dokument", "relation": "dokument_von", "direction": "in"}],
         "documents": True},
        {"name": "Finanzen", "groups": ["Anwaltschaft", "Buchhaltung"], "select": {"type": "Rechnung"}},
    ],
    "people": [{"email": "mb@x.example", "name": "M B", "kuerzel": "MB", "groups": ["Partner", "admin"]}],
    "agents": [{"id": "AGENT-a", "role": "reader", "groups": ["Partner", "everyone"]}],
}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake = FakeCore()
    for t in ("Akte", "Frist", "Rechnung", "Dokument", "Auftrag", "Zeitaufwand", "Mandat"):
        fake.node_type(t)
    a17 = fake.node("Akte", "2024-017", "2024-017 Meierhans ./. Rüegg")
    a18 = fake.node("Akte", "2024-018", "2024-018 Anderes", label=False)     # its key is named by the schema only
    f1 = fake.node("Frist", "FR-1")
    f2 = fake.node("Frist", "FR-2")
    r1 = fake.node("Rechnung", "RE-1")
    r2 = fake.node("Rechnung", "RE-2")
    r3 = fake.node("Rechnung", "RE-3")
    d1 = fake.node("Dokument", "DOK-1", facts={"pfad": "Quarzfels/Praxis/Autodoc/0001/klage.docx"})
    d2 = fake.node("Dokument", "DOK-2", facts={"pfad": "Quarzfels/Praxis/Autodoc/0001/notiz.txt"})
    d3 = fake.node("Dokument", "DOK-3", facts={"pfad": "Quarzfels/Praxis/Autodoc/0002/fremd.docx"})
    d4 = fake.node("Dokument", "DOK-4", facts={"pfad": "Quarzfels/Praxis/Autodoc/0001/scan.tif"})   # no stored document
    for child, rel, parent in ((f1, "frist_von", a17), (f2, "frist_von", a18), (r1, "rechnung_von", a17),
                               (r2, "rechnung_von", a18), (r3, "rechnung_von", a18), (d1, "dokument_von", a17),
                               (d1, "rechtsschrift_zu", a17), (d2, "dokument_von", a17), (d3, "dokument_von", a18),
                               (d4, "dokument_von", a17)):
        fake.edge(child, rel, parent)
    fake.document("Quarzfels/Praxis/Autodoc/0001/klage.docx")
    fake.document("\\\\srv\\share\\Quarzfels\\Praxis\\Autodoc\\0001\\notiz.txt")
    fake.document("Quarzfels/Praxis/Autodoc/0002/fremd.docx")
    fake.document("Quarzfels/Gemeinsam/weisung.pdf")
    fake.document("Autodoc/0009/zugewiesen.pdf")
    fake.assignments[d2] = ["Autodoc/0009/zugewiesen.pdf"]
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(PLAN, allow_unicode=True), encoding="utf-8")
    ids = dict(a17=a17, a18=a18, f1=f1, f2=f2, r1=r1, r2=r2, r3=r3, d1=d1, d2=d2, d3=d3, d4=d4)
    return fake, plan_path, ids


def run(fake: FakeCore, *argv: str) -> int:
    core = da.Core("https://core.invalid", fake, rate=1e9, sleep=lambda s: None)
    return da.main(list(argv), core=core)


def read(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def groups_of(fake: FakeCore, *names: str) -> list[str]:
    by_name = {g["name"]: gid for gid, g in fake.groups.items()}
    return sorted(by_name[n] for n in names)


def test_plan_resolves_rules_with_include_hops_and_writes_nothing(world, capsys):
    fake, plan, ids = world
    assert run(fake, "plan", "--plan", str(plan), "--out", "resolved.json") == 0
    assert fake.writes() == []
    resolved = read("resolved.json")
    assert [m["name"] for m in resolved["groups"]["missing"]] == ["Partner", "Anwaltschaft", "Buchhaltung", "Akte 2024-017"]
    akte, finanzen = resolved["rules"]
    assert {n["id"] for n in akte["nodes"]} == {ids[k] for k in ("a17", "f1", "r1", "d1", "d2", "d4")}
    assert akte["counts"]["by_type"] == {"Akte": 1, "Dokument": 3, "Frist": 1, "Rechnung": 1}
    # the invoice of the protected matter belongs to the first rule, the others to the second
    assert {n["id"] for n in finanzen["nodes"]} == {ids["r2"], ids["r3"]}
    assert finanzen["counts"]["claimed_by_earlier_rule"] == 1
    # documents: one by its exact path, one by the path under a share prefix, one filed on the node
    assert {d["pointer"] for d in akte["documents"]} == {
        "Quarzfels/Praxis/Autodoc/0001/klage.docx", "\\\\srv\\share\\Quarzfels\\Praxis\\Autodoc\\0001\\notiz.txt",
        "Autodoc/0009/zugewiesen.pdf"}
    matching = akte["counts"]["document_matching"]
    assert matching["nodes_without_stored_document"] == 1 and matching["by_assignment"] == 1 and matching["by_path"] == 2
    assert resolved["writes_needed"] == 4 + 8 + 3
    out = capsys.readouterr().out
    assert "Meierhans" not in out and "klage" not in out          # counts only


def test_apply_then_second_apply_changes_nothing(world, capsys):
    fake, plan, ids = world
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json") == 0
    result = read("result.json")
    assert result["counts"] == {"groups_created": 4, "nodes_set": 8, "nodes_unchanged": 0, "documents_set": 3,
                                "documents_unchanged": 0}
    assert result["failures"] == []
    assert fake.groups[result["groups"]["Anwaltschaft"]]["parent"] == result["groups"]["Partner"]
    assert fake.groups[result["groups"]["Partner"]]["parent"] == fake.admin
    assert result["groups"]["admin"] == fake.admin and result["groups"]["everyone"] == fake.everyone
    assert fake.nodes[ids["a17"]]["access_group_ids"] == groups_of(fake, "Akte 2024-017")
    assert fake.nodes[ids["d4"]]["access_group_ids"] == groups_of(fake, "Akte 2024-017")
    assert fake.nodes[ids["r1"]]["access_group_ids"] == groups_of(fake, "Akte 2024-017")
    assert fake.nodes[ids["r2"]]["access_group_ids"] == groups_of(fake, "Anwaltschaft", "Buchhaltung")
    assert fake.nodes[ids["a18"]]["access_group_ids"] == [] and fake.nodes[ids["d3"]]["access_group_ids"] == []
    assert fake.documents["Quarzfels/Praxis/Autodoc/0001/klage.docx"]["access_groups"] == groups_of(fake, "Akte 2024-017")
    assert fake.documents["Quarzfels/Praxis/Autodoc/0002/fremd.docx"]["access_groups"] == []
    assert fake.documents["Quarzfels/Gemeinsam/weisung.pdf"]["access_groups"] == []
    # people and agents are copied, with the ids of their groups
    assert result["people"][0]["group_ids"] == [result["groups"]["Partner"], fake.admin]
    assert result["agents"][0]["group_ids"] == [result["groups"]["Partner"], fake.everyone]

    fake.calls.clear()
    capsys.readouterr()
    assert run(fake, "apply", "--plan", str(plan), "--out", "result2.json") == 0
    assert fake.writes() == []
    again = read("result2.json")["counts"]
    assert again == {"groups_created": 0, "nodes_set": 0, "nodes_unchanged": 8, "documents_set": 0,
                     "documents_unchanged": 3}
    assert "nothing to change" in capsys.readouterr().out


def test_apply_from_a_resolved_plan(world):
    fake, plan, ids = world
    assert run(fake, "plan", "--plan", str(plan), "--out", "resolved.json") == 0
    fake.calls.clear()
    assert run(fake, "apply", "--plan", str(plan), "--resolved", "resolved.json", "--out", "result.json") == 0
    assert not any("facts/batch" in path or path == "secured/graph/edges" for _, path in fake.calls)
    assert read("result.json")["counts"]["nodes_set"] == 8
    plan.write_text(plan.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    assert run(fake, "apply", "--plan", str(plan), "--resolved", "resolved.json") == 2      # another plan: refused


def test_check_passes_after_apply_and_fails_on_drift(world, capsys):
    fake, plan, ids = world
    assert run(fake, "check", "--plan", str(plan)) == 1           # before apply: nothing carries the groups
    assert "FAIL  overall" in capsys.readouterr().out
    assert run(fake, "apply", "--plan", str(plan)) == 0
    capsys.readouterr()
    assert run(fake, "check", "--plan", str(plan)) == 0
    out = capsys.readouterr().out
    assert "PASS  rule 'Akte 17' nodes: 6 of 6" in out and "PASS  rule 'Akte 17' documents: 3 of 3" in out
    assert "PASS  rule 'Finanzen' nodes: 2 of 2" in out and "PASS  overall" in out and "FAIL" not in out
    fake.nodes[ids["f1"]]["access_group_ids"] = []                  # someone opened a deadline
    fake.documents["Autodoc/0009/zugewiesen.pdf"]["access_groups"] = groups_of(fake, "Partner")
    assert run(fake, "check", "--plan", str(plan)) == 1
    out = capsys.readouterr().out
    assert "FAIL  rule 'Akte 17' nodes: 5 of 6" in out and "FAIL  rule 'Akte 17' documents: 2 of 3" in out
    assert "PASS  rule 'Finanzen' nodes: 2 of 2" in out
    assert "Meierhans" not in out


def test_undo_clears_what_the_plan_set_and_keeps_groups(world, capsys):
    fake, plan, ids = world
    assert run(fake, "apply", "--plan", str(plan)) == 0
    other = fake.group("Compliance", fake.admin)
    fake.nodes[ids["f1"]]["access_group_ids"] = [other]             # not the plan's groups: not ours to clear
    assert run(fake, "undo", "--plan", str(plan), "--out", "undo.json") == 0
    counts = read("undo.json")["counts"]
    assert counts["nodes_cleared"] == 7 and counts["nodes_left_other_groups"] == 1 and counts["documents_cleared"] == 3
    assert counts["groups_deleted"] == 0 and len(fake.groups) == 2 + 4 + 1
    assert fake.nodes[ids["a17"]]["access_group_ids"] == [] and fake.nodes[ids["f1"]]["access_group_ids"] == [other]
    assert all(d["access_groups"] == [] for d in fake.documents.values())
    fake.calls.clear()
    assert run(fake, "undo", "--plan", str(plan), "--force", "--delete-groups") == 0
    assert fake.nodes[ids["f1"]]["access_group_ids"] == []
    assert sorted(g["name"] for g in fake.groups.values()) == ["Compliance", "everyone", "tenant-admin"]
    fake.calls.clear()
    capsys.readouterr()
    assert run(fake, "undo", "--plan", str(plan)) == 0
    assert fake.writes() == [] and "nothing to undo" in capsys.readouterr().out


def test_retries_503_429_and_a_dropped_connection(world):
    fake, plan, ids = world
    fake.fail = [["GET", "secured/access_groups", 503, "brain_busy", 2],
                 ["POST", "secured/graph/facts/batch", 429, "rate_limited", 1],
                 ["PATCH", "secured/graph/nodes/", 503, "brain_busy", 2],
                 ["PUT", "secured/document_access", "drop", None, 1],
                 ["GET", "secured/graph/edges", "drop", None, 1]]
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json") == 0
    result = read("result.json")
    assert result["failures"] == [] and result["retries"] >= 7
    assert result["counts"]["nodes_set"] == 8 and result["counts"]["documents_set"] == 3


def test_a_post_that_ran_before_its_503_is_not_created_twice(world):
    fake, plan, ids = world
    real_route = fake.route
    state = {"first": True}

    def route(method, path, params, body):
        answer = real_route(method, path, params, body)
        if method == "POST" and path == "secured/access_groups" and state["first"]:
            state["first"] = False
            return Response(503, {"error_code": "brain_busy"}, {"Retry-After": "0"})   # created, but the answer is lost
        return answer

    fake.route = route
    assert run(fake, "apply", "--plan", str(plan)) == 0
    assert sorted(g["name"] for g in fake.groups.values()).count("Partner") == 1


def test_a_store_that_refuses_node_groups_is_seen_at_the_first_write(world, capsys):
    fake, plan, ids = world
    fake.patch_supported = False
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--no-recreate") == 1
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert len(patches) == 3                                         # one node, three tries, then no other node
    result = read("result.json")
    assert sum(1 for f in result["failures"] if f["kind"] == "node") == 8
    assert result["counts"]["documents_set"] == 3                    # the documents are still walled
    out = capsys.readouterr().out
    assert "graph store" in out and "stopped early" in out
    assert not any(c[0] == "DELETE" for c in fake.calls)             # --no-recreate: no node is created again


def test_groups_are_reused_by_name_and_extra_groups_are_left_alone(world):
    fake, plan, ids = world
    partner = fake.group("partner", fake.admin)                      # same name, other case
    fake.group("Mandatsteam Alt", fake.admin)
    fake.group("Praktikum", partner)
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json") == 0
    result = read("result.json")
    assert result["groups"]["Partner"] == partner and result["counts"]["groups_created"] == 3
    assert fake.groups[result["groups"]["Anwaltschaft"]]["parent"] == partner
    assert {"Mandatsteam Alt", "Praktikum"} <= {g["name"] for g in fake.groups.values()}


def test_a_group_under_another_parent_stops_before_any_write(world, capsys):
    fake, plan, ids = world
    fake.group("Anwaltschaft", fake.admin)                           # the plan wants it under Partner
    assert run(fake, "apply", "--plan", str(plan)) == 1
    assert fake.writes() == [] and "another parent" in capsys.readouterr().out


def test_wrong_tenant_and_unknown_key_are_refused(world, tmp_path, capsys):
    fake, plan, ids = world
    wrong = dict(PLAN, special_groups={"admin": uid(1), "everyone": fake.everyone})
    path = tmp_path / "wrong.yaml"
    path.write_text(yaml.safe_dump(wrong), encoding="utf-8")
    assert run(fake, "apply", "--plan", str(path)) == 2
    missing = json.loads(json.dumps(PLAN))
    missing["rules"][0]["select"]["key"] = "2099-001"
    path.write_text(yaml.safe_dump(missing), encoding="utf-8")
    assert run(fake, "apply", "--plan", str(path)) == 2
    assert fake.writes() == [] and "2099-001" in capsys.readouterr().err


def test_where_selects_on_a_fact_and_two_hops_are_followed(world, tmp_path):
    fake, plan, ids = world
    m1 = fake.node("Mandat", "MDT-1033", "Schreinerei Z: Buchhaltung")
    m2 = fake.node("Mandat", "MDT-1034", "Sanitär H: Buchhaltung")
    orders = {}
    for key, name, art, mandat in (("AUF-1033-Lohn", "Lohn 2026 Z", "Lohn", m1), ("AUF-1033-JA", "Jahresabschluss 2026 Z", "Jahresabschluss", m1),
                                   ("AUF-1034-Lohn", "Lohn 2026 H", "Lohn", m2), ("AUF-1034-JA", "Jahresabschluss 2026 H", "Jahresabschluss", m2)):
        orders[key] = fake.node("Auftrag", key, name, facts={"art": art})
        fake.edge(orders[key], "auftrag_von", mandat)
    times = {}
    for key, order in orders.items():
        times[key] = fake.node("Zeitaufwand", "ZA-" + key)
        fake.edge(times[key], "aufwand_fuer", order)
    spec = {"tenant": TENANT,
            "groups": [{"name": "Partner", "parent": "admin"}, {"name": "Lohn", "parent": "Partner"},
                       {"name": "Vertraulich", "parent": "Partner"}],
            "rules": [{"name": "vertraulich", "groups": ["Vertraulich"],
                       "select": {"type": "Mandat", "key": "MDT-1033", "name_contains": "Schreinerei"},
                       "include": [{"type": "Auftrag", "include": [{"type": "Zeitaufwand"}]}]},
                      {"name": "lohn", "groups": ["Lohn"],
                       "select": {"type": "Auftrag", "name_contains": "Lohn ", "where": {"fact": "art", "equals": "Lohn"}},
                       "include": [{"type": "Zeitaufwand"}]}]}
    path = tmp_path / "treuhand.yaml"
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")
    assert run(fake, "apply", "--plan", str(path), "--out", "result.json") == 0
    vertraulich, lohn = groups_of(fake, "Vertraulich"), groups_of(fake, "Lohn")
    for nid in (m1, orders["AUF-1033-Lohn"], orders["AUF-1033-JA"], times["AUF-1033-Lohn"], times["AUF-1033-JA"]):
        assert fake.nodes[nid]["access_group_ids"] == vertraulich
    assert fake.nodes[orders["AUF-1034-Lohn"]]["access_group_ids"] == lohn
    assert fake.nodes[times["AUF-1034-Lohn"]]["access_group_ids"] == lohn
    for nid in (m2, orders["AUF-1034-JA"], times["AUF-1034-JA"]):
        assert fake.nodes[nid]["access_group_ids"] == []
    assert run(fake, "check", "--plan", str(path)) == 0


def test_a_document_under_a_folder_rule_is_left_alone(world):
    fake, plan, ids = world
    fake.documents["Quarzfels/Praxis/Autodoc/0001/klage.docx"]["acl_folder_id"] = uid(77)
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json") == 0
    assert read("result.json")["counts"]["documents_set"] == 2
    assert fake.documents["Quarzfels/Praxis/Autodoc/0001/klage.docx"]["access_groups"] == []


@pytest.mark.parametrize("change, message", [
    (lambda p: p["groups"].append({"name": "admin", "parent": None}), "never created"),
    (lambda p: p["groups"].append({"name": "X", "parent": "everyone"}), "no child groups"),
    (lambda p: p["groups"].append({"name": "X", "parent": "Nirgends"}), "not a group of the plan"),
    (lambda p: p["rules"][0].update(groups=["Unbekannt"]), "is not in the plan"),
    (lambda p: p["rules"][0]["select"].update(keys=["a"]), "one of key, keys, where"),
    (lambda p: p["people"][0].update(groups=["Unbekannt"]), "people 'mb@x.example'"),
    (lambda p: p["agents"][0].update(groups=[]), "agents 'AGENT-a'"),
    (lambda p: p.update(tenant="demo"), "tenant must be"),
])
def test_plan_file_problems_are_named(change, message):
    plan = json.loads(json.dumps(PLAN))
    change(plan)
    with pytest.raises(da.PlanError) as err:
        da.validate_plan(plan)
    assert message in str(err.value)


@pytest.mark.parametrize("name", ["quarzfels.yaml", "arvenhof.yaml"])
def test_the_two_shipped_plans_are_valid(name):
    plan = da.load_plan(HERE.parent / name)
    names = {g["name"] for g in plan["groups"]}
    assert all(set(r["groups"]) <= names for r in plan["rules"])
    emails = [p["email"] for p in plan["people"]]
    assert len(emails) == len(set(emails)) == {"quarzfels.yaml": 13, "arvenhof.yaml": 11}[name]
    assert all(p["email"] == f"{p['kuerzel'].lower()}@{name.split('.')[0]}.example" for p in plan["people"])
    assert sum(1 for p in plan["people"] if "admin" in p["groups"]) == 1
    assert [a["id"] for a in plan["agents"]] == ["AGENT-knovas-thread-runtime", "AGENT-knovas-orchestrator"]
    text = (HERE.parent / name).read_text(encoding="utf-8")
    assert "\u2014" not in text


def test_quarzfels_memberships_follow_the_matter_rights():
    plan = da.load_plan(HERE.parent / "quarzfels.yaml")
    members = lambda group: {p["kuerzel"] for p in plan["people"] if group in p["groups"]}  # noqa: E731
    assert members("Akte 2024-017") == {p["kuerzel"] for p in plan["people"]} - {"NM"}
    assert members("Akte 2024-055") == {"AS", "SK", "MB"}
    assert members("Akte 2024-112") == {"AS", "JF", "MB", "CL"}
    assert members("Partner") == {"MB", "AS", "PW"} and members("Buchhaltung") == {"RG"}
    assert members("Sekretariat") == {"RG", "MS", "CL"} and len(members("Anwaltschaft")) == 7


def test_path_matching_is_exact_at_folder_boundaries():
    index = da.DocumentIndex([
        {"pointer": "a/b/0001/x.docx", "pointers": ["a/b/0001/x.docx"], "uuid": "1", "groups": [], "folder_rule": False},
        {"pointer": "a/b/0002/x.docx", "pointers": ["a/b/0002/x.docx"], "uuid": "2", "groups": [], "folder_rule": False},
        {"pointer": "0003/y.docx", "pointers": ["0003/y.docx"], "uuid": "3", "groups": [], "folder_rule": False}])
    assert index.by_path("b/0001/x.docx")[0]["uuid"] == "1"
    assert index.by_path("A\\B\\0002\\X.docx")[0]["uuid"] == "2"
    assert index.by_path("x.docx") == (None, "ambiguous")           # a bare file name names two documents
    assert index.by_path("root/store/0003/y.docx")[0]["uuid"] == "3"  # the pointer is the end of the path
    assert index.by_path("01/x.docx") == (None, "none")              # not a folder boundary
    assert index.by_path("root/y.docx") == (None, "none")            # only the file name fits: not enough


# ---------------------------------------------------------------------------------------------------------------------
# a Brain on the graph store: a node's groups are set by creating the node again
# ---------------------------------------------------------------------------------------------------------------------

RULE_KEYS = ("2024-017", "FR-1", "RE-1", "DOK-1", "DOK-2", "DOK-4", "RE-2", "RE-3")
OTHER_KEYS = ("2024-018", "FR-2", "DOK-3", "MDT-1")


@pytest.fixture()
def graph(world):
    """The world on the graph store, with everything a node can carry: a description, dated, rejected and
    restricted facts, two facts of one name, the runner's bookkeeping, an edge to a node no rule matches, an edge
    with a restriction of its own, a filing, an end date and a write rule."""
    fake, plan, ids = world
    fake.patch_supported = False
    partner = fake.group("Altgruppe", fake.admin)
    mandat = fake.node("Mandat", "MDT-1")
    fake.nodes[ids["a17"]]["description"] = "Forderung aus Werkvertrag"
    fake.nodes[ids["f1"]]["valid_to"] = "2027-06-30"
    fake.fact(ids["a17"], "status", "offen", valid_from="2026-01-05", valid_to="2027-01-01")
    fake.fact(ids["a17"], "status", "pendent", valid_from="2026-03-01")
    fake.fact(ids["a17"], "streitwert", "CHF 48000", curation_status="rejected")
    fake.fact(ids["a17"], "honorar", "CHF 320", access_group_ids=[partner], provenance_pointer="Autodoc/0009/zugewiesen.pdf")
    for nid in (ids["a17"], ids["r1"], ids["d1"]):
        fake.fact(nid, "mapping", "praxis", valid_from="2026-11-20")
        fake.fact(nid, "in_source", "true", valid_from="2026-11-20")
        fake.fact(nid, "provenance", '{"g":[["praxis",0,"2026-11-20",{"status":"ab12"}]],"m":["praxis"],"v":2}')
    fake.edge(ids["a17"], "akte_von", mandat)
    fake.edge(ids["r1"], "geprueft_von", ids["f1"], groups=[partner])
    fake.write_rules[ids["r1"]] = [partner]
    return fake, plan, ids


def pictures(fake: FakeCore, keys=RULE_KEYS + OTHER_KEYS) -> dict:
    return {key: fake.picture(fake.by_key(key)) for key in keys}


def test_recreate_round_trip_leaves_everything_but_ids_and_groups(graph, tmp_path, capsys):
    fake, plan, ids = graph
    before, edges_before, nodes_before = pictures(fake), len(fake.edges), len(fake.nodes)
    backup = tmp_path / "backup"
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(backup)) == 0
    out = capsys.readouterr().out
    assert "PASS  re-created nodes: 8 of 8" in out and "FAIL" not in out and "Meierhans" not in out
    assert len([c for c in fake.calls if c[0] == "PATCH" and "valid_to" not in str(c)]) >= 3   # the probe, three tries
    assert pictures(fake) == before                                  # facts, edges, filings, description, validity
    assert len(fake.edges) == edges_before and len(fake.nodes) == nodes_before
    for key in RULE_KEYS:
        assert fake.by_key(key) not in ids.values()                  # a new node
    assert fake.nodes[fake.by_key("2024-017")]["access_group_ids"] == groups_of(fake, "Akte 2024-017")
    assert fake.nodes[fake.by_key("RE-2")]["access_group_ids"] == groups_of(fake, "Anwaltschaft", "Buchhaltung")
    for key, old in (("2024-018", "a18"), ("FR-2", "f2"), ("DOK-3", "d3")):
        assert fake.by_key(key) == ids[old] and fake.nodes[ids[old]]["access_group_ids"] == []
    result = read("result.json")
    assert result["failures"] == [] and result["counts"]["nodes_set"] == 8 and result["counts"]["nodes_recreated"] == 8
    assert result["counts"]["documents_set"] == 3
    rec = result["recreate"]
    assert rec["complete"] and rec["verify"] == {"pass": 8, "fail": 0, "failed": []} and rec["edges"] == edges_before - 2
    # the backup: one file a node, an index, a journal that ends with the pass done
    index = read(backup / "index.json")
    assert set(index["nodes"]) == {ids[k] for k in ("a17", "f1", "r1", "d1", "d2", "d4", "r2", "r3")}
    saved = read(backup / f"{ids['a17']}.json")
    assert saved["node"]["name"].startswith("2024-017") and len(saved["facts"]) == 8 and len(saved["edges"]) == 7
    journal = [json.loads(line) for line in (backup / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert journal[0]["ev"] == "pass_start" and journal[-1]["ev"] == "pass_done"
    assert {e["n"]: e["new"] for e in journal if e["ev"] == "created"} == rec["ids"]
    assert run(fake, "check", "--plan", str(plan)) == 0

    # a second run finds the groups in place: no write, no second re-creation
    fake.calls.clear()
    capsys.readouterr()
    assert run(fake, "apply", "--plan", str(plan), "--out", "again.json", "--backup-dir", str(tmp_path / "second")) == 0
    assert fake.writes() == [] and not (tmp_path / "second").exists()
    assert "nothing to change" in capsys.readouterr().out and "recreate" not in read("again.json")


def test_an_edge_between_two_recreated_nodes_is_made_once_between_the_new_ids(graph, tmp_path):
    fake, plan, ids = graph
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(tmp_path / "b")) == 0
    akte, frist, rechnung = fake.by_key("2024-017"), fake.by_key("FR-1"), fake.by_key("RE-1")
    between = [e for e in fake.edges if {e["node_lo"], e["node_hi"]} <= {akte, frist, rechnung}]
    assert sorted((e["relation"], e["node_lo"], e["node_hi"]) for e in between) == sorted([
        ("frist_von", frist, akte), ("rechnung_von", rechnung, akte), ("geprueft_von", rechnung, frist)])
    assert next(e for e in between if e["relation"] == "geprueft_von")["access_group_ids"] == groups_of(fake, "Altgruppe")
    assert next(e for e in between if e["relation"] == "frist_von")["access_group_ids"] == []      # no own restriction
    assert not any(end in ids.values() and end not in fake.nodes for e in fake.edges for end in (e["node_lo"], e["node_hi"]))
    posts = [c for c in fake.calls if c == ("POST", "secured/graph/edges")]
    assert len(posts) == len({e["id"] for e in fake.edges}) - 2      # every edge of a re-created node, each once


@pytest.mark.parametrize("crash", [
    ["POST", "/facts", 3, "before"],         # dies between two facts of the first node
    ["POST", "/facts", 3, "after"],          # the fact was written, its answer and journal line are lost
    ["POST", "secured/graph/nodes", 2, "after"],   # the second node was created, nobody knows its id
    ["DELETE", "secured/graph/nodes/", 2, "after"],  # deleted, but the journal only holds the intent
    ["POST", "secured/graph/edges", 2, "after"],
    ["GET", "secured/graph/nodes/", 20, "before"],   # among the reads (backup or read-back)
    ["DELETE", "secured/graph/nodes/", 1, "before"],  # the probe node was created and is still there
])
def test_a_run_that_dies_is_finished_from_its_backup(graph, tmp_path, crash, capsys):
    fake, plan, ids = graph
    before, edges_before, nodes_before = pictures(fake), len(fake.edges), len(fake.nodes)
    backup = tmp_path / "backup"
    fake.crash_at = list(crash)
    with pytest.raises(Crash):
        run(fake, "apply", "--plan", str(plan), "--backup-dir", str(backup))
    if not (backup / "journal.jsonl").exists():                      # died before anything was deleted
        assert len(fake.nodes) == nodes_before
        assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(tmp_path / "b2")) == 0
    else:
        fake.calls.clear()
        capsys.readouterr()
        assert run(fake, "apply", "--plan", str(plan), "--resume", str(backup), "--out", "result.json") == 0
        saved = {p.name for p in backup.iterdir()}
        assert not [c for c in fake.calls if c[0] == "GET" and c[1].split("/")[-1] in
                    {n[:-5] for n in saved if n.endswith(".json")} - set(fake.nodes)]   # a gone node is never read
    assert pictures(fake) == before and len(fake.edges) == edges_before and len(fake.nodes) == nodes_before
    assert run(fake, "check", "--plan", str(plan)) == 0


def test_a_server_error_after_a_write_ran_does_not_write_twice(graph, tmp_path):
    fake, plan, ids = graph
    before, nodes_before = pictures(fake), len(fake.nodes)
    real_route, lost = fake.route, {"secured/graph/nodes": 2, "facts": 4, "secured/graph/edges": 3}

    def route(method, path, params, body):
        answer = real_route(method, path, params, body)
        for part in lost:
            if method == "POST" and path.endswith(part) and answer.status_code == 201:
                lost[part] -= 1
                if lost[part] == 0:
                    return Response(503, {"error_code": "brain_busy"}, {"Retry-After": "0"})
        return answer

    fake.route = route
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(tmp_path / "b")) == 0
    assert all(v <= 0 for v in lost.values())
    assert pictures(fake) == before and len(fake.nodes) == nodes_before


def test_a_node_that_holds_what_cannot_be_carried_is_left_alone(graph, tmp_path, capsys):
    fake, plan, ids = graph
    fake.identifiers[ids["f1"]] = [{"id": uid(5), "identifier_text": "Frist Meierhans"}]
    fake.evidence[fake.facts[ids["d1"]][0]["id"]] = [{"id": uid(6), "chunk_id": uid(7), "stance": "supports"}]
    fake.facts[ids["r2"]][0]["curation_status"] = "extracted"
    before = pictures(fake)
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(tmp_path / "b")) == 1
    out = capsys.readouterr().out
    assert "left as they are: 3 node(s)" in out and "identifier(s): 1 node(s)" in out
    assert "evidence links" in out and "a status the API cannot set" in out and "Meierhans" not in out
    assert pictures(fake) == before
    for key in ("f1", "d1", "r2"):                                   # same node, untouched
        assert ids[key] in fake.nodes and fake.nodes[ids[key]]["access_group_ids"] == []
    assert fake.by_key("2024-017") != ids["a17"]                     # the others were re-created
    result = read("result.json")
    assert result["counts"]["nodes_recreated"] == 5
    refused = [f for f in result["failures"] if f["error"].startswith("not re-created")]
    assert {f["id"] for f in refused} == {ids["f1"], ids["d1"], ids["r2"]}
    why = {r["node"]: r["why"] for r in read(tmp_path / "b" / "index.json")["refused"]}
    assert why[ids["f1"]] == ["1 identifier(s)"] and why[ids["d1"]] == ["1 fact(s) with evidence links"]


def test_restore_puts_the_backup_back_unrestricted(graph, tmp_path, capsys):
    fake, plan, ids = graph
    before = pictures(fake)
    backup = tmp_path / "backup"
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(backup)) == 0
    applied = {key: fake.by_key(key) for key in RULE_KEYS}
    fake.fact(applied["RE-2"], "notiz", "nach dem Backup geschrieben")
    capsys.readouterr()
    assert run(fake, "restore", "--plan", str(plan), "--backup-dir", str(backup), "--out", "restore.json") == 0
    out = capsys.readouterr().out
    assert "will be gone" in out and "PASS  re-created nodes: 8 of 8" in out
    assert pictures(fake) == before                                  # the note written after the backup is gone
    for key in RULE_KEYS:
        nid = fake.by_key(key)
        assert nid not in applied.values() and nid not in ids.values()
        assert fake.nodes[nid]["access_group_ids"] == []
    assert read("restore.json")["failures"] == []
    fake.calls.clear()
    assert run(fake, "restore", "--plan", str(plan), "--backup-dir", str(backup)) == 0
    assert fake.writes() == [] and "already put back" in capsys.readouterr().out
    other = dict(PLAN, tenant=str(uuid.UUID(int=9)))
    (tmp_path / "other.yaml").write_text(yaml.safe_dump(other), encoding="utf-8")
    assert run(fake, "restore", "--plan", str(tmp_path / "other.yaml"), "--backup-dir", str(backup)) == 2


def test_restore_after_a_run_that_died(graph, tmp_path):
    fake, plan, ids = graph
    before, nodes_before = pictures(fake), len(fake.nodes)
    backup = tmp_path / "backup"
    fake.crash_at = ["POST", "/facts", 12, "before"]
    with pytest.raises(Crash):
        run(fake, "apply", "--plan", str(plan), "--backup-dir", str(backup))
    assert run(fake, "restore", "--plan", str(plan), "--backup-dir", str(backup)) == 0
    assert pictures(fake) == before and len(fake.nodes) == nodes_before
    assert all(fake.nodes[fake.by_key(k)]["access_group_ids"] == [] for k in RULE_KEYS)
    assert fake.by_key("RE-3") == ids["r3"]                          # never deleted: not touched by the restore


def test_an_old_backup_and_a_stopped_run_are_not_run_over(graph, tmp_path, capsys):
    fake, plan, ids = graph
    before, nodes_before = pictures(fake), len(fake.nodes)
    first = tmp_path / "run" / "first"
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(first)) == 0
    assert run(fake, "undo", "--plan", str(plan), "--backup-dir", str(tmp_path / "run" / "undo")) == 0
    fake.calls.clear()
    # the nodes of the first backup were created again by the undo: restoring it would make every node twice
    assert run(fake, "restore", "--plan", str(plan), "--backup-dir", str(first)) == 2
    assert fake.writes() == [] and "make them twice" in capsys.readouterr().err
    # a run that died: a new run does not start over it, and a node brain-runner made again is not made twice
    fake.crash_at = ["POST", "secured/graph/nodes", 2, "before"]
    with pytest.raises(Crash):
        run(fake, "apply", "--plan", str(plan), "--recreate", "--backup-dir", str(tmp_path / "run" / "died"))
    assert len(fake.nodes) == nodes_before - 1
    fake.calls.clear()
    assert run(fake, "apply", "--plan", str(plan), "--recreate", "--backup-dir", str(tmp_path / "run" / "next")) in (1, 2)
    assert not any(c[0] == "DELETE" for c in fake.calls)
    again = fake.node("Akte", "2024-017", "2024-017 Meierhans ./. Rüegg")
    fake.facts[again][0]["label"] = "key"
    assert run(fake, "apply", "--plan", str(plan), "--resume", str(tmp_path / "run" / "died")) == 1
    assert "exists again" in capsys.readouterr().out and len(fake.nodes) == nodes_before
    del fake.nodes[again], fake.facts[again]
    assert run(fake, "apply", "--plan", str(plan), "--resume", str(tmp_path / "run" / "died")) == 0
    assert pictures(fake) == before and len(fake.nodes) == nodes_before


def test_undo_on_the_graph_store_recreates_unrestricted(graph, tmp_path):
    fake, plan, ids = graph
    before = pictures(fake)
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(tmp_path / "a")) == 0
    applied = {key: fake.by_key(key) for key in RULE_KEYS}
    assert run(fake, "undo", "--plan", str(plan), "--out", "undo.json", "--backup-dir", str(tmp_path / "u")) == 0
    counts = read("undo.json")["counts"]
    assert counts["nodes_cleared"] == 8 and counts["nodes_recreated"] == 8 and counts["documents_cleared"] == 3
    assert pictures(fake) == before
    for key in RULE_KEYS:
        assert fake.by_key(key) != applied[key] and fake.nodes[fake.by_key(key)]["access_group_ids"] == []
    fake.calls.clear()
    assert run(fake, "undo", "--plan", str(plan), "--backup-dir", str(tmp_path / "u2")) == 0
    assert fake.writes() == []


def test_only_key_and_limit_try_it_on_one_node(graph, tmp_path, capsys):
    fake, plan, ids = graph
    before = pictures(fake)
    assert run(fake, "apply", "--plan", str(plan), "--only-key", "FR-1", "--recreate", "--out", "one.json",
               "--backup-dir", str(tmp_path / "one")) == 0
    assert not any(c[0] == "PATCH" and c[1].endswith(ids["f1"]) for c in fake.calls)    # --recreate: no probe
    assert fake.by_key("FR-1") != ids["f1"] and fake.by_key("2024-017") == ids["a17"]
    assert fake.nodes[fake.by_key("FR-1")]["access_group_ids"] == groups_of(fake, "Akte 2024-017")
    assert fake.nodes[fake.by_key("FR-1")]["valid_to"] == "2027-06-30"
    assert pictures(fake) == before
    one = read("one.json")
    assert one["counts"]["nodes_recreated"] == 1 and one["counts"]["nodes_skipped"] == 7
    assert one["counts"]["documents_set"] == 0 and all(d["access_groups"] == [] for d in fake.documents.values())
    assert "partial run" in capsys.readouterr().out
    assert run(fake, "apply", "--plan", str(plan), "--limit", "2", "--out", "two.json", "--backup-dir", str(tmp_path / "two")) == 0
    assert read("two.json")["counts"]["nodes_recreated"] == 2
    assert run(fake, "apply", "--plan", str(plan), "--only-key", "NIRGENDS") == 2
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(tmp_path / "rest")) == 0
    assert pictures(fake) == before and run(fake, "check", "--plan", str(plan)) == 0


def test_plan_says_what_a_recreation_would_move(graph, capsys):
    fake, plan, ids = graph
    fake.identifiers[ids["f1"]] = [{"id": uid(5), "identifier_text": "x"}]
    assert run(fake, "plan", "--plan", str(plan), "--out", "resolved.json") == 0
    assert fake.writes() == []
    size = read("resolved.json")["recreate"]
    edges = {e["id"] for e in fake.edges if {e["node_lo"], e["node_hi"]} & ({ids[k] for k in ("a17", "r1", "d1", "d2", "d4", "r2", "r3")})}
    facts = sum(len(fake.facts[ids[k]]) for k in ("a17", "r1", "d1", "d2", "d4", "r2", "r3"))
    assert size["nodes"] == 7 and size["cannot_be_carried"] == 1 and size["reasons"] == {"identifier(s)": 1}
    assert size["facts"] == facts and size["edges"] == len(edges) and size["filings"] == 1
    # a delete and a create a node, its facts, one reject, one filing, one write rule; every edge once
    assert size["writes"] == 7 * 2 + facts + 1 + 1 + 1 + len(edges)
    out = capsys.readouterr().out
    assert f"7 node(s) with {facts} facts, {len(edges)} edges and 1 filings" in out and "minutes at 6 writes a second" in out
    fake.calls.clear()
    assert run(fake, "plan", "--plan", str(plan), "--no-size") == 0
    assert not any("write-rule" in path for _, path in fake.calls)


def test_a_node_that_reads_back_differently_stops_the_run_and_names_its_backup(graph, tmp_path, capsys):
    fake, plan, ids = graph
    real_route = fake.route

    def route(method, path, params, body):
        if method == "POST" and path.endswith("/facts") and body.get("label") == "status":
            body = {**body, "value": str(body["value"]).upper()}     # a Core that stores another value than it was sent
        return real_route(method, path, params, body)

    fake.route = route
    backup = tmp_path / "backup"
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(backup)) == 1
    out = capsys.readouterr().out
    assert "FAIL  re-created nodes: 0 of 1" in out and f"facts differ; backup: {backup / (ids['a17'] + '.json')}" in out
    assert "restore --plan" in out and "--resume" in out
    assert len([c for c in fake.calls if c[0] == "DELETE"]) == 2     # the probe and one node, then nothing else
    assert all(ids[k] in fake.nodes for k in ("f1", "r1", "d1", "d2", "d4", "r2", "r3"))
    assert len([e for e in fake.edges if fake.by_key("2024-017") in (e["node_lo"], e["node_hi"])]) == 7   # its edges are back
    fake.route = real_route
    assert run(fake, "restore", "--plan", str(plan), "--backup-dir", str(backup)) == 0


def test_retired_nodes_stop_a_recreation_before_any_delete(graph, tmp_path, capsys):
    fake, plan, ids = graph
    fake.nodes[ids["f2"]]["valid_to"] = "2026-12-01"                 # retired: its edges are not listed
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(tmp_path / "b")) == 1
    assert "retired node(s)" in capsys.readouterr().out and not any(c[0] == "DELETE" for c in fake.calls)
    assert read("result.json")["counts"]["documents_set"] == 3 and not (tmp_path / "b").exists()
    assert run(fake, "apply", "--plan", str(plan), "--allow-retired-neighbours", "--backup-dir", str(tmp_path / "b")) == 0


def test_a_fact_its_attribute_refuses_is_kept_under_its_label(graph, tmp_path, capsys):
    fake, plan, ids = graph
    key_attr = fake.facts[ids["r3"]][0]["attribute_id"]
    fake.facts[ids["r3"]][0]["label"] = "key"
    fake.refusing_attributes.add(key_attr)
    assert run(fake, "apply", "--plan", str(plan), "--only-key", "RE-3", "--backup-dir", str(tmp_path / "b")) == 0
    new = next(nid for nid, rows in fake.facts.items() if nid in fake.nodes and nid != ids["r3"]
               and any(r["label"] == "key" and r["value"] == "RE-3" for r in rows))
    assert fake.facts[new][0]["attribute_id"] is None and fake.facts[new][0]["value"] == "RE-3"
    assert "kept under their label" in capsys.readouterr().out


def test_a_backup_folder_in_use_and_a_changed_backup_file_are_refused(graph, tmp_path):
    fake, plan, ids = graph
    backup = tmp_path / "backup"
    fake.crash_at = ["POST", "/facts", 3, "before"]
    with pytest.raises(Crash):
        run(fake, "apply", "--plan", str(plan), "--backup-dir", str(backup))
    writes = len(fake.writes())
    assert run(fake, "apply", "--plan", str(plan), "--backup-dir", str(backup)) == 2      # not empty: --resume it
    file = backup / f"{ids['a17']}.json"
    file.write_text(file.read_text(encoding="utf-8").replace("pendent", "erledigt"), encoding="utf-8")
    assert run(fake, "apply", "--plan", str(plan), "--resume", str(backup)) == 2
    assert [c for c in fake.writes()[writes:] if c[0] != "PATCH"] == []


def test_a_core_that_creates_no_node_with_groups_is_seen_before_any_delete(graph, tmp_path, capsys):
    fake, plan, ids = graph
    nodes_before = dict(fake.nodes)
    fake.fail = [["POST", "secured/graph/nodes", 403, "group_not_dominated", 1]]
    backup = tmp_path / "backup"
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(backup)) == 1
    assert "does not create a node with groups" in capsys.readouterr().out
    assert fake.nodes == nodes_before and not any(c[0] == "DELETE" for c in fake.calls)
    assert run(fake, "apply", "--plan", str(plan), "--resume", str(backup)) == 0
    assert not any(n["name"] == da.PROBE_NAME for n in fake.nodes.values())


def test_a_node_the_core_refuses_to_delete_is_left_as_it_is(graph, tmp_path, capsys):
    fake, plan, ids = graph
    fake.delete_link_limit = 0                                       # as on the graph store
    before = pictures(fake)
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json", "--backup-dir", str(tmp_path / "b")) == 1
    assert pictures(fake) == before
    assert not any(c[0] == "DELETE" and "/facts/" in c[1] for c in fake.calls)


def test_refill_puts_the_backup_facts_back_on_a_node_that_lost_them(graph, tmp_path, capsys):
    import refill_facts as rf

    fake, plan, ids = graph
    core = da.Core("https://core.invalid", fake, rate=1e9, sleep=lambda s: None)
    node = ids["a17"]
    doc, why = da.Capture(core).node(node)
    assert not why
    (tmp_path / f"{node}.json").write_text(json.dumps(doc), encoding="utf-8")
    before = pictures(fake)
    fake.facts[node] = fake.facts[node][:2]
    argv = ["--plan", str(plan), "--backup-dir", str(tmp_path), "--node", node]
    assert rf.main(["plan", *argv], core=core) == 0 and "missing: 6" in capsys.readouterr().out
    assert rf.main(["apply", *argv], core=core) == 0 and "PASS written: 6" in capsys.readouterr().out
    assert pictures(fake) == before
    fake.calls.clear()
    assert rf.main(["apply", *argv], core=core) == 0 and fake.writes() == []


PROTECTED = {"plan": {"sets": [
    {"group": "Akte 2024-017", "nodes": [
        {"type": "Akte", "key": "2026-901", "name": "2026-901 Geheim", "facts": {"status": "offen"},
         "edges": [{"relation": "akte_von", "to_type": "Mandat", "to_key": "MDT-9"}]},
        {"type": "Frist", "key": "FR-9901", "name": "Frist geheim", "description": "d", "facts": {"datum": "2026-12-23"},
         "edges": [{"relation": "frist_von", "to_type": "Akte", "to_key": "2026-901"}]}]},
    {"group": "Buchhaltung",
     "new_type": {"name": "Lohnlauf", "description": "Der Lohnlauf", "attributes": {"key": "Schlüssel", "monat": "Monat"}},
     "nodes": [{"type": "Lohnlauf", "key": "LL-1", "name": "Lohnlauf 1", "facts": {"monat": "2026-12"}, "mandat": "MDT-9"}]},
]}}


def test_protected_nodes_are_created_with_their_groups_once(world, tmp_path, capsys):
    import protected_nodes as pn

    fake, plan, ids = world
    fake.node_type("Mitarbeiter")
    mandat, pk = fake.node("Mandat", "MDT-9"), fake.node("Mitarbeiter", "MA-PK")
    assert run(fake, "apply", "--plan", str(plan), "--out", "r.json", "--no-recreate") in (0, 1)
    f = tmp_path / "protected.yaml"
    f.write_text(yaml.safe_dump(PROTECTED, allow_unicode=True), encoding="utf-8")
    core = da.Core("https://core.invalid", fake, rate=1e9, sleep=lambda s: None)
    argv = ["--plan", str(plan), "--file", str(f)]
    capsys.readouterr()
    assert pn.main(["check", *argv], core=core) == 1
    assert pn.main(["apply", *argv], core=core) == 0
    out = capsys.readouterr().out
    assert "failed: 0" in out
    akte, frist, lauf = fake.by_key("2026-901"), fake.by_key("FR-9901"), fake.by_key("LL-1")
    assert fake.nodes[akte]["access_group_ids"] == groups_of(fake, "Akte 2024-017") == fake.nodes[frist]["access_group_ids"]
    assert fake.nodes[lauf]["access_group_ids"] == groups_of(fake, "Buchhaltung")
    assert fake.type_groups[fake.types["Lohnlauf"]] == groups_of(fake, "Buchhaltung")
    pairs = {(e["node_lo"], e["relation"], e["node_hi"]) for e in fake.edges}
    assert {(akte, "akte_von", mandat), (frist, "frist_von", akte), (lauf, "lohnlauf_von", mandat),
            (lauf, "lohnlauf_durch", pk)} <= pairs
    assert {f["label"] or "attr" for f in fake.facts[lauf]} == {"key", "attr", "source"} and len(fake.facts[lauf]) == 3
    fake.calls.clear()
    assert pn.main(["apply", *argv], core=core) == 0 and fake.writes() == []
    assert pn.main(["check", *argv], core=core) == 0
