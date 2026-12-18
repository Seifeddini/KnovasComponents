"""``RestRecordsConnector``: a read-only connector over an HTTP/JSON API, from its ``connector.json`` (``spec``).

**Reading** (``read``): every stream of the configuration in its order, page after page as its ``paging`` says, one
``record`` per item (``external_id`` ``<record_kind>:<primary key>``; ``fields`` by the configuration's names, each a
string, an integer, a boolean, null or a list of them, decimals as strings, a string at most 32,768 bytes of UTF-8;
``links`` to other items by their ``external_id``). ``version`` is the item's ``cursor_field`` (a value that moves on
every change, such as an update time) when the configuration names one and the item has it, else ``h-`` and a hash of
the record's fields and links, so an unchanged item keeps its version and a changed one gets a new one.

A listing is complete only when every stream reached its last page: then a ``tombstone`` for every item the state saw
that is gone, a ``generation`` and the new ``state`` (``{"seen": {external_id: version}}``). A listing that stopped
early (the page bound, a cursor the API gave twice) yields its records and nothing that reports an absence
(GI-CONN-02). A failed call raises ``RestError`` (a code only). The same answers give the same stream.

**What a package adds**: ``transform(stream, item)``, called on every item before anything is read from it, may
return the item changed, or None to leave it out. Nothing else.

Logs carry codes and counts only: never an id, a value, a URL or the credential (GI-DATA-02, GI-DATA-04, GI-CONN-07).
"""
from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from knovas_connector_kit import PROTOCOL, SUITE_VERSION
from knovas_connector_kit.canonical import digest
from knovas_connector_kit.connector import Connector
from knovas_connector_kit.conformance.stamp import REPORT_FILE, ZERO, Stamp, package_digest
from knovas_connector_kit.conformance.stamp import read as read_report
from knovas_connector_kit.rest.client import Credential, RestClient, RestError, base_url_of
from knovas_connector_kit.rest.spec import Spec, Stream, pluck

log = logging.getLogger("knovas_connector_kit.rest")

SPEC_FILE = "connector.json"
MAX_PAGES = 1000
MAX_LIST = 500
MAX_TEXT_BYTES = 32 * 1024
SETTINGS_KEYS = ("base_url", "max_pages")
STREAMS = ["record", "tombstone", "generation", "state"]
_DIGITS = re.compile(r"(\d+)")


def package_sha256(package_dir: Path) -> str:
    """What a conformance report is made for: the package's Python files (``stamp.package_digest``) and its
    ``connector.json``, which decides what the connector reads."""
    package_dir = Path(package_dir)
    spec = (package_dir / SPEC_FILE).read_bytes().replace(b"\r\n", b"\n")
    return digest([package_digest(package_dir), [SPEC_FILE, hashlib.sha256(spec).hexdigest()]])


def conformance_stamp(package_dir: Path) -> Stamp:
    """What the declaration takes from the package's committed ``conformance-report.json``: only a report intact, of
    this suite, without a failure and made for exactly this package; else nothing and a zero hash."""
    stamp = read_report(Path(package_dir) / REPORT_FILE, package_sha256=package_sha256(package_dir))
    if stamp.problem:
        log.warning("conformance.report_unusable %s: the declaration names no property", stamp.problem)
    return stamp


def _text(value: str) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= MAX_TEXT_BYTES:
        return value
    return raw[:MAX_TEXT_BYTES - 3].decode("utf-8", errors="ignore") + "…"


def scalar(value: Any) -> Any:
    """One value as a record carries it: a string, an integer, a boolean or null (an object is null)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 - 1 else str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return None


def field_value(value: Any) -> Any:
    if isinstance(value, list):
        return [scalar(v) for v in value[:MAX_LIST] if not isinstance(v, (list, dict))]
    return scalar(value)


def _id(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text if 0 < len(text) <= 900 and text.isprintable() else None


def natural(external_id: str) -> tuple:
    return tuple(int(p) if p.isdigit() else p for p in _DIGITS.split(external_id))


class RestRecordsConnector(Connector):
    """``source(key)`` the source Link assigned (``{key, kind, access, settings}``), ``credential(source)`` its
    credential at the site with the host it is bound to (``client.credential_from_environment``)."""

    def __init__(self, spec: Spec, *, source: Callable[[str], Optional[dict]],
                 credential: Callable[[Mapping], Optional[Credential]], package_dir: Optional[Path] = None,
                 session: Any = None, sleep: Optional[Callable[[float], None]] = None):
        self.spec = spec
        self._source, self._credential = source, credential
        self.package_dir = Path(package_dir) if package_dir is not None else None
        self.session, self.sleep = session, sleep
        self.prefix = spec.source_kind

    # ------------------------------------------------------------------ what a package may change

    def transform(self, stream: str, item: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        return item

    # ------------------------------------------------------------------ the declaration

    def declaration(self) -> dict:
        if self.package_dir is not None:
            digest_now, stamp = package_sha256(self.package_dir), conformance_stamp(self.package_dir)
        else:
            digest_now, stamp = ZERO, Stamp()
        return {"protocol": PROTOCOL,
                "connector": {"name": self.spec.name, "version": self.spec.version, "package_sha256": digest_now},
                "source_kind": self.spec.source_kind, "streams": list(STREAMS), "fetch": False, "actions": [],
                "conformance": {"suite": SUITE_VERSION, "passed": list(stamp.passed),
                                "report_sha256": stamp.report_sha256}}

    # ------------------------------------------------------------------ the source

    def settings_of(self, source: Mapping[str, Any]) -> dict:
        raw = source.get("settings") if isinstance(source.get("settings"), Mapping) else {}
        max_pages = raw.get("max_pages", MAX_PAGES)
        if set(raw) - set(SETTINGS_KEYS) or not isinstance(max_pages, int) or isinstance(max_pages, bool) \
                or not 1 <= max_pages <= 100_000:
            raise RestError(f"{self.prefix}.bad_settings")
        return {"base_url": base_url_of(self.spec, raw, self.prefix), "max_pages": max_pages}

    def open(self, source_key: str) -> tuple[RestClient, dict]:
        source = self._source(source_key)
        if not isinstance(source, Mapping) or source.get("kind") != self.spec.source_kind:
            raise RestError(f"{self.prefix}.unknown_source")
        return self.client_for(source), self.settings_of(source)

    def client_for(self, source: Mapping[str, Any]) -> RestClient:
        settings = self.settings_of(source)
        kwargs: dict = {"session": self.session}
        if self.sleep is not None:
            kwargs["sleep"] = self.sleep
        return RestClient(self.spec, settings["base_url"], self._credential(source), prefix=self.prefix, **kwargs)

    def check(self, source: Mapping[str, Any]) -> str:
        """``source.ok`` when the first page of the first stream answers (the call a read starts with), else the code
        of what failed."""
        if source.get("kind") != self.spec.source_kind:
            return "source.kind_unknown"
        stream = self.spec.streams[0]
        try:
            client = self.client_for(source)
            self._items(client.get(stream.path, self._params(stream, None, 0, stream.paging.first_page)), stream)
        except RestError as err:
            return err.code
        return "source.ok"

    # ------------------------------------------------------------------ reading

    def _items(self, page: Any, stream: Stream) -> list:
        found = pluck(page, stream.items)
        if not isinstance(found, list):
            raise RestError(f"{self.prefix}.bad_answer")
        return found

    @staticmethod
    def _params(stream: Stream, cursor: Optional[str], offset: int, number: int) -> dict:
        paging, params = stream.paging, dict(stream.query)
        if paging.size_param:
            params[paging.size_param] = paging.page_size
        if paging.kind == "cursor" and cursor is not None:
            params[paging.cursor_param] = cursor
        elif paging.kind == "offset":
            params[paging.offset_param] = offset
        elif paging.kind == "page":
            params[paging.page_param] = number
        return params

    def _list(self, client: RestClient, stream: Stream, max_pages: int) -> tuple[list, bool]:
        paging, items = stream.paging, []
        cursor, cursors, offset, number = None, set(), 0, paging.first_page
        for _page in range(max_pages):
            page = client.get(stream.path, self._params(stream, cursor, offset, number))
            got = self._items(page, stream)
            items.extend(got)
            if paging.kind == "none":
                return items, True
            if paging.kind == "cursor":
                nxt = pluck(page, paging.next)
                if nxt is None or nxt == "":
                    return items, True
                cursor = str(nxt)
                if cursor in cursors:
                    return items, False                    # the API gave this cursor before: a loop, not an end
                cursors.add(cursor)
            else:
                if len(got) < paging.page_size:
                    return items, True
                offset, number = offset + len(got), number + 1
        return items, False                                # the page bound: more may follow

    def record(self, source: str, stream: Stream, item: Mapping[str, Any]) -> Optional[dict]:
        key = _id(pluck(item, stream.primary_key))
        if key is None:
            return None
        fields = {name: field_value(pluck(item, path)) for name, path in stream.fields.items()}
        links: list = []
        for link in stream.links:
            found = pluck(item, link.path)
            for value in (found if isinstance(found, list) else [found]):
                other = _id(value)
                entry = {"relation": link.relation, "external_id": f"{link.record_kind}:{other}"}
                if other is not None and entry not in links and len(links) < MAX_LIST:
                    links.append(entry)
        version = _id(pluck(item, stream.cursor_field)) if stream.cursor_field else None
        if version is None or len(version) > 200:
            version = "h-" + digest([fields, links])[:32]
        payload: dict = {"record_kind": stream.record_kind, "fields": fields}
        if links:
            payload["links"] = links
        return {"type": "record", "source": source, "external_id": f"{stream.record_kind}:{key}", "version": version,
                "payload": payload}

    def read(self, source: str, state: Optional[dict]) -> list[dict]:
        client, settings = self.open(source)
        seen = dict((state or {}).get("seen") or {})
        out: list = []
        complete = True
        for stream in self.spec.streams:
            items, done = self._list(client, stream, settings["max_pages"])
            complete = complete and done
            records: dict = {}
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                item = self.transform(stream.name, item)
                found = self.record(source, stream, item) if isinstance(item, Mapping) else None
                if found is not None and found["external_id"] not in records:
                    records[found["external_id"]] = found
            out.extend(records[k] for k in sorted(records, key=natural))
        log.info("rest.read", extra={"records": len(out), "complete": complete})
        if not complete:
            return out
        now = {m["external_id"]: m["version"] for m in out}
        for gone in sorted(set(seen) - set(now), key=natural):
            out.append({"type": "tombstone", "source": source, "external_id": gone})
        out.append({"type": "generation", "source": source,
                    "payload": {"id": "g-" + digest(sorted(now.items()))[:16], "complete": True,
                                "counts": {"record": len(now)}}})
        out.append({"type": "state", "source": source, "state": {"seen": now}})
        return out
