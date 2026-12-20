#!/usr/bin/env python3
"""Restrict whole node types of a demo tenant to access groups (FEAT-2026-11-19-demo-law-firm).

Reads `type_rules: [{type, groups: [...]}]` from the same plan as demo_access.py and sets each type's
`required_groups` with `PATCH /secured/graph/node-types/<id>` (the one rights change the graph store accepts on an
existing object). A node is readable only by who may read the node and its type, so this hides every node of the
type from everybody else. Run it after `demo_access.py apply` (the groups must exist).

    python3 type_access.py plan|apply|check|undo --plan quarzfels.yaml

Connection as demo_access.py: --api --cert --key --ca or BRAIN_API_URL, BRAIN_CERT, BRAIN_KEY, BRAIN_CA.
"""
from __future__ import annotations

import argparse
import sys

import demo_access as da


def _types(core: da.Core) -> dict[str, dict]:
    _, data = core.call("GET", "secured/graph/node-types")
    return {t["name"]: t for t in (data or {}).get("node_types") or []}


def main(argv: list[str] | None = None, core: da.Core | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["plan", "apply", "check", "undo"])
    ap.add_argument("--plan", required=True)
    for flag in ("--api", "--cert", "--key", "--ca"):
        ap.add_argument(flag)
    ap.add_argument("--rate", type=float, default=8.0)
    ap.add_argument("--max-attempts", type=int, default=6)
    args = ap.parse_args(argv)
    try:
        plan = da.load_plan(args.plan)
        rules = plan.get("type_rules") or []
        core = core or da.connect(args, plan["tenant"])
        groups = da.Groups.read(core)
        da.check_tenant(plan, groups)
        types = _types(core)
        failed = 0
        for rule in rules:
            name, wanted_names = rule["type"], list(rule.get("groups") or [])
            t = types.get(name)
            if t is None:
                print(f"FAIL {name}: the tenant has no such node type")
                failed += 1
                continue
            wanted = [] if args.command == "undo" else groups.ids(wanted_names)
            if wanted is None:
                print(f"FAIL {name}: a group of {wanted_names} does not exist yet (run demo_access.py apply first)")
                failed += 1
                continue
            current = sorted(str(g) for g in t.get("access_group_ids") or [])
            same = current == sorted(wanted)
            if args.command in ("plan", "check"):
                word = "PASS" if same else ("FAIL" if args.command == "check" else "would change")
                print(f"{word} {name}: carries {len(current)} group(s), planned {len(wanted)}")
                failed += args.command == "check" and not same
                continue
            if same:
                print(f"unchanged {name}")
                continue
            try:
                core.call("PATCH", f"secured/graph/node-types/{t['id']}", body={"required_groups": wanted})
            except da.CoreError as exc:
                print(f"FAIL {name}: {exc}")
                failed += 1
                continue
            after = sorted(str(g) for g in (_types(core).get(name) or {}).get("access_group_ids") or [])
            ok = after == sorted(wanted)
            print(f"{'set' if ok else 'FAIL (read back differs)'} {name}: {len(after)} group(s)")
            failed += not ok
        if not rules:
            print("the plan has no type_rules")
        return 1 if failed else 0
    except (da.PlanError, da.CoreError) as exc:
        print(f"stopped: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
