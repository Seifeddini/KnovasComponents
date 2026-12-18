"""``python -m knovas_connector_kit.openapi --spec S --config C --out DIR [--context-path P] [--force]``."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from knovas_connector_kit.openapi.generate import GenerateError, generate


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m knovas_connector_kit.openapi",
                                 description="Write a connector package from an OpenAPI 3 description")
    ap.add_argument("--spec", required=True, help="the OpenAPI 3 description, JSON or YAML")
    ap.add_argument("--config", required=True, help="the short configuration, JSON or YAML")
    ap.add_argument("--out", required=True, help="the package folder to write")
    ap.add_argument("--context-path", help="the package's path below the image build's context (the folder that holds KnovasConnectorKit)")
    ap.add_argument("--force", action="store_true", help="write into a folder that is not empty")
    args = ap.parse_args(argv)
    try:
        notes = generate(Path(args.spec), Path(args.config), Path(args.out), context_path=args.context_path,
                         force=args.force)
    except GenerateError as err:
        print(f"openapi: {err}", file=sys.stderr)
        return 2
    print(f"openapi: package written to {args.out}; {len(notes)} draft notes to check (README.md)", file=sys.stderr)
    for note in notes:
        print(f"  - {note}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
