"""Backend sheets: check them against the code and render their generated fields (SS-959).

A backend sheet (``BKD-<name>.yaml``, format 1) describes one kind of source a company connects: how it reaches the
Brain, what is read, fetched and written, the credential, the setup and the gaps. Its written fields are kept by a
person; its generated fields hold only the word ``generated`` and are rendered here from the code. The sheets live in
a folder this repository does not hold; a settings file next to them says where the code keeps what this tool reads.

    python backend_sheets.py check  --sheets DIR --settings FILE --repo DIR [--json]
    python backend_sheets.py render --sheets DIR --settings FILE --repo DIR --out DIR [--check]

``check`` exits 1 when a sheet and the code disagree:

- a kind of source the code serves has no sheet, or a sheet names a kind no code serves without saying ``planned``;
- what the sheet's paths ``do`` (read, fetch, write) differs from what the code offers for that kind;
- a path on protocol 2.0 has no connector declaration, or a declaration has no such path; a declaration or its
  conformance report disagree, or the report names a failed property;
- the write permissions a sheet lists per staging (``write_<staging>``) differ from the declared staging;
- a sheet names a component card, a switch or a file that the repository does not hold (unless the settings list it
  as kept elsewhere); a switch counts only where a file other than a Markdown page names it.

``render`` writes one page per sheet and an index into ``--out``; with ``--check`` it writes nothing and exits 1 when
a page there differs from what it would write. The tool names no source kind: everything it knows about the code comes
from the settings. Only PyYAML is needed.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DOES = ("read", "fetch", "write")
PATH_TOKEN = re.compile(r"(?<![\w./-])(?:\./)?(?:[\w.-]+/)+[\w.-]+\.(?:py|ya?ml|json|md|sh|toml|txt|ps1)\b")
TEXT_SUFFIXES = {".py", ".yml", ".yaml", ".json", ".md", ".sh", ".toml", ".txt", ".env", ".example", ".ps1", ".cfg",
                 ".ini", ".js", ".ts", ".html"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", "dist", "build"}
GENERATED = "generated"


@dataclass
class Problem:
    code: str
    sheet: str
    message: str

    def as_dict(self) -> dict:
        return {"code": self.code, "sheet": self.sheet, "message": self.message}


@dataclass
class Code:
    """What the repository offers per kind of source, read from the files the settings name."""
    offers: dict = field(default_factory=dict)          # kind -> set of read/fetch/write
    declarations: dict = field(default_factory=dict)    # kind -> declaration (dict)
    reports: dict = field(default_factory=dict)         # kind -> conformance report (dict)
    problems: list = field(default_factory=list)

    def add(self, kind: str, does: str) -> None:
        self.offers.setdefault(kind, set()).add(does)


# ------------------------------------------------------------------ reading


def read_sheets(folder: Path) -> tuple[dict, list]:
    sheets, problems = {}, []
    for path in sorted(folder.glob("BKD-*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            problems.append(Problem("sheet_unreadable", path.stem, type(exc).__name__))
            continue
        if not isinstance(data, dict) or data.get("sheet") != 1 or data.get("id") != path.stem:
            problems.append(Problem("sheet_invalid", path.stem, "not a format 1 sheet whose id is its file name"))
            continue
        sheets[path.stem] = data
    return sheets, problems


def _keys_of(tree: ast.AST, name: str) -> list | None:
    """The literal keys of the module-level dict assigned to ``name``, or None when there is none."""
    for node in getattr(tree, "body", []):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(t, ast.Name) and t.id == name for t in targets) and isinstance(node.value, ast.Dict):
            out = []
            for key in node.value.keys:
                try:
                    out.append(ast.literal_eval(key))
                except (ValueError, TypeError):
                    out.append(None)
            return out
    return None


def read_code(repo: Path, settings: dict) -> Code:
    code = Code()
    for reg in settings.get("registries") or []:
        path = repo / reg["file"]
        try:
            keys = _keys_of(ast.parse(path.read_text(encoding="utf-8")), reg["name"])
        except (OSError, SyntaxError) as exc:
            code.problems.append(Problem("registry_unreadable", "-", f"{reg['file']}: {type(exc).__name__}"))
            continue
        if keys is None:
            code.problems.append(Problem("registry_missing", "-", f"{reg['file']} has no dict {reg['name']}"))
            continue
        means = reg.get("means")
        for key in keys:
            if isinstance(means, str) and isinstance(key, str):
                code.add(key, means)
            elif isinstance(means, dict) and isinstance(key, tuple) and len(key) == 2 and key[0] in means:
                code.add(key[1], means[key[0]])
            else:
                code.problems.append(Problem("registry_key", "-", f"{reg['name']} in {reg['file']}: key {key!r}"))
    for kind, files in (settings.get("connectors") or {}).items():
        for what in ("declaration", "conformance"):
            try:
                data = json.loads((repo / files[what]).read_text(encoding="utf-8"))
            except (OSError, KeyError, ValueError) as exc:
                code.problems.append(Problem(f"{what}_unreadable", "-", f"{kind}: {type(exc).__name__}"))
                continue
            (code.declarations if what == "declaration" else code.reports)[kind] = data
        decl = code.declarations.get(kind)
        if decl is not None:
            if decl.get("source_kind") != kind:
                code.problems.append(Problem("declaration_kind", "-",
                                             f"the declaration for {kind} names {decl.get('source_kind')!r}"))
            if decl.get("streams"):
                code.add(kind, "read")
            if decl.get("fetch"):
                code.add(kind, "fetch")
            if decl.get("actions"):
                code.add(kind, "write")
    return code


def repo_files(repo: Path) -> list[str]:
    out = []
    for path in repo.rglob("*"):
        if path.is_file() and not (SKIP_DIRS & set(path.relative_to(repo).parts)):
            out.append(path.relative_to(repo).as_posix())
    return out


def strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


# ------------------------------------------------------------------ checking


def check(sheets: dict, code: Code, settings: dict, repo: Path) -> list[Problem]:
    problems = list(code.problems)
    external = settings.get("external") or {}
    ext_components = set(external.get("components") or [])
    ext_switches = set(external.get("switches") or [])
    ext_paths = set(external.get("paths") or [])
    cards = repo / settings.get("cards", "docs/components")
    files = repo_files(repo)
    texts = None

    by_kind: dict = {}
    for sid, sheet in sheets.items():
        if sheet.get("source_kind"):
            by_kind.setdefault(sheet["source_kind"], []).append(sid)
    for kind in sorted(set(code.offers) | set(code.declarations)):
        if kind not in by_kind:
            problems.append(Problem("kind_without_sheet", "-", f"the code serves {kind!r}; no sheet names it"))
    for kind, ids in sorted(by_kind.items()):
        if len(ids) > 1:
            problems.append(Problem("kind_twice", ",".join(ids), f"{kind!r} has more than one sheet"))

    for sid, sheet in sorted(sheets.items()):
        kind, status = sheet.get("source_kind"), sheet.get("status")
        paths = [p for p in sheet.get("paths") or [] if isinstance(p, dict)]
        claimed = {d for p in paths for d in (p.get("does") or [])}
        if claimed - set(DOES):
            problems.append(Problem("does_unknown", sid, f"unknown does {sorted(claimed - set(DOES))}"))
        protocols = {str(p.get("protocol")) for p in paths}
        if not kind:
            if status != "planned" and protocols - {"none"}:
                problems.append(Problem("kind_missing", sid, "no source_kind, but a path speaks a protocol"))
        elif kind not in code.offers and kind not in code.declarations:
            if status != "planned":
                problems.append(Problem("kind_without_code", sid, f"no code serves {kind!r} and the sheet is {status}"))
        else:
            offered = code.offers.get(kind, set())
            for does in DOES:
                if does in claimed and does not in offered:
                    problems.append(Problem("does_not_offered", sid, f"the sheet says {does}; the code offers no {does}"))
                if does in offered and does not in claimed:
                    problems.append(Problem("does_not_claimed", sid, f"the code offers {does}; no path of the sheet says so"))
        decl = code.declarations.get(kind) if kind else None
        if "2.0" in protocols and decl is None:
            problems.append(Problem("declaration_missing", sid, "a path speaks protocol 2.0; no declaration is named"))
        if decl is not None:
            if "2.0" not in protocols:
                problems.append(Problem("protocol_not_claimed", sid, "the code declares protocol 2.0; no path says 2.0"))
            report = code.reports.get(kind)
            conf = decl.get("conformance") or {}
            if report is None:
                problems.append(Problem("report_missing", sid, "no conformance report"))
            else:
                if report.get("source_kind") != kind:
                    problems.append(Problem("report_kind", sid, f"the report is for {report.get('source_kind')!r}"))
                if report.get("failed"):
                    problems.append(Problem("report_failed", sid, f"failed: {sorted(report['failed'])}"))
                if sorted(conf.get("passed") or []) != sorted(report.get("passed") or []):
                    problems.append(Problem("report_passed", sid, "the declaration's passed properties are not the report's"))
                if conf.get("report_sha256") != report.get("report_sha256"):
                    problems.append(Problem("report_hash", sid, "the declaration names another report"))
            staging = {s for a in decl.get("actions") or [] for s in a.get("staging") or []}
            perms = ((sheet.get("access") or {}).get("permissions") or {}) if isinstance(sheet.get("access"), dict) else {}
            written = {k[len("write_"):] for k in perms if isinstance(k, str) and k.startswith("write_")}
            if written and written != staging:
                problems.append(Problem("staging_mismatch", sid,
                                        f"permissions name staging {sorted(written)}; declared {sorted(staging)}"))
        for p in paths:
            comp = p.get("component")
            if comp and comp not in ext_components:
                card = cards / card_name(comp)
                if not card.is_file():
                    problems.append(Problem("card_missing", sid, f"no card {card.relative_to(repo).as_posix()}"))
            for switch in p.get("switch") or []:
                if switch in ext_switches:
                    continue
                if texts is None:
                    texts = _texts(repo, [f for f in files if not f.endswith(".md")])
                if not any(switch in t for t in texts):
                    problems.append(Problem("switch_unknown", sid, f"no file of the repository names {switch}"))
        for text in strings(sheet):
            for token in PATH_TOKEN.findall(text):
                token = token[2:] if token.startswith("./") else token
                if token in ext_paths:
                    continue
                if not any(f == token or f.endswith("/" + token) for f in files):
                    problems.append(Problem("path_missing", sid, f"no file {token}"))
    seen, unique = set(), []
    for p in problems:
        if (p.code, p.sheet, p.message) not in seen:
            seen.add((p.code, p.sheet, p.message))
            unique.append(p)
    return unique


def card_name(component: str) -> str:
    """``L3-KNOVAS-LINK`` -> ``L3-knovas-link.card.yaml``: the level stays upper case, the name is lower case."""
    level, _, name = component.partition("-")
    return f"{level}-{name.lower()}.card.yaml"


def _texts(repo: Path, files: list[str]) -> list[str]:
    out = []
    for rel in files:
        path = repo / rel
        if path.suffix in TEXT_SUFFIXES or path.name.endswith(".env.example"):
            try:
                out.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return out


# ------------------------------------------------------------------ rendering


def _cell(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value) or "-"
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_sheet(sid: str, sheet: dict, code: Code, settings: dict) -> str:
    kind = sheet.get("source_kind")
    decl = code.declarations.get(kind) if kind else None
    report = code.reports.get(kind) if kind else None
    approval = sheet.get("approval") or {}
    state = approval.get("state", "draft")
    repo_name = settings.get("repository", "the code")
    lines = [f"# {sheet.get('name', sid)} ({sid})", "",
             f"<!-- Generated by backend_sheets.py render from {sid}.yaml and {repo_name}; never edit by hand. -->", ""]
    if state != "accepted":
        lines += ["> **Draft:** the written fields are not yet accepted by their owner.", ""]
    lines += [f"- Kind of source: `{kind}`" if kind else "- Kind of source: none in the code",
              f"- Status: {sheet.get('status')}", f"- Owner: {sheet.get('owner')}",
              f"- Written fields: {state}" + (f" ({approval.get('approved_by')}, {approval.get('approved_on')})"
                                              if state == "accepted" else ""),
              f"- Issues: {_cell(sheet.get('issues'))}", ""]
    lines += ["## Paths into the Brain", "", "| Component | Protocol | Door | Does | Switches | What |", "|---|---|---|---|---|---|"]
    for p in sheet.get("paths") or []:
        lines.append(f"| {_cell(p.get('component'))} | {_cell(p.get('protocol'))} | {_cell(p.get('door'))} | "
                     f"{_cell(p.get('does'))} | {_cell(p.get('switch'))} | {_cell(p.get('what'))} |")
    lines += ["", f"What the code offers for this kind: {_cell(sorted(code.offers.get(kind, set()))) if kind else '-'}.", ""]
    lines += ["## Reading", ""]
    reading = sheet.get("reading")
    if isinstance(reading, dict):
        for key, value in reading.items():
            if value == GENERATED and key == "streams":
                value = _cell(decl.get("streams")) if decl and decl.get("streams") else "none declared"
                lines.append(f"- streams (generated, from the declaration): {value}")
            else:
                lines.append(f"- {key}: {_cell(value)}")
    else:
        lines.append(f"- {_cell(reading)}")
    lines += ["", "## Fetching originals (generated)", ""]
    if decl is not None:
        lines.append(f"- Declared: {'yes' if decl.get('fetch') else 'no'}.")
    lines.append(f"- Served by the code: {'yes' if kind and 'fetch' in code.offers.get(kind, set()) else 'no'}.")
    lines += ["", "## Writing (generated, from the declaration)", ""]
    if decl and decl.get("actions"):
        lines += ["| Action | Target | Parameters | Preview | Staging | Grouping | Inverse |", "|---|---|---|---|---|---|---|"]
        for a in decl["actions"]:
            params = ", ".join(f"{p['name']} ({p['kind']}{', required' if p.get('required') else ''})"
                               for p in a.get("params") or [])
            lines.append(f"| {a['name']} | {_cell(a.get('target_kind'))} | {params or '-'} | {_cell(a.get('preview'))} | "
                         f"{_cell(a.get('staging'))} | {_cell(a.get('grouping'))} | {_cell(a.get('inverse'))} |")
    elif kind and "write" in code.offers.get(kind, set()):
        lines.append("- Written by the code outside protocol 2.0 (no declared actions).")
    else:
        lines.append("- Read only.")
    lines += ["", "## Access", ""]
    access = sheet.get("access")
    if isinstance(access, dict):
        for key, value in access.items():
            if isinstance(value, dict):
                lines.append(f"- {key}: " + "; ".join(f"{k}: {_cell(v)}" for k, v in value.items()))
            else:
                lines.append(f"- {key}: {_cell(value)}")
    lines += ["", "## Proof (generated, from the conformance report)", ""]
    if report:
        lines += [f"- Suite {report.get('suite')}, connector {report.get('connector', {}).get('name')} "
                  f"{report.get('connector', {}).get('version')}.",
                  f"- Passed: {_cell(sorted(report.get('passed') or []))}.",
                  f"- Not applicable: {_cell(sorted(report.get('not_applicable') or []))}.",
                  f"- Failed: {_cell(sorted(report.get('failed') or []))}.",
                  f"- Report SHA-256: `{report.get('report_sha256')}`."]
    else:
        lines.append("- No conformance report: this kind is not served by a protocol 2.0 connector.")
    lines += ["", "## Brain", "", f"- {settings.get('brain_note') or 'Not read by this tool.'}", ""]
    lines += ["## Setup", ""] + [f"{i}. {_cell(s)}" for i, s in enumerate(sheet.get("setup") or [], 1)]
    lines += ["", "## Gaps", ""]
    for gap in sheet.get("gaps") or []:
        lines.append(f"- {gap.get('issue') or 'no issue'}: {_cell(gap.get('says'))}")
    return "\n".join(lines).rstrip() + "\n"


def render_index(sheets: dict, problems: list) -> str:
    lines = ["# Backend sheets", "", "<!-- Generated by backend_sheets.py render; never edit by hand. -->", "",
             "| Sheet | Name | Kind | Status | Written fields | Open gaps |", "|---|---|---|---|---|---|"]
    for sid, sheet in sorted(sheets.items()):
        lines.append(f"| [{sid}]({sid}.md) | {_cell(sheet.get('name'))} | {_cell(sheet.get('source_kind'))} | "
                     f"{_cell(sheet.get('status'))} | {(sheet.get('approval') or {}).get('state', 'draft')} | "
                     f"{len(sheet.get('gaps') or [])} |")
    lines += ["", f"Check: {len(problems)} problem(s) when this page was written."]
    return "\n".join(lines) + "\n"


def pages(sheets: dict, code: Code, settings: dict, problems: list) -> dict:
    out = {f"{sid}.md": render_sheet(sid, sheet, code, settings) for sid, sheet in sheets.items()}
    out["README.md"] = render_index(sheets, problems)
    return out


# ------------------------------------------------------------------ the command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backend_sheets.py")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "render"):
        p = sub.add_parser(name)
        p.add_argument("--sheets", required=True, type=Path, help="the folder of the BKD-*.yaml sheets")
        p.add_argument("--settings", required=True, type=Path, help="where the code keeps what this tool reads")
        p.add_argument("--repo", required=True, type=Path, help="the checkout of the code")
        if name == "check":
            p.add_argument("--json", action="store_true", help="print the problems as JSON")
        else:
            p.add_argument("--out", required=True, type=Path, help="the folder of the rendered pages")
            p.add_argument("--check", action="store_true", help="write nothing; exit 1 when a page is stale")
    args = parser.parse_args(argv)
    settings = yaml.safe_load(args.settings.read_text(encoding="utf-8")) or {}
    if settings.get("settings") != 1:
        print("the settings file is not format 1", file=sys.stderr)
        return 2
    sheets, problems = read_sheets(args.sheets)
    code = read_code(args.repo, settings)
    problems += check(sheets, code, settings, args.repo)
    if args.command == "check":
        if args.json:
            print(json.dumps([p.as_dict() for p in problems], indent=2))
        else:
            for p in problems:
                print(f"{p.sheet}: {p.code}: {p.message}")
            print(f"{len(sheets)} sheet(s), {len(problems)} problem(s)")
        return 1 if problems else 0
    stale = []
    for name, text in pages(sheets, code, settings, problems).items():
        target = args.out / name
        if args.check:
            if not target.is_file() or target.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            args.out.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    if args.check:
        for name in stale:
            print(f"stale: {name}")
        print(f"{len(stale)} stale page(s)")
        return 1 if stale else 0
    print(f"{len(sheets)} page(s) written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
