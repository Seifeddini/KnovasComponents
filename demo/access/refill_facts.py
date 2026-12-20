"""Put the facts of a backup back on a node that still exists.

    python refill_facts.py plan|apply --plan quarzfels.yaml --backup-dir <folder> --node <node id>

For the one case the re-creation leaves a node in: its facts were deleted and the Core then refused to delete the
node (found on Quarzfels, 20 Dec 2026). Every fact of the backup that the node does not hold is written again, as
the re-creation writes it; a fact the node holds is left alone, so a second run writes nothing. `plan` only reads.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demo_access as da  # noqa: E402


def _signature(f: dict) -> tuple:
    status = "rejected" if f.get("curation_status") == "rejected" else ""
    return (*da._fact_signature({**f, "curation_status": ""})[:4], status)


def main(argv: list[str] | None = None, core: da.Core | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["plan", "apply"])
    ap.add_argument("--plan", required=True)
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--node", required=True, help="the id of the node as the backup names it")
    for flag in ("--api", "--cert", "--key", "--ca"):
        ap.add_argument(flag)
    ap.add_argument("--rate", type=float, default=6.0)
    ap.add_argument("--max-attempts", type=int, default=6)
    args = ap.parse_args(argv)
    try:
        plan = da.load_plan(args.plan)
        doc = json.loads((Path(args.backup_dir) / f"{args.node}.json").read_text(encoding="utf-8"))
        if str(doc.get("node_id")) != args.node:
            raise da.PlanError("the backup file is not of this node")
        core = core or da.connect(args, plan["tenant"])
        path = f"secured/graph/nodes/{args.node}/facts"
        _, data = core.call("GET", path)
        have = Counter(_signature(f) for f in (data or {}).get("facts") or [])
        missing = []
        for f in doc["facts"]:
            sig = _signature(f)
            if have[sig] > 0:
                have[sig] -= 1
            else:
                missing.append(f)
        print(f"backup facts: {len(doc['facts'])}, on the node: {len((data or {}).get('facts') or [])}, "
              f"missing: {len(missing)}")
        if args.command == "plan" or not missing:
            return 0
        written = 0
        for f in missing:
            body = da._fact_body(f)
            try:
                _, made = core.call("POST", path, body=body, ok=(200, 201))
            except da.CoreError as exc:
                if exc.status != 400 or "attribute_id" not in body or not body.get("label"):
                    raise
                body.pop("attribute_id")
                _, made = core.call("POST", path, body=body, ok=(200, 201))
            written += 1
            if f.get("curation_status") == "rejected":
                core.call("POST", f"secured/graph/facts/{(made or {}).get('fact', {}).get('id')}/reject", body={})
        _, data = core.call("GET", path)
        want = Counter(_signature(f) for f in doc["facts"])
        now = Counter(_signature(f) for f in (data or {}).get("facts") or [])
        ok = want == now
        print(f"{'PASS' if ok else 'FAIL'} written: {written}; the node's facts {'are' if ok else 'are NOT'} those "
              f"of the backup")
        return 0 if ok else 1
    except da.PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except da.CoreError as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
