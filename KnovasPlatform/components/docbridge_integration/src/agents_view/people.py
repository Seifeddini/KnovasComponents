"""Which Brain Person a Platform account is (SS-1243 S4; DEC-0094 WS6: "a Platform account matches its Person by
e-mail"), and which projects that person started.

A ``Person`` node holds ``email`` (trimmed, lower-cased; written by the mapping platform-people) and ``key``
(``PERS-…``). The lookup reads the Person nodes and their facts as the signed-in person (the client attaches the person's
principal token; with nobody signed in it refuses), keeps the e-mail -> key map for five minutes *per reader* (what one
person may see never answers another's lookup) and answers only a unique match: two Persons with one address, or one
key on two Persons, or none, is no person, and the page says so. Rejected facts count for nothing. A Brain that cannot
be read is not asked again for 30 seconds: the last map is used meanwhile, or the lookup fails at once.

The Brain admits a company's reads at a rate, and a facts batch counts as one read per node it names. A read the
Brain refuses for that (429) is no failure here: ``_patient`` asks again a second later, and ``_facts`` names fewer
nodes per batch (``PACED_BATCH``, and keeps to that for ``PACED_SECONDS``), for ``RATE_PATIENCE_SECONDS`` at most.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

CACHE_SECONDS = 300.0
FAILURE_BACKOFF_SECONDS = 30.0
MAX_READERS = 256
PERSON_TYPE = "Person"
PROJECT_TYPE = "Project"
BATCH = 500                    # what one facts batch may name
PACED_BATCH = 20               # after a refusal for rate: what the standard plan refills in a second
SMALLEST_BATCH = 10
PACED_SECONDS = 600.0          # how long batches stay small after a refusal
RATE_REFUSED = 429
RATE_WAIT_SECONDS = 1.0        # the Brain's own Retry-After is a whole number of seconds, at least 1
RATE_PATIENCE_SECONDS = 6.0    # per read; after that the read fails as before
_clock = time.monotonic
_sleep = time.sleep
_paced_until = 0.0             # one Platform serves one company, so one memory is enough


def _open_facts(facts: Any, names: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    out: Dict[str, str] = {}
    rows = [f for f in facts or [] if isinstance(f, dict) and not f.get("valid_to")
            and f.get("curation_status") != "rejected"]
    rows.sort(key=lambda f: str(f.get("valid_from") or f.get("created_at") or ""), reverse=True)
    for f in rows:
        # A fact written by attribute id alone (the chat's own Project facts) comes back without a label: name it
        # by its attribute (local fix, 12 Dec 2026: the demo tenant listed no projects).
        label = str(f.get("label") or (names or {}).get(str(f.get("attribute_id") or "")) or "")
        if label and label not in out and f.get("value") is not None:
            out[label] = str(f.get("value"))
    return out


def _id(node: Dict[str, Any]) -> str:
    return str(node.get("id") or node.get("node_id") or "")


def _patient(read: Callable[[], Any]) -> Any:
    """``read()``; refused for rate (an error whose ``status`` is 429), it is asked again a second later while the
    patience lasts. Every other error, and the last refusal, is raised as it came."""
    give_up = _clock() + RATE_PATIENCE_SECONDS
    while True:
        try:
            return read()
        except Exception as exc:  # noqa: BLE001 - told apart by its status, raised again unless it is the rate
            if getattr(exc, "status", None) != RATE_REFUSED or _clock() + RATE_WAIT_SECONDS > give_up:
                raise
        _sleep(RATE_WAIT_SECONDS)


def _type_id(client: Any, name: str) -> Optional[str]:
    for t in _patient(client.graph_node_types) or []:
        if isinstance(t, dict) and str(t.get("name") or "") == name:
            return str(t.get("id") or t.get("node_type_id") or "") or None
    return None


def _nodes_of(client: Any, type_id: str) -> List[Dict[str, Any]]:
    """Every node of one type the principal in force may see (one read, whatever their number)."""
    return [n for n in _patient(lambda: client.graph_nodes(node_type_id=type_id)) or []
            if isinstance(n, dict) and _id(n)]


def _attribute_names(client: Any, type_id: Optional[str]) -> Dict[str, str]:
    if not type_id:
        return {}
    try:
        return {str(a.get("id") or a.get("attribute_id") or ""): str(a["name"])
                for a in client.graph_schema(type_id) or [] if isinstance(a, dict) and a.get("name")}
    except Exception:  # noqa: BLE001 - without names only labelled facts count, as before
        return {}


def _facts(client: Any, ids: List[str], type_id: Optional[str] = None) -> Dict[str, Dict[str, str]]:
    """The open facts of ``ids``, by node. A batch the Brain refuses for rate is asked again with fewer nodes, then
    a second later, for ``RATE_PATIENCE_SECONDS`` at most per batch; any other refusal raises LookupError at once."""
    global _paced_until
    out: Dict[str, Dict[str, str]] = {}
    names = _attribute_names(client, type_id)
    size = PACED_BATCH if _clock() < _paced_until else BATCH
    give_up = _clock() + RATE_PATIENCE_SECONDS
    start = 0
    while start < len(ids):
        chunk = ids[start:start + size]
        status, payload = client.graph_facts_batch(chunk)
        if status == RATE_REFUSED:
            _paced_until = _clock() + PACED_SECONDS
            if len(chunk) > PACED_BATCH:           # first ask for less: a smaller batch often passes at once
                size = PACED_BATCH
                continue
            if _clock() + RATE_WAIT_SECONDS > give_up:
                raise LookupError(f"facts unreadable ({status})")
            _sleep(RATE_WAIT_SECONDS)
            size = SMALLEST_BATCH
            continue
        if status >= 400 or not isinstance(payload, dict):
            raise LookupError(f"facts unreadable ({status})")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        by_node = data.get("facts_by_node") if isinstance(data.get("facts_by_node"), dict) else {}
        for nid in chunk:
            out[nid] = _open_facts(by_node.get(nid), names)
        start += len(chunk)
        give_up = _clock() + RATE_PATIENCE_SECONDS
    return out


class PersonDirectory:
    """``person_for(email, reader) -> "PERS-…" | None``; cached ``CACHE_SECONDS`` per reader (a Person the reader may
    not see is not found, so the page says the account has no Person rather than guessing)."""

    def __init__(self, client: Callable[[], Any], *, clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        #: reader -> (loaded at, e-mail -> key, key -> e-mail, failed at)
        self._maps: Dict[str, tuple] = {}

    def _load(self) -> tuple:
        client = self._client()
        type_id = _type_id(client, PERSON_TYPE)
        if type_id is None:
            raise LookupError("no Person type")
        nodes = _nodes_of(client, type_id)
        facts = _facts(client, [_id(n) for n in nodes])
        by_email: Dict[str, Optional[str]] = {}
        by_key: Dict[str, Optional[str]] = {}
        for node in nodes:
            f = facts.get(_id(node), {})
            email, key = f.get("email", "").strip().lower(), f.get("key", "")
            if not email or not key.startswith("PERS-"):
                continue
            by_email[email] = None if email in by_email else key   # two Persons, one address: nobody
            by_key[key] = None if key in by_key else email         # one key on two Persons: nobody
        for email, key in list(by_email.items()):
            if key is not None and by_key.get(key) is None:
                by_email[email] = None
        return by_email, {k: v for k, v in by_key.items() if v is not None}

    def _map(self, reader: str) -> tuple:
        reader = str(reader or "")
        with self._lock:
            now = self._clock()
            at, by_email, by_key, failed = self._maps.get(reader, (float("-inf"), None, None, float("-inf")))
            if by_email is not None and now - at < CACHE_SECONDS:
                return by_email, by_key
            if now - failed < FAILURE_BACKOFF_SECONDS:
                if by_email is not None:
                    return by_email, by_key                          # stale, while the Brain is down
                raise LookupError("persons unreadable (backing off)")
            try:
                by_email, by_key = self._load()
            except Exception:
                self._maps[reader] = (at, by_email, by_key, now)
                if by_email is not None:
                    return by_email, by_key
                raise
            if reader not in self._maps and len(self._maps) >= MAX_READERS:
                self._maps.pop(next(iter(self._maps)))
            self._maps[reader] = (now, by_email, by_key, float("-inf"))
            return by_email, by_key

    def person_for(self, email: str, reader: str = "") -> Optional[str]:
        local = _local_people()
        address = str(email or "").strip().lower()
        if address in local:
            return local[address]
        return self._map(reader)[0].get(address)

    def email_of(self, key: str, reader: str = "") -> Optional[str]:
        for address, person in _local_people().items():
            if person == key:
                return address
        return self._map(reader)[1].get(key)


def _local_people() -> Dict[str, str]:
    """Local development only (branch local/platform-live): LOCAL_PERSON_MAP="a@b.ch=PERS-x;c@d.ch=PERS-y" maps a
    local account to its Brain Person while the Knovas tenant's Persons carry no ``email`` fact yet."""
    import os

    out: Dict[str, str] = {}
    for pair in (os.environ.get("LOCAL_PERSON_MAP") or "").split(";"):
        address, _, person = pair.partition("=")
        if address.strip() and _PERSON.match(person.strip()):
            out[address.strip().lower()] = person.strip()
    return out


_PERSON = re.compile(r"^PERS-[A-Za-z0-9._-]+$")
_ON_BEHALF = re.compile(r"on behalf of\s+(PERS-[A-Za-z0-9._-]+)", re.IGNORECASE)


def owner_of(created_by: Any) -> Optional[str]:
    """The same rule as the Agents service's (``broker/projects.py``): ``PERS-x`` or "… on behalf of PERS-x"."""
    if not isinstance(created_by, str):
        return None
    text = created_by.strip()
    if _PERSON.match(text):
        return text
    found = _ON_BEHALF.search(text)
    return found.group(1) if found else None


def projects_of(client: Any, person: str, *, limit: int = 100) -> List[Dict[str, str]]:
    """The person's own projects for the start form: Project nodes whose ``created_by`` names the person (the
    Agents service checks the same before it starts a thread). ``[{key, name, status}]``, active first."""
    type_id = _type_id(client, PROJECT_TYPE)
    if type_id is None:
        return []
    nodes = _nodes_of(client, type_id)
    facts = _facts(client, [_id(n) for n in nodes], type_id)
    out = []
    for node in nodes:
        f = facts.get(_id(node), {})
        if not f.get("key") or owner_of(f.get("created_by")) != person:
            continue
        out.append({"key": f["key"], "name": str(node.get("name") or f["key"]), "status": f.get("status", "")})
    out.sort(key=lambda p: (p["status"] == "archived", p["name"].lower()))
    return out[:limit]
