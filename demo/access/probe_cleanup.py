"""Read and remove the two throwaway probe objects a test left in Arvenhof, as the administrator group.

    python probe_cleanup.py look|remove --plan arvenhof.yaml

They carry groups, so a caller that names no group cannot see them. `look` only reads: it shows whether naming the
administrator group makes them visible. `remove` deletes exactly these two (no facts, no edges, no nodes of the type).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo_access as da  # noqa: E402

PROBE_NODE = "32df1574-615a-4171-83b9-88a383dd0c51"
PROBE_TYPE = "1793eb64-2642-40fa-8c5c-a5f7cbabb26b"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["look", "remove"])
    ap.add_argument("--plan", required=True)
    for flag in ("--api", "--cert", "--key", "--ca"):
        ap.add_argument(flag)
    ap.add_argument("--rate", type=float, default=6.0)
    ap.add_argument("--max-attempts", type=int, default=3)
    args = ap.parse_args(argv)
    plan = da.load_plan(args.plan)
    core = da.connect(args, plan["tenant"])
    groups = da.Groups.read(core)
    da.check_tenant(plan, groups)
    core.graph_caller = [groups.admin["id"]]
    for kind, path, name_key in (("node", f"secured/graph/nodes/{PROBE_NODE}", "node"),
                                 ("type", f"secured/graph/node-types/{PROBE_TYPE}", "node_type")):
        try:
            _, data = core.call("GET", path, ok=(200, 404))
        except da.CoreError as exc:
            print(f"{kind}: GET stopped: {exc}")
            return 1
        row = (data or {}).get(name_key) or {}
        name = str(row.get("name") or "")
        if not name:
            print(f"{kind}: not visible (or gone)")
            continue
        print(f"{kind}: visible, name '{name}', groups {len(row.get('access_group_ids') or [])}")
        if args.command == "remove":
            if not name.startswith("demo_access probe"):
                print(f"{kind}: NOT a probe by its name; left alone")
                return 1
            status, _ = core.call("DELETE", path, ok=(200, 204), attempts=1)
            print(f"{kind}: deleted ({status})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
