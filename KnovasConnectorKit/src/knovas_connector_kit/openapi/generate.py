"""The generator: an OpenAPI 3 description and a short configuration in, a connector package out.

The short configuration (JSON or YAML)::

    name: <connector name, lower case, digits, ->         # the package is knovas_connector_<name with _>
    source_kind: <kind>                                    # optional: the name with _
    version: 0.1.0                                         # optional
    base_url: https://<host>                               # optional: the description's first server
    auth: {kind: bearer | basic | header, header: <name>}  # optional: the operation's security scheme
    streams:
      - operation: <operationId of a GET that lists items>
        record_kind: <kind of record>
        primary_key: <path to the item's id>
        cursor_field: <path to a value that moves on every change>   # optional
        query: {<param>: <fixed value>}                               # optional
        fields: {<field name>: <path>}                                # optional: the item schema's scalars
        links: [{relation, path, record_kind}]                        # optional
        items: <path to the list in the answer>                       # optional: the one array of the answer
        paging: {...}                                                 # optional: from the query parameters
        page_size: <n>                                                # optional: the guessed paging's page size

Every guess is a draft note: ``connector.json`` keeps them under ``draft_notes`` and the package's README lists them
as the checks a person makes before the first recording. The generator writes the same files for the same input.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from string import Template
from typing import Any, Mapping, Optional

from knovas_connector_kit.rest import spec as rest_spec

NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
CURSOR_PARAMS = ("after", "cursor", "starting_after", "page_token", "pageToken", "next_token", "nextToken",
                 "continuation", "nextPageToken", "next")
NEXT_NAMES = ("next_cursor", "nextCursor", "nextPageToken", "next_page_token", "cursor", "after")
SIZE_PARAMS = ("limit", "per_page", "page_size", "pageSize", "size", "count", "maxResults", "max_results")
OFFSET_PARAMS = ("offset", "skip", "start", "startAt")
PAGE_PARAMS = ("page", "page_number", "pageNumber")
SCALARS = ("string", "integer", "number", "boolean")
MAX_DEPTH = 12


class GenerateError(ValueError):
    pass


def load_any(path: Path) -> Any:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        raise GenerateError(f"{Path(path).name}: cannot be read") from None
    if Path(path).suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise GenerateError("a YAML file needs PyYAML (pip install PyYAML), or give it as JSON") from None
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError:
            raise GenerateError(f"{Path(path).name}: not YAML") from None
    try:
        return json.loads(text)
    except ValueError:
        raise GenerateError(f"{Path(path).name}: not JSON") from None


# ------------------------------------------------------------------ reading the description

class Description:
    def __init__(self, raw: Any):
        if not isinstance(raw, Mapping) or not str(raw.get("openapi", "")).startswith("3."):
            raise GenerateError("the description is not OpenAPI 3 (its openapi field)")
        self.raw = raw

    def ref(self, node: Any, depth: int = 0) -> Any:
        while isinstance(node, Mapping) and "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/") or depth > MAX_DEPTH:
                raise GenerateError("only local $ref (#/...) are read")
            found: Any = self.raw
            for part in ref[2:].split("/"):
                found = found.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(found, Mapping) else None
            if found is None:
                raise GenerateError(f"$ref {ref} names nothing")
            node, depth = found, depth + 1
        return node

    def schema(self, node: Any, depth: int = 0) -> dict:
        """A schema with its $ref resolved and the properties of its allOf joined."""
        node = self.ref(node)
        if not isinstance(node, Mapping):
            return {}
        if "allOf" in node and depth < MAX_DEPTH:
            joined: dict = {"type": "object", "properties": {}}
            for part in node["allOf"]:
                part = self.schema(part, depth + 1)
                joined["properties"].update(part.get("properties") or {})
            return joined
        return dict(node)

    def operation(self, operation_id: str) -> tuple[str, str, dict, list]:
        for path, item in (self.raw.get("paths") or {}).items():
            item = self.ref(item)
            for method in ("get", "put", "post", "delete", "patch", "head", "options"):
                op = item.get(method)
                if isinstance(op, Mapping) and op.get("operationId") == operation_id:
                    params = [self.ref(p) for p in list(item.get("parameters") or []) + list(op.get("parameters") or [])]
                    return method.upper(), path, dict(op), params
        raise GenerateError(f"operation {operation_id}: not in the description")

    def response_schema(self, op: Mapping) -> dict:
        responses = op.get("responses") or {}
        for code in ("200", "2XX", "default"):
            if code in responses:
                content = (self.ref(responses[code]).get("content") or {})
                for media, body in content.items():
                    if media.split(";")[0].strip() in ("application/json", "*/*") or media.endswith("+json"):
                        return self.schema(body.get("schema"))
        raise GenerateError(f"operation {op.get('operationId')}: no JSON answer for 200")

    def security(self, op: Mapping) -> Optional[tuple[str, dict]]:
        wanted = op.get("security", self.raw.get("security")) or []
        schemes = ((self.raw.get("components") or {}).get("securitySchemes")) or {}
        for requirement in wanted:
            for name in requirement or {}:
                if name in schemes:
                    return name, self.ref(schemes[name])
        return None


def _find_paths(desc: Description, schema: Mapping, names: tuple, prefix: str = "", depth: int = 0) -> list[str]:
    """Paths in an answer whose last part is one of ``names``, shallow first."""
    out: list = []
    props = (desc.schema(schema).get("properties") or {}) if depth < 4 else {}
    for key, sub in props.items():
        path = f"{prefix}{key}"
        if key in names:
            out.append(path)
        out.extend(_find_paths(desc, desc.schema(sub), names, path + ".", depth + 1))
    return sorted(out, key=lambda p: (p.count("."), names.index(p.rsplit(".", 1)[-1]) if p.rsplit(".", 1)[-1]
                                      in names else 99))


def _has_path(desc: Description, schema: Mapping, path: str) -> bool:
    node = desc.schema(schema)
    for part in path.split("."):
        key = part[:-2] if part.endswith("[]") else part
        props = node.get("properties") or {}
        if key not in props:
            return False
        node = desc.schema(props[key])
        if part.endswith("[]"):
            node = desc.schema(node.get("items"))
    return True


def _derive_fields(desc: Description, item: Mapping, notes: list, where: str) -> dict:
    fields: dict = {}
    for key, sub in sorted((item.get("properties") or {}).items()):
        sub = desc.schema(sub)
        kind = sub.get("type")
        if kind in SCALARS or (kind is None and "enum" in sub):
            fields[key] = key
        elif kind == "array" and desc.schema(sub.get("items")).get("type") in SCALARS:
            fields[key] = key
        elif kind == "object" and sub.get("properties"):
            for inner, inner_schema in sorted(sub["properties"].items()):
                if desc.schema(inner_schema).get("type") in SCALARS:
                    fields[f"{key}_{inner}"] = f"{key}.{inner}"
        elif kind == "object":
            notes.append(f"{where}: {key} is an object without named properties; name the ones to read in fields")
    if not fields:
        raise GenerateError(f"{where}: no scalar field in the item schema; name the fields in the configuration")
    notes.append(f"{where}: fields taken from the item schema ({len(fields)}); keep only what a mapping reads")
    return fields


def _paging(desc: Description, query: dict, answer: Mapping, notes: list, where: str) -> dict:
    size = next((p for p in SIZE_PARAMS if p in query), None)
    page_size = 100
    if size:
        maximum = desc.schema(query[size].get("schema")).get("maximum")
        if isinstance(maximum, int) and 1 <= maximum < 100:
            page_size = maximum
    cursor = next((p for p in CURSOR_PARAMS if p in query), None)
    if cursor:
        found = _find_paths(desc, answer, (cursor,) + NEXT_NAMES)
        if not found:
            raise GenerateError(f"{where}: a cursor parameter {cursor}, but no next cursor in the answer; name "
                                "paging in the configuration")
        notes.append(f"{where}: paging guessed as cursor ({cursor} from {found[0]}); check that the last page has "
                     f"no {found[0]}")
        out = {"kind": "cursor", "cursor_param": cursor, "next": found[0]}
    elif next((p for p in OFFSET_PARAMS if p in query), None) and size:
        offset = next(p for p in OFFSET_PARAMS if p in query)
        notes.append(f"{where}: paging guessed as offset ({offset}, {size}); check how the API ends a listing")
        out = {"kind": "offset", "offset_param": offset}
    elif next((p for p in PAGE_PARAMS if p in query), None) and size:
        page = next(p for p in PAGE_PARAMS if p in query)
        notes.append(f"{where}: paging guessed as page numbers ({page}, {size}, first page 1); check the first page")
        out = {"kind": "page", "page_param": page, "first_page": 1}
    else:
        notes.append(f"{where}: no paging parameter found; the operation is read in one call")
        return {"kind": "none"}
    if size:
        out.update(size_param=size, page_size=page_size)
    elif out["kind"] == "cursor":
        notes.append(f"{where}: no page size parameter; the API's own page size is used")
    return out


def _auth(desc: Description, op: Mapping, given: Any, notes: list) -> dict:
    if given is not None:
        return dict(given)
    found = desc.security(op)
    if found is None:
        raise GenerateError("no security scheme in the description; give auth in the configuration")
    name, scheme = found
    kind, where = scheme.get("type"), scheme.get("in")
    if kind == "http" and str(scheme.get("scheme", "")).lower() == "bearer":
        return {"kind": "bearer"}
    if kind == "http" and str(scheme.get("scheme", "")).lower() == "basic":
        return {"kind": "basic"}
    if kind == "apiKey" and where == "header":
        return {"kind": "header", "header": scheme.get("name")}
    if kind in ("oauth2", "openIdConnect"):
        notes.append(f"auth: scheme {name} is {kind}; the connector sends a token as bearer and refreshes nothing")
        return {"kind": "bearer"}
    raise GenerateError(f"auth: scheme {name} ({kind}, in {where}) is not supported; a key in the URL never is")


def build_config(desc_raw: Any, short: Any) -> dict:
    """``connector.json`` from the description and the short configuration."""
    if not isinstance(short, Mapping) or not isinstance(short.get("name"), str) or not NAME.match(short["name"]):
        raise GenerateError("name: lower case letters, digits and -, starting with a letter")
    desc = Description(desc_raw)
    notes: list = []
    name = short["name"]
    streams_in = short.get("streams")
    if not isinstance(streams_in, list) or not streams_in:
        raise GenerateError("streams: at least one")
    streams, auth = [], None
    for i, s in enumerate(streams_in):
        if not isinstance(s, Mapping) or not s.get("operation") or not s.get("record_kind") or not s.get("primary_key"):
            raise GenerateError(f"streams[{i}]: operation, record_kind and primary_key")
        method, path, op, params = desc.operation(str(s["operation"]))
        where = f"streams[{i}] ({s['operation']})"
        if method != "GET":
            raise GenerateError(f"{where}: {method}; a listing is read with GET")
        if "{" in path:
            raise GenerateError(f"{where}: a path with parameters is not read yet")
        query = {p["name"]: p for p in params if isinstance(p, Mapping) and p.get("in") == "query"}
        for p in params:
            if isinstance(p, Mapping) and p.get("in") == "query" and p.get("required") \
                    and p["name"] not in (s.get("query") or {}):
                notes.append(f"{where}: the query parameter {p['name']} is required; check it is in query or paging")
        for k in s.get("query") or {}:
            if k not in query:
                notes.append(f"{where}: query names {k}, which the description does not list")
        answer = desc.response_schema(op)
        if s.get("items") is not None:
            items = s["items"]
        elif answer.get("type") == "array":
            items = ""
        else:
            arrays = [k for k, v in (answer.get("properties") or {}).items() if desc.schema(v).get("type") == "array"]
            if len(arrays) != 1:
                raise GenerateError(f"{where}: the answer has {len(arrays)} lists; name items in the configuration")
            items = arrays[0]
        item = desc.schema(desc.schema(answer if items == "" else (answer.get("properties") or {}).get(items))
                           .get("items"))
        for key in ("primary_key", "cursor_field"):
            if s.get(key) and not _has_path(desc, item, s[key]):
                notes.append(f"{where}: {key} {s[key]} is not in the item schema; check it in a recording")
        fields = dict(s["fields"]) if s.get("fields") else _derive_fields(desc, item, notes, where)
        paging = dict(s["paging"]) if s.get("paging") else _paging(desc, query, answer, notes, where)
        if s.get("page_size") is not None:
            if not paging.get("size_param"):
                raise GenerateError(f"{where}: page_size, but the paging has no page size parameter")
            paging["page_size"] = s["page_size"]
        if not s.get("cursor_field"):
            notes.append(f"{where}: no cursor_field; a record's version is a hash of what it carries")
        stream = {"name": re.sub(r"[^a-z0-9_]", "_", str(s.get("name") or s["record_kind"]).lower()),
                  "record_kind": s["record_kind"], "method": "GET", "path": path.rstrip("/") or path,
                  "query": dict(s.get("query") or {}), "items": items, "primary_key": s["primary_key"],
                  "cursor_field": s.get("cursor_field"), "paging": paging, "fields": fields,
                  "links": [dict(x) for x in s.get("links") or []]}
        streams.append(stream)
        stream_auth = _auth(desc, op, short.get("auth"), notes)
        if auth is not None and stream_auth != auth:
            raise GenerateError("the operations need different authentication; one connector has one")
        auth = stream_auth
    servers = desc.raw.get("servers") or []
    base_url = short.get("base_url") or (servers[0].get("url") if servers and isinstance(servers[0], Mapping) else None)
    if not isinstance(base_url, str) or "{" in base_url:
        raise GenerateError("base_url: the description names no plain server; give base_url in the configuration")
    config = {"config_version": rest_spec.CONFIG_VERSION, "name": name,
              "source_kind": short.get("source_kind") or name.replace("-", "_"),
              "version": short.get("version") or "0.1.0", "base_url": base_url.rstrip("/"), "auth": auth,
              "streams": streams, "draft_notes": sorted(set(notes), key=notes.index)}
    try:
        rest_spec.load(config)
    except rest_spec.SpecError as err:
        raise GenerateError(f"connector.json would not load: {err}") from None
    return config


# ------------------------------------------------------------------ the package

def _template(name: str) -> Template:
    return Template((Path(__file__).resolve().parent / "templates" / name).read_text(encoding="utf-8"))


TEMPLATES = {
    "README.md": "README.md.tmpl",
    "pyproject.toml": "pyproject.toml.tmpl",
    "requirements.txt": "requirements.txt.tmpl",
    "Dockerfile": "Dockerfile.tmpl",
    "Dockerfile.dockerignore": "Dockerfile.dockerignore.tmpl",
    "deploy/docker-compose.$name.yml": "docker-compose.yml.tmpl",
    "src/$package/__init__.py": "init.py.tmpl",
    "src/$package/__main__.py": "main.py.tmpl",
    "src/$package/connector.py": "connector.py.tmpl",
    "tests/conftest.py": "conftest.py.tmpl",
    "tests/harness.py": "harness.py.tmpl",
    "tests/test_replay.py": "test_replay.py.tmpl",
    "tests/test_conformance.py": "test_conformance.py.tmpl",
}


def files(config: dict, context_path: str) -> dict[str, str]:
    """Every file of the package by its path, from ``connector.json``."""
    name = config["name"]
    package = "knovas_connector_" + name.replace("-", "_")
    notes = config.get("draft_notes") or []
    streams = "\n".join(f"| `{s['name']}` | `{s['record_kind']}` | `GET {s['path']}` | `{s['primary_key']}` | "
                        f"{('`' + s['cursor_field'] + '`') if s.get('cursor_field') else 'hash'} | "
                        f"{s['paging']['kind']} | {len(s['fields'])} |" for s in config["streams"])
    values = {"name": name, "package": package, "source_kind": config["source_kind"], "version": config["version"],
              "context": context_path.rstrip("/"), "env": re.sub(r"[^A-Z0-9]", "_", name.upper()),
              "host": config["base_url"].split("://", 1)[1].split("/", 1)[0], "auth": config["auth"]["kind"],
              "notes": "\n".join(f"- [ ] {n}" for n in notes) or "- (none)", "streams": streams,
              "kind_line": "SYNC_CREDENTIAL_" + re.sub(r"[^A-Z0-9]", "_", config["source_kind"].upper())}
    out = {Template(path).substitute(values): _template(tmpl).substitute(values) for path, tmpl in TEMPLATES.items()}
    out[f"src/{package}/connector.json"] = json.dumps(config, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return out


def generate(spec_path: Path, config_path: Path, out: Path, *, context_path: Optional[str] = None,
             force: bool = False) -> list[str]:
    """Write the package; the draft notes. A folder that is not empty is written only with ``force``, and then only
    the generator's own files: recordings, the expected stream and the conformance report stay."""
    config = build_config(load_any(spec_path), load_any(config_path))
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not force:
        raise GenerateError(f"{out}: not empty (--force writes the generator's files again, nothing else)")
    if context_path is None:
        context_path = _context_path(out)
    for rel, text in files(config, context_path).items():
        target = out / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    (out / "tests" / "recordings").mkdir(parents=True, exist_ok=True)
    return list(config["draft_notes"])


def _context_path(out: Path) -> str:
    """The package's path below the folder that holds KnovasConnectorKit (the image build's context)."""
    here = out.resolve()
    for parent in [here] + list(here.parents):
        if (parent / "KnovasConnectorKit" / "pyproject.toml").is_file():
            return here.relative_to(parent).as_posix()
    return "<path of the package below the build context>"
