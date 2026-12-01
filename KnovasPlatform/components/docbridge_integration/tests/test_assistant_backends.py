"""Connections to providers the customer already uses (DEC-0086, assistant.backends).

A backend is a connection, not a model the Platform trains or hosts. Anthropic and OpenAI are built in.
An administrator adds, lists, updates and removes models on a connection, and may add another connection.
Keys stay in platform_settings, sealed, and never come back in a list or a log line. No test reaches
Anthropic or OpenAI.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import requests
from cryptography.fernet import Fernet
from flask import Flask

import platform_settings as ps
from assistant import backends, providers
from assistant.core import make_service
from assistant.errors import CoreBusy, CoreFailed
from web_interface.settings_routes import create_settings_blueprint

KEY = "sk-test-not-a-real-key"
ROLES = ("admin", "member")


class _Config:
    def __init__(self, path: Path):
        self.config_path = str(path)

    def get(self, key, default=None):
        return default


class _MemoryStore:
    def __init__(self):
        self.rows_ = {}

    def rows(self, tenant):
        return {k: v for (t, k), v in self.rows_.items() if t in (tenant, "")}

    def put(self, key, tenant, value, user, old=None):
        self.rows_[(tenant, key)] = {"value": value, "secret": None, "updated_by": user.email, "updated_at": "now"}

    def put_secret(self, key, tenant, sealed, user):
        self.rows_[(tenant, key)] = {"value": None, "secret": sealed, "updated_by": user.email, "updated_at": "now"}

    def clear(self, key, tenant, user, old=None):
        self.rows_.pop((tenant, key), None)


class _Person:
    def __init__(self, *roles):
        self.id = "00000000-0000-0000-0000-00000000000a"
        self.email = f"{'-'.join(roles) or 'niemand'}@example.test"
        self.roles = frozenset(roles)


class _Gate:
    def __init__(self, user):
        self.user = user

    def current_user(self):
        return self.user


ADMIN, MEMBER = _Person("admin"), _Person("member")


@pytest.fixture
def resolver(tmp_path):
    raw = (Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(raw, encoding="utf-8")
    store = _MemoryStore()
    found = ps.Resolver(_Config(path), tenant="tenant-a", store=lambda: store, environ={},
                        box=ps.SecretBox(Fernet.generate_key().decode()))
    found.store = store
    return found


def _page(resolver, user, transport=None, claude=None):
    app = Flask(__name__)
    app.register_blueprint(create_settings_blueprint(
        resolver, gate=_Gate(user), roles=lambda: list(ROLES), profiles=lambda: [],
        bundle_github=lambda repo: None, repository=lambda: "", make_repo=lambda repo, token: None,
        anthropic_client=claude, openai_transport=transport))
    return app.test_client()


def _ids(body, backend):
    found = next(item for item in body["backends"] if item["id"] == backend)
    return [model["id"] for model in found["models"]]


# --- the catalog ------------------------------------------------------------------------------------------


def test_until_an_administrator_changes_them_the_two_connections_are_implied(resolver):
    listed = backends.list_backends(resolver)
    assert [item["id"] for item in listed] == ["anthropic", "openai"]
    assert [model["id"] for model in listed[0]["models"]] == list(providers.ANTHROPIC_MODELS)
    assert [model["id"] for model in listed[1]["models"]] == list(backends.DEFAULT_OPENAI_MODELS)
    assert listed[0]["key_set"] is False and "api_key" not in json.dumps(listed)
    assert resolver.installation_value(backends.CATALOG_KEY) is None


def test_an_administrator_adds_updates_and_removes_a_model(resolver):
    backends.add_model(resolver, ADMIN, "openai", model_id="gpt-4.1-nano", label="Nano")
    models = backends.list_models(resolver, "openai")
    assert models[-1] == {"id": "gpt-4.1-nano", "label": "Nano", "selected": False}
    backends.update_model(resolver, ADMIN, "openai", "gpt-4.1-nano", label="Klein")
    assert backends.list_models(resolver, "openai")[-1]["label"] == "Klein"
    backends.remove_model(resolver, ADMIN, "openai", "gpt-4.1-nano")
    assert "gpt-4.1-nano" not in [model["id"] for model in backends.list_models(resolver, "openai")]


def test_a_removed_model_stays_removed(resolver):
    backends.remove_model(resolver, ADMIN, "openai", "gpt-4.1-mini")
    assert [model["id"] for model in backends.list_models(resolver, "openai")] == ["gpt-4.1"]


def test_the_last_model_and_the_built_in_connections_stay(resolver):
    with pytest.raises(backends.BackendError):
        backends.remove_backend(resolver, ADMIN, "openai")
    backends.remove_model(resolver, ADMIN, "openai", "gpt-4.1-mini")
    with pytest.raises(backends.BackendError):
        backends.remove_model(resolver, ADMIN, "openai", "gpt-4.1")


def test_another_connection_keeps_its_key_in_the_same_table_and_never_lists_it(resolver, caplog):
    caplog.set_level(logging.DEBUG)
    backends.add_backend(resolver, ADMIN, kind="openai", backend_id="openai-eu", label="OpenAI EU", api_key=KEY,
                         roles=ROLES)
    body = json.dumps(backends.list_backends(resolver))
    assert "openai-eu" in body and KEY not in body and KEY not in caplog.text
    row = resolver.store.rows_[("", "assistant.backend.openai-eu.api_key")]
    assert KEY.encode() not in bytes(row["secret"]) and row["value"] is None
    assert backends.key_for(resolver, "openai-eu") == KEY
    catalog = json.dumps(resolver.installation_value(backends.CATALOG_KEY))
    assert KEY not in catalog


def test_the_built_in_anthropic_key_stays_the_registry_secret(resolver):
    backends.update_backend(resolver, ADMIN, "anthropic", api_key=KEY, roles=ROLES)
    assert resolver.secret("assistant.anthropic_api_key") == KEY
    assert not any(key == "assistant.backend.anthropic.api_key" for (_, key) in resolver.store.rows_)
    assert backends.list_backends(resolver)[0]["key_set"] is True


def test_choosing_a_model_sets_the_provider_the_customer_calls(resolver):
    backends.select_model(resolver, ADMIN, "openai", "gpt-4.1-mini", roles=ROLES)
    assert resolver.value("assistant.provider") == "openai"
    chosen = next(model for model in backends.list_models(resolver, "openai") if model["selected"])
    assert chosen["id"] == "gpt-4.1-mini"
    call = backends.calling(resolver, "openai")
    assert call is not None and call.model == "gpt-4.1-mini" and call.backend_id == "openai"


def test_anthropic_without_a_saved_catalog_keeps_the_existing_path(resolver):
    resolver.save(ADMIN, {"assistant.provider": "anthropic", "assistant.model": "claude-haiku-5-5"}, roles=ROLES)
    assert backends.calling(resolver, "anthropic") is None


def test_a_model_the_administrator_added_is_what_anthropic_is_asked(resolver):
    from test_assistant_providers import FakeAnthropic

    backends.add_model(resolver, ADMIN, "anthropic", model_id="claude-custom-1", label="Custom")
    backends.select_model(resolver, ADMIN, "anthropic", "claude-custom-1", roles=ROLES)
    resolver.save(ADMIN, {"assistant.enabled": "an", "assistant.anthropic_api_key": KEY}, roles=ROLES)
    fake = FakeAnthropic()
    service = make_service(resolver, object(), split=lambda answer: (answer, []), anthropic_client=fake)
    assert service._generate(system_instruction="Regeln", messages=[{"role": "user", "content": "Frage?"}],
                             max_tokens=32) 
    assert fake.requests[0]["model"] == "claude-custom-1"
    assert fake.built[0]["api_key"] == KEY


# --- OpenAI, never the network -------------------------------------------------------------------------------


def test_openai_is_one_post_to_its_own_address_and_the_key_stays_out_of_the_body(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://evil.example")
    seen = {}

    def post(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        return _Response(200, {"choices": [{"message": {"content": "Hallo"}}],
                               "usage": {"prompt_tokens": 3, "completion_tokens": 1}})

    monkeypatch.setattr(requests, "post", post)
    text = backends.make_openai_generate(api_key=KEY, model="gpt-4.1")(
        system_instruction="Regeln", messages=[{"role": "user", "content": "Frage?"}], max_tokens=32)
    assert text == "Hallo"
    assert seen["url"] == "https://api.openai.com/v1/chat/completions"
    assert seen["kwargs"]["allow_redirects"] is False
    assert seen["kwargs"]["headers"]["Authorization"] == "Bearer " + KEY
    assert seen["kwargs"]["json"] == {
        "model": "gpt-4.1",
        "max_completion_tokens": 32,
        "messages": [{"role": "system", "content": "Regeln"}, {"role": "user", "content": "Frage?"}],
    }
    assert "temperature" not in seen["kwargs"]["json"]
    assert KEY not in caplog.text and "Frage?" not in caplog.text and "Regeln" not in caplog.text


def test_a_model_that_is_not_on_the_connection_sends_nothing(monkeypatch):
    def post(url, **kwargs):
        raise AssertionError("a test tried to call OpenAI")

    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(CoreFailed) as caught:
        backends.make_openai_generate(api_key=KEY, model="not-a-model", allowed=("gpt-4.1",))(
            system_instruction="s", messages=[{"role": "user", "content": "q"}], max_tokens=8)
    assert caught.value.reason == "openai_model_unknown"


def test_without_a_key_nothing_is_called(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    with pytest.raises(CoreFailed) as caught:
        backends.make_openai_generate(api_key="", model="gpt-4.1")(
            system_instruction="s", messages=[{"role": "user", "content": "q"}], max_tokens=8)
    assert caught.value.reason == "openai_key_missing"


@pytest.mark.parametrize("status, error", [(429, CoreBusy), (401, CoreFailed), (500, CoreFailed)])
def test_openai_errors_carry_no_body(monkeypatch, status, error):
    def post(url, **kwargs):
        return _Response(status, {"error": {"message": "SECRET-BODY Frage geheim"}})

    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(error) as caught:
        backends.make_openai_generate(api_key=KEY, model="gpt-4.1")(
            system_instruction="s", messages=[{"role": "user", "content": "q"}], max_tokens=8)
    assert "SECRET-BODY" not in str(caught.value) and "Frage" not in str(caught.value)


def test_a_second_connection_is_the_one_that_is_called(resolver):
    backends.add_backend(resolver, ADMIN, kind="openai", backend_id="openai-eu", label="OpenAI EU", api_key=KEY,
                         roles=ROLES)
    backends.select_model(resolver, ADMIN, "openai-eu", "gpt-4.1", roles=ROLES)
    resolver.save(ADMIN, {"assistant.enabled": "an"}, roles=ROLES)
    seen = {}

    def transport(payload, *, api_key, timeout):
        seen["api_key"] = api_key
        seen["model"] = payload["model"]
        return {"choices": [{"message": {"content": "ok"}}]}

    service = make_service(resolver, object(), split=lambda answer: (answer, []), openai_transport=transport)
    assert service._generate(system_instruction="s", messages=[{"role": "user", "content": "q"}], max_tokens=8) == "ok"
    assert seen == {"api_key": KEY, "model": "gpt-4.1"}


def test_the_service_calls_the_openai_connection_the_customer_chose(resolver):
    resolver.save(ADMIN, {"assistant.enabled": "an", "assistant.provider": "openai",
                          "assistant.openai_api_key": KEY}, roles=ROLES)
    seen = {}

    def transport(payload, *, api_key, timeout):
        seen["payload"] = payload
        seen["api_key"] = api_key
        seen["timeout"] = timeout
        return {"choices": [{"message": {"content": "ok"}}]}

    service = make_service(resolver, object(), split=lambda answer: (answer, []), openai_transport=transport)
    assert service._generate(system_instruction="Regeln", messages=[{"role": "user", "content": "Frage?"}],
                             max_tokens=20) == "ok"
    assert seen["api_key"] == KEY and seen["timeout"] == 60.0
    assert seen["payload"]["model"] == "gpt-4.1"
    assert KEY not in json.dumps(seen["payload"])


# --- the page ------------------------------------------------------------------------------------------------


def test_only_an_administrator_manages_the_connections(resolver):
    member = _page(resolver, MEMBER)
    assert member.get("/api/settings/assistant/backends").status_code == 403
    assert member.post("/api/settings/assistant/backends/openai/models",
                       json={"id": "gpt-4.1-nano"}).status_code == 403
    admin = _page(resolver, ADMIN)
    listed = admin.get("/api/settings/assistant/backends")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.get_json()["backends"]] == ["anthropic", "openai"]
    added = admin.post("/api/settings/assistant/backends/openai/models",
                       json={"id": "gpt-4.1-nano", "label": "Nano"})
    assert added.status_code == 200 and "gpt-4.1-nano" in _ids(added.get_json(), "openai")
    assert KEY not in added.get_data(as_text=True)
    renamed = admin.patch("/api/settings/assistant/backends/openai/models/gpt-4.1-nano", json={"label": "Klein"})
    nano = next(model for model in renamed.get_json()["backends"][1]["models"] if model["id"] == "gpt-4.1-nano")
    assert nano["label"] == "Klein"
    removed = admin.delete("/api/settings/assistant/backends/openai/models/gpt-4.1-nano")
    assert "gpt-4.1-nano" not in _ids(removed.get_json(), "openai")


def test_a_typed_key_is_tested_and_never_echoed(resolver, caplog):
    caplog.set_level(logging.DEBUG)
    seen = {}

    def transport(payload, *, api_key, timeout):
        seen["api_key"] = api_key
        seen["payload"] = payload
        return {"choices": [{"message": {"content": "ok"}}]}

    response = _page(resolver, ADMIN, transport).post(
        "/api/settings/assistant/backends/openai/test", json={"api_key": KEY})
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    assert seen["api_key"] == KEY
    assert "Verbindungstest" in seen["payload"]["messages"][1]["content"]
    assert KEY not in response.get_data(as_text=True) and KEY not in caplog.text


def test_the_page_says_when_openai_is_chosen_without_a_key(resolver):
    resolver.save(ADMIN, {"assistant.provider": "openai"}, roles=ROLES)
    problems = _page(resolver, ADMIN).get("/api/settings/platform").get_json()["problems"]
    assert problems["assistant.openai_api_key"] == providers.OPENAI_KEY_MISSING_TEXT
    assert KEY not in json.dumps(problems)


class _Response:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload
