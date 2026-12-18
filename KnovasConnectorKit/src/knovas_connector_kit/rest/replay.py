"""Record an API's answers once, replay them offline (SS-1714): the tests of a connector package run without the API,
the credential or a network, and show exactly the stream the connector makes from those answers.

- ``Recorder(session, base_url)`` wraps the real session for one read (``record`` on a package's command line): it keeps
  every GET's path, query, status and JSON answer (and ``Retry-After``), never a request header, so never the
  credential. **What it keeps is what the API answered: the source's data.** A recording of a real company's source
  stays at that site; a package's tests carry made-up or anonymised answers only.
- ``Replay(recording)`` answers the same calls from the recording (``request`` as ``transport.Session``); a call it
  has no answer for raises ``NotRecorded``, naming the call, so a test says what is missing.
- ``ReplayHarness``: the conformance harness (``conformance/harness.py``) of a read-only package over its recording;
  the suite may delete an item behind the connector, cut the listing (the page bound set to one page: the recording
  needs a stream of at least two pages) and make the next call fail with a text that quotes the credential.

A recording file: ``{"recording": 1, "base_url": ..., "exchanges": [{"method", "path", "query", "status",
"headers", "body"}]}``, keys sorted, two-space indent.
"""
from __future__ import annotations

import copy
import json
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Mapping, Optional

from knovas_connector_kit.rest.client import Credential
from knovas_connector_kit.rest.spec import Spec, pluck
from knovas_connector_kit.rest.transport import Answer, with_query

RECORDING_VERSION = 1


class NotRecorded(AssertionError):
    """The replay has no answer for this call."""


def _key(method: str, path: str, query: Mapping[str, Any]) -> str:
    return json.dumps([method, path, sorted((str(k), str(v)) for k, v in (query or {}).items())])


def _split(url: str, base_url: str, params: Optional[Mapping[str, Any]]) -> tuple[str, dict]:
    if not url.startswith(base_url + "/"):
        raise NotRecorded("a call to another address than the recording's base_url")
    parts = urllib.parse.urlsplit(with_query(url, params))
    return parts.path[len(urllib.parse.urlsplit(base_url).path):], dict(urllib.parse.parse_qsl(parts.query))


class Recorder:
    def __init__(self, session: Any, base_url: str):
        self.session, self.base_url = session, base_url.rstrip("/")
        self.exchanges: list[dict] = []

    def request(self, method: str, url: str, *, params: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        answer = self.session.request(method, url, params=params, **kwargs)
        path, query = _split(url, self.base_url, params)
        try:
            body = answer.json()
        except ValueError:
            body = None
        headers = {k: v for k, v in (getattr(answer, "headers", None) or {}).items() if k.lower() == "retry-after"}
        self.exchanges.append({"method": method, "path": path, "query": query, "status": answer.status_code,
                               "headers": headers, "body": body})
        return answer

    def recording(self) -> dict:
        return {"recording": RECORDING_VERSION, "base_url": self.base_url, "exchanges": list(self.exchanges)}

    def write(self, path: Path) -> None:
        write(self.recording(), path)


def write(recording: dict, path: Path) -> None:
    Path(path).write_text(json.dumps(recording, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def load(path: Path) -> dict:
    recording = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(recording, dict) or recording.get("recording") != RECORDING_VERSION \
            or not isinstance(recording.get("exchanges"), list):
        raise ValueError("not a recording of this kit")
    return recording


class Replay:
    def __init__(self, recording: Mapping[str, Any]):
        self.base_url = str(recording["base_url"]).rstrip("/")
        self.answers: dict[str, dict] = {}
        for ex in recording["exchanges"]:
            self.answers.setdefault(_key(ex["method"], ex["path"], ex.get("query") or {}), copy.deepcopy(ex))
        self.calls: list[str] = []
        self.secret_failure: Optional[str] = None

    def request(self, method: str, url: str, *, params: Optional[Mapping[str, Any]] = None,
                headers: Optional[Mapping[str, str]] = None, **_: Any) -> Answer:
        path, query = _split(url, self.base_url, params)
        if self.secret_failure is not None:
            secret, self.secret_failure = self.secret_failure, None
            raise ConnectionError(f"the API refused the request made with {secret}")
        key = _key(method, path, query)
        self.calls.append(key)
        found = self.answers.get(key)
        if found is None:
            raise NotRecorded(f"not recorded: {method} {path} {sorted(query.items())}")
        body = b"" if found.get("body") is None else json.dumps(found["body"]).encode("utf-8")
        return Answer(found["status"], found.get("headers") or {}, body)

    def items(self, spec: Spec):
        """Every recorded item, with its stream: ``(stream, list holding it, index)``."""
        for ex in self.answers.values():
            for stream in spec.streams:
                if ex["path"] == stream.path and ex["status"] == 200:
                    found = pluck(ex["body"], stream.items)
                    if isinstance(found, list):
                        for i, item in enumerate(found):
                            yield stream, found, i


class ReplayHarness:
    """The conformance harness of a read-only package over a recording: ``connector_factory(source, credential,
    session)`` makes the package's connector."""

    source = "replayed-source"

    def __init__(self, spec: Spec, connector_factory: Any, recording: Mapping[str, Any]):
        self.spec = spec
        self.replay = Replay(recording)
        host = urllib.parse.urlsplit(self.replay.base_url).hostname or ""
        self.credential = f"canary-{uuid.uuid4().hex}"
        self.settings: dict = {"base_url": self.replay.base_url}
        self.connector = connector_factory(
            source=lambda key: ({"key": key, "kind": spec.source_kind, "access": "read",
                                 "settings": dict(self.settings)} if key == self.source else None),
            credential=lambda s: Credential(self.credential, host), session=self.replay)

    def _external_ids(self) -> list[str]:
        out = []
        for stream, found, i in self.replay.items(self.spec):
            key = pluck(found[i], stream.primary_key) if isinstance(found[i], Mapping) else None
            if key is not None:
                out.append(f"{stream.record_kind}:{key}")
        return sorted(out)

    def sample_steps(self) -> list[dict]:
        """No action: the step only names an item the suite deletes behind the connector."""
        return [{"action": "read_only", "target": self._external_ids()[0], "params": {}}]

    def same_item_steps(self):
        return None

    def computed_step(self):
        return None

    def _is(self, stream: Any, item: Any, target: str) -> bool:
        return isinstance(item, Mapping) and f"{stream.record_kind}:{pluck(item, stream.primary_key)}" == target

    def delete_behind(self, target: str) -> None:
        """The item goes away from every recorded page that lists it."""
        for stream, found, _i in list(self.replay.items(self.spec)):
            found[:] = [item for item in found if not self._is(stream, item, target)]

    def change_behind(self, target: str) -> None:
        for stream, found, i in self.replay.items(self.spec):
            if self._is(stream, found[i], target):
                found[i] = dict(found[i], _changed_behind=True)
                if stream.cursor_field and "." not in stream.cursor_field:
                    found[i][stream.cursor_field] = f"{found[i].get(stream.cursor_field)}-changed"
                return

    def set_cut_listing(self, on: bool) -> None:
        if on:
            self.settings["max_pages"] = 1
        else:
            self.settings.pop("max_pages", None)

    def writes(self, target: str) -> int:
        return 0

    def crash_after_next_write(self) -> None:
        pass

    def fail_next_call_with_secret(self) -> None:
        self.replay.secret_failure = self.credential

    def alter_next_write(self) -> None:
        pass

    def review(self, stage_ref: str, accept: bool) -> None:
        raise AssertionError("a read-only connector stages nothing")
