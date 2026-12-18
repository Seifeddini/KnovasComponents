"""``knovas-connector-hubspot-crm`` (or ``python -m knovas_connector_hubspot_crm``): serve, dump-stream, record, replay, check, declaration
(``knovas_connector_kit.rest.cli``)."""
from __future__ import annotations

import sys

from knovas_connector_kit.rest.cli import main

from knovas_connector_hubspot_crm.connector import Connector


def run() -> int:
    return main(sys.argv[1:], Connector, prog="knovas-connector-hubspot-crm")


if __name__ == "__main__":
    sys.exit(run())
