"""SS-1714: a read-only connector over an HTTP/JSON API from its connector.json (``knovas_connector_kit.rest``). The
kit owns paging, records, versions, state, tombstones and the generation, the credential bound to one host, retries
and code-only errors; record and replay make the tests offline. Every API here is a replayed, made-up one."""
from __future__ import annotations

import copy
import functools
import json
import logging

import pytest

from knovas_connector_kit import contracts
from knovas_connector_kit.rest import replay as R
from knovas_connector_kit.rest import spec as S
from knovas_connector_kit.rest.client import Credential, RestClient, RestError, credential_from_environment
from knovas_connector_kit.rest.connector import RestRecordsConnector
from knovas_connector_kit.rest.transport import Answer

BASE = "https://api.records.example"
HOST = "api.records.example"
SECRET = "canary-secret-0000"


def config(**stream) -> dict:
    s = {"name": "things", "record_kind": "thing", "method": "GET", "path": "/v1/things", "query": {"state": "all"},
         "items": "data", "primary_key": "id", "cursor_field": "modified",
         "paging": {"kind": "cursor", "cursor_param": "after", "next": "meta.next", "size_param": "limit",
                    "page_size": 2},
         "fields": {"title": "attributes.title", "tags": "attributes.tags", "score": "attributes.score"},
         "links": [{"relation": "owner", "path": "owners[].id", "record_kind": "person"}]}
    s.update(stream)
    return {"config_version": 1, "name": "records-connector", "source_kind": "made_up_records", "version": "0.1.0",
            "base_url": BASE, "auth": {"kind": "bearer"}, "streams": [s]}


def thing(n: int, modified: str = "m1", **attributes) -> dict:
    return {"id": n, "modified": modified, "attributes": dict({"title": f"Thing {n}", "tags": ["a", "b"],
                                                               "score": 1.5}, **attributes),
            "owners": [{"id": "p1"}, {"id": "p2"}]}


def ex(query: dict, body, status: int = 200, path: str = "/v1/things", headers=None) -> dict:
    return {"method": "GET", "path": path, "query": {k: str(v) for k, v in query.items()}, "status": status,
            "headers": headers or {}, "body": body}


def two_pages() -> dict:
    q = {"state": "all", "limit": 2}
    return {"recording": 1, "base_url": BASE, "exchanges": [
        ex(q, {"data": [thing(2), thing(1)], "meta": {"next": "c2"}}),
        ex(dict(q, after="c2"), {"data": [thing(3), thing(1)], "meta": {}}),
    ]}


def connector(cfg=None, recording=None, *, settings=None, credential=Credential(SECRET, HOST), cls=RestRecordsConnector):
    replay = R.Replay(recording or two_pages())
    src = {"key": "src", "kind": "made_up_records", "access": "read", "settings": settings or {}}
    c = cls(S.load(cfg or config()), source=lambda k: src if k == "src" else None, credential=lambda s: credential,
            session=replay, sleep=lambda seconds: None)
    return c, replay


# ------------------------------------------------------------------ connector.json

def test_the_configuration_loads_and_refuses_what_is_not_of_its_form():
    assert S.load(config()).streams[0].paging.cursor_param == "after"
    for change in ({"base_url": "http://api.records.example"}, {"base_url": "https://user@api.records.example"},
                   {"auth": {"kind": "header", "header": "Cookie"}}, {"auth": {"kind": "query"}},
                   {"surprise": 1}, {"config_version": 2}):
        with pytest.raises(S.SpecError):
            S.load(dict(config(), **change))
    for stream in ({"query": {"limit": 5}}, {"method": "POST"}, {"path": "/v1/things/{id}"}, {"fields": {}},
                   {"paging": {"kind": "cursor", "cursor_param": "after"}}, {"primary_key": "a..b"}):
        with pytest.raises(S.SpecError):
            S.load(config(**stream))


def test_a_path_reads_nested_values_and_lists():
    item = thing(1)
    assert S.pluck(item, "attributes.title") == "Thing 1"
    assert S.pluck(item, "owners[].id") == ["p1", "p2"]
    assert S.pluck(item, "missing.deeper") is None
    assert S.pluck({"a": [{"b": {"c": 1}}, {"b": {}}]}, "a[].b.c") == [1, None]


# ------------------------------------------------------------------ reading

def test_a_complete_listing_gives_records_in_order_a_generation_and_the_state():
    c, replay = connector()
    out = c.read("src", None)
    assert [m["type"] for m in out] == ["record"] * 3 + ["generation", "state"]
    assert [m["external_id"] for m in out[:3]] == ["thing:1", "thing:2", "thing:3"]       # the first page's wins
    first = out[0]
    assert first["version"] == "m1"
    assert first["payload"] == {"record_kind": "thing", "fields": {"title": "Thing 1", "tags": ["a", "b"],
                                                                  "score": "1.5"},
                                "links": [{"relation": "owner", "external_id": "person:p1"},
                                          {"relation": "owner", "external_id": "person:p2"}]}
    assert out[-1]["state"] == {"seen": {"thing:1": "m1", "thing:2": "m1", "thing:3": "m1"}}
    assert all(contracts.valid("stream-message.schema.json", m) for m in out)
    assert c.read("src", None) == out


def test_an_item_gone_since_the_state_is_a_tombstone_only_after_a_complete_listing():
    c, replay = connector()
    state = c.read("src", None)[-1]["state"]
    for _s, found, i in list(replay.items(c.spec)):
        if found[i]["id"] == 3:
            del found[i]
            break
    out = c.read("src", state)
    assert [m["external_id"] for m in out if m["type"] == "tombstone"] == ["thing:3"]
    cut, _ = connector(settings={"max_pages": 1})
    partial = cut.read("src", state)
    assert [m["type"] for m in partial] == ["record", "record"]


def test_a_cursor_the_api_gave_before_is_a_cut_listing_not_an_end():
    recording = two_pages()
    recording["exchanges"][1]["body"]["meta"]["next"] = "c2"
    c, _ = connector(recording=recording)
    assert {m["type"] for m in c.read("src", {"seen": {"thing:9": "m1"}})} == {"record"}


@pytest.mark.parametrize("paging, queries", [
    ({"kind": "offset", "offset_param": "offset", "size_param": "limit", "page_size": 2},
     [{"offset": 0}, {"offset": 2}]),
    ({"kind": "page", "page_param": "page", "size_param": "limit", "page_size": 2, "first_page": 1},
     [{"page": 1}, {"page": 2}]),
])
def test_offset_and_page_numbers_end_on_a_short_page(paging, queries):
    base = {"state": "all", "limit": 2}
    recording = {"recording": 1, "base_url": BASE, "exchanges": [
        ex(dict(base, **queries[0]), {"data": [thing(1), thing(2)]}),
        ex(dict(base, **queries[1]), {"data": [thing(3)]})]}
    c, replay = connector(config(paging=paging), recording)
    out = c.read("src", None)
    assert [m["external_id"] for m in out if m["type"] == "record"] == ["thing:1", "thing:2", "thing:3"]
    assert out[-2]["type"] == "generation" and len(replay.calls) == 2


def test_without_paging_one_call_and_a_list_answer():
    recording = {"recording": 1, "base_url": BASE, "exchanges": [ex({"state": "all"}, [thing(1)])]}
    c, _ = connector(config(paging={"kind": "none"}, items=""), recording)
    assert [m["type"] for m in c.read("src", None)] == ["record", "generation", "state"]


def test_without_a_cursor_field_the_version_is_a_hash_of_what_the_record_carries():
    c, replay = connector(config(cursor_field=None))
    before = {m["external_id"]: m["version"] for m in c.read("src", None) if m["type"] == "record"}
    assert all(v.startswith("h-") for v in before.values())
    for _s, found, i in replay.items(c.spec):
        if found[i]["id"] == 2:
            found[i] = thing(2, title="Renamed")
    after = {m["external_id"]: m["version"] for m in c.read("src", None) if m["type"] == "record"}
    assert after["thing:2"] != before["thing:2"] and after["thing:1"] == before["thing:1"]


def test_transform_changes_or_leaves_out_an_item():
    class Shaped(RestRecordsConnector):
        def transform(self, stream, item):
            return None if item["id"] == 2 else dict(item, attributes=dict(item["attributes"], title="Shaped"))
    c, _ = connector(cls=Shaped)
    records = [m for m in c.read("src", None) if m["type"] == "record"]
    assert [m["external_id"] for m in records] == ["thing:1", "thing:3"]
    assert {m["payload"]["fields"]["title"] for m in records} == {"Shaped"}


def test_values_are_what_the_protocol_carries():
    big = "x" * 40000
    recording = {"recording": 1, "base_url": BASE, "exchanges": [
        ex({"state": "all"}, {"data": [thing(1, title=big, tags=[{"nested": 1}, "ok", 7], score=2 ** 60)]})]}
    c, _ = connector(config(paging={"kind": "none"}), recording)
    fields = c.read("src", None)[0]["payload"]["fields"]
    assert len(fields["title"].encode("utf-8")) <= 32 * 1024 and fields["title"].endswith("…")
    assert fields["tags"] == ["ok", 7] and fields["score"] == str(2 ** 60)


# ------------------------------------------------------------------ the credential and errors

def test_the_credential_goes_only_to_its_host_and_only_in_a_header():
    seen = []

    class Spy(R.Replay):
        def request(self, method, url, **kw):
            seen.append((url, kw.get("params"), kw.get("headers")))
            return super().request(method, url, **kw)

    c, _ = connector()
    c.session = Spy(two_pages())
    c.read("src", None)
    assert all(url.startswith(BASE + "/") and SECRET not in json.dumps(params) and
               headers["Authorization"] == f"Bearer {SECRET}" for url, params, headers in seen)
    other, replay = connector(settings={"base_url": "https://elsewhere.example"})
    with pytest.raises(RestError) as err:
        other.read("src", None)
    assert err.value.code == "made_up_records.bad_settings" and replay.calls == []
    none, _ = connector(credential=None)
    with pytest.raises(RestError, match="no_credential"):
        none.read("src", None)


def test_the_credential_comes_from_the_site_environment_with_its_host_line():
    src = {"key": "crm-main", "kind": "made_up_records"}
    env = {"SYNC_CREDENTIAL_CRM_MAIN": SECRET, "SYNC_CREDENTIAL_CRM_MAIN_HOST": HOST}
    assert credential_from_environment(src, "made_up_records", env) == Credential(SECRET, HOST)
    assert credential_from_environment(src, "made_up_records", {"SYNC_CREDENTIAL_CRM_MAIN": SECRET}) is None
    assert credential_from_environment(src, "made_up_records", {"SYNC_CREDENTIAL_MADE_UP_RECORDS": SECRET,
                                                                 "SYNC_CREDENTIAL_MADE_UP_RECORDS_HOST": HOST}).host == HOST


class Scripted:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def request(self, method, url, **kw):
        self.calls += 1
        return self.answers.pop(0)


@pytest.mark.parametrize("answers, code, calls", [
    ([Answer(429, {"Retry-After": "2"}), Answer(200, {}, b'{"data": []}')], None, 2),
    ([Answer(503)] * 4, "x.http_503", 4),
    ([Answer(401)], "x.unauthorized", 1),
    ([Answer(302, {"Location": "https://elsewhere.example/"})], "x.http_302", 1),
    ([Answer(200, {}, b"not json")], "x.bad_answer", 1),
])
def test_a_call_retries_429_and_5xx_and_fails_with_a_code_only(answers, code, calls):
    waits = []
    session = Scripted(*answers)
    client = RestClient(S.load(config()), BASE, Credential(SECRET, HOST), prefix="x", session=session,
                        sleep=waits.append)
    if code is None:
        assert client.get("/v1/things") == {"data": []} and waits == [2.0]
    else:
        with pytest.raises(RestError) as err:
            client.get("/v1/things")
        assert err.value.code == code and SECRET not in str(err.value)
    assert session.calls == calls


def test_a_failure_that_quotes_the_credential_leaves_a_code_and_no_log_line_with_it(caplog):
    c, replay = connector()
    replay.secret_failure = SECRET
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(RestError) as err:
            c.read("src", None)
    assert err.value.code == "made_up_records.unreachable"
    assert err.value.__cause__ is None and SECRET not in caplog.text


# ------------------------------------------------------------------ record and replay

def test_a_recording_keeps_the_answers_and_never_a_request_header(tmp_path):
    live = R.Replay(two_pages())                 # stands in for the API
    recorder = R.Recorder(live, BASE)
    c, _ = connector()
    c.session = recorder
    first = c.read("src", None)
    recorder.write(tmp_path / "main.json")
    text = (tmp_path / "main.json").read_text(encoding="utf-8")
    assert SECRET not in text and "Authorization" not in text
    again, _ = connector(recording=R.load(tmp_path / "main.json"))
    assert again.read("src", None) == first


def test_a_call_the_recording_does_not_hold_says_which():
    recording = copy.deepcopy(two_pages())
    del recording["exchanges"][1]
    c, _ = connector(recording=recording)
    with pytest.raises(R.NotRecorded, match="after"):
        c.read("src", None)


def test_the_replay_harness_passes_the_read_properties():
    from knovas_connector_kit.conformance import READ_PROPERTIES, run

    spec = S.load(config())

    def factory():
        return R.ReplayHarness(spec, functools.partial(RestRecordsConnector, spec), two_pages())
    report = run(factory)
    assert report["failed"] == {} and sorted(report["passed"]) == sorted(READ_PROPERTIES)
