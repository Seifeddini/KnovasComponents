"""``connector.json``: what a connector over an HTTP/JSON API reads, checked when it is loaded.

    {"config_version": 1, "name": "<connector name>", "source_kind": "<kind>", "version": "0.1.0",
     "base_url": "https://<host>[/<prefix>]",
     "auth": {"kind": "bearer" | "basic" | "header", "header": "<name, for kind header>"},
     "streams": [{
        "name": "<stream>", "record_kind": "<kind of record>", "method": "GET", "path": "/<list operation>",
        "query": {"<param>": "<fixed value>"},
        "items": "<path to the list in the answer, empty when the answer is the list>",
        "primary_key": "<path to the item's id>",
        "cursor_field": "<path to a value that moves on every change of the item, or null>",
        "paging": {"kind": "cursor", "cursor_param": "after", "next": "<path to the next cursor>",
                   "size_param": "limit", "page_size": 100}
                | {"kind": "offset", "offset_param": "offset", "size_param": "limit", "page_size": 100}
                | {"kind": "page", "page_param": "page", "size_param": "per_page", "page_size": 100, "first_page": 1}
                | {"kind": "none"},
        "fields": {"<field name>": "<path in the item>"},
        "links": [{"relation": "<name>", "path": "<path to the other item's id>", "record_kind": "<its kind>"}]
     }]}

A **path** is dotted (``properties.name``); ``[]`` after a part takes every element of a list there
(``associations.companies.results[].id``). An item's ``external_id`` is ``<record_kind>:<primary key>``, so the ids of
two streams never collide and a mapping selects one kind with the ``records`` extractor's ``record_kind`` option.

The fixed ``query`` holds no credential: the credential goes in a header only (``auth``), never in a URL.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

TOKEN = re.compile(r"^[a-z][a-z0-9_.-]{0,62}$")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
PATH_PART = re.compile(r"^[A-Za-z_$@][A-Za-z0-9_$@-]{0,127}(\[\])?$")
PARAM = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\[\]-]{0,127}$")
HEADER = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
BASE_URL = re.compile(r"^https://[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
                      r"(?:/[A-Za-z0-9._~-]+)*$")
OPERATION_PATH = re.compile(r"^(?:/[A-Za-z0-9._~-]+)+/?$")
AUTH_KINDS = ("bearer", "basic", "header")
PAGING_KINDS = ("cursor", "offset", "page", "none")
#: Header names a configuration may not take for the credential: they carry something else.
RESERVED_HEADERS = frozenset({"host", "content-type", "content-length", "accept", "cookie", "x-component"})
MAX_PAGE_SIZE = 1000
CONFIG_VERSION = 1


class SpecError(ValueError):
    """The configuration is not of its form; the text names the key, never a value."""


@dataclass(frozen=True)
class Paging:
    kind: str
    cursor_param: Optional[str] = None
    next: Optional[str] = None
    offset_param: Optional[str] = None
    page_param: Optional[str] = None
    size_param: Optional[str] = None
    page_size: int = 100
    first_page: int = 1


@dataclass(frozen=True)
class Link:
    relation: str
    path: str
    record_kind: str


@dataclass(frozen=True)
class Stream:
    name: str
    record_kind: str
    method: str
    path: str
    query: dict
    items: str
    primary_key: str
    cursor_field: Optional[str]
    paging: Paging
    fields: dict
    links: tuple = ()


@dataclass(frozen=True)
class Spec:
    name: str
    source_kind: str
    version: str
    base_url: str
    auth_kind: str
    auth_header: Optional[str]
    streams: tuple = field(default_factory=tuple)


def _path(value: Any, where: str, *, empty: bool = False) -> str:
    if value == "" and empty:
        return ""
    if not isinstance(value, str) or not value or not all(PATH_PART.match(p) for p in value.split(".")):
        raise SpecError(f"{where}: a dotted path")
    return value


def _paging(raw: Any, where: str) -> Paging:
    if not isinstance(raw, Mapping) or raw.get("kind") not in PAGING_KINDS:
        raise SpecError(f"{where}.kind: one of {', '.join(PAGING_KINDS)}")
    kind = raw["kind"]
    allowed = {"none": {"kind"}, "cursor": {"kind", "cursor_param", "next", "size_param", "page_size"},
               "offset": {"kind", "offset_param", "size_param", "page_size"},
               "page": {"kind", "page_param", "size_param", "page_size", "first_page"}}[kind]
    if set(raw) - allowed:
        raise SpecError(f"{where}: unknown keys for paging {kind}")
    size = raw.get("page_size", 100)
    if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= MAX_PAGE_SIZE:
        raise SpecError(f"{where}.page_size: 1 to {MAX_PAGE_SIZE}")
    params = {k: raw.get(k) for k in ("cursor_param", "offset_param", "page_param", "size_param") if raw.get(k)}
    for k, v in params.items():
        if not isinstance(v, str) or not PARAM.match(v):
            raise SpecError(f"{where}.{k}: a query parameter name")
    needs = {"cursor": ("cursor_param", "next"), "offset": ("offset_param", "size_param"),
             "page": ("page_param", "size_param"), "none": ()}[kind]
    for k in needs:
        if not raw.get(k):
            raise SpecError(f"{where}.{k}: required for paging {kind}")
    first = raw.get("first_page", 1)
    if not isinstance(first, int) or isinstance(first, bool) or first not in (0, 1):
        raise SpecError(f"{where}.first_page: 0 or 1")
    return Paging(kind, raw.get("cursor_param"), _path(raw["next"], f"{where}.next") if kind == "cursor" else None,
                  raw.get("offset_param"), raw.get("page_param"), raw.get("size_param"), size, first)


def _stream(raw: Any, i: int) -> Stream:
    where = f"streams[{i}]"
    if not isinstance(raw, Mapping):
        raise SpecError(f"{where}: an object")
    known = {"name", "record_kind", "method", "path", "query", "items", "primary_key", "cursor_field", "paging",
             "fields", "links"}
    if set(raw) - known:
        raise SpecError(f"{where}: unknown keys {sorted(set(raw) - known)}")
    name, kind = raw.get("name"), raw.get("record_kind")
    if not isinstance(name, str) or not NAME.match(name):
        raise SpecError(f"{where}.name: lower case letters, digits, _")
    if not isinstance(kind, str) or not TOKEN.match(kind):
        raise SpecError(f"{where}.record_kind: lower case letters, digits, _ . -")
    if raw.get("method", "GET") != "GET":
        raise SpecError(f"{where}.method: GET (a listing is read only)")
    path = raw.get("path")
    if not isinstance(path, str) or not OPERATION_PATH.match(path):
        raise SpecError(f"{where}.path: /segments, no template, no query")
    query = raw.get("query") or {}
    if not isinstance(query, Mapping) or not all(isinstance(k, str) and PARAM.match(k) for k in query) or \
            not all(isinstance(v, (str, int, bool)) for v in query.values()):
        raise SpecError(f"{where}.query: parameter names and fixed scalar values")
    fields = raw.get("fields")
    if not isinstance(fields, Mapping) or not fields or len(fields) > 500:
        raise SpecError(f"{where}.fields: 1 to 500 fields by name")
    for k, v in fields.items():
        if not isinstance(k, str) or not PARAM.match(k):
            raise SpecError(f"{where}.fields: a field name")
        _path(v, f"{where}.fields.{k}")
    links = []
    for j, link in enumerate(raw.get("links") or []):
        if not isinstance(link, Mapping) or set(link) != {"relation", "path", "record_kind"} \
                or not isinstance(link["relation"], str) or not 0 < len(link["relation"]) <= 200 \
                or not isinstance(link["record_kind"], str) or not TOKEN.match(link["record_kind"]):
            raise SpecError(f"{where}.links[{j}]: relation, path, record_kind")
        links.append(Link(link["relation"], _path(link["path"], f"{where}.links[{j}].path"), link["record_kind"]))
    cursor_field = raw.get("cursor_field")
    paging = _paging(raw.get("paging") or {"kind": "none"}, f"{where}.paging")
    params = {p for p in (paging.cursor_param, paging.offset_param, paging.page_param, paging.size_param) if p}
    if params & set(query):
        raise SpecError(f"{where}.query: names a paging parameter")
    return Stream(name, kind, "GET", path, dict(query), _path(raw.get("items", ""), f"{where}.items", empty=True),
                  _path(raw.get("primary_key"), f"{where}.primary_key"),
                  None if cursor_field is None else _path(cursor_field, f"{where}.cursor_field"), paging,
                  dict(fields), tuple(links))


def load(raw: Any) -> Spec:
    """The configuration, checked; ``SpecError`` naming the first key that is not of its form."""
    if not isinstance(raw, Mapping):
        raise SpecError("the configuration is a JSON object")
    known = {"config_version", "name", "source_kind", "version", "base_url", "auth", "streams", "draft_notes"}
    if set(raw) - known:
        raise SpecError(f"unknown keys {sorted(set(raw) - known)}")
    if raw.get("config_version") != CONFIG_VERSION:
        raise SpecError(f"config_version: {CONFIG_VERSION}")
    for key, rule in (("name", TOKEN), ("source_kind", TOKEN), ("version", VERSION), ("base_url", BASE_URL)):
        if not isinstance(raw.get(key), str) or not rule.match(raw[key]):
            raise SpecError(f"{key}: not of its form")
    auth = raw.get("auth")
    if not isinstance(auth, Mapping) or auth.get("kind") not in AUTH_KINDS:
        raise SpecError(f"auth.kind: one of {', '.join(AUTH_KINDS)}")
    header = auth.get("header")
    if auth["kind"] == "header":
        if not isinstance(header, str) or not HEADER.match(header) or header.lower() in RESERVED_HEADERS:
            raise SpecError("auth.header: the header that carries the key")
    elif header is not None:
        raise SpecError("auth.header: only for kind header")
    streams = raw.get("streams")
    if not isinstance(streams, list) or not streams or len(streams) > 50:
        raise SpecError("streams: 1 to 50 streams")
    parsed = tuple(_stream(s, i) for i, s in enumerate(streams))
    if len({s.name for s in parsed}) != len(parsed) or len({s.record_kind for s in parsed}) != len(parsed):
        raise SpecError("streams: each name and record_kind once")
    return Spec(raw["name"], raw["source_kind"], raw["version"], raw["base_url"], auth["kind"], header, parsed)


def load_file(path: Path) -> Spec:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SpecError("connector.json cannot be read as JSON") from None
    return load(raw)


# ------------------------------------------------------------------ paths

def pluck(obj: Any, path: str) -> Any:
    """The value at a dotted path; with ``[]`` a list of the values found below every element (None where absent)."""
    if path == "":
        return obj
    current: list = [obj]
    flat = False
    for part in path.split("."):
        many = part.endswith("[]")
        key = part[:-2] if many else part
        nxt: list = []
        for value in current:
            got = value.get(key) if isinstance(value, Mapping) else None
            if many:
                flat = True
                nxt.extend(got if isinstance(got, list) else [])
            else:
                nxt.append(got)
        current = nxt
    return current if flat else current[0]
