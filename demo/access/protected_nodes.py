"""Create new protected demo nodes with their groups from the first write.

    python protected_nodes.py plan|apply|check --plan quarzfels.yaml --file protected-nodes.yaml

On the graph store a node carries rights only from its creation (an existing node cannot be changed, a loaded one
cannot be deleted). So protected demo content is created new: every node of the file is POSTed with
`required_groups`, then gets its facts (`key`, `source` and the file's) and its edges, by key. A new node type of
the file is created with the same groups, with its attributes. A node that exists (same type, same `key` fact) is
left alone, so a second run writes only what is missing. The groups must exist (demo_access.py apply first).
`plan` and `check` only read. Nothing is ever deleted.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo_access as da  # noqa: E402

SOURCE = "Demo: vertraulich"


def load_sets(path: str, stem: str) -> list[dict]:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    part = doc.get(stem)
    if not part:
        raise da.PlanError(f"the file has no part '{stem}'")
    sets = part.get("sets") or [part]
    for s in sets:
        for n in s.get("nodes") or []:
            n.setdefault("edges", [])
            if n.get("mandat"):                          # the Lohnlauf short form
                n["edges"] = [{"relation": "lohnlauf_von", "to_type": "Mandat", "to_key": n["mandat"]},
                              {"relation": "lohnlauf_durch", "to_type": "Mitarbeiter", "to_key": "MA-PK"}]
    return sets


class Brain:
    def __init__(self, core: da.Core):
        self.core = core
        self.types: dict[str, dict] = {}
        self.attrs: dict[str, dict[str, str]] = {}
        self.by_key: dict[str, dict[str, str]] = {}
        self.read_types()

    def read_types(self) -> None:
        _, data = self.core.call("GET", "secured/graph/node-types")
        self.types = {t["name"]: t for t in (data or {}).get("node_types") or []}

    def attributes(self, type_name: str) -> dict[str, str]:
        """attribute name -> id"""
        if type_name not in self.attrs:
            _, data = self.core.call("GET", f"secured/graph/node-types/{self.types[type_name]['id']}/schema")
            self.attrs[type_name] = {a["name"]: str(a["id"]) for a in (data or {}).get("attributes") or []}
        return self.attrs[type_name]

    def raw_facts(self, node_ids: list[str]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for i in range(0, len(node_ids), da.FACTS_BATCH):
            batch = node_ids[i:i + da.FACTS_BATCH]
            _, data = self.core.call("POST", "secured/graph/facts/batch", body={"node_ids": batch}, units=len(batch))
            out.update({n: (data or {}).get("facts_by_node", {}).get(n) or [] for n in batch})
        return out

    def named(self, type_name: str, facts: list[dict]) -> dict[str, str]:
        names = {v: k for k, v in self.attributes(type_name).items()}
        out = {}
        for f in facts:
            if f.get("curation_status") == "rejected":
                continue
            name = f.get("label") or names.get(str(f.get("attribute_id") or ""))
            if name:
                out[str(name)] = da._text(f.get("value"))
        return out

    def find(self, type_name: str, key: str, q: str | None = None) -> str | None:
        """The id of the node of a type whose `key` fact is `key`. With `q` only nodes whose name contains it."""
        if type_name not in self.types:
            return None
        cache = self.by_key.setdefault(type_name, {})
        if key in cache:
            return cache[key]
        params = {"node_type_id": str(self.types[type_name]["id"])}
        if q:
            params["q"] = q
        _, data = self.core.call("GET", "secured/graph/nodes", params=params)
        ids = [str(n["id"]) for n in (data or {}).get("nodes") or []]
        found = None
        for nid, facts in self.raw_facts(ids).items():
            k = self.named(type_name, facts).get("key")
            if k and not q:
                cache[k] = nid
            if k == key:
                found = nid
        return found


def main(argv: list[str] | None = None, core: da.Core | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["plan", "apply", "check"])
    ap.add_argument("--plan", required=True, help="the tenant's access plan (tenant id, special groups)")
    ap.add_argument("--file", required=True, help="the protected nodes")
    for flag in ("--api", "--cert", "--key", "--ca"):
        ap.add_argument(flag)
    ap.add_argument("--rate", type=float, default=6.0)
    ap.add_argument("--max-attempts", type=int, default=6)
    args = ap.parse_args(argv)
    write = args.command == "apply"
    try:
        plan = da.load_plan(args.plan)
        sets = load_sets(args.file, plan["_stem"])
        core = core or da.connect(args, plan["tenant"])
        groups = da.Groups.read(core)
        da.check_tenant(plan, groups)
        core.graph_caller = [groups.admin["id"]]         # else the nodes it creates are hidden from it at once
        brain = Brain(core)
        failed = made = 0
        own: dict[tuple[str, str], str] = {}
        todo_edges: list[tuple[str, dict, dict]] = []

        def say(word: str, text: str) -> None:
            nonlocal failed
            failed += word == "FAIL"
            print(f"{word} {text}")

        for s in sets:
            gids = groups.ids([s["group"]])
            if gids is None:
                say("FAIL", f"group '{s['group']}' does not exist (run demo_access.py apply first)")
                continue
            new_type = s.get("new_type")
            if new_type:
                name = new_type["name"]
                t = brain.types.get(name)
                if t is None and write:
                    _, data = core.call("POST", "secured/graph/node-types", ok=(200, 201), attempts=1,
                                        body={"name": name, "description": new_type.get("description"),
                                              "required_groups": gids})
                    brain.read_types()
                    t = brain.types.get(name)
                    made += 1
                if t is None:
                    say("FAIL" if args.command == "check" else "would create", f"node type {name}")
                else:
                    have = sorted(str(g) for g in t.get("access_group_ids") or [])
                    say("PASS" if have == sorted(gids) else "FAIL", f"node type {name}: {len(have)} group(s)")
                    attrs = brain.attributes(name)
                    for i, (attr, text) in enumerate((new_type.get("attributes") or {}).items()):
                        if attr not in attrs and write:
                            core.call("POST", f"secured/graph/node-types/{t['id']}/schema", ok=(200, 201),
                                      body={"name": attr, "datatype": "text", "description": text, "sort_order": i})
                            made += 1
                    brain.attrs.pop(name, None)
                    missing = [a for a in new_type.get("attributes") or {} if a not in brain.attributes(name)]
                    if missing:
                        say("FAIL" if args.command != "plan" else "would create", f"{name}: {len(missing)} attribute(s)")
            for n in s.get("nodes") or []:
                tname, key = n["type"], str(n["key"])
                if tname not in brain.types:
                    say("FAIL" if args.command != "plan" or not new_type else "would create", f"{tname} {key}: no such type yet")
                    continue
                wanted = {"key": key, "source": SOURCE, **{k: str(v) for k, v in (n.get("facts") or {}).items()}}
                nid = brain.find(tname, key, q=n["name"])
                if nid is None and write:
                    body = {"name": n["name"], "node_type_id": str(brain.types[tname]["id"]), "required_groups": gids}
                    if n.get("description"):
                        body["description"] = n["description"]
                    _, data = core.call("POST", "secured/graph/nodes", ok=(200, 201), attempts=1, body=body)
                    nid = str(((data or {}).get("node") or {}).get("id") or "")
                    if not nid:
                        raise da.PlanError("the Core created a node and did not name it")
                    stored = da._stored_groups(data, "node")
                    if stored is not None and sorted(stored) != sorted(gids):
                        raise da.PlanError(f"{tname} {key} was created WITHOUT its groups; stopped")
                    made += 1
                    key_attr = brain.attributes(tname).get("key")
                    core.call("POST", f"secured/graph/nodes/{nid}/facts", ok=(200, 201),
                              body={"label": "key", "value": key, **({"attribute_id": key_attr} if key_attr else {})})
                if nid is None:
                    say("FAIL" if args.command == "check" else "would create", f"{tname} {key}")
                    continue
                own[(tname, key)] = nid
                _, detail = core.call("GET", f"secured/graph/nodes/{nid}")
                node_groups = sorted(str(g) for g in ((detail or {}).get("node") or {}).get("access_group_ids") or [])
                have = brain.named(tname, (detail or {}).get("facts") or [])
                attrs = brain.attributes(tname)
                for label, value in wanted.items():
                    if label in have:
                        continue
                    if write:
                        body = {"value": value, **({"attribute_id": attrs[label]} if label in attrs else {"label": label})}
                        try:
                            core.call("POST", f"secured/graph/nodes/{nid}/facts", ok=(200, 201), body=body)
                        except da.CoreError as exc:
                            if exc.status != 400 or "attribute_id" not in body:
                                raise
                            core.call("POST", f"secured/graph/nodes/{nid}/facts", ok=(200, 201),
                                      body={"value": value, "label": label})
                        made += 1
                        have[label] = value
                wrong = [k for k, v in wanted.items() if have.get(k) != v]
                ok = node_groups == sorted(gids) and not wrong
                word = "PASS" if ok else ("would write" if args.command == "plan" and node_groups == sorted(gids) else "FAIL")
                say(word, f"{tname} {key}: groups {'ok' if node_groups == sorted(gids) else 'WRONG'}, "
                          f"facts {len(wanted) - len(wrong)} of {len(wanted)}")
                for e in n["edges"]:
                    todo_edges.append((nid, n, e))
        for nid, n, e in todo_edges:
            other = own.get((e["to_type"], str(e["to_key"]))) or brain.find(e["to_type"], str(e["to_key"]))
            label = f"{n['key']} -{e['relation']}-> {e['to_type']} {e['to_key']}"
            if other is None:
                say("FAIL", f"edge {label}: the other node was not found")
                continue
            _, data = core.call("GET", "secured/graph/edges", params={"node_id": nid})
            there = any(x.get("relation") == e["relation"] and {str(x.get("node_lo")), str(x.get("node_hi"))} == {nid, other}
                        for x in (data or {}).get("edges") or [])
            if not there and write:
                try:
                    core.call("POST", "secured/graph/edges", ok=(200, 201),
                              body={"node_lo": nid, "node_hi": other, "relation": e["relation"]})
                    made += 1
                    there = True
                except da.CoreError as exc:
                    if exc.status != 409:
                        raise
                    there = True
            say("PASS" if there else ("would create" if args.command == "plan" else "FAIL"), f"edge {label}")
        print(f"written: {made}; failed: {failed}")
        return 1 if failed else 0
    except da.PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except da.CoreError as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
