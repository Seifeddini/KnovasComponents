#!/usr/bin/env python3
"""Put access restrictions into a DEMO tenant of the Knovas Brain (invented data), from one YAML plan.

    python demo_access.py plan  --plan quarzfels.yaml            read only: resolve, print counts, write the resolved plan
    python demo_access.py apply --plan quarzfels.yaml            create missing groups, set the groups on nodes and documents
    python demo_access.py check --plan quarzfels.yaml            read only: PASS/FAIL per rule, counts only
    python demo_access.py undo  --plan quarzfels.yaml            back to unrestricted (groups stay unless --delete-groups)

The tenant is the client certificate's (BRAIN_API_URL, BRAIN_CERT, BRAIN_KEY, BRAIN_CA, or --api --cert --key --ca).
Nothing here names a person to the Core: `people` and `agents` of a plan are only checked and copied into the result
for the tool that provisions them. Output is counts and group names, never a node's name, a fact or a certificate.

Routes used (the Core's secure API; contracts in Knovas_Developer_Kit/api):
    GET    /secured/access_groups                       the group tree (nested), read before anything is decided
    POST   /secured/access_groups                       {name, parent: <parent group id>}
    DELETE /secured/access_groups/<id>                  only with undo --delete-groups
    GET    /secured/graph/node-types                    type name -> id
    GET    /secured/graph/node-types/<id>/schema        attribute id -> fact name (a fact's label wins when it has one)
    GET    /secured/graph/nodes?node_type_id=&q=        the nodes of a type, each with its access_group_ids
    POST   /secured/graph/facts/batch                   {node_ids: [...]}   (the key fact, a rule's `where` fact, the path fact)
    GET    /secured/graph/edges?node_id=                what hangs on a node (`include`)
    PATCH  /secured/graph/nodes/<id>                    {required_groups: [group ids]}    ([] = unrestricted)
    GET    /secured/graph/nodes/<id>                    assignments: the stored documents filed on a node
    GET    /secured/documents?limit=&after=             the document inventory with each document's access_groups
    PUT    /secured/document_access                     {pointer, access_groups: [group ids]}

A node matched by two rules belongs to the first rule of the plan that matches it (so "every invoice that is not in a
protected matter" is simply a later rule). Writes are sequential and paced; 429, 5xx and dropped connections are
retried with a backoff. Every command resolves the tenant's current state first, so a second apply changes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable

import yaml

TOOL_VERSION = 1
ALIASES = ("admin", "everyone")
RETRY_STATUSES = {429, 500, 502, 503, 504}
BACKOFF = (1.0, 2.0, 4.0, 8.0, 16.0, 30.0)
MAX_GROUPS_PER_OBJECT = 32          # the Core's DOCUMENT_MAX_ASSIGNED_GROUPS
FACTS_BATCH = 20                    # node ids per facts read: one admission unit each, the standard burst is 20
DOCUMENTS_PAGE = 500
ACL_MARK = "__acl_"                 # what starts the Core's marks in acl_folder_id (no folder rule)
STORE_HINT = ("The Core answered 503 brain_cutover_in_progress to the first node write on every try. On a tenant whose "
              "Brain is on the graph store the Core cannot change the groups of an existing node yet "
              "(GraphKnowledgeGraphRepository.set_object_acl serves node types only): a gap in the Core, not in "
              "the plan. No further node was tried.")


class PlanError(Exception):
    """The plan file is wrong, or the tenant does not fit it. Nothing was written."""


class CoreError(Exception):
    """An answer the tool cannot go on from: status and error code only (a body may quote tenant content)."""

    def __init__(self, method: str, path: str, status: int, code: str | None):
        super().__init__(f"{method} {path} -> {status} {code or 'no_error_code'}")
        self.status, self.code = status, code


# ---------------------------------------------------------------------------------------------------------------------
# the client
# ---------------------------------------------------------------------------------------------------------------------

class Core:
    """Sequential, paced client of the secure API with retries. `session` is a requests.Session (or a stand-in)."""

    def __init__(self, base_url: str, session: Any, rate: float = 8.0, max_attempts: int = 6,
                 sleep: Callable[[float], None] = time.sleep):
        self.base, self.s = base_url.rstrip("/"), session
        self.rate, self.max_attempts, self.sleep = max(0.1, rate), max(1, max_attempts), sleep
        self.requests_made = self.retries = 0

    def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None,
             ok: tuple[int, ...] = (200,), units: int = 1, attempts: int | None = None) -> tuple[int, Any]:
        """(status, json) once the status is in `ok`; CoreError otherwise. A retryable answer is sent again."""
        url = f"{self.base}/{path.lstrip('/')}"
        limit = attempts or self.max_attempts
        status, data, code = 599, None, None
        for attempt in range(limit):
            wait = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            try:
                r = self.s.request(method, url, params=params, json=body, timeout=90)
            except Exception as exc:  # noqa: BLE001 - a dropped connection or a timeout (requests' own classes)
                if not _is_connection_error(exc):
                    raise
                status, data, code = 599, None, "connection"
            else:
                self.requests_made += 1
                status = r.status_code
                try:
                    data = r.json()
                except ValueError:
                    data = None
                code = data.get("error_code") if isinstance(data, dict) else None
                if status in ok:
                    self.sleep(max(1, units) / self.rate)
                    return status, data
                if status not in RETRY_STATUSES:
                    raise CoreError(method, path, status, code)
                named = _seconds((getattr(r, "headers", None) or {}).get("Retry-After"))
                if named is not None:
                    wait = min(max(named, 0.5), 60.0)
            if attempt + 1 < limit:
                self.retries += 1
                self.sleep(wait)
        raise CoreError(method, path, status, code)


def _is_connection_error(exc: Exception) -> bool:
    try:
        import requests
        if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
            return True
    except ImportError:  # pragma: no cover - requests is a dependency of the tool
        pass
    return isinstance(exc, (ConnectionError, TimeoutError))


def _seconds(value: Any) -> float | None:
    try:
        n = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < float("inf") else None


def connect(args: argparse.Namespace, tenant: str) -> Core:
    """The mTLS client from the flags or the environment. Reads the certificate's CN only to compare the tenant."""
    import requests

    api = args.api or os.environ.get("BRAIN_API_URL")
    cert = args.cert or os.environ.get("BRAIN_CERT")
    key = args.key or os.environ.get("BRAIN_KEY")
    ca = args.ca or os.environ.get("BRAIN_CA")
    if not (api and cert and key and ca):
        raise PlanError("the API and the tenant's client certificate are needed: --api --cert --key --ca, or "
                        "BRAIN_API_URL, BRAIN_CERT, BRAIN_KEY and BRAIN_CA")
    for label, path in (("certificate", cert), ("key", key), ("CA bundle", ca)):
        if not Path(path).is_file():
            raise PlanError(f"the {label} file does not exist")
    cn = certificate_common_name(cert)
    if cn is None:
        print("note: the certificate's tenant could not be read here; the group ids of the plan are the check")
    elif tenant.lower() not in cn.lower():
        raise PlanError("the client certificate belongs to another tenant than the plan names; nothing was sent")
    session = requests.Session()
    session.cert, session.verify = (cert, key), ca
    return Core(api, session, rate=args.rate, max_attempts=args.max_attempts)


def certificate_common_name(cert_path: str) -> str | None:
    """The subject CN of a PEM certificate (the tenant id), or None when this Python cannot decode it."""
    try:
        import ssl
        decoded = ssl._ssl._test_decode_cert(cert_path)  # noqa: SLF001 - the standard library's only X.509 reader
        for rdn in decoded.get("subject", ()):
            for name, value in rdn:
                if name == "commonName":
                    return str(value)
    except Exception:  # noqa: BLE001 - unreadable here: the caller falls back to the group ids
        return None
    return None


# ---------------------------------------------------------------------------------------------------------------------
# the plan file
# ---------------------------------------------------------------------------------------------------------------------

def norm_name(name: str) -> str:
    """The Core's uniqueness key of a group name (normalize_group_name)."""
    return str(name).replace("\x00", "").strip().casefold()


def load_plan(path: str | Path) -> dict:
    raw = Path(path).read_bytes()
    plan = yaml.safe_load(raw)
    if not isinstance(plan, dict):
        raise PlanError("the plan is not a YAML mapping")
    plan["_sha256"] = hashlib.sha256(raw).hexdigest()
    plan["_stem"] = Path(path).stem
    validate_plan(plan)
    return plan


def validate_plan(plan: dict) -> None:
    """Everything that can be checked without the tenant. Raises PlanError with every finding."""
    bad: list[str] = []
    try:
        uuid.UUID(str(plan.get("tenant")))
    except ValueError:
        bad.append("tenant must be the tenant's UUID")
    groups = plan.get("groups") or []
    names: dict[str, str] = {}
    for g in groups:
        name = (g or {}).get("name")
        if not name or not isinstance(name, str) or len(name) > 128:
            bad.append("every group needs a name of 1 to 128 characters")
            continue
        if norm_name(name) in ALIASES:
            bad.append(f"group '{name}': admin and everyone are the tenant's own groups and are never created")
        if norm_name(name) in names:
            bad.append(f"group '{name}' is named twice")
        names[norm_name(name)] = name
    for g in groups:
        parent = (g or {}).get("parent")
        if parent is None:
            continue
        if norm_name(parent) == "everyone":
            bad.append(f"group '{g.get('name')}': the everyone group has no child groups")
        elif norm_name(parent) != "admin" and norm_name(parent) not in names:
            bad.append(f"group '{g.get('name')}': parent '{parent}' is not a group of the plan")
    known = set(names) | set(ALIASES)

    def check_groups(where: str, listed: Any, allow_empty: bool = False) -> None:
        if not isinstance(listed, list) or (not listed and not allow_empty):
            bad.append(f"{where}: groups must be a list of group names")
            return
        if len(listed) > MAX_GROUPS_PER_OBJECT:
            bad.append(f"{where}: at most {MAX_GROUPS_PER_OBJECT} groups")
        for name in listed:
            if norm_name(name) not in known:
                bad.append(f"{where}: group '{name}' is not in the plan")

    seen_rules: set[str] = set()
    for i, rule in enumerate(plan.get("rules") or []):
        label = f"rule '{(rule or {}).get('name') or i + 1}'"
        if not (rule or {}).get("name") or rule["name"] in seen_rules:
            bad.append(f"{label}: every rule needs its own name")
        seen_rules.add((rule or {}).get("name"))
        check_groups(label, (rule or {}).get("groups"))
        sel = (rule or {}).get("select") or {}
        if not sel.get("type"):
            bad.append(f"{label}: select needs a type")
        if sum(1 for k in ("key", "keys", "where") if sel.get(k)) > 1:
            bad.append(f"{label}: select takes one of key, keys, where")
        where = sel.get("where")
        if where and (not where.get("fact") or ("equals" in where) == ("in" in where)):
            bad.append(f"{label}: where needs a fact and one of equals, in")
        _check_includes(label, (rule or {}).get("include"), bad)
    for kind in ("people", "agents"):
        for i, entry in enumerate(plan.get(kind) or []):
            who = (entry or {}).get("email") or (entry or {}).get("id") or f"{kind} {i + 1}"
            check_groups(f"{kind} '{who}'", (entry or {}).get("groups"))
    documents = plan.get("documents") or {}
    if not isinstance(documents, dict):
        bad.append("documents must be a mapping (node_types, path_fact, assignments)")
    if bad:
        raise PlanError("the plan has " + str(len(bad)) + " problem(s):\n  - " + "\n  - ".join(bad))


def _check_includes(label: str, includes: Any, bad: list[str], depth: int = 1) -> None:
    if includes is None:
        return
    if not isinstance(includes, list) or depth > 3:
        bad.append(f"{label}: include is a list, nested at most three deep")
        return
    for inc in includes:
        if not isinstance(inc, dict) or not inc.get("type"):
            bad.append(f"{label}: every include needs a type")
            continue
        if inc.get("direction", "any") not in ("in", "out", "any"):
            bad.append(f"{label}: direction is in, out or any")
        _check_includes(label, inc.get("include"), bad, depth + 1)


# ---------------------------------------------------------------------------------------------------------------------
# reading the tenant
# ---------------------------------------------------------------------------------------------------------------------

class Groups:
    """The tenant's group tree, flat: id -> {id, name, parent, is_admin, is_everyone}."""

    def __init__(self, nested: list[dict]):
        self.by_id: dict[str, dict] = {}

        def walk(nodes: list[dict], parent: str | None) -> None:
            for n in nodes or []:
                gid = str(n["group_id"])
                self.by_id[gid] = {"id": gid, "name": n.get("name") or "", "parent": parent,
                                   "is_admin": bool(n.get("is_admin")), "is_everyone": bool(n.get("is_everyone"))}
                walk(n.get("children") or [], gid)

        walk(nested, None)
        self.by_name = {norm_name(g["name"]): g for g in self.by_id.values()}
        self.admin = next((g for g in self.by_id.values() if g["is_admin"]), None)
        self.everyone = next((g for g in self.by_id.values() if g["is_everyone"]), None)

    @classmethod
    def read(cls, core: Core) -> "Groups":
        _, data = core.call("GET", "secured/access_groups")
        return cls((data or {}).get("groups") or [])

    def find(self, name: str) -> dict | None:
        """A group by plan name; admin and everyone are the tenant's flagged groups whatever they are called."""
        key = norm_name(name)
        if key == "admin":
            return self.admin
        if key == "everyone":
            return self.everyone
        return self.by_name.get(key)

    def ids(self, names: list[str]) -> list[str] | None:
        """Sorted ids of `names`, or None while one of them does not exist yet."""
        found = [self.find(n) for n in names]
        return None if any(g is None for g in found) else sorted({g["id"] for g in found})


def check_tenant(plan: dict, groups: Groups) -> None:
    """The tenant behind the certificate is the plan's: it has both special groups, with the ids the plan expects."""
    if groups.admin is None or groups.everyone is None:
        raise PlanError("the tenant has no administrator group or no everyone group; this tool creates neither")
    expected = plan.get("special_groups") or {}
    for alias, group in (("admin", groups.admin), ("everyone", groups.everyone)):
        want = expected.get(alias)
        if want and str(want).lower() != group["id"].lower():
            raise PlanError(f"the tenant's {alias} group is not the one the plan expects: this certificate belongs "
                            "to another tenant, or the plan is stale. Nothing was written.")


def plan_groups(plan: dict, groups: Groups) -> tuple[list[dict], list[str]]:
    """(the plan's groups that are missing, parents first; problems with the ones that exist)."""
    missing, problems = [], []
    for g in plan.get("groups") or []:
        have = groups.find(g["name"])
        if have is None:
            missing.append({"name": g["name"], "parent": g.get("parent")})
            continue
        if have["is_admin"] or have["is_everyone"]:
            problems.append(f"group '{g['name']}' is the tenant's administrator or everyone group")
            continue
        want_parent = groups.find(g["parent"]) if g.get("parent") else None
        if (g.get("parent") and want_parent is None) or (want_parent or {}).get("id") != have["parent"]:
            problems.append(f"group '{g['name']}' exists under another parent than the plan names "
                            "(the Core has no move; rename or delete it by hand, or change the plan)")
    order, placed = [], {norm_name(n) for n in ALIASES} | {norm_name(g["name"]) for g in groups.by_id.values()}
    pending = list(missing)
    while pending:
        before = len(pending)
        for g in list(pending):                          # plan order, a parent before its children
            if g["parent"] is None or norm_name(g["parent"]) in placed:
                order.append(g)
                placed.add(norm_name(g["name"]))
                pending.remove(g)
        if len(pending) == before:
            problems.append("the plan's group parents form a cycle")
            break
    return order, problems


class Tenant:
    """Cached reads of one tenant's graph and document inventory."""

    def __init__(self, core: Core):
        self.core = core
        self._types: dict[str, str] | None = None
        self._nodes: dict[str, dict[str, dict]] = {}
        self._attrs: dict[str, dict[str, str]] = {}
        self._facts: dict[str, dict[str, list[str]]] = {}
        self._edges: dict[str, list[dict]] = {}
        self._inventory: list[dict] | None = None

    def type_id(self, name: str) -> str:
        if self._types is None:
            _, data = self.core.call("GET", "secured/graph/node-types")
            self._types = {t["name"]: str(t["id"]) for t in (data or {}).get("node_types") or []}
        if name not in self._types:
            raise PlanError(f"the tenant has no node type '{name}'")
        return self._types[name]

    def nodes(self, type_name: str) -> dict[str, dict]:
        """Every node of a type: id -> {id, type, groups (None when the Core did not say)}."""
        if type_name not in self._nodes:
            self._nodes[type_name] = self._list(type_name, None)
        return self._nodes[type_name]

    def search(self, type_name: str, text: str) -> dict[str, dict]:
        """The nodes of a type whose name contains `text` (the Core's own substring filter)."""
        return self._list(type_name, text)

    def _list(self, type_name: str, q: str | None) -> dict[str, dict]:
        params = {"node_type_id": self.type_id(type_name)}
        if q:
            params["q"] = q
        _, data = self.core.call("GET", "secured/graph/nodes", params=params)
        out = {}
        for n in (data or {}).get("nodes") or []:
            groups = n.get("access_group_ids")
            out[str(n["id"])] = {"id": str(n["id"]), "type": type_name,
                                 "groups": None if groups is None else sorted(str(g) for g in groups)}
        return out

    def _attribute_names(self, type_name: str) -> dict[str, str]:
        if type_name not in self._attrs:
            _, data = self.core.call("GET", f"secured/graph/node-types/{self.type_id(type_name)}/schema")
            self._attrs[type_name] = {str(a["id"]): a["name"] for a in (data or {}).get("attributes") or []}
        return self._attrs[type_name]

    def facts(self, type_name: str, node_ids: list[str]) -> dict[str, dict[str, list[str]]]:
        """node id -> fact name -> values, for nodes of one type. Rejected facts are left out."""
        names = self._attribute_names(type_name)
        todo = [n for n in node_ids if n not in self._facts]
        for i in range(0, len(todo), FACTS_BATCH):
            batch = todo[i:i + FACTS_BATCH]
            _, data = self.core.call("POST", "secured/graph/facts/batch", body={"node_ids": batch}, units=len(batch))
            by_node = (data or {}).get("facts_by_node") or {}
            for nid in batch:
                found: dict[str, list[str]] = {}
                for f in by_node.get(nid) or []:
                    if f.get("curation_status") == "rejected":
                        continue
                    name = f.get("label") or names.get(str(f.get("attribute_id") or ""))
                    if name:
                        found.setdefault(str(name), []).append(_text(f.get("value")))
                self._facts[nid] = found
        return {n: self._facts.get(n, {}) for n in node_ids}

    def edges(self, node_id: str) -> list[dict]:
        if node_id not in self._edges:
            _, data = self.core.call("GET", "secured/graph/edges", params={"node_id": node_id})
            self._edges[node_id] = [{"lo": str(e.get("node_lo")), "hi": str(e.get("node_hi")),
                                     "relation": e.get("relation")} for e in (data or {}).get("edges") or []]
        return self._edges[node_id]

    def assignments(self, node_id: str) -> list[str]:
        """The pointers of the stored documents filed on a node."""
        _, data = self.core.call("GET", f"secured/graph/nodes/{node_id}")
        return [str(a["pointer"]) for a in (data or {}).get("assignments") or [] if a.get("pointer")]

    def inventory(self) -> list[dict]:
        """Every stored document: {pointer, pointers, uuid, groups, folder_rule}."""
        if self._inventory is None:
            out, after = [], None
            while True:
                params: dict[str, Any] = {"limit": DOCUMENTS_PAGE}
                if after:
                    params["after"] = after
                _, data = self.core.call("GET", "secured/documents", params=params)
                for d in (data or {}).get("documents") or []:
                    pointers = [str(p) for p in d.get("pointers") or []]
                    if d.get("pointer") and str(d["pointer"]) not in pointers:
                        pointers.insert(0, str(d["pointer"]))
                    if not pointers:
                        continue
                    folder = d.get("acl_folder_id")
                    out.append({"pointer": str(d.get("pointer") or pointers[0]), "pointers": pointers,
                                "uuid": str(d.get("document_uuid") or pointers[0]),
                                "groups": sorted(str(g) for g in d.get("access_groups") or []),
                                "folder_rule": bool(folder) and not str(folder).startswith(ACL_MARK)})
                after = (data or {}).get("next_after")
                if not after:
                    break
            self._inventory = out
        return self._inventory


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def norm_path(value: str) -> str:
    """A pointer or a path fact, comparable: NFC, forward slashes, no leading slash, lower case."""
    value = unicodedata.normalize("NFC", str(value)).replace("\\", "/").strip().lower()
    return "/".join(p for p in value.split("/") if p)


class DocumentIndex:
    """Stored documents by pointer and by every path suffix of a pointer."""

    def __init__(self, inventory: list[dict]):
        self.exact: dict[str, dict] = {}
        self.suffix: dict[str, list[dict]] = {}
        for doc in inventory:
            for pointer in doc["pointers"]:
                self.exact[pointer] = doc
                parts = norm_path(pointer).split("/")
                for i in range(len(parts)):
                    bucket = self.suffix.setdefault("/".join(parts[i:]), [])
                    if doc not in bucket:
                        bucket.append(doc)

    def by_path(self, value: str) -> tuple[dict | None, str]:
        """(the one document a path names, how) or (None, 'none' | 'ambiguous'). The whole path must be the end of
        a pointer; else the pointer must be the end of the path, at least folder and file name."""
        parts = norm_path(value).split("/")
        if not parts or not parts[0]:
            return None, "none"
        hits = self.suffix.get("/".join(parts), [])
        for drop in range(1, max(1, len(parts) - 1)):
            if hits:
                break
            tail = "/".join(parts[drop:])
            hits = [d for d in self.suffix.get(tail, []) if any(norm_path(p) == tail for p in d["pointers"])]
        if len(hits) == 1:
            return hits[0], "path"
        return None, "ambiguous" if hits else "none"


# ---------------------------------------------------------------------------------------------------------------------
# resolving the rules
# ---------------------------------------------------------------------------------------------------------------------

def select_nodes(tenant: Tenant, sel: dict, label: str, warnings: list[str]) -> dict[str, dict]:
    type_name = sel["type"]
    keys = [str(sel["key"])] if sel.get("key") else [str(k) for k in sel.get("keys") or []]
    narrowed = tenant.search(type_name, sel["name_contains"]) if sel.get("name_contains") else None
    if keys:
        found: dict[str, dict] = {}
        open_keys = set(keys)

        def take(candidates: dict[str, dict]) -> None:
            facts = tenant.facts(type_name, list(candidates))
            for nid, node in candidates.items():
                hit = open_keys & set(facts[nid].get("key", []))
                if hit:
                    found[nid] = node
                    open_keys.difference_update(hit)

        if narrowed is not None:
            take(narrowed)
        for key in list(open_keys):                      # a key is often part of the name: a cheap first look
            if key in open_keys:
                take(tenant.search(type_name, key))
        if open_keys:                                    # else every node of the type
            take({n: v for n, v in tenant.nodes(type_name).items() if n not in found})
        if open_keys:
            raise PlanError(f"{label}: no {type_name} node has the key " + ", ".join(sorted(open_keys)))
        return found
    candidates = narrowed if narrowed is not None else tenant.nodes(type_name)
    where = sel.get("where")
    if not where:
        return dict(candidates)
    wanted = {_text(where["equals"])} if "equals" in where else {_text(v) for v in where["in"]}
    facts = tenant.facts(type_name, list(candidates))
    found = {nid: node for nid, node in candidates.items() if wanted & set(facts[nid].get(where["fact"], []))}
    if not found:
        warnings.append(f"{label}: no {type_name} node has {where['fact']} as the plan asks")
    return found


def walk_includes(tenant: Tenant, parents: dict[str, dict], includes: list[dict] | None,
                  matched: dict[str, dict]) -> None:
    for inc in includes or []:
        pool = tenant.nodes(inc["type"])
        direction, relation = inc.get("direction", "any"), inc.get("relation")
        children: dict[str, dict] = {}
        for pid in parents:
            for e in tenant.edges(pid):
                if relation and e["relation"] != relation:
                    continue
                if e["hi"] == pid and e["lo"] != pid and direction in ("in", "any") and e["lo"] in pool:
                    children[e["lo"]] = pool[e["lo"]]
                if e["lo"] == pid and e["hi"] != pid and direction in ("out", "any") and e["hi"] in pool:
                    children[e["hi"]] = pool[e["hi"]]
        matched.update(children)
        walk_includes(tenant, children, inc.get("include"), matched)


def resolve_documents(tenant: Tenant, plan: dict, nodes: dict[str, dict], index: DocumentIndex,
                      taken: set[str]) -> tuple[list[dict], dict[str, int]]:
    cfg = plan.get("documents") or {}
    node_types = set(cfg.get("node_types") or ["Dokument"])
    path_fact = cfg.get("path_fact")
    counts = {"nodes_looked_at": 0, "by_assignment": 0, "by_path": 0, "nodes_without_stored_document": 0,
              "ambiguous_paths": 0, "under_folder_rule": 0, "claimed_by_earlier_rule": 0}
    out: dict[str, dict] = {}
    by_type: dict[str, list[str]] = {}
    for nid, node in nodes.items():
        if node["type"] in node_types:
            by_type.setdefault(node["type"], []).append(nid)
    for type_name, ids in by_type.items():
        facts = tenant.facts(type_name, ids) if path_fact else {}
        for nid in ids:
            counts["nodes_looked_at"] += 1
            hits: list[tuple[dict, str]] = []
            if cfg.get("assignments", True):
                for pointer in tenant.assignments(nid):
                    if pointer in index.exact:
                        hits.append((index.exact[pointer], "by_assignment"))
            for value in (facts.get(nid, {}).get(path_fact, []) if path_fact else []):
                doc, how = index.by_path(value)
                if doc is not None:
                    hits.append((doc, "by_path"))
                elif how == "ambiguous":
                    counts["ambiguous_paths"] += 1
            if not hits:
                counts["nodes_without_stored_document"] += 1
            for doc, how in hits:
                if doc["uuid"] in out:
                    continue
                if doc["uuid"] in taken:
                    counts["claimed_by_earlier_rule"] += 1
                    continue
                if doc["folder_rule"]:
                    counts["under_folder_rule"] += 1
                    continue
                counts[how] += 1
                out[doc["uuid"]] = {"pointer": doc["pointer"], "uuid": doc["uuid"], "groups": doc["groups"]}
    taken.update(out)
    return list(out.values()), counts


def resolve(core: Core, plan: dict) -> dict:
    """The plan against the tenant as it is now. Reads only."""
    groups = Groups.read(core)
    check_tenant(plan, groups)
    missing, problems = plan_groups(plan, groups)
    tenant = Tenant(core)
    warnings: list[str] = []
    rules_out, taken_nodes, taken_docs = [], set(), set()
    index: DocumentIndex | None = None
    for rule in plan.get("rules") or []:
        label = f"rule '{rule['name']}'"
        roots = select_nodes(tenant, rule["select"], label, warnings)
        matched = dict(roots)
        walk_includes(tenant, roots, rule.get("include"), matched)
        own = {nid: node for nid, node in matched.items() if nid not in taken_nodes}
        taken_nodes.update(own)
        documents, doc_counts = [], {}
        if rule.get("documents"):
            if index is None:
                index = DocumentIndex(tenant.inventory())
            documents, doc_counts = resolve_documents(tenant, plan, own, index, taken_docs)
        by_type: dict[str, int] = {}
        for node in own.values():
            by_type[node["type"]] = by_type.get(node["type"], 0) + 1
        if not own:
            warnings.append(f"{label}: matches no node")
        unread = sum(1 for n in own.values() if n["groups"] is None)
        if unread:
            warnings.append(f"{label}: the Core did not say which groups {unread} node(s) carry")
        rules_out.append({"name": rule["name"], "groups": list(rule["groups"]),
                          "target": groups.ids(rule["groups"]),
                          "nodes": sorted(own.values(), key=lambda n: (n["type"], n["id"])),
                          "documents": sorted(documents, key=lambda d: d["pointer"]),
                          "counts": {"roots": len(roots), "nodes": len(own), "by_type": dict(sorted(by_type.items())),
                                     "claimed_by_earlier_rule": len(matched) - len(own),
                                     "documents": len(documents), **({"document_matching": doc_counts} if doc_counts else {})}})
    return {"tool": "demo_access", "version": TOOL_VERSION, "tenant": plan["tenant"], "plan_sha256": plan["_sha256"],
            "groups": {"special": {"admin": groups.admin["id"], "everyone": groups.everyone["id"]},
                       "existing": {g["name"]: groups.find(g["name"])["id"] for g in plan.get("groups") or []
                                    if groups.find(g["name"])},
                       "missing": missing, "other_groups_in_tenant": len(groups.by_id) - 2 - sum(
                           1 for g in plan.get("groups") or [] if groups.find(g["name"]))},
            "rules": rules_out, "people": plan.get("people") or [], "agents": plan.get("agents") or [],
            "warnings": warnings, "problems": problems, "requests": core.requests_made}


# ---------------------------------------------------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------------------------------------------------

def write_json(path: str | Path, data: dict) -> None:
    Path(path).write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


def print_resolved(resolved: dict) -> None:
    g = resolved["groups"]
    print(f"groups: {len(g['existing'])} of the plan exist, {len(g['missing'])} to create"
          + (" (" + ", ".join(m["name"] for m in g["missing"]) + ")" if g["missing"] else "")
          + f"; {g['other_groups_in_tenant']} other group(s) in the tenant are left alone")
    for rule in resolved["rules"]:
        c = rule["counts"]
        types = ", ".join(f"{n} {t}" for t, n in c["by_type"].items()) or "nothing"
        line = f"rule '{rule['name']}' -> [{', '.join(rule['groups'])}]: {c['nodes']} nodes ({types})"
        if c["claimed_by_earlier_rule"]:
            line += f"; {c['claimed_by_earlier_rule']} belong to an earlier rule"
        if "document_matching" in c:
            m = c["document_matching"]
            line += (f"; {c['documents']} stored documents ({m['by_assignment']} by assignment, {m['by_path']} by path; "
                     f"{m['nodes_without_stored_document']} nodes without one, {m['ambiguous_paths']} ambiguous, "
                     f"{m['under_folder_rule']} under a folder rule and left alone)")
        print(line)
    for w in resolved["warnings"]:
        print(f"warning: {w}")
    for p in resolved["problems"]:
        print(f"problem: {p}")


def _same(current: list[str] | None, target: list[str] | None) -> bool:
    return current is not None and target is not None and sorted(current) == sorted(target)


def cmd_plan(core: Core, plan: dict, args: argparse.Namespace) -> int:
    resolved = resolve(core, plan)
    print_resolved(resolved)
    writes = len(resolved["groups"]["missing"])
    for rule in resolved["rules"]:
        writes += sum(1 for n in rule["nodes"] if not _same(n["groups"], rule["target"]))
        writes += sum(1 for d in rule["documents"] if not _same(d["groups"], rule["target"]))
    resolved["writes_needed"] = writes
    out = args.out or f"{plan['_stem']}.resolved.json"
    write_json(out, resolved)
    print(f"apply would send {writes} write(s); {core.requests_made} read request(s) made; resolved plan: {out}")
    return 1 if resolved["problems"] else 0


class Writer:
    """Paced writes with a count per outcome. The first write of a kind (node, document) is a probe with fewer
    tries; a kind whose probe fails, or that fails `stop_after` times in a row, is not tried again in this run."""

    def __init__(self, core: Core, extra_node_body: dict | None = None, extra_doc_body: dict | None = None,
                 stop_after: int = 3):
        self.core, self.stop_after = core, stop_after
        self.node_extra, self.doc_extra = extra_node_body or {}, extra_doc_body or {}
        self.failures: list[dict] = []
        self.sent = {"node": 0, "document": 0}
        self.in_a_row = {"node": 0, "document": 0}
        self.stopped: dict[str, str | None] = {}         # kind -> the error code it stopped on

    def _send(self, kind: str, ref: str, rule: str, method: str, path: str, body: dict, stored_key: str,
              want: list[str]) -> bool:
        if kind in self.stopped:
            self.failures.append({"kind": kind, "id": ref, "rule": rule, "error": "not tried (stopped)"})
            return False
        probe = self.sent[kind] == 0
        try:
            _, data = self.core.call(method, path, body=body, attempts=3 if probe else None)
            stored = _stored_groups(data, stored_key)
            if stored is not None and stored != sorted(want):
                raise CoreError(method, path, 200, "groups_not_stored")
        except CoreError as exc:
            self.failures.append({"kind": kind, "id": ref, "rule": rule, "error": str(exc)})
            self.in_a_row[kind] += 1
            if probe or self.in_a_row[kind] >= self.stop_after:
                self.stopped[kind] = exc.code
            return False
        self.sent[kind] += 1
        self.in_a_row[kind] = 0
        return True

    def node(self, node_id: str, group_ids: list[str], rule: str) -> bool:
        return self._send("node", node_id, rule, "PATCH", f"secured/graph/nodes/{node_id}",
                          {"required_groups": group_ids, **self.node_extra}, "node", group_ids)

    def document(self, pointer: str, uuid_: str, group_ids: list[str], rule: str) -> bool:
        return self._send("document", uuid_, rule, "PUT", "secured/document_access",
                          {"pointer": pointer, "access_groups": group_ids, **self.doc_extra}, "document", group_ids)

    @property
    def store_refused_nodes(self) -> bool:
        return self.stopped.get("node") == "brain_cutover_in_progress"


def _stored_groups(data: Any, kind: str) -> list[str] | None:
    """The groups the Core says it stored, when its answer names them (else None: nothing to compare)."""
    if not isinstance(data, dict):
        return None
    found = (data.get("node") or {}).get("access_group_ids") if kind == "node" else data.get("access_groups")
    return None if found is None else sorted(str(g) for g in found)


def create_groups(core: Core, plan: dict, missing: list[dict]) -> tuple[Groups, int, list[dict]]:
    """Create the missing groups, parents first. A create answered 409 (it ran on an earlier try) is read back."""
    created, failures = 0, []
    groups = Groups.read(core)
    for g in missing:
        if groups.find(g["name"]) is not None:
            continue
        parent = groups.find(g["parent"]) if g.get("parent") else None
        if g.get("parent") and parent is None:
            failures.append({"kind": "group", "id": g["name"], "error": "its parent could not be created"})
            continue
        try:
            core.call("POST", "secured/access_groups", ok=(200, 201),
                      body={"name": g["name"], **({"parent": parent["id"]} if parent else {})})
            created += 1
        except CoreError as exc:
            if exc.status != 409:
                failures.append({"kind": "group", "id": g["name"], "error": str(exc)})
                continue
        groups = Groups.read(core)
        if groups.find(g["name"]) is None:
            failures.append({"kind": "group", "id": g["name"], "error": "not in the tree after its create"})
    return groups, created, failures


def _acting(args: argparse.Namespace, groups: Groups) -> tuple[dict, dict]:
    """With --acting-as-admin: the caller names the administrator group (for a tenant that enforces body-asserted
    groups). A tenant whose posture is disabled needs none, and none is sent by default."""
    if not getattr(args, "acting_as_admin", False):
        return {}, {}
    return {"access_groups": [groups.admin["id"]]}, {"acting_as": [groups.admin["id"]]}


def cmd_apply(core: Core, plan: dict, args: argparse.Namespace) -> int:
    if args.resolved:
        resolved = json.loads(Path(args.resolved).read_text(encoding="utf-8"))
        if resolved.get("tenant") != plan["tenant"] or resolved.get("plan_sha256") != plan["_sha256"]:
            raise PlanError("the resolved plan was made from another plan file or tenant; run plan again")
        now = Groups.read(core)
        check_tenant(plan, now)
        resolved["groups"]["missing"], resolved["problems"] = plan_groups(plan, now)
    else:
        resolved = resolve(core, plan)
    if resolved["problems"]:
        print_resolved(resolved)
        print("nothing was written: fix the problems above first")
        return 1
    groups, created, failures = create_groups(core, plan, resolved["groups"]["missing"])
    _, problems = plan_groups(plan, groups)
    counts = {"groups_created": created, "nodes_set": 0, "nodes_unchanged": 0, "documents_set": 0,
              "documents_unchanged": 0}
    writer = Writer(core, *_acting(args, groups), stop_after=args.stop_after)
    per_rule = []
    if failures or problems:
        for p in problems:
            failures.append({"kind": "group", "id": "-", "error": p})
    else:
        for rule in resolved["rules"]:
            target = groups.ids(rule["groups"])
            done = {"name": rule["name"], "nodes_set": 0, "nodes_unchanged": 0, "documents_set": 0,
                    "documents_unchanged": 0}
            for node in rule["nodes"]:
                if _same(node["groups"], target):
                    done["nodes_unchanged"] += 1
                elif writer.node(node["id"], target, rule["name"]):
                    done["nodes_set"] += 1
            for doc in rule["documents"]:
                if _same(doc["groups"], target):
                    done["documents_unchanged"] += 1
                elif writer.document(doc["pointer"], doc["uuid"], target, rule["name"]):
                    done["documents_set"] += 1
            for k in ("nodes_set", "nodes_unchanged", "documents_set", "documents_unchanged"):
                counts[k] += done[k]
            per_rule.append(done)
            print(f"rule '{rule['name']}': {done['nodes_set']} nodes set, {done['nodes_unchanged']} already right; "
                  f"{done['documents_set']} documents set, {done['documents_unchanged']} already right")
    failures += writer.failures
    group_ids = {g["name"]: groups.find(g["name"])["id"] for g in plan.get("groups") or [] if groups.find(g["name"])}
    group_ids.update({"admin": groups.admin["id"], "everyone": groups.everyone["id"]})

    def with_ids(entries: list[dict]) -> list[dict]:
        return [{**e, "group_ids": [group_ids[n] if n in group_ids else (groups.find(n) or {}).get("id")
                                    for n in e.get("groups") or []]} for e in entries]

    result = {"tool": "demo_access", "version": TOOL_VERSION, "command": "apply", "tenant": plan["tenant"],
              "plan_sha256": plan["_sha256"], "groups": group_ids, "counts": counts, "rules": per_rule,
              "people": with_ids(plan.get("people") or []), "agents": with_ids(plan.get("agents") or []),
              "failures": failures, "warnings": resolved["warnings"],
              "requests": core.requests_made, "retries": core.retries}
    out = args.out or f"{plan['_stem']}.result.json"
    write_json(out, result)
    changed = created + counts["nodes_set"] + counts["documents_set"]
    print(f"groups created: {created}; nodes set: {counts['nodes_set']}, already right: {counts['nodes_unchanged']}; "
          f"documents set: {counts['documents_set']}, already right: {counts['documents_unchanged']}; "
          f"failures: {len(failures)}; requests: {core.requests_made} ({core.retries} retried)")
    if not changed and not failures:
        print("nothing to change: the tenant already carries the plan")
    if failures:
        kinds: dict[str, int] = {}
        for f in failures:
            kinds[f["error"]] = kinds.get(f["error"], 0) + 1
        for error, n in sorted(kinds.items(), key=lambda kv: -kv[1])[:5]:
            print(f"failed x{n}: {_shorten(error)}")
        for kind in writer.stopped:
            print(f"stopped early: {kind} writes kept failing and were not tried further")
        if writer.store_refused_nodes:
            print(STORE_HINT)
    print(f"result: {out}")
    return 1 if failures else 0


def _shorten(error: str) -> str:
    """An error line without the object's id (a path names one)."""
    parts = error.split(" ")
    if len(parts) >= 2 and "/" in parts[1]:
        segs = parts[1].split("/")
        parts[1] = "/".join("<id>" if _looks_like_uuid(s) else s for s in segs)
    return " ".join(parts)


def _looks_like_uuid(text: str) -> bool:
    try:
        uuid.UUID(text)
        return True
    except ValueError:
        return False


def cmd_check(core: Core, plan: dict, args: argparse.Namespace) -> int:
    resolved = resolve(core, plan)
    failed = 0

    def line(ok: bool, text: str) -> None:
        nonlocal failed
        failed += 0 if ok else 1
        print(f"{'PASS' if ok else 'FAIL'}  {text}")

    g = resolved["groups"]
    wanted = len(plan.get("groups") or [])
    line(not g["missing"] and not resolved["problems"],
         f"groups: {len(g['existing'])} of {wanted} exist under the parent the plan names")
    for rule in resolved["rules"]:
        target = rule["target"]
        right = sum(1 for n in rule["nodes"] if _same(n["groups"], target))
        line(bool(rule["nodes"]) and right == len(rule["nodes"]),
             f"rule '{rule['name']}' nodes: {right} of {len(rule['nodes'])} carry exactly the planned groups")
        if any(r.get("documents") for r in plan["rules"] if r["name"] == rule["name"]):
            right = sum(1 for d in rule["documents"] if _same(d["groups"], target))
            skipped = rule["counts"].get("document_matching", {}).get("under_folder_rule", 0)
            line(right == len(rule["documents"]),
                 f"rule '{rule['name']}' documents: {right} of {len(rule['documents'])} carry exactly the planned "
                 f"groups" + (f" ({skipped} under a folder rule, not checked)" if skipped else ""))
    for kind in ("people", "agents"):
        entries = plan.get(kind) or []
        if entries:
            named = sum(1 for e in entries if _groups_exist(resolved, e.get("groups") or []))
            line(named == len(entries), f"{kind}: {named} of {len(entries)} name only groups that exist")
    for w in resolved["warnings"]:
        print(f"warning: {w}")
    print(f"{'FAIL' if failed else 'PASS'}  overall ({failed} failed check(s), {core.requests_made} read request(s))")
    return 1 if failed else 0


def _groups_exist(resolved: dict, names: list[str]) -> bool:
    existing = {norm_name(n) for n in resolved["groups"]["existing"]} | set(ALIASES)
    return all(norm_name(n) in existing for n in names)


def cmd_undo(core: Core, plan: dict, args: argparse.Namespace) -> int:
    resolved = resolve(core, plan)
    groups = Groups.read(core)
    writer = Writer(core, *_acting(args, groups), stop_after=args.stop_after)
    counts = {"nodes_cleared": 0, "nodes_already_open": 0, "nodes_left_other_groups": 0, "documents_cleared": 0,
              "documents_already_open": 0, "documents_left_other_groups": 0, "groups_deleted": 0}
    for rule in resolved["rules"]:
        target = rule["target"]
        for kind, items in (("nodes", rule["nodes"]), ("documents", rule["documents"])):
            for item in items:
                if item["groups"] == []:
                    counts[f"{kind}_already_open"] += 1
                elif not (_same(item["groups"], target) or args.force):
                    counts[f"{kind}_left_other_groups"] += 1     # someone else's decision, or unreadable: not ours
                elif kind == "nodes" and writer.node(item["id"], [], rule["name"]):
                    counts["nodes_cleared"] += 1
                elif kind == "documents" and writer.document(item["pointer"], item["uuid"], [], rule["name"]):
                    counts["documents_cleared"] += 1
    failures = list(writer.failures)
    if args.delete_groups and not failures:
        depth = {g["name"]: 0 for g in plan.get("groups") or []}
        parents = {g["name"]: g.get("parent") for g in plan.get("groups") or []}
        for name in depth:
            p, d = parents.get(name), 0
            while p in parents and d < 40:
                p, d = parents.get(p), d + 1
            depth[name] = d
        for name in sorted(depth, key=lambda n: -depth[n]):                   # children first
            have = groups.find(name)
            if have is None or have["is_admin"] or have["is_everyone"]:
                continue
            try:
                core.call("DELETE", f"secured/access_groups/{have['id']}", ok=(200, 204))
                counts["groups_deleted"] += 1
            except CoreError as exc:
                failures.append({"kind": "group", "id": name, "error": str(exc)})
    result = {"tool": "demo_access", "version": TOOL_VERSION, "command": "undo", "tenant": plan["tenant"],
              "plan_sha256": plan["_sha256"], "counts": counts, "failures": failures,
              "requests": core.requests_made, "retries": core.retries}
    out = args.out or f"{plan['_stem']}.undo.json"
    write_json(out, result)
    print("; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in counts.items()) + f"; failures: {len(failures)}")
    if not any(counts[k] for k in ("nodes_cleared", "documents_cleared", "groups_deleted")) and not failures:
        print("nothing to undo")
    if counts["nodes_left_other_groups"] or counts["documents_left_other_groups"]:
        print("objects that carry other groups than the plan's were left alone (--force clears them too)")
    for f in failures[:5]:
        print(f"failed: {f['kind']} {_shorten(f['error'])}")
    if writer.store_refused_nodes:
        print(STORE_HINT)
    print(f"result: {out}")
    return 1 if failures else 0


COMMANDS = {"plan": cmd_plan, "apply": cmd_apply, "check": cmd_check, "undo": cmd_undo}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="demo_access", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name)
        p.add_argument("--plan", required=True, help="the tenant's plan (YAML)")
        p.add_argument("--out", help="where the command's JSON goes (default: <plan name>.<resolved|result|undo>.json)")
        p.add_argument("--api", help="the secure API's base URL (default: BRAIN_API_URL)")
        p.add_argument("--cert", help="the tenant's client certificate, PEM (default: BRAIN_CERT)")
        p.add_argument("--key", help="its private key, PEM (default: BRAIN_KEY)")
        p.add_argument("--ca", help="the CA bundle the server is checked against (default: BRAIN_CA)")
        p.add_argument("--rate", type=float, default=6.0, help="requests a second at most (default 6)")
        p.add_argument("--max-attempts", type=int, default=6, help="tries per request on 429, 5xx, timeouts")
        if name in ("apply", "undo"):
            p.add_argument("--stop-after", type=int, default=3, help="stop after this many failed writes in a row")
            p.add_argument("--acting-as-admin", action="store_true",
                           help="name the administrator group as the caller's (only for a tenant whose posture is "
                                "enforcing; a disabled tenant needs none)")
        if name == "apply":
            p.add_argument("--resolved", help="the JSON an earlier plan wrote: apply exactly that, without resolving again")
        if name == "undo":
            p.add_argument("--delete-groups", action="store_true", help="also delete the plan's groups")
            p.add_argument("--force", action="store_true", help="also clear matched objects that carry other groups")
        if name == "check":
            pass
    return parser


def main(argv: list[str] | None = None, core: Core | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = load_plan(args.plan)
        core = core or connect(args, plan["tenant"])
        return COMMANDS[args.command](core, plan, args)
    except PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except CoreError as exc:
        print(f"error: the Core refused a request the tool needs: {_shorten(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
