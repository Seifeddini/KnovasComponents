"""SS-1714: a connector package from an OpenAPI 3 description and a short configuration
(``knovas_connector_kit.openapi``), proven on the HubSpot CRM example (``examples/hubspot-crm``: a hand-written excerpt
of the description, made-up recorded answers, no call to HubSpot). The generator writes the same package for the
same input, says what it guessed, and the package's own offline tests pass."""
from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from knovas_connector_kit import contracts
from knovas_connector_kit.openapi.generate import GenerateError, build_config, files, generate, load_any
from knovas_connector_kit.rest import spec as rest_spec

KIT = Path(__file__).resolve().parents[1]
EXAMPLE = KIT / "examples" / "hubspot-crm"
PACKAGE = EXAMPLE / "connector"
CONTEXT = "KnovasConnectorKit/examples/hubspot-crm/connector"
#: What a person adds after generating: the recording, the expected stream, the conformance report.
NOT_GENERATED = {"tests/recordings/main.json", "tests/expected-stream.jsonl",
                 "src/knovas_connector_hubspot_crm/conformance-report.json"}


def committed() -> dict[str, str]:
    return {p.relative_to(PACKAGE).as_posix(): p.read_text(encoding="utf-8") for p in PACKAGE.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts}


# ------------------------------------------------------------------ the HubSpot example

def test_the_example_package_is_exactly_what_the_generator_writes():
    config = build_config(load_any(EXAMPLE / "openapi.json"), load_any(EXAMPLE / "connector.config.json"))
    want = files(config, CONTEXT)
    got = committed()
    assert set(got) - set(want) == NOT_GENERATED
    for path, text in want.items():
        assert got[path] == text, f"{path} differs from the generator's: generate the example again"


def test_the_example_reads_both_list_operations_with_cursor_paging_and_a_bearer_token():
    spec = rest_spec.load_file(PACKAGE / "src" / "knovas_connector_hubspot_crm" / "connector.json")
    assert spec.auth_kind == "bearer" and spec.base_url == "https://api.hubapi.com"
    companies, deals = spec.streams
    assert (companies.path, companies.items, companies.primary_key, companies.cursor_field) == \
        ("/crm/v3/objects/companies", "results", "id", "updatedAt")
    assert (deals.paging.kind, deals.paging.cursor_param, deals.paging.next, deals.paging.size_param) == \
        ("cursor", "after", "paging.next.after", "limit")
    assert deals.links[0].path == "associations.companies.results[].id"


def test_the_example_packages_own_offline_tests_pass():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(KIT / "src"), os.environ.get("PYTHONPATH", "")]))
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], cwd=PACKAGE,
                          env=env, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]


def _example():
    sys.path.insert(0, str(PACKAGE / "src"))
    try:
        from knovas_connector_hubspot_crm.connector import Connector
    finally:
        sys.path.remove(str(PACKAGE / "src"))
    return Connector


def test_dump_stream_writes_what_the_mapping_runner_reads(tmp_path):
    """The file ``brain-runner plan --source records --stream`` takes: messages of one source, record, generation and
    state only, a complete generation, every message of the protocol; the credential and the address nowhere."""
    from knovas_connector_kit.rest import replay
    from knovas_connector_kit.rest.cli import main

    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    out, err = tmp_path / "crm-main.jsonl", io.StringIO()
    environ = {"SYNC_CREDENTIAL_CRM_MAIN": "pat-made-up-0000", "SYNC_CREDENTIAL_CRM_MAIN_HOST": "api.hubapi.com"}
    session = replay.Replay(replay.load(PACKAGE / "tests" / "recordings" / "main.json"))
    code = main(["dump-stream", "--source", "crm-main", "--settings", str(settings), "--out", str(out)], _example(),
                environ=environ, session=session, stderr=err)
    assert code == 0, err.getvalue()
    messages = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert {m["source"] for m in messages} == {"crm-main"}
    assert {m["type"] for m in messages} == {"record", "generation", "state"}
    assert all(contracts.valid("stream-message.schema.json", m) for m in messages)
    expected = (PACKAGE / "tests" / "expected-stream.jsonl").read_text(encoding="utf-8")
    assert out.read_text(encoding="utf-8") == expected.replace('"source":"replayed-source"', '"source":"crm-main"')
    assert "pat-made-up" not in err.getvalue() and "hubapi" not in err.getvalue()
    assert err.getvalue().strip().endswith("6 records, generation g-57e6e3dd05c5d101, 8 messages")
    assert (out.stat().st_mode & 0o777) == 0o600


def test_dump_stream_without_the_credentials_host_line_writes_nothing(tmp_path):
    from knovas_connector_kit.rest.cli import main
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    err = io.StringIO()
    code = main(["dump-stream", "--source", "crm-main", "--settings", str(settings), "--out", str(tmp_path / "o")],
                _example(), environ={"SYNC_CREDENTIAL_CRM_MAIN": "pat-made-up-0000"}, stderr=err)
    assert code == 2 and "hubspot_crm.no_credential" in err.getvalue() and not (tmp_path / "o").exists()


# ------------------------------------------------------------------ what the generator guesses

def description(params: list, answer: dict, *, security=None, path="/v1/things", method="get") -> dict:
    return {"openapi": "3.0.3", "servers": [{"url": "https://api.records.example/"}],
            "components": {"securitySchemes": security or {"token": {"type": "http", "scheme": "bearer"}}},
            "security": [{name: []} for name in (security or {"token": None})],
            "paths": {path: {method: {"operationId": "listThings", "parameters": params,
                                      "responses": {"200": {"content": {"application/json": {"schema": answer}}}}}}}}


ITEM = {"type": "object", "properties": {"id": {"type": "integer"}, "title": {"type": "string"},
                                         "meta": {"type": "object", "properties": {"rank": {"type": "number"}}},
                                         "extra": {"type": "object", "additionalProperties": True},
                                         "tags": {"type": "array", "items": {"type": "string"}}}}
WRAPPED = {"type": "object", "properties": {"data": {"type": "array", "items": ITEM}, "total": {"type": "integer"}}}
SHORT = {"name": "made-up", "streams": [{"operation": "listThings", "record_kind": "thing", "primary_key": "id"}]}


def q(name: str, **schema) -> dict:
    return {"name": name, "in": "query", "schema": dict({"type": "string"}, **schema)}


@pytest.mark.parametrize("params, paging", [
    ([q("offset"), q("limit", type="integer", maximum=50)],
     {"kind": "offset", "offset_param": "offset", "size_param": "limit", "page_size": 50}),
    ([q("page"), q("per_page")], {"kind": "page", "page_param": "page", "size_param": "per_page", "page_size": 100,
                                  "first_page": 1}),
    ([q("filter")], {"kind": "none"}),
])
def test_paging_is_guessed_from_the_query_parameters_and_said(params, paging):
    config = build_config(description(params, WRAPPED), SHORT)
    stream = config["streams"][0]
    assert stream["paging"] == paging and stream["items"] == "data"
    assert stream["fields"] == {"id": "id", "meta_rank": "meta.rank", "tags": "tags", "title": "title"}
    notes = " ".join(config["draft_notes"])
    assert "paging" in notes and "extra is an object without named properties" in notes and "no cursor_field" in notes


def test_a_cursor_needs_its_next_cursor_in_the_answer():
    answer = copy.deepcopy(WRAPPED)
    with pytest.raises(GenerateError, match="no next cursor"):
        build_config(description([q("cursor")], answer), SHORT)
    answer["properties"]["next_cursor"] = {"type": "string"}
    assert build_config(description([q("cursor")], answer), SHORT)["streams"][0]["paging"] == \
        {"kind": "cursor", "cursor_param": "cursor", "next": "next_cursor"}


def test_authentication_comes_from_the_security_scheme_and_never_from_the_url():
    header = {"key": {"type": "apiKey", "in": "header", "name": "X-Api-Key"}}
    assert build_config(description([], WRAPPED, security=header), SHORT)["auth"] == \
        {"kind": "header", "header": "X-Api-Key"}
    with pytest.raises(GenerateError, match="not supported"):
        build_config(description([], WRAPPED, security={"key": {"type": "apiKey", "in": "query", "name": "k"}}),
                     SHORT)
    oauth = build_config(description([], WRAPPED, security={"o": {"type": "oauth2", "flows": {}}}), SHORT)
    assert oauth["auth"] == {"kind": "bearer"} and any("refreshes nothing" in n for n in oauth["draft_notes"])


@pytest.mark.parametrize("change, message", [
    ({"method": "post"}, "GET"), ({"path": "/v1/things/{id}"}, "path with parameters"),
])
def test_what_the_generator_does_not_read_is_refused(change, message):
    with pytest.raises(GenerateError, match=message):
        build_config(description([], WRAPPED, **change), SHORT)
    with pytest.raises(GenerateError, match="not in the description"):
        build_config(description([], WRAPPED), dict(SHORT, streams=[dict(SHORT["streams"][0], operation="nope")]))
    two_lists = {"type": "object", "properties": {"a": {"type": "array"}, "b": {"type": "array"}}}
    with pytest.raises(GenerateError, match="2 lists"):
        build_config(description([], two_lists), SHORT)


def test_it_writes_into_an_empty_folder_and_again_only_with_force_keeping_the_recordings(tmp_path):
    out = tmp_path / "pkg"
    notes = generate(EXAMPLE / "openapi.json", EXAMPLE / "connector.config.json", out, context_path=CONTEXT)
    assert len(notes) == 2 and (out / "tests" / "recordings").is_dir()
    (out / "tests" / "recordings" / "main.json").write_text("{}", encoding="utf-8")
    with pytest.raises(GenerateError, match="not empty"):
        generate(EXAMPLE / "openapi.json", EXAMPLE / "connector.config.json", out, context_path=CONTEXT)
    generate(EXAMPLE / "openapi.json", EXAMPLE / "connector.config.json", out, context_path=CONTEXT, force=True)
    assert (out / "tests" / "recordings" / "main.json").read_text(encoding="utf-8") == "{}"


def test_a_yaml_description_and_configuration_read_as_their_json(tmp_path):
    yaml = pytest.importorskip("yaml")
    (tmp_path / "d.yaml").write_text(yaml.safe_dump(load_any(EXAMPLE / "openapi.json")), encoding="utf-8")
    (tmp_path / "c.yml").write_text(yaml.safe_dump(load_any(EXAMPLE / "connector.config.json")), encoding="utf-8")
    assert build_config(load_any(tmp_path / "d.yaml"), load_any(tmp_path / "c.yml")) == \
        build_config(load_any(EXAMPLE / "openapi.json"), load_any(EXAMPLE / "connector.config.json"))
