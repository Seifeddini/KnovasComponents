"""Which Brain Person a Platform account is (SS-1243 S4; DEC-0094 WS6: "a Platform account matches its Person by
e-mail"), and which projects that person started.

A ``Person`` node holds ``email`` (trimmed, lower-cased; written by the mapping platform-people) and ``key``
(``PERS-…``). The lookup reads the Person nodes and their facts as the signed-in person (the client attaches the person's
principal token; with nobody signed in it refuses), keeps the e-mail -> key map for five minutes and answers only a unique match:
two Persons with one address, or none, is no person, and the page says so.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

CACHE_SECONDS = 300.0
PERSON_TYPE = "Person"
PROJECT_TYPE = "Project"


def _open_facts(facts: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    rows = [f for f in facts or [] if isinstance(f, dict) and not f.get("valid_to")]
    rows.sort(key=lambda f: str(f.get("valid_from") or f.get("created_at") or ""), reverse=True)
    for f in rows:
        label = str(f.get("label") or "")
        if label and label not in out and f.get("value") is not None:
            out[label] = str(f.get("value"))
    return out


def _id(node: Dict[str, Any]) -> str:
    return str(node.get("id") or node.get("node_id") or "")


def _type_id(client: Any, name: str) -> Optional[str]:
    for t in client.graph_node_types() or []:
        if isinstance(t, dict) and str(t.get("name") or "") == name:
            return str(t.get("id") or t.get("node_type_id") or "") or None
    return None


def _facts(client: Any, ids: List[str]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for start in range(0, len(ids), 500):
        status, payload = client.graph_facts_batch(ids[start:start + 500])
        if status >= 400 or not isinstance(payload, dict):
            raise LookupError(f"facts unreadable ({status})")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        by_node = data.get("facts_by_node") if isinstance(data.get("facts_by_node"), dict) else {}
        for nid in ids[start:start + 500]:
            out[nid] = _open_facts(by_node.get(nid))
    return out


class PersonDirectory:
    """``person_for(email) -> "PERS-…" | None``; cached ``CACHE_SECONDS`` (a Person the reader may not see is not
    found, so the page says the account has no Person rather than guessing)."""

    def __init__(self, client: Callable[[], Any], *, clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._clock = clock
        self._lock = threading.Lock()
        self._at = float("-inf")
        self._by_email: Dict[str, Optional[str]] = {}
        self._by_key: Dict[str, str] = {}

    def _load(self) -> None:
        client = self._client()
        type_id = _type_id(client, PERSON_TYPE)
        if type_id is None:
            raise LookupError("no Person type")
        nodes = [n for n in client.graph_nodes(node_type_id=type_id) or [] if isinstance(n, dict) and _id(n)]
        facts = _facts(client, [_id(n) for n in nodes])
        by_email: Dict[str, Optional[str]] = {}
        by_key: Dict[str, str] = {}
        for node in nodes:
            f = facts.get(_id(node), {})
            email, key = f.get("email", "").strip().lower(), f.get("key", "")
            if not email or not key.startswith("PERS-"):
                continue
            by_email[email] = None if email in by_email else key   # two Persons, one address: nobody
            by_key[key] = email
        self._by_email, self._by_key, self._at = by_email, by_key, self._clock()

    def _fresh(self) -> None:
        with self._lock:
            if self._clock() - self._at >= CACHE_SECONDS:
                self._load()

    def person_for(self, email: str) -> Optional[str]:
        self._fresh()
        return self._by_email.get(str(email or "").strip().lower())

    def email_of(self, key: str) -> Optional[str]:
        self._fresh()
        return self._by_key.get(key)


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
    nodes = [n for n in client.graph_nodes(node_type_id=type_id) or [] if isinstance(n, dict) and _id(n)]
    facts = _facts(client, [_id(n) for n in nodes])
    out = []
    for node in nodes:
        f = facts.get(_id(node), {})
        if not f.get("key") or owner_of(f.get("created_by")) != person:
            continue
        out.append({"key": f["key"], "name": str(node.get("name") or f["key"]), "status": f.get("status", "")})
    out.sort(key=lambda p: (p["status"] == "archived", p["name"].lower()))
    return out[:limit]
