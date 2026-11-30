"""PMVP-26: the hosted language model's entries on the settings page, and its "Verbindung testen".

The registry (the provider ``knovas_llm``, its key as a secret without any fallback on the environment or a file,
the model's name), what the page says when the provider is chosen without its key or without the installation's
settings key, and "Verbindung testen": administrators only, one ``GET /llm/v1/models`` with the key typed or saved,
over the tenant's certificate, the result in the words the page uses today, the key never echoed or logged.

The requests go to the fake of tests/fake_knovas_llm.py (127.0.0.1); nothing reaches Knovas. ASCII-only.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from flask import Flask

import fake_knovas_llm as fake
import platform_settings as ps
from assistant import providers
from web_interface.settings_routes import create_settings_blueprint

ROLES = ("admin", "approver", "ingestion_manager", "member")
KEY = "knovas-llm-test-not-a-key"
ERROR_BODY = "FEHLERTEXT-DER-GEGENSEITE-31337"
TEST_URL = "/api/settings/platform/test/assistant.knovas_llm_api_key"


class _Config:
    def __init__(self, path: Path):
        self.config_path = str(path)

    def get(self, key, default=None):
        return default


class _MemoryStore:
    def __init__(self):
        self.rows_, self.log = {}, []

    def rows(self, tenant):
        return {k: v for (t, k), v in self.rows_.items() if t in (tenant, "")}

    def put(self, key, tenant, value, user, old=None):
        self.rows_[(tenant, key)] = {"value": value, "secret": None, "updated_by": user.email, "updated_at": "now"}
        self.log.append((key, old, value))

    def put_secret(self, key, tenant, sealed, user):
        self.rows_[(tenant, key)] = {"value": None, "secret": sealed, "updated_by": user.email, "updated_at": "now"}
        self.log.append((key, ps.SECRET_SET, ps.SECRET_SET))

    def clear(self, key, tenant, user, old=None):
        self.rows_.pop((tenant, key), None)
        self.log.append((key, old, None))


class _Person:
    def __init__(self, *roles):
        self.id = "00000000-0000-0000-0000-00000000000" + str(len(roles))
        self.email = f"{'-'.join(roles) or 'niemand'}@example.test"
        self.roles = frozenset(roles)


class _Gate:
    def __init__(self, user):
        self.user = user

    def current_user(self):
        return self.user


ADMIN, MEMBER = _Person("admin"), _Person("member")


def _resolver(tmp_path, environ=None, box=None):
    raw = (Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(raw, encoding="utf-8")
    store = _MemoryStore()
    r = ps.Resolver(_Config(path), tenant="tenant-a", store=lambda: store, environ=environ or {},
                    box=box if box is not None else ps.SecretBox(Fernet.generate_key().decode()))
    r.store = store
    return r


@pytest.fixture
def resolver(tmp_path):
    return _resolver(tmp_path)


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    return fake.make_pki(tmp_path_factory.mktemp("pki"))


@pytest.fixture
def llm(pki):
    server = fake.FakeKnovasLlm(pki)
    yield server
    server.stop()


def _page(resolver, user, client=None):
    app = Flask(__name__)
    app.register_blueprint(create_settings_blueprint(
        resolver, gate=_Gate(user), roles=lambda: list(ROLES), profiles=lambda: [],
        bundle_github=lambda repo: None, repository=lambda: "", make_repo=lambda repo, token: None,
        knovas_client=(lambda: client) if client is not None else None))
    return app.test_client()


def _save(resolver, **values):
    resolver.save(ADMIN, {f"assistant.{k}": v for k, v in values.items()}, roles=ROLES)


# --- the registry -------------------------------------------------------------------------------------


def test_the_provider_is_offered_and_its_two_entries_are_registered():
    assert providers.PROVIDERS == ("knovas", "anthropic", "knovas_llm")
    assert ps.REGISTRY["assistant.provider"].choices == providers.PROVIDERS
    key, model = ps.REGISTRY[providers.SETTING_KNOVAS_LLM_KEY], ps.REGISTRY[providers.SETTING_KNOVAS_LLM_MODEL]
    assert (providers.SETTING_KNOVAS_LLM_KEY, providers.SETTING_KNOVAS_LLM_MODEL) == (
        "assistant.knovas_llm_api_key", "assistant.knovas_llm_model")
    for entry in (key, model):
        assert entry.scope == "installation" and entry.label and entry.help
    assert key.kind == "secret"
    assert key.env == () and key.file_key is None            # no fallback on the environment, none on a file
    assert (model.kind, model.env, model.fallback) == ("text", ("ASSISTANT_KNOVAS_LLM_MODEL",), "knovas-llm-v1")
    assert "knovas_llm" in ps.REGISTRY["assistant.provider"].help
    assert "Pseudonym" in ps.REGISTRY["assistant.provider"].help


def test_the_page_and_the_assistant_name_the_same_entries():
    from web_interface import settings_routes

    assert (settings_routes.KNOVAS_LLM_KEY, settings_routes.KNOVAS_LLM_MODEL) == (
        providers.SETTING_KNOVAS_LLM_KEY, providers.SETTING_KNOVAS_LLM_MODEL)


def test_the_defaults(resolver):
    assert resolver.value("assistant.provider") == "knovas"              # as before
    assert resolver.value("assistant.knovas_llm_model") == "knovas-llm-v1"
    assert resolver.secret("assistant.knovas_llm_api_key") is None


def test_the_provider_can_be_chosen_on_the_page(resolver):
    _save(resolver, provider="knovas_llm")
    assert resolver.value("assistant.provider") == "knovas_llm"
    assert providers.chosen_provider(resolver.value("assistant.provider")) == providers.PROVIDER_KNOVAS_LLM


@pytest.mark.parametrize("name", ["KNOVAS_LLM_API_KEY", "ASSISTANT_KNOVAS_LLM_API_KEY", "ASSISTANT_KNOVAS_LLM_KEY",
                                  "OPENAI_API_KEY", "LITELLM_API_KEY", "ANTHROPIC_API_KEY"])
def test_the_key_never_comes_from_the_environment(tmp_path, name):
    r = _resolver(tmp_path, environ={name: "aus-der-umgebung"})
    assert r.secret("assistant.knovas_llm_api_key") is None
    entry = next(e for e in r.entries() if e["key"] == "assistant.knovas_llm_api_key")
    assert entry["set"] is False and entry["pinned"] is False


def test_the_key_is_sealed_audited_as_changed_and_never_shown(resolver, caplog):
    caplog.set_level(logging.DEBUG)
    _save(resolver, knovas_llm_api_key=KEY)
    assert resolver.secret("assistant.knovas_llm_api_key") == KEY
    (row,) = [v for (t, k), v in resolver.store.rows_.items() if k == "assistant.knovas_llm_api_key"]
    assert KEY.encode() not in bytes(row["secret"]) and row["value"] is None
    assert resolver.store.log == [("assistant.knovas_llm_api_key", ps.SECRET_SET, ps.SECRET_SET)]
    entry = next(e for e in resolver.entries() if e["key"] == "assistant.knovas_llm_api_key")
    assert entry["set"] is True and entry["value"] is None
    assert KEY not in json.dumps(resolver.entries()) and KEY not in caplog.text


def test_the_deployment_pins_the_model(tmp_path):
    r = _resolver(tmp_path, environ={"ASSISTANT_KNOVAS_LLM_MODEL": "knovas-llm-v2"})
    assert r.value("assistant.knovas_llm_model") == "knovas-llm-v2" and r.effective("assistant.knovas_llm_model").pinned
    with pytest.raises(ps.Pinned):
        r.save(ADMIN, {"assistant.knovas_llm_model": "knovas-llm-v3"}, roles=ROLES)


@pytest.mark.parametrize("name", ["zwei worte", "modell;drop", "x" * 101, "-fuehrt", "{\"a\": 1}"])
def test_a_model_name_that_is_not_a_name_is_refused(resolver, name):
    with pytest.raises(ps.SettingError):
        _save(resolver, knovas_llm_model=name)


@pytest.mark.parametrize("name", ["knovas-llm-v1", "knovas-llm-v2", "hosted_vllm/Qwen3-8B", "qwen3:8b", "m.1"])
def test_a_model_name_is_saved(resolver, name):
    _save(resolver, knovas_llm_model=name)
    assert resolver.value("assistant.knovas_llm_model") == name


# --- what the page says -------------------------------------------------------------------------------


def test_the_page_says_when_knovas_llm_is_chosen_without_a_key(resolver):
    page = _page(resolver, ADMIN)
    assert page.get("/api/settings/platform").get_json()["problems"] == {}
    _save(resolver, provider="knovas_llm")
    problems = page.get("/api/settings/platform").get_json()["problems"]
    assert problems == {"assistant.knovas_llm_api_key": providers.KNOVAS_LLM_KEY_MISSING_TEXT}
    assert "knovas_llm" in problems["assistant.knovas_llm_api_key"]
    _save(resolver, knovas_llm_api_key=KEY)
    body = page.get("/api/settings/platform")
    assert body.get_json()["problems"] == {} and KEY not in body.get_data(as_text=True)


def test_the_anthropic_key_does_not_stand_in_for_this_one(resolver):
    _save(resolver, provider="knovas_llm", anthropic_api_key="sk-ant-test-not-a-key")
    assert providers.settings_problems(resolver) == {
        "assistant.knovas_llm_api_key": providers.KNOVAS_LLM_KEY_MISSING_TEXT}


def test_the_page_says_when_the_installation_has_no_settings_key(tmp_path):
    r = _resolver(tmp_path, environ={"ASSISTANT_PROVIDER": "knovas_llm"}, box=ps.SecretBox(None))
    problems = providers.settings_problems(r)
    assert problems["assistant.provider"] == providers.KNOVAS_LLM_NEEDS_SETTINGS_KEY_TEXT
    assert "PLATFORM_SETTINGS_KEY" in problems["assistant.provider"] and "Pseudonym" in problems["assistant.provider"]


def test_the_other_providers_get_no_new_line(resolver):
    assert providers.settings_problems(resolver) == {}
    _save(resolver, provider="anthropic")
    assert providers.settings_problems(resolver) == {"assistant.anthropic_api_key": providers.KEY_MISSING_TEXT}


def test_the_pages_script_offers_the_connection_test_for_both_keys():
    script = (Path(__file__).resolve().parents[1] / "src" / "web_interface" / "static" / "js"
              / "platform_settings.js").read_text(encoding="utf-8")
    assert "'assistant.anthropic_api_key', 'assistant.knovas_llm_api_key'" in script
    assert "CONNECTION_TESTS.includes(s.key) ? 'Verbindung testen'" in script


# --- "Verbindung testen" ------------------------------------------------------------------------------


def test_only_an_administrator_tests_the_connection(resolver, llm):
    client = fake.real_client(llm)
    assert _page(resolver, MEMBER, client).post(TEST_URL, json={"value": KEY}).status_code == 403
    assert _page(resolver, None, client).post(TEST_URL, json={"value": KEY}).status_code == 401
    assert llm.requests == []


def test_the_typed_key_is_tested_with_one_request_for_the_models_and_never_echoed(resolver, llm, caplog):
    caplog.set_level(logging.DEBUG)
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": f"  {KEY} "})
    assert r.status_code == 200
    # PMVP-27: the answer also names the gateway's models, as plain names (listed under assistant.knovas_llm_models).
    assert r.get_json() == {"ok": True, "message": "funktioniert", "model": "knovas-llm-v1", "models": ["knovas-llm-v1"]}
    (sent,) = llm.requests
    assert (sent.method, sent.path, sent.raw) == ("GET", "/llm/v1/models", b"")       # no text is sent
    assert sent.headers["authorization"] == f"Bearer {KEY}" and sent.client_cn == fake.TENANT
    assert KEY not in r.get_data(as_text=True) and KEY not in caplog.text
    assert "connection test knovas_llm ok" in caplog.text


def test_without_a_typed_key_the_saved_one_is_tested(resolver, llm):
    _save(resolver, knovas_llm_api_key=KEY)
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={})
    assert r.get_json()["ok"] is True and llm.requests[0].headers["authorization"] == f"Bearer {KEY}"


def test_without_any_key_nothing_is_called(resolver, llm):
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": ""})
    assert r.get_json() == {"ok": False, "error": "kein Schl\u00fcssel gesetzt", "outcome": "no_key"}
    assert llm.requests == []


@pytest.mark.parametrize("status, error, outcome", [
    (401, "Schl\u00fcssel abgelehnt", "key_refused"),
    (403, "Schl\u00fcssel abgelehnt (HTTP 403)", "key_refused"),
    (429, "ausgelastet, bitte gleich noch einmal versuchen", "busy"),
    (500, "Fehler des Knovas LLM (HTTP 500)", "error"),
    (503, "Fehler des Knovas LLM (HTTP 503)", "error"),
    (404, "Fehler des Knovas LLM (HTTP 404)", "error"),
])
def test_a_refusal_is_said_in_the_pages_words_and_nothing_of_the_answer_is_shown(resolver, llm, caplog, status,
                                                                               error, outcome):
    caplog.set_level(logging.DEBUG)
    llm.models = fake.Answer(status=status, payload={"error": ERROR_BODY})
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": KEY})
    assert r.get_json() == {"ok": False, "error": error, "outcome": outcome}
    assert len(llm.requests) == 1                             # one request, no retry
    assert ERROR_BODY not in r.get_data(as_text=True)
    assert ERROR_BODY not in caplog.text and KEY not in caplog.text
    assert f"connection test knovas_llm {outcome}" in caplog.text


def test_the_words_are_todays_where_today_has_any():
    assert providers.TEST_TEXTS["ok"] == "funktioniert"
    for outcome in ("no_key", "key_refused", "busy", "no_connection", "model_unknown"):
        assert outcome in providers.TEST_TEXTS


def test_no_connection_says_so(resolver, pki):
    server = fake.FakeKnovasLlm(pki)
    gone = fake.real_client(server)
    server.stop()
    r = _page(resolver, ADMIN, gone).post(TEST_URL, json={"value": KEY})
    assert r.get_json() == {"ok": False, "error": "keine Verbindung", "outcome": "no_connection"}


def test_a_model_the_list_does_not_name_says_so(resolver, llm):
    llm.models = fake.Answer(payload=fake.models_payload("ein-anderes-modell"))
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": KEY})
    # PMVP-27: both answers name the gateway's models (shown under assistant.knovas_llm_models).
    assert r.get_json() == {"ok": False, "error": "dieses Modell wird nicht angeboten", "outcome": "model_unknown",
                            "models": ["ein-anderes-modell"]}
    _save(resolver, knovas_llm_model="ein-anderes-modell")
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": KEY})
    assert r.get_json() == {"ok": True, "message": "funktioniert", "model": "ein-anderes-modell",
                            "models": ["ein-anderes-modell"]}


@pytest.mark.parametrize("answer", [fake.Answer(raw=b"kein JSON"), fake.Answer(payload={"data": []}),
                                    fake.Answer(payload={"models": ["x"]}), fake.Answer(payload=["x"]),
                                    fake.Answer(payload={"data": [{"name": "x"}]})])
def test_a_list_of_another_shape_says_nothing_against_the_model(resolver, llm, answer):
    """The answer's shape is not final on the other side: only a list that names models can say one is missing."""
    llm.models = answer
    r = _page(resolver, ADMIN, fake.real_client(llm)).post(TEST_URL, json={"value": KEY})
    assert r.get_json()["ok"] is True


def test_without_a_certificate_the_test_says_so_and_calls_nothing(resolver, llm):
    from knovas_client import KnovasAPIClient

    legacy = KnovasAPIClient(config_loader=fake.StubConfig({
        "api.base_url": "http://127.0.0.1:9", "api.rate_limit.requests_per_second": 0}))
    for client in (legacy, None):
        r = _page(resolver, ADMIN, client).post(TEST_URL, json={"value": KEY})
        assert r.get_json() == {"ok": False, "error": "kein Zertifikat eingerichtet (gesicherte Knovas-API)",
                                "outcome": "no_certificate"}
    assert llm.requests == []


def test_the_test_sends_no_pseudonym_and_no_assertion(resolver, llm):
    client = fake.real_client(llm)

    class _Broker:
        def current_user(self):
            raise AssertionError("the connection test asked who is signed in")

        def assertion_for(self, user):
            raise AssertionError("the connection test asked for an assertion")

    client.attach_principal_broker(_Broker())
    _page(resolver, ADMIN, client).post(TEST_URL, json={"value": KEY})
    (sent,) = llm.requests
    assert sent.raw == b"" and "?" not in sent.path
    assert not [name for name in sent.headers if "signature" in name or "assertion" in name]


def test_the_anthropic_test_is_as_it_was(resolver):
    """The other key's test still goes to Claude's fake and nowhere near the hosted model."""
    from test_assistant_providers import FakeAnthropic

    claude = FakeAnthropic()
    app = Flask(__name__)
    app.register_blueprint(create_settings_blueprint(
        resolver, gate=_Gate(ADMIN), roles=lambda: list(ROLES), profiles=lambda: [],
        bundle_github=lambda repo: None, repository=lambda: "", make_repo=lambda repo, token: None,
        anthropic_client=claude))
    r = app.test_client().post("/api/settings/platform/test/assistant.anthropic_api_key",
                               json={"value": "sk-ant-test-not-a-key"})
    assert r.get_json()["ok"] is True and len(claude.requests) == 1
