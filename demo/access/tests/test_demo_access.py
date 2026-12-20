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


class FakeCore:
    """The routes of the secure API the tool uses, over plain dicts. `fail` holds answers to give first:
    (method, path part, status, error_code, times)."""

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
        self.nodes[nid] = {"id": nid, "name": name or key, "node_type_id": tid, "access_group_ids": []}
        key_attr = next(a for a, n in self.attrs[tid].items() if n == "key")
        rows = [{"id": self.new_id(), "node_id": nid, "attribute_id": key_attr, "label": "key" if label else None,
                 "value": key, "curation_status": "confirmed"}]
        for fact, value in (facts or {}).items():
            rows.append({"id": self.new_id(), "node_id": nid, "attribute_id": None, "label": fact, "value": value,
                         "curation_status": "confirmed"})
        self.facts[nid] = rows
        return nid

    def edge(self, src: str, relation: str, dst: str) -> None:
        self.edges.append({"id": self.new_id(), "node_lo": src, "node_hi": dst, "relation": relation})

    def document(self, pointer: str, groups=(), folder: str = "__acl_folder_none__") -> None:
        self.documents[pointer] = {"pointer": pointer, "pointers": [pointer], "document_uuid": self.new_id(),
                                   "access_groups": list(groups), "acl_folder_id": folder}

    # -- the session the tool talks to -----------------------------------------------------------------------------
    def request(self, method, url, params=None, json=None, timeout=None):  # noqa: A002 - requests' own name
        path = urlparse(url).path.lstrip("/")
        self.calls.append((method, path))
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
        if path == "secured/graph/node-types":
            return Response(200, {"node_types": [{"id": tid, "name": name} for name, tid in self.types.items()]})
        if path.startswith("secured/graph/node-types/") and path.endswith("/schema"):
            return Response(200, {"attributes": [{"id": a, "name": n} for a, n in self.attrs[parts[-2]].items()]})
        if path == "secured/graph/nodes":
            rows = [n for n in self.nodes.values() if n["node_type_id"] == params.get("node_type_id")
                    and (not params.get("q") or params["q"].lower() in n["name"].lower())]
            return Response(200, {"nodes": [dict(n) for n in rows]})
        if path.startswith("secured/graph/nodes/") and method == "GET":
            node = self.nodes.get(parts[-1])
            if node is None:
                return Response(404, {"error_code": "not_found"})
            return Response(200, {"node": dict(node), "facts": self.facts.get(parts[-1], []),
                                  "assignments": [{"pointer": p, "status": "active"}
                                                  for p in self.assignments.get(parts[-1], [])]})
        if path.startswith("secured/graph/nodes/") and method == "PATCH":
            if not self.patch_supported:
                return Response(503, {"status": "error", "error_code": "brain_cutover_in_progress"}, {"Retry-After": "0"})
            node = self.nodes.get(parts[-1])
            ids = self.resolve_groups(body.get("required_groups") or [])
            if node is None or ids is None:
                return Response(404, {"error_code": "unknown_group"})
            node["access_group_ids"] = ids
            return Response(200, {"node": dict(node)})
        if path == "secured/graph/facts/batch":
            assert len(body["node_ids"]) <= 500
            return Response(200, {"facts_by_node": {n: self.facts[n] for n in body["node_ids"] if n in self.facts}})
        if path == "secured/graph/edges":
            nid = params.get("node_id")
            return Response(200, {"edges": [e for e in self.edges if nid in (e["node_lo"], e["node_hi"])]})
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
    assert run(fake, "apply", "--plan", str(plan), "--out", "result.json") == 1
    patches = [c for c in fake.calls if c[0] == "PATCH"]
    assert len(patches) == 3                                         # one node, three tries, then no other node
    result = read("result.json")
    assert sum(1 for f in result["failures"] if f["kind"] == "node") == 8
    assert result["counts"]["documents_set"] == 3                    # the documents are still walled
    out = capsys.readouterr().out
    assert "graph store" in out and "stopped early" in out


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
