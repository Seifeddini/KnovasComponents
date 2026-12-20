#!/usr/bin/env python3
"""Put access restrictions into a DEMO tenant of the Knovas Brain (invented data), from one YAML plan.

    python demo_access.py plan  --plan quarzfels.yaml            read only: resolve, print counts, write the resolved plan
    python demo_access.py apply --plan quarzfels.yaml            create missing groups, set the groups on nodes and documents
    python demo_access.py check --plan quarzfels.yaml            read only: PASS/FAIL per rule, counts only
    python demo_access.py undo  --plan quarzfels.yaml            back to unrestricted (groups stay unless --delete-groups)
    python demo_access.py restore --plan quarzfels.yaml --backup-dir <folder>    put a backup of re-created nodes back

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

A Brain on the graph store sets a node's groups only when the node is created (the PATCH above answers 503
brain_cutover_in_progress). There apply and undo create the node again: back it up completely, delete it, create it with
`required_groups`, put back its facts, filings and edges, read it back. Routes of that way:
    GET    /secured/graph/nodes?include_retired=true    retired nodes (their edges cannot be read: asked first)
    GET    /secured/graph/nodes/<id>                    node, facts, assignments, sections: the backup
    GET    /secured/graph/edges                         every edge of the tenant, once
    GET    /secured/graph/nodes/<id>/identifiers | /filters | /write-rule | /facts/trust
    GET    /secured/graph/facts/<id>/evidence           only for a fact whose trust signals do not say "no link"
    GET    /secured/graph/proposals                     sort proposals, once
    DELETE /secured/graph/nodes/<id>                    takes the node's facts, edges and filings with it
    POST   /secured/graph/nodes                         {name, node_type_id, description, required_groups}
    POST   /secured/graph/nodes/<id>/facts              {value, label, attribute_id, valid_from, valid_to, provenance_*}
    POST   /secured/graph/facts/<id>/reject             a fact that was rejected is rejected again
    POST   /secured/graph/nodes/<id>/knowledge          {pointer, chunk_id, rank}: a filing
    PATCH  /secured/graph/nodes/<id>                    {valid_to} when the node had an end date
    PUT    /secured/graph/nodes/<id>/write-rule         {required_write_groups} when the node had a write rule
    POST   /secured/graph/edges                         {node_lo, node_hi, relation}: same direction, new ids
A node that holds something these routes cannot write (identifiers, filters, sections, evidence links, a fact or edge
the Core derived, a fact status other than manual or rejected) is not touched and is reported.

A node matched by two rules belongs to the first rule of the plan that matches it (so "every invoice that is not in a
protected matter" is simply a later rule). Writes are sequential and paced; 429, 5xx and dropped connections are
retried with a backoff. Every command resolves the tenant's current state first, so a second apply changes nothing.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
import unicodedata
import uuid
from collections import Counter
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
STORE_REFUSAL = "brain_cutover_in_progress"     # the graph store's answer to a change of an existing node's groups
AMBIGUOUS = RETRY_STATUSES | {599}              # answers after which a write may or may not have run (599: none)
WRITES_A_SECOND = 6.0                           # what the plan's minutes are counted with (the default --rate)
EVIDENCE_COUNTS = ("supporting_links", "contradiction_pressure", "mention_links")   # a fact's trust signals
CARRIED_FACT_STATUS = ("manual", "rejected")    # what a fact made through the API can be (created, then rejected)
CARRIED_FILING_SOURCES = (None, "manual", "upload")
PROBE_NAME = "demo_access probe (deleted at once)"    # the node a pass creates and deletes before it deletes any other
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
# re-creating nodes: the graph store sets a node's groups only when the node is created
# ---------------------------------------------------------------------------------------------------------------------

class Stopped(Exception):
    """A re-creation cannot go on (the Core does not answer, or a node read back differs). What was done is in the
    journal; the same pass goes on with --resume."""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _write_synced(path: Path, text: str) -> None:
    """Write a file so that it is on the disk when this returns (the file, then its folder)."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    _sync_dir(path.parent)


def _sync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:                                      # a platform that cannot open a folder (Windows)
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _send_once(core: Core, method: str, path: str, body: dict | None, ok: tuple[int, ...]) -> tuple[int, Any, str | None]:
    """One try of a write that must not run twice. (status, json, error code); a retryable status or no answer
    (599) comes back instead of being sent again: the write may have run."""
    try:
        status, data = core.call(method, path, body=body, ok=ok, attempts=1)
        return status, data, None
    except CoreError as exc:
        if exc.status in AMBIGUOUS:
            return exc.status, None, exc.code
        raise


def _create_once(core: Core, path: str, body: dict, find: Callable[[], Any]) -> tuple[Any, bool]:
    """POST something that must exist exactly once. After a server error or a lost answer, `find` looks whether it is
    there; it is sent again only when it is not. Returns (the answer or what `find` found, whether it was found)."""
    status, code = 599, None
    for attempt in range(core.max_attempts):
        status, data, code = _send_once(core, "POST", path, body, (200, 201))
        if status in (200, 201):
            return data, False
        core.retries += 1
        core.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
        if status != 429:                                # 429 was not run; anything else may have been
            found = find()
            if found is not None:
                return found, True
    raise CoreError("POST", path, status, code)


def _fact_signature(f: dict) -> tuple:
    """What makes a fact the same fact for a reader: its name, value, validity and status."""
    return (str(f.get("label") or f.get("attribute_id") or ""),
            json.dumps(f.get("value"), sort_keys=True, ensure_ascii=False),
            str(f.get("valid_from") or "")[:10], str(f.get("valid_to") or "")[:10],
            str(f.get("curation_status") or ""))


def _fact_body(f: dict) -> dict:
    body: dict[str, Any] = {"value": f.get("value")}
    for field in ("label", "attribute_id", "valid_from", "valid_to", "provenance_pointer", "provenance_chunk_id"):
        if f.get(field) is not None:
            body[field] = f[field]
    if f.get("access_group_ids"):                        # a fact with a restriction of its own keeps it
        body["required_groups"] = [str(g) for g in f["access_group_ids"]]
    return body


def _no_links(signals: Any) -> bool:
    """True when a fact's trust signals say it has no evidence link at all."""
    try:
        return isinstance(signals, dict) and all(int(signals[k]) == 0 for k in EVIDENCE_COUNTS)
    except (KeyError, TypeError, ValueError):
        return False


class Capture:
    """Everything the Core holds on a node, read for its backup. The edges and the sort proposals of the tenant are
    read once."""

    def __init__(self, core: Core):
        self.core = core
        self._edges: dict[str, list[dict]] | None = None
        self._proposals: dict[str, list[dict]] | None = None

    def edges_of(self, node_id: str) -> list[dict]:
        if self._edges is None:
            _, data = self.core.call("GET", "secured/graph/edges")
            self._edges = {}
            for e in (data or {}).get("edges") or []:
                for end in {str(e.get("node_lo")), str(e.get("node_hi"))}:
                    self._edges.setdefault(end, []).append(e)
        return self._edges.get(str(node_id), [])

    def proposals_of(self, node_id: str) -> list[dict]:
        if self._proposals is None:
            _, data = self.core.call("GET", "secured/graph/proposals")
            self._proposals = {}
            for p in (data or {}).get("proposals") or []:
                self._proposals.setdefault(str(p.get("node_id")), []).append(p)
        return self._proposals.get(str(node_id), [])

    def retired_nodes(self) -> int:
        """Nodes whose validity has ended. The Core lists no edge of such a node, so an edge between one of them and
        a re-created node cannot be read and would be lost."""
        _, data = self.core.call("GET", "secured/graph/nodes", params={"include_retired": "true"})
        today = now_iso()[:10]
        return sum(1 for n in (data or {}).get("nodes") or [] if n.get("valid_to") and str(n["valid_to"])[:10] <= today)

    def node(self, node_id: str) -> tuple[dict, list[str]]:
        """(the backup of one node, why it cannot be re-created). An empty list: everything on it can be carried."""
        call = self.core.call
        _, detail = call("GET", f"secured/graph/nodes/{node_id}")
        detail = detail or {}
        node, facts = dict(detail.get("node") or {}), list(detail.get("facts") or [])
        assignments, sections = list(detail.get("assignments") or []), list(detail.get("sections") or [])
        identifiers = list((call("GET", f"secured/graph/nodes/{node_id}/identifiers")[1] or {}).get("identifiers") or [])
        filters = list((call("GET", f"secured/graph/nodes/{node_id}/filters")[1] or {}).get("filters") or [])
        write_groups = list((call("GET", f"secured/graph/nodes/{node_id}/write-rule")[1] or {})
                            .get("required_write_groups") or [])
        try:
            trust = list((call("GET", f"secured/graph/nodes/{node_id}/facts/trust")[1] or {}).get("trust") or [])
        except CoreError:                                # no trust read here: every fact is asked for its evidence
            trust = []
        signals = {str(t.get("fact_id")): t.get("signals") for t in trust if isinstance(t, dict)}
        evidence: dict[str, list[dict]] = {}
        for f in facts:                                  # only a fact whose signals do not say "no link" is asked
            if _no_links(signals.get(str(f.get("id")))):
                continue
            rows = (call("GET", f"secured/graph/facts/{f['id']}/evidence")[1] or {}).get("evidence") or []
            if rows:
                evidence[str(f["id"])] = list(rows)
        edges, proposals = list(self.edges_of(node_id)), list(self.proposals_of(node_id))
        doc = {"version": 1, "captured_at": now_iso(), "node_id": str(node_id), "node": node, "facts": facts,
               "assignments": assignments, "sections": sections, "identifiers": identifiers, "filters": filters,
               "required_write_groups": write_groups, "trust": trust, "evidence": evidence, "edges": edges,
               "sort_proposals": proposals}
        why: list[str] = []

        def count(n: int, text: str) -> None:
            if n:
                why.append(f"{n} {text}")

        if str(node.get("id")) != str(node_id) or not node.get("name"):
            why.append("the node could not be read")
        if not node.get("node_type_id"):
            why.append("it has no node type")
        if node.get("derived_from_filter_id"):
            why.append("it was made by a filter")
        count(len(sections), "section(s)")
        count(len(identifiers), "identifier(s)")
        count(len(filters), "filter(s)")
        count(len(proposals), "sort proposal(s)")
        count(len(evidence), "fact(s) with evidence links")
        count(sum(1 for f in facts if f.get("curation_status") not in CARRIED_FACT_STATUS),
              "fact(s) with a status the API cannot set")
        count(sum(1 for f in facts if f.get("confidence") is not None), "fact(s) with a confidence")
        count(sum(1 for f in facts if isinstance(f.get("value"), (dict, list)) or f.get("value") is None),
              "fact(s) whose value is not a plain value")
        count(sum(1 for f in facts if not (f.get("label") or f.get("attribute_id"))), "fact(s) without a name")
        count(sum(1 for a in assignments if a.get("source_filter_id") or a.get("section_id") or not a.get("pointer")
                  or a.get("assignment_source") not in CARRIED_FILING_SOURCES
                  or a.get("status") not in (None, "active")), "filing(s) made by a filter or in a section")
        count(sum(1 for e in edges if e.get("source_fact_id") or e.get("source_filter_id")
                  or e.get("edge_source") not in (None, "manual")), "edge(s) derived from a fact or a filter")
        return doc, why


def backup_size(doc: dict) -> dict[str, int]:
    """The write calls one node costs, without its edges (an edge between two re-created nodes is written once)."""
    facts, rejected = len(doc["facts"]), sum(1 for f in doc["facts"] if f.get("curation_status") == "rejected")
    extras = (1 if doc["node"].get("valid_to") else 0) + (1 if doc.get("required_write_groups") else 0)
    return {"facts": facts, "filings": len(doc["assignments"]), "edges": len(doc["edges"]),
            "writes": 2 + facts + rejected + len(doc["assignments"]) + extras}


class Backup:
    """A backup folder: one JSON a node (named by the node's id as it was), `index.json`, and `journal.jsonl`."""

    def __init__(self, path: Path, index: dict):
        self.dir, self.index = Path(path), index
        self._docs: dict[str, dict] = {}

    @classmethod
    def create(cls, path: Path, tenant: str, command: str) -> "Backup":
        path = Path(path)
        if path.exists() and any(path.iterdir()):
            raise PlanError(f"the backup folder {path} is not empty; name a new one (or --resume it)")
        path.mkdir(parents=True, exist_ok=True)
        return cls(path, {"tool": "demo_access", "version": TOOL_VERSION, "tenant": tenant, "command": command,
                          "created_at": now_iso(), "nodes": {}, "type_node_ids": {}, "refused": []})

    @classmethod
    def open(cls, path: str | Path, tenant: str) -> "Backup":
        path = Path(path)
        try:
            index = json.loads((path / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PlanError(f"{path} is not a backup folder of this tool (no readable index.json)") from exc
        if index.get("tenant") != tenant:
            raise PlanError("the backup belongs to another tenant than the plan names; nothing was sent")
        return cls(path, index)

    def put(self, doc: dict, rule: str, type_name: str) -> None:
        node_id = doc["node_id"]
        text = json.dumps(doc, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
        _write_synced(self.dir / f"{node_id}.json", text)
        self._docs[node_id] = doc
        self.index["nodes"][node_id] = {
            "file": f"{node_id}.json", "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "rule": rule,
            "type": type_name, "original_groups": sorted(str(g) for g in doc["node"].get("access_group_ids") or []),
            **backup_size(doc)}

    def save_index(self) -> None:
        _write_synced(self.dir / "index.json", json.dumps(self.index, indent=1, ensure_ascii=False, sort_keys=True) + "\n")

    def doc(self, node_id: str) -> dict:
        if node_id not in self._docs:
            entry = self.index["nodes"][node_id]
            raw = (self.dir / entry["file"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                raise PlanError(f"the backup file {entry['file']} was changed after it was written; nothing was sent")
            self._docs[node_id] = json.loads(raw.decode("utf-8"))
        return self._docs[node_id]


class Journal:
    """`journal.jsonl`: one line per step that happened, on the disk before the next step starts. A pass is one
    walk over the backup's nodes (an apply, an undo or a restore); a pass that did not finish is taken up again."""

    def __init__(self, path: Path):
        self.path, self.events = Path(path), []
        tail = b"\n"
        if self.path.exists():
            raw = self.path.read_bytes()
            tail = raw[-1:] or b"\n"
            for line in raw.decode("utf-8", errors="replace").splitlines():
                try:
                    self.events.append(json.loads(line))
                except ValueError:                       # a line cut off by a crash: that step is not known to be done
                    continue
        self._f = open(self.path, "a", encoding="utf-8")
        if tail != b"\n":
            self._f.write("\n")

    def add(self, ev: str, **fields: Any) -> dict:
        row = {"at": now_iso(), "ev": ev, **fields}
        self._f.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        self._f.flush()
        os.fsync(self._f.fileno())
        self.events.append(row)
        return row

    def close(self) -> None:
        self._f.close()

    def passes(self) -> list[dict]:
        return [e for e in self.events if e["ev"] == "pass_start"]

    def finished(self, number: int) -> bool:
        return any(e["ev"] == "pass_done" and e.get("pass") == number for e in self.events)

    def current_id(self, node_id: str, before: int | None = None) -> str:
        """The id a backed-up node has now: the one its last re-creation gave it (in a pass before `before`)."""
        current = node_id
        for e in self.events:
            if e["ev"] == "created" and e.get("n") == node_id and (before is None or e.get("pass", 0) < before):
                current = e["new"]
        return current

    def created_ids(self) -> set[str]:
        return {e["new"] for e in self.events if e["ev"] == "created"}

    def touched(self) -> set[str]:
        return {e["n"] for e in self.events if e["ev"] in ("deleted", "created")}

    def gone(self, node_id: str) -> bool:
        """True when a pass deleted the node and none created it again since: the tenant is without it."""
        last = [e["ev"] for e in self.events if e["ev"] in ("deleted", "created") and e.get("n") == node_id]
        return bool(last) and last[-1] == "deleted"


class Recreation:
    """One pass: every node is deleted, created again with its groups, and gets back its facts and filings from its
    backup; then the edges whose two ends are in their final form. Each node is read back before the next one is
    touched, so a wrong assumption costs one node, and that node's backup names everything it held."""

    def __init__(self, core: Core, backup: Backup, journal: Journal, number: int):
        self.core, self.backup, self.journal, self.number = core, backup, journal, number
        start = next(e for e in journal.passes() if e["pass"] == number)
        self.mode, self.batches = start["mode"], [(b[0], list(b[1])) for b in start["batches"]]
        self.targets = {n: sorted(g) for n, g in start["targets"].items()}
        self.nodes = [n for _, ids in self.batches for n in ids]
        self.in_pass = set(self.nodes)
        self.st: dict[str, dict] = {n: {"intent": False, "deleted": False, "new": None, "facts": {}, "rejected": set(),
                                        "filings": set(), "extras": False, "ready": False, "content": None,
                                        "edges": None, "problems": [], "untyped": 0} for n in self.nodes}
        self.edges_done: dict[str, Any] = {}
        for e in journal.events:
            if e.get("pass") != number or e["ev"] in ("pass_start", "pass_done"):
                continue
            if e["ev"] == "edge":
                self.edges_done[e["e"]] = e.get("id")
                continue
            s = self.st.get(e.get("n"))
            if s is None:
                continue
            if e["ev"] == "delete_intent":
                s["intent"] = True
            elif e["ev"] == "deleted":
                s["deleted"] = True
            elif e["ev"] == "created":
                s["new"] = e["new"]
            elif e["ev"] == "fact":
                s["facts"][int(e["i"])] = e["id"]
                s["untyped"] += 1 if e.get("untyped") else 0
            elif e["ev"] == "fact_rejected":
                s["rejected"].add(int(e["i"]))
            elif e["ev"] == "filing":
                s["filings"].add(int(e["i"]))
            elif e["ev"] == "extras":
                s["extras"] = True
            elif e["ev"] == "ready":
                s["ready"] = True
            elif e["ev"] == "verified":
                s["content"], s["problems"] = bool(e["ok"]), list(e.get("problems") or [])
        self.before = {n: journal.current_id(n, before=number) for n in self.nodes}
        # as this run finds them: a step whose answer a crash lost may have run without a journal line
        self.taken_up = {n: {"intent": s["intent"], "deleted": s["deleted"], "new": s["new"]} for n, s in self.st.items()}
        self.writes = 0
        self.failures: list[dict] = []
        self.edge_failed: set[str] = set()
        self.stopped: str | None = None
        self.leftovers = 0

    def _log(self, ev: str, **fields: Any) -> None:
        self.journal.add(ev, **{"pass": self.number, **fields})

    # -- before the first delete ------------------------------------------------------------------------------------
    def _probe(self) -> None:
        """Create a node of the first node's type with its groups and delete it again: a Core that does not create a
        node with groups says so before any node of the tenant is gone."""
        doc, target = self.backup.doc(self.nodes[0]), self.targets[self.nodes[0]]
        type_id = doc["node"]["node_type_id"]
        try:
            try:
                _, data = self.core.call("POST", "secured/graph/nodes", ok=(200, 201), attempts=1,
                                         body={"name": PROBE_NAME, "node_type_id": type_id, "required_groups": list(target)})
            except CoreError as exc:
                raise Stopped(f"the Core does not create a node with groups ({_shorten(str(exc))}); no node was deleted") from exc
            stored = _stored_groups(data, "node")
            if stored is not None and stored != target:
                raise Stopped("the Core created a node without the groups it was given; no node was deleted")
        finally:
            self.writes += 1
            _, listed = self.core.call("GET", "secured/graph/nodes", params={"node_type_id": type_id, "q": PROBE_NAME})
            for row in (listed or {}).get("nodes") or []:
                if row.get("name") == PROBE_NAME:
                    self.core.call("DELETE", f"secured/graph/nodes/{row['id']}", ok=(200, 204, 404))
                    self.writes += 1
        self._log("probe", ok=True)

    # -- one node ---------------------------------------------------------------------------------------------------
    def _delete(self, n: str) -> None:
        s, node_id = self.st[n], self.before[n]
        gone_is_fine = self.taken_up[n]["intent"] or self.mode == "restore"
        if not s["intent"]:
            self._log("delete_intent", n=n, id=node_id)
            s["intent"] = True
        path, status, code = f"secured/graph/nodes/{node_id}", 599, None
        if getattr(self, "facts_first", False) and not s.get("unlinked") and self.backup.doc(n)["facts"]:
            self._unlink(n)
        for attempt in range(self.core.max_attempts):
            ok = (200, 204, 404) if gone_is_fine or attempt else (200, 204)
            status, _, code = _send_once(self.core, "DELETE", path, None, ok)
            self.writes += 1
            if status in ok:
                self._log("deleted", n=n)
                s["deleted"] = True
                return
            if attempt == 0 and status in (409, 500) and not s.get("unlinked"):
                # the graph store deletes no node that holds a fact: delete its facts first, from now on for every node
                self._unlink(n)
                self.facts_first = True
                continue
            self.core.retries += 1
            self.core.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
        raise CoreError("DELETE", path, status, code)

    def _unlink(self, n: str) -> None:
        """Delete the node's facts, each of them in the backup. The graph store refuses to delete a node that still
        holds a fact (its plugin: `visible_through_parent`); edges and filings go with the node."""
        doc = self.backup.doc(n)
        self._log("unlink_intent", n=n)
        for f in doc["facts"]:
            self.core.call("DELETE", f"secured/graph/facts/{f['id']}", ok=(200, 204, 404))
            self.writes += 1
        self.st[n]["unlinked"] = True
        self._log("unlinked", n=n, facts=len(doc["facts"]))

    def _adopt(self, doc: dict, target: list[str]) -> str | None:
        """The node a create made whose answer was lost: of the same type and name, not known before, with the
        planned groups and still without a fact."""
        type_id = str(doc["node"]["node_type_id"])
        _, data = self.core.call("GET", "secured/graph/nodes", params={"node_type_id": type_id})
        known = (set(self.backup.index["type_node_ids"].get(type_id, [])) | self.journal.created_ids()
                 | set(self.backup.index["nodes"]))
        found = None
        key = next((f.get("value") for f in doc["facts"] if f.get("label") == "key"), None)
        for row in (data or {}).get("nodes") or []:
            if str(row["id"]) in known or row.get("name") != doc["node"]["name"]:
                continue
            _, facts = self.core.call("GET", f"secured/graph/nodes/{row['id']}/facts")
            facts = (facts or {}).get("facts") or []
            if key is not None and any(f.get("label") == "key" and f.get("value") == key for f in facts):
                raise Stopped("a node with the key of a deleted node exists again: another tool made it since the "
                              "backup (brain-runner?). Creating it from the backup would make it twice; decide by "
                              "hand which one stays")
            if facts or sorted(str(g) for g in row.get("access_group_ids") or []) != target:
                continue
            if found is None:
                found = str(row["id"])
            else:
                self.leftovers += 1
        return found

    def _create(self, n: str, doc: dict, target: list[str]) -> str:
        node = doc["node"]
        body = {"name": node["name"], "node_type_id": node["node_type_id"], "required_groups": list(target)}
        if node.get("description") is not None:
            body["description"] = node["description"]
        new = self._adopt(doc, target) if self.taken_up[n]["deleted"] else None
        if new is None:
            data, found = _create_once(self.core, "secured/graph/nodes", body, lambda: self._adopt(doc, target))
            self.writes += 1
            new = data if found else str(((data or {}).get("node") or {}).get("id") or "")
            if not new:
                raise Stopped("the Core created a node and did not name it")
        self._log("created", n=n, new=new)
        self.st[n]["new"] = new
        return new

    def _unjournaled_fact(self, n: str, new: str, f: dict) -> dict | None:
        """A fact on the new node that no journal line names and that is this backup fact: written by a try whose
        answer was lost."""
        _, data = self.core.call("GET", f"secured/graph/nodes/{new}/facts")
        mine = set(self.st[n]["facts"].values())
        want = _fact_signature({**f, "curation_status": "manual"})
        return next((row for row in (data or {}).get("facts") or []
                     if str(row.get("id")) not in mine and _fact_signature(row) == want), None)

    def _fact(self, n: str, new: str, i: int, f: dict, look_first: bool) -> None:
        body, untyped = _fact_body(f), False
        path = f"secured/graph/nodes/{new}/facts"
        row = self._unjournaled_fact(n, new, f) if look_first else None
        if row is None:
            find = lambda: self._unjournaled_fact(n, new, f)  # noqa: E731
            try:
                data, found = _create_once(self.core, path, body, find)
            except CoreError as exc:
                # the attribute no longer takes the value it holds: kept under its label, as brain-runner does
                if exc.status != 400 or "attribute_id" not in body or not body.get("label"):
                    raise
                body.pop("attribute_id")
                data, found = _create_once(self.core, path, body, find)
                untyped = True
            self.writes += 1
            row = data if found else (data or {}).get("fact") or {}
        if not row.get("id"):
            raise Stopped("the Core created a fact and did not name it")
        self._log("fact", n=n, i=i, id=str(row["id"]), **({"untyped": True} if untyped else {}))
        self.st[n]["facts"][i] = str(row["id"])
        self.st[n]["untyped"] += 1 if untyped else 0

    def _node(self, n: str) -> None:
        s, doc, target = self.st[n], self.backup.doc(n), self.targets[n]
        if not s["deleted"]:
            self._delete(n)
        resumed_inside = s["new"] is not None            # a run before this one stopped among its facts
        new = s["new"] or self._create(n, doc, target)
        for i, f in enumerate(doc["facts"]):             # in the order they were made: the newest of a name wins
            if i not in s["facts"]:
                self._fact(n, new, i, f, look_first=resumed_inside)
        for i, f in enumerate(doc["facts"]):
            if f.get("curation_status") == "rejected" and i not in s["rejected"]:
                try:
                    self.core.call("POST", f"secured/graph/facts/{s['facts'][i]}/reject", body={})
                except CoreError:                        # refused: fine when an earlier try already rejected it
                    _, now = self.core.call("GET", f"secured/graph/nodes/{new}/facts")
                    if not any(str(r.get("id")) == s["facts"][i] and r.get("curation_status") == "rejected"
                               for r in (now or {}).get("facts") or []):
                        raise
                self.writes += 1
                self._log("fact_rejected", n=n, i=i)
                s["rejected"].add(i)
        for i, a in enumerate(doc["assignments"]):       # filing is idempotent: a second try finds the first
            if i in s["filings"]:
                continue
            body = {"pointer": a["pointer"], "rank": float(a.get("rank") or 0.0)}
            if a.get("chunk_id"):
                body["chunk_id"] = a["chunk_id"]
            self.core.call("POST", f"secured/graph/nodes/{new}/knowledge", body=body, ok=(200, 201))
            self.writes += 1
            self._log("filing", n=n, i=i)
            s["filings"].add(i)
        if not s["extras"]:
            if doc["node"].get("valid_to"):
                self.core.call("PATCH", f"secured/graph/nodes/{new}", body={"valid_to": str(doc["node"]["valid_to"])[:10]})
                self.writes += 1
            if doc.get("required_write_groups"):
                self.core.call("PUT", f"secured/graph/nodes/{new}/write-rule",
                               body={"required_write_groups": [str(g) for g in doc["required_write_groups"]]})
                self.writes += 1
            self._log("extras", n=n)
            s["extras"] = True
        self._log("ready", n=n)
        s["ready"] = True

    def _verify_content(self, n: str) -> bool:
        """Read the new node back: type, name, description, validity, groups, facts and filings as in the backup."""
        s, doc, target = self.st[n], self.backup.doc(n), self.targets[n]
        _, data = self.core.call("GET", f"secured/graph/nodes/{s['new']}")
        data = data or {}
        node, old = data.get("node") or {}, doc["node"]
        problems = []
        for field in ("node_type_id", "name"):
            if node.get(field) != old.get(field):
                problems.append(field)
        if (node.get("description") or None) != (old.get("description") or None):
            problems.append("description")
        if str(node.get("valid_to") or "")[:10] != str(old.get("valid_to") or "")[:10]:
            problems.append("valid_to")
        if sorted(str(g) for g in node.get("access_group_ids") or []) != target:
            problems.append("groups")
        if Counter(map(_fact_signature, data.get("facts") or [])) != Counter(map(_fact_signature, doc["facts"])):
            problems.append("facts")
        filed = lambda rows: Counter((str(a.get("pointer")), str(a.get("chunk_id") or "")) for a in rows)  # noqa: E731
        if filed(data.get("assignments") or []) != filed(doc["assignments"]):
            problems.append("filings")
        self._log("verified", n=n, ok=not problems, problems=problems)
        s["content"], s["problems"] = not problems, problems
        return not problems

    # -- edges ------------------------------------------------------------------------------------------------------
    def _end(self, node_id: Any, stopping: bool = False) -> str | None:
        """An edge end of a backup as it is now; None while that node still waits for its re-creation in this pass.
        When the pass stops, a node it has not touched yet is an end as it stands."""
        node_id = str(node_id)
        if node_id in self.in_pass:
            s = self.st[node_id]
            if stopping and not s["intent"]:
                return self.before[node_id]
            return s["new"] if s["ready"] else None
        if node_id in self.backup.index["nodes"]:
            return self.journal.current_id(node_id)
        return node_id

    def _edges(self, stopping: bool = False) -> None:
        """Put back every edge whose two ends are in their final form, once. `stopping`: the pass ends early, so a
        re-created node is also linked to the nodes the pass did not reach, as they stand. Such an edge goes with
        that node when a later run re-creates it, and is then made between the two new nodes."""
        for n in self.nodes:
            if not self.st[n]["ready"]:
                continue
            for e in self.backup.doc(n)["edges"]:
                eid = str(e["id"])
                if eid in self.edges_done or eid in self.edge_failed:
                    continue
                lo, hi = self._end(e["node_lo"], stopping), self._end(e["node_hi"], stopping)
                if lo is None or hi is None:
                    continue
                final = self._end(e["node_lo"]) is not None and self._end(e["node_hi"]) is not None
                body = {"node_lo": lo, "node_hi": hi, "relation": e["relation"]}
                if e.get("access_group_ids"):            # only an edge that had a restriction of its own keeps one
                    body["required_groups"] = [str(g) for g in e["access_group_ids"]]
                try:
                    new_id = self._edge(body)
                except CoreError as exc:
                    if exc.status in AMBIGUOUS:
                        raise
                    self.edge_failed.add(eid)
                    self.failures.append({"kind": "edge", "id": eid, "error": str(exc)})
                    continue
                if final:
                    self._log("edge", e=eid, id=new_id)
                    self.edges_done[eid] = new_id
                else:
                    self._log("edge_for_now", e=eid, id=new_id)
                    self.edge_failed.add(eid)            # not again in this run

    def _edge(self, body: dict) -> str | None:
        """POST one edge. The Core keeps one edge a pair and relation: a 409 says it stands (a lost answer's)."""
        status, code = 599, None
        for attempt in range(self.core.max_attempts):
            try:
                status, data, code = _send_once(self.core, "POST", "secured/graph/edges", body, (200, 201))
            except CoreError as exc:
                if exc.status == 409 and exc.code != "mutual_edge":
                    return None
                raise
            self.writes += 1
            if status in (200, 201):
                return str(((data or {}).get("edge") or {}).get("id") or "") or None
            self.core.retries += 1
            self.core.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
        raise CoreError("POST", "secured/graph/edges", status, code)

    def _verify_edges(self) -> None:
        """Every re-created node has the edges of its backup: same relation, same direction, same other end."""
        now = Capture(self.core)
        for n in self.nodes:
            s = self.st[n]
            if not s["ready"]:
                continue
            want: Counter = Counter()
            for e in self.backup.doc(n)["edges"]:
                lo, hi = self._end(e["node_lo"]), self._end(e["node_hi"])
                own = tuple(sorted(str(g) for g in e.get("access_group_ids") or []))
                want[(e["relation"], lo, hi, own)] += 1
            have: Counter = Counter()
            for e in now.edges_of(s["new"]):
                own = tuple(sorted(str(g) for g in e.get("access_group_ids") or []))
                key = (e["relation"], str(e["node_lo"]), str(e["node_hi"]))
                have[(*key, own) if (*key, own) in want else (*key, ())] += 1
            s["edges"] = want == have

    # -- the pass ---------------------------------------------------------------------------------------------------
    def run(self) -> dict:
        try:
            if not any(s["intent"] for s in self.st.values()):
                self._probe()
            for _, ids in self.batches:
                for n in ids:
                    s = self.st[n]
                    if not s["ready"]:
                        self._node(n)
                    if s["content"] is None and not self._verify_content(n):
                        raise Stopped("a re-created node does not read back as its backup; the nodes after it were "
                                      "not touched")
                self._edges()
        except (CoreError, Stopped) as exc:
            self.stopped = _shorten(str(exc))
            try:                                         # the nodes that are whole again still get their edges
                self._edges(stopping=True)
            except (CoreError, Stopped):
                pass
        complete = False
        if self.stopped is None:
            self._verify_edges()
            pending = sum(1 for n in self.nodes for e in self.backup.doc(n)["edges"] if str(e["id"]) not in self.edges_done)
            complete = all(s["ready"] for s in self.st.values()) and not pending
            if complete and not self.journal.finished(self.number):
                self._log("pass_done")
        return self.result(complete)

    def result(self, complete: bool) -> dict:
        ready = [n for n in self.nodes if self.st[n]["ready"]]
        failed = [{"node": n, "new": self.st[n]["new"], "backup": str(self.backup.dir / self.backup.index["nodes"][n]["file"]),
                   "problems": self.st[n]["problems"] + ([] if self.st[n]["edges"] in (True, None) else ["edges"])}
                  for n in ready if self.st[n]["content"] is False or self.st[n]["edges"] is False]
        half = [n for n in self.nodes if self.st[n]["deleted"] and not self.st[n]["ready"]]
        return {"backup_dir": str(self.backup.dir), "pass": self.number, "mode": self.mode, "nodes": len(self.nodes),
                "recreated": len(ready), "ids": {n: self.st[n]["new"] for n in ready},
                "facts": sum(len(self.st[n]["facts"]) for n in self.nodes), "edges": len(self.edges_done),
                "filings": sum(len(self.st[n]["filings"]) for n in self.nodes),
                "facts_kept_without_attribute": sum(self.st[n]["untyped"] for n in self.nodes),
                "writes": self.writes, "verify": {"pass": len(ready) - len(failed), "fail": len(failed), "failed": failed},
                "failures": self.failures, "stopped": self.stopped, "complete": complete,
                "deleted_not_restored": [{"node": n, "backup": str(self.backup.dir / self.backup.index["nodes"][n]["file"])}
                                         for n in half],
                "possible_leftover_nodes": self.leftovers}


def _reason(why: str) -> str:
    """A refusal without its count, to add up over nodes."""
    head, _, rest = why.partition(" ")
    return rest if head.isdigit() else why


def size_recreation(core: Core, items: list[tuple[str, dict, list[str]]]) -> dict:
    """What re-creating `items` (rule, node, target groups) would move. Reads only."""
    capture = Capture(core)
    retired = capture.retired_nodes()
    total: Counter = Counter()
    reasons: Counter = Counter()
    edges: set[str] = set()
    for _, node, _target in items:
        try:
            doc, why = capture.node(node["id"])
        except CoreError as exc:
            why = [f"it could not be read completely ({_shorten(str(exc))})"]
        if why:
            total["refused"] += 1
            reasons.update(_reason(w) for w in why)
            continue
        size = backup_size(doc)
        total.update(nodes=1, facts=size["facts"], filings=size["filings"], writes=size["writes"])
        edges.update(str(e["id"]) for e in doc["edges"])
    writes = total["writes"] + len(edges)
    return {"nodes": total["nodes"], "facts": total["facts"], "edges": len(edges), "filings": total["filings"],
            "writes": writes, "minutes_at_6_writes_a_second": round(writes / WRITES_A_SECOND / 60, 1),
            "cannot_be_carried": total["refused"], "reasons": dict(reasons), "retired_nodes_in_tenant": retired}


def unfinished_backups(parent: Path, tenant: str) -> list[str]:
    """The backup folders next to a new one whose last pass did not finish, for this tenant."""
    out = []
    for folder in sorted(parent.iterdir()) if parent.is_dir() else []:
        if not ((folder / "index.json").is_file() and (folder / "journal.jsonl").is_file()):
            continue
        try:
            if json.loads((folder / "index.json").read_text(encoding="utf-8")).get("tenant") != tenant:
                continue
            events = [json.loads(line) for line in (folder / "journal.jsonl").read_text(encoding="utf-8").splitlines()
                      if line.strip().endswith("}")]
        except (OSError, ValueError):
            out.append(str(folder))                      # unreadable: a person looks before anything is deleted
            continue
        started = [e["pass"] for e in events if e.get("ev") == "pass_start"]
        if started and not any(e.get("ev") == "pass_done" and e.get("pass") == started[-1] for e in events):
            out.append(str(folder))
    return out


def default_backup_dir(tenant: str) -> Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(__file__).resolve().parent / "run" / tenant / f"backup-{stamp}"


def recreate(core: Core, plan: dict, args: argparse.Namespace, command: str,
             items: list[tuple[str, dict, list[str]]]) -> dict:
    """Back up every node of `items` (rule, node, target groups), then re-create them, each rule as its own batch.
    Nothing is deleted before every backup and the index are on the disk."""
    capture = Capture(core)
    retired = capture.retired_nodes()
    if retired and not getattr(args, "allow_retired_neighbours", False):
        return {"not_started": f"the tenant has {retired} retired node(s). The Core lists no edge of a retired node, so "
                               "an edge between one of them and a re-created node cannot be backed up and would be "
                               "lost. Nothing was deleted. --allow-retired-neighbours goes on all the same."}
    path = Path(args.backup_dir) if getattr(args, "backup_dir", None) else default_backup_dir(plan["tenant"])
    if path.exists() and any(path.iterdir()):
        raise PlanError(f"the backup folder {path} is not empty; name a new one (or --resume it)")
    stopped = unfinished_backups(path.parent, plan["tenant"])
    if stopped:
        return {"not_started": "an earlier re-creation of this tenant stopped before its end and may have left nodes "
                               f"deleted: {', '.join(stopped)}. Nothing was deleted. Finish it first with --resume "
                               "<that folder>, or go back with restore --backup-dir <that folder>."}
    backup = Backup.create(path, plan["tenant"], command)
    batches: dict[str, list[str]] = {}
    targets: dict[str, list[str]] = {}
    type_ids: set[str] = set()
    for rule, node, target in items:
        try:
            doc, why = capture.node(node["id"])
        except CoreError as exc:
            doc, why = None, [f"it could not be read completely ({_shorten(str(exc))})"]
        if why:
            backup.index["refused"].append({"node": node["id"], "rule": rule, "why": why})
            continue
        backup.put(doc, rule, node["type"])
        batches.setdefault(rule, []).append(node["id"])
        targets[node["id"]] = sorted(target)
        type_ids.add(str(doc["node"]["node_type_id"]))
    for type_id in sorted(type_ids):                     # the ids that exist now: a node made later is not one of them
        _, data = core.call("GET", "secured/graph/nodes", params={"node_type_id": type_id})
        backup.index["type_node_ids"][type_id] = sorted(str(n["id"]) for n in (data or {}).get("nodes") or [])
    backup.save_index()
    refused = backup.index["refused"]
    if not targets:
        return {"backup_dir": str(backup.dir), "nodes": 0, "recreated": 0, "ids": {}, "facts": 0, "edges": 0,
                "filings": 0, "facts_kept_without_attribute": 0, "writes": 0, "failures": [], "stopped": None,
                "verify": {"pass": 0, "fail": 0, "failed": []}, "complete": True, "deleted_not_restored": [],
                "possible_leftover_nodes": 0, "refused": refused, "mode": command, "pass": 0}
    journal = Journal(backup.dir / "journal.jsonl")
    try:
        journal.add("pass_start", **{"pass": 1, "mode": command, "batches": [[r, ids] for r, ids in batches.items()],
                                     "targets": targets})
        result = Recreation(core, backup, journal, 1).run()
    finally:
        journal.close()
    return {**result, "refused": refused}


def resume_recreation(core: Core, plan: dict, path: str, command: str) -> dict | None:
    """Take up the pass a stopped run left in `path`. None when its last pass is finished."""
    backup = Backup.open(path, plan["tenant"])
    journal = Journal(backup.dir / "journal.jsonl")
    try:
        passes = journal.passes()
        if not passes or journal.finished(passes[-1]["pass"]):
            return None
        if (passes[-1]["mode"] == "restore") != (command == "restore"):
            raise PlanError(f"the unfinished pass of this backup is {'a restore' if passes[-1]['mode'] == 'restore' else 'an ' + passes[-1]['mode']}: "
                            f"take it up with the same command")
        return {**Recreation(core, backup, journal, passes[-1]["pass"]).run(), "refused": []}
    finally:
        journal.close()


def recreation_failures(r: dict) -> list[dict]:
    """What a re-creation leaves to report, as the failure entries of a result file."""
    if r.get("not_started"):
        return [{"kind": "recreate", "id": "-", "error": r["not_started"]}]
    out = [{"kind": "node", "id": x["node"], "rule": x.get("rule"), "error": "not re-created: " + "; ".join(x["why"])}
           for x in r.get("refused") or []]
    out += [{"kind": "node", "id": f["new"], "error": f"re-created, but {', '.join(f['problems'])} differ from the "
                                                       f"backup {f['backup']}"} for f in r["verify"]["failed"]]
    out += r["failures"]
    if r["stopped"]:
        out.append({"kind": "recreate", "id": "-", "error": f"stopped: {r['stopped']}"})
    elif not r["complete"]:
        out.append({"kind": "recreate", "id": "-", "error": "not everything of the backup could be put back"})
    return out


def print_recreation(r: dict, args: argparse.Namespace, command: str) -> None:
    if r.get("not_started"):
        print(r["not_started"])
        return
    print(f"re-created {r['recreated']} of {r['nodes']} node(s): {r['facts']} facts, {r['edges']} edges, "
          f"{r['filings']} filings put back with {r['writes']} write call(s); backup: {r['backup_dir']}")
    v = r["verify"]
    if r["recreated"]:
        good = r["complete"] and not v["fail"]
        print(f"{'PASS' if good else 'FAIL'}  re-created nodes: {v['pass']} of {r['recreated']} read back as their "
              f"backup with the planned groups" + ("" if r["complete"] else " (edges not checked: the pass is not finished)"))
    for f in v["failed"][:20]:
        print(f"FAIL  node {f['new']}: {', '.join(f['problems'])} differ; backup: {f['backup']}")
    if r.get("refused"):
        reasons: Counter = Counter(_reason(w) for x in r["refused"] for w in x["why"])
        print(f"left as they are: {len(r['refused'])} node(s) hold something that cannot be carried over ("
              + ", ".join(f"{t}: {n} node(s)" for t, n in reasons.most_common()) + ")")
    if r["facts_kept_without_attribute"]:
        print(f"note: {r['facts_kept_without_attribute']} fact(s) were refused by their attribute and are kept under "
              "their label (same name and value)")
    if r["possible_leftover_nodes"]:
        print(f"note: {r['possible_leftover_nodes']} empty node(s) may be left from an interrupted create: check by hand")
    for f in r["failures"][:5]:
        print(f"failed: {f['kind']} {_shorten(f['error'])}")
    if r["stopped"] or not r["complete"]:
        print(f"stopped: {r['stopped'] or 'not everything could be put back'}")
        for d in r["deleted_not_restored"]:
            print(f"deleted and not yet restored: {d['backup']}")
        print(f"go on with:  {command} --plan {args.plan} --resume {r['backup_dir']}")
        if command != "restore":
            print(f"or go back:  restore --plan {args.plan} --backup-dir {r['backup_dir']}")


def selection(core: Core, args: argparse.Namespace, resolved: dict) -> tuple[Callable[[dict], bool], bool]:
    """(whether a node is part of this run, whether the run is a partial one): --only-key and --limit."""
    keys = {str(k) for k in getattr(args, "only_key", None) or []}
    left = [getattr(args, "limit", None)]
    wanted: set[str] | None = None
    if keys:
        tenant, wanted, found = Tenant(core), set(), set()
        by_type: dict[str, list[str]] = {}
        for rule in resolved["rules"]:
            for node in rule["nodes"]:
                by_type.setdefault(node["type"], []).append(node["id"])
        for type_name, ids in by_type.items():
            facts = tenant.facts(type_name, ids)
            for nid in ids:
                hit = keys & set(facts[nid].get("key", []))
                if hit:
                    wanted.add(nid)
                    found |= hit
        if keys - found:
            raise PlanError("no node the plan matches has the key " + ", ".join(sorted(keys - found)))

    def take(node: dict) -> bool:
        if wanted is not None and node["id"] not in wanted:
            return False
        if left[0] is not None:
            if left[0] <= 0:
                return False
            left[0] -= 1
        return True

    return take, bool(keys) or left[0] is not None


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
    need = [(rule["name"], n, rule["target"] or []) for rule in resolved["rules"] for n in rule["nodes"]
            if not _same(n["groups"], rule["target"])]
    if need and not args.no_size:
        size = resolved["recreate"] = size_recreation(core, need)
        print(f"where the Core cannot change a node's groups in place (a Brain on the graph store), apply creates "
              f"the nodes again: {size['nodes']} node(s) with {size['facts']} facts, {size['edges']} edges and "
              f"{size['filings']} filings, about {size['writes']} write calls, "
              f"{size['minutes_at_6_writes_a_second']} minutes at 6 writes a second")
        if size["cannot_be_carried"]:
            print(f"  {size['cannot_be_carried']} more node(s) hold something that cannot be carried over and would "
                  "be left as they are (" + ", ".join(f"{t}: {n} node(s)" for t, n in size["reasons"].items()) + ")")
        if size["retired_nodes_in_tenant"]:
            print(f"  the tenant has {size['retired_nodes_in_tenant']} retired node(s): their edges cannot be read, "
                  "so apply re-creates nothing without --allow-retired-neighbours")
    elif need:
        print(f"{len(need)} node(s) would be re-created where the Core cannot change groups in place (not sized: --no-size)")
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
        return self.stopped.get("node") == STORE_REFUSAL

    def switch_to_recreate(self) -> None:
        """The probe's refusal is the reason to re-create, not a failure of the run."""
        self.failures.pop()
        self.stopped.pop("node", None)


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


def take_up(core: Core, plan: dict, args: argparse.Namespace, command: str) -> bool:
    """--resume: finish the pass a stopped run left in a backup folder. False when it is still not whole."""
    if getattr(args, "resolved", None):
        raise PlanError("--resume and --resolved do not go together: the resolved plan names nodes by their old ids")
    check_tenant(plan, Groups.read(core))
    resumed = resume_recreation(core, plan, args.resume, command)
    if resumed is None:
        print("nothing to resume: the last pass of this backup is finished")
        return True
    print_recreation(resumed, args, command)
    return not recreation_failures(resumed)


def cmd_apply(core: Core, plan: dict, args: argparse.Namespace) -> int:
    if args.resume and not take_up(core, plan, args, "apply"):
        return 1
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
    todo: list[tuple[str, dict, list[str]]] = []         # nodes to create again: (rule, node, target groups)
    recreation = None
    skipped = 0
    if failures or problems:
        for p in problems:
            failures.append({"kind": "group", "id": "-", "error": p})
    else:
        take, partial = selection(core, args, resolved)
        recreating = bool(args.recreate)
        for rule in resolved["rules"]:
            target = groups.ids(rule["groups"])
            done = {"name": rule["name"], "nodes_set": 0, "nodes_unchanged": 0, "documents_set": 0,
                    "documents_unchanged": 0}
            waiting = 0
            for node in rule["nodes"]:
                if _same(node["groups"], target):
                    done["nodes_unchanged"] += 1
                elif not take(node):
                    skipped += 1
                elif recreating:
                    todo.append((rule["name"], node, target))
                    waiting += 1
                elif writer.node(node["id"], target, rule["name"]):
                    done["nodes_set"] += 1
                elif writer.store_refused_nodes and not args.no_recreate:
                    writer.switch_to_recreate()          # the first node write is the probe: no other is tried
                    recreating = True
                    todo.append((rule["name"], node, target))
                    waiting += 1
            for doc in [] if partial else rule["documents"]:
                if _same(doc["groups"], target):
                    done["documents_unchanged"] += 1
                elif writer.document(doc["pointer"], doc["uuid"], target, rule["name"]):
                    done["documents_set"] += 1
            for k in ("nodes_set", "nodes_unchanged", "documents_set", "documents_unchanged"):
                counts[k] += done[k]
            per_rule.append(done)
            print(f"rule '{rule['name']}': {done['nodes_set']} nodes set, {done['nodes_unchanged']} already right"
                  + (f", {waiting} to create again" if waiting else "")
                  + f"; {done['documents_set']} documents set, {done['documents_unchanged']} already right")
        if partial:
            counts["nodes_skipped"] = skipped
            print(f"a partial run (--only-key, --limit): {skipped} other node(s) and every document were left for the full run")
        if todo:
            recreation = recreate(core, plan, args, "apply", todo)
            print_recreation(recreation, args, "apply")
            rule_of = {node["id"]: rule for rule, node, _ in todo}
            for old_id in recreation.get("ids") or {}:
                next(d for d in per_rule if d["name"] == rule_of[old_id])["nodes_set"] += 1
                counts["nodes_set"] += 1
            counts["nodes_recreated"] = recreation.get("recreated", 0)
            failures += recreation_failures(recreation)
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
    if recreation is not None:
        result["recreate"] = recreation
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
    if args.resume and not take_up(core, plan, args, "undo"):
        return 1
    resolved = resolve(core, plan)
    groups = Groups.read(core)
    writer = Writer(core, *_acting(args, groups), stop_after=args.stop_after)
    counts = {"nodes_cleared": 0, "nodes_already_open": 0, "nodes_left_other_groups": 0, "documents_cleared": 0,
              "documents_already_open": 0, "documents_left_other_groups": 0, "groups_deleted": 0}
    take, partial = selection(core, args, resolved)
    recreating, skipped = bool(args.recreate), 0
    todo: list[tuple[str, dict, list[str]]] = []
    for rule in resolved["rules"]:
        target = rule["target"]
        for kind, items in (("nodes", rule["nodes"]), ("documents", [] if partial else rule["documents"])):
            for item in items:
                if item["groups"] == []:
                    counts[f"{kind}_already_open"] += 1
                elif not (_same(item["groups"], target) or args.force):
                    counts[f"{kind}_left_other_groups"] += 1     # someone else's decision, or unreadable: not ours
                elif kind == "documents":
                    if writer.document(item["pointer"], item["uuid"], [], rule["name"]):
                        counts["documents_cleared"] += 1
                elif not take(item):
                    skipped += 1
                elif recreating:
                    todo.append((rule["name"], item, []))
                elif writer.node(item["id"], [], rule["name"]):
                    counts["nodes_cleared"] += 1
                elif writer.store_refused_nodes and not args.no_recreate:
                    writer.switch_to_recreate()
                    recreating = True
                    todo.append((rule["name"], item, []))
    failures = list(writer.failures)
    recreation = None
    if partial:
        counts["nodes_skipped"] = skipped
        print(f"a partial run (--only-key, --limit): {skipped} other node(s) and every document were left for the full run")
    if todo:
        recreation = recreate(core, plan, args, "undo", todo)
        print_recreation(recreation, args, "undo")
        counts["nodes_cleared"] += recreation.get("recreated", 0)
        counts["nodes_recreated"] = recreation.get("recreated", 0)
        failures += recreation_failures(recreation)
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
    if recreation is not None:
        result["recreate"] = recreation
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


def cmd_restore(core: Core, plan: dict, args: argparse.Namespace) -> int:
    """The way back from a backup folder: every node of it that was deleted or re-created is created once more as the
    backup holds it, with the groups it had then. An unfinished restore is taken up where it stopped."""
    check_tenant(plan, Groups.read(core))
    backup = Backup.open(args.backup_dir, plan["tenant"])
    journal = Journal(backup.dir / "journal.jsonl")
    try:
        passes = journal.passes()
        last = passes[-1] if passes else None
        if last and last["mode"] == "restore" and journal.finished(last["pass"]):
            print("nothing to restore: this backup was already put back")
            return 0
        if last and last["mode"] == "restore":
            number = last["pass"]
        else:
            touched = journal.touched()
            if not touched:
                print("nothing to restore: no node of this backup was deleted")
                return 0
            moved = 0
            for node_id in sorted(touched):              # the node this journal knows must still be the node
                if journal.gone(node_id):
                    continue
                try:
                    core.call("GET", f"secured/graph/nodes/{journal.current_id(node_id)}", params={"include_retired": "true"})
                except CoreError as exc:
                    if exc.status != 404:
                        raise
                    moved += 1
            if moved:
                raise PlanError(f"{moved} node(s) of this backup are no longer the nodes its journal knows: a later "
                                "run created them again or deleted them. Restoring would make them twice. Nothing "
                                "was written; use the backup of that later run, or undo.")
            batches: dict[str, list[str]] = {}
            for node_id, entry in backup.index["nodes"].items():
                if node_id in touched:
                    batches.setdefault(entry["rule"], []).append(node_id)
            number = (last["pass"] if last else 0) + 1
            print(f"restoring {len(touched)} node(s) as they were on {backup.index['created_at']}. Anything written "
                  "to them since then is not in the backup and will be gone (undo reads them again and keeps it).")
            journal.add("pass_start", **{"pass": number, "mode": "restore",
                                         "batches": [[r, ids] for r, ids in batches.items()],
                                         "targets": {n: backup.index["nodes"][n]["original_groups"] for n in touched}})
        restored = {**Recreation(core, backup, journal, number).run(), "refused": []}
    finally:
        journal.close()
    print_recreation(restored, args, "restore")
    failures = recreation_failures(restored)
    out = args.out or f"{plan['_stem']}.restore.json"
    write_json(out, {"tool": "demo_access", "version": TOOL_VERSION, "command": "restore", "tenant": plan["tenant"],
                     "recreate": restored, "failures": failures, "requests": core.requests_made, "retries": core.retries})
    print(f"result: {out}")
    return 1 if failures else 0


COMMANDS = {"plan": cmd_plan, "apply": cmd_apply, "check": cmd_check, "undo": cmd_undo, "restore": cmd_restore}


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
        if name == "plan":
            p.add_argument("--no-size", action="store_true",
                           help="do not read what a re-creation of the nodes would move (five reads a node)")
        if name == "restore":
            p.add_argument("--backup-dir", required=True, help="the backup folder to put back")
        if name in ("apply", "undo"):
            how = p.add_mutually_exclusive_group()
            how.add_argument("--recreate", action="store_true",
                             help="set a node's groups by creating the node again, without trying to change it first")
            how.add_argument("--no-recreate", action="store_true",
                             help="never create a node again: report the nodes the Core refuses to change")
            p.add_argument("--backup-dir", help="where the nodes are backed up before they are created again "
                                                "(default: run/<tenant>/backup-<time>/ next to this tool; must be empty)")
            p.add_argument("--resume", metavar="BACKUP_DIR",
                           help="first finish the re-creation a stopped run left in this backup folder")
            p.add_argument("--only-key", action="append", metavar="KEY",
                           help="only the node with this key fact (repeatable); documents are left for the full run")
            p.add_argument("--limit", type=int, metavar="N", help="at most N nodes; documents are left for the full run")
            p.add_argument("--allow-retired-neighbours", action="store_true",
                           help="create nodes again although the tenant has retired nodes, whose edges cannot be read")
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
