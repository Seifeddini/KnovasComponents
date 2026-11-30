"""The conformance report a connector package carries, and what its declaration takes from it.

A v2 declaration names the properties the connector passed (``conformance.passed``), the report that says so
(``report_sha256``) and the package the report was made for (``connector.package_sha256``); the Builder offers reading
and writing on ``passed`` (SPEC-write-back-14). So that the statement points at a real run, a package keeps the
report of the suite's run on its own code next to its code, as a file, and its declaration reads ``passed`` and
``report_sha256`` from it, never from a constant:

    python -m knovas_connector_kit.conformance <harness module>:<factory> > <package>/conformance-report.json

``read`` takes ``passed`` and the report's hash only from a report that is intact (its hash is its content's), of
this suite, without a failure, and made for exactly this package (its ``connector.package_sha256`` equals the
package's digest now). Anything else gives no property and a zero hash, with the reason: a connector that cannot
show its report claims nothing, and the Builder offers it nothing. A package's tests hold the committed report to a
fresh run and to the package (each connector package's own conformance tests), and its image
build reads it, so neither a stale report nor a zero hash ships.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from knovas_connector_kit import SUITE_VERSION
from knovas_connector_kit.canonical import digest

ZERO = "0" * 64
REPORT_FILE = "conformance-report.json"


def package_digest(root: Path) -> str:
    """SHA-256 over a package's Python files: each file's path below ``root`` (with ``/``) and the hash of its content
    with line endings as LF, so a checkout on Windows gives the same digest. What a report is made for."""
    root = Path(root)
    files = sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    return digest([[p.relative_to(root).as_posix(), hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()]
                   for p in files])


@dataclass(frozen=True)
class Stamp:
    passed: list = field(default_factory=list)
    report_sha256: str = ZERO
    problem: Optional[str] = None           # why the report gives nothing; None when it is good


def check(report: object, *, package_sha256: str, suite: str = SUITE_VERSION) -> Optional[str]:
    """Why ``report`` cannot back this package's declaration, or None."""
    if not isinstance(report, dict) or not isinstance(report.get("connector"), dict):
        return "report_unreadable"
    if digest({k: v for k, v in report.items() if k != "report_sha256"}) != report.get("report_sha256"):
        return "report_altered"
    if report.get("suite") != suite:
        return "report_of_another_suite"
    if report["connector"].get("package_sha256") != package_sha256 or package_sha256 == ZERO:
        return "report_of_another_package"
    if report.get("failed"):
        return "report_has_failures"
    return None


def read(path: Path, *, package_sha256: str, suite: str = SUITE_VERSION) -> Stamp:
    """What a declaration may take from the report at ``path``."""
    try:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Stamp(problem="report_missing")
    problem = check(report, package_sha256=package_sha256, suite=suite)
    if problem:
        return Stamp(problem=problem)
    return Stamp(passed=sorted(report["passed"]), report_sha256=report["report_sha256"])


def write(report: dict, path: Path) -> None:
    """The report as the file a package keeps (sorted keys, two-space indent, a final newline)."""
    Path(path).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
