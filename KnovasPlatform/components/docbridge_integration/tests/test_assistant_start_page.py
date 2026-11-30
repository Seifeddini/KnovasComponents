"""PMVP-27, the builder's own tests beside the frozen acceptance test: what the order left to the builder or the
coordinator settled after the freeze, and the parts of the model's way the acceptance test does not reach.

- A model sent while the provider is ``knovas`` (no picker) is refused with 400, as a model that is not allowed
  (the coordinator, 2026-11-30); an empty one counts as none sent.
- The refusal: 400, the question back in the box, nothing asked, the value sent in no log line.
- ``assistant.models`` is stored canonically (``a, b``: repeats dropped, the order kept); an empty value removes it.
- ``providers.model_choice``: the allowed list and the default for each provider (O-5); a deployment's pin with a name
  that is not a model is left out.
- "Verbindung testen" of ``knovas_llm`` lists the gateway's models as plain names (the coordinator, 2026-11-30).
- The confirmation part (``_parts.html`` ``confirm_dialog``) and its script.

Work order docs/platform-mvp/work-orders/PMVP-27.md. This file is ASCII-only: umlauts are \\u escapes.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

import conftest  # noqa: E402
from assistant import providers  # noqa: E402
from assistant.service import Passage, Reply, Sentence  # noqa: E402
from web_interface import assistant_routes  # noqa: E402

pytestmark = pytest.mark.skipif(not conftest.platform_db_reachable(),
                                reason="No PostgreSQL at the identity test DSN")

WEB = Path(__file__).resolve().parents[1] / "src" / "web_interface"
QUESTION = "Wer hat den Mietvertrag Seefeldstrasse unterschrieben?"
OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"


@pytest.fixture(autouse=True)
def settings_key(monkeypatch):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("PLATFORM_SETTINGS_KEY", Fernet.generate_key().decode())
    for name in ("ASSISTANT_MODEL", "ASSISTANT_MODELS", "ASSISTANT_KNOVAS_LLM_MODELS", "ASSISTANT_KNOVAS_LLM_MODEL",
                 "ASSISTANT_MODE"):
        monkeypatch.delenv(name, raising=False)


class FakeService:
    def __init__(self):
        self.calls = []

    def answer(self, question, history=(), *, search_text=None):
        self.calls.append(question)
        return Reply(status="answered", sentences=[Sentence(text="Frau Muster.", refs=(1,), quote="Muster")],
                     passages=[Passage(number=1, pointer="a.pdf", title="a.pdf", page=1, text="Muster")], removed=0)


@pytest.fixture
def service(workbench_app):
    fake = FakeService()
    workbench_app.extensions[assistant_routes.EXTENSION]["service"] = lambda: fake
    return fake


def _provider(monkeypatch, name):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", name)


def _settings(client, values, expect=200):
    response = client.post("/api/settings/platform", json={"values": values})
    assert response.status_code == expect, response.get_data(as_text=True)[:300]
    return response.get_json()


def _ask(client, **extra):
    return client.post("/fragen", data={"csrf_token": client._token, "question": QUESTION, **extra})


# --- the coordinator's settlement: a model with the provider knovas ---------------------------------------------


def test_a_model_sent_with_the_provider_knovas_is_refused(member_client, service, platform_db, monkeypatch):
    _provider(monkeypatch, "knovas")
    response = _ask(member_client, model=OPUS)
    assert response.status_code == 400
    assert service.calls == []
    assert platform_db.execute("SELECT count(*) FROM assistant_chats").fetchone()[0] == 0
    assert _ask(member_client).status_code == 303, "without a model the Core answers as before"


def test_an_empty_model_counts_as_none_sent(member_client, service, monkeypatch):
    _provider(monkeypatch, "anthropic")
    assert _ask(member_client, model="").status_code == 303
    assert service.calls == [QUESTION]


def test_the_refusal_logs_no_value_and_keeps_the_question(member_client, service, monkeypatch, caplog):
    _provider(monkeypatch, "anthropic")
    caplog.set_level(logging.DEBUG, logger="web_interface")
    response = _ask(member_client, model="gpt-4o-<script>")
    page = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "Dieses Modell steht nicht zur Auswahl" in page
    assert re.search(r'<textarea[^>]*name="question"[^>]*>' + re.escape(QUESTION) + "</textarea>", page)
    lines = [record.getMessage() for record in caplog.records]
    assert any("model_refused" in line for line in lines)
    assert not [line for line in lines if "gpt-4o" in line or QUESTION in line]
    assert service.calls == []


# --- the setting -------------------------------------------------------------------------------------------------


def test_the_list_is_stored_canonically(admin_client, monkeypatch):
    _provider(monkeypatch, "anthropic")
    body = _settings(admin_client, {"assistant.models": f"  {HAIKU} ,{OPUS}, {HAIKU},, "})
    (entry,) = [e for e in body["settings"] if e["key"] == "assistant.models"]
    assert entry["value"] == f"{HAIKU}, {OPUS}"
    body = _settings(admin_client, {"assistant.models": ""})
    (entry,) = [e for e in body["settings"] if e["key"] == "assistant.models"]
    assert entry["source"] == "default" and not entry["value"]


def test_the_knovas_llm_list_is_offered_to_an_administrator(admin_client, monkeypatch):
    _provider(monkeypatch, "knovas_llm")
    body = admin_client.get("/api/settings/platform").get_json()
    (entry,) = [e for e in body["settings"] if e["key"] == "assistant.knovas_llm_models"]
    assert entry["kind"] == "text" and entry["label"] and "knovas-llm-v1" in entry["help"]


class _Settings:
    def __init__(self, values):
        self.values = values

    def value(self, key):
        return self.values.get(key)


@pytest.mark.parametrize("values, allowed, default", [
    ({"assistant.provider": "knovas"}, (), None),
    ({"assistant.provider": "nonsense"}, (), None),
    ({"assistant.provider": "anthropic"}, (OPUS,), OPUS),
    ({"assistant.provider": "anthropic", "assistant.model": SONNET}, (SONNET,), SONNET),
    ({"assistant.provider": "anthropic", "assistant.models": f"{HAIKU}, {OPUS}"}, (HAIKU, OPUS), OPUS),
    ({"assistant.provider": "anthropic", "assistant.model": OPUS, "assistant.models": f"{SONNET}, {HAIKU}"},
     (SONNET, HAIKU), SONNET),
    ({"assistant.provider": "anthropic", "assistant.models": f"gpt-4o, {HAIKU}"}, (HAIKU,), HAIKU),
    ({"assistant.provider": "anthropic", "assistant.models": "gpt-4o"}, (OPUS,), OPUS),
    ({"assistant.provider": "knovas_llm"}, ("knovas-llm-v1",), "knovas-llm-v1"),
    ({"assistant.provider": "knovas_llm", "assistant.knovas_llm_models": "a-1, knovas-llm-v1, ../x"},
     ("a-1", "knovas-llm-v1"), "knovas-llm-v1"),
])
def test_the_allowed_models_and_the_default(values, allowed, default):
    assert providers.model_choice(_Settings(values)) == (allowed, default)


# --- "Verbindung testen" of knovas_llm lists the gateway's models ------------------------------------------------


class _Gateway:
    def __init__(self, payload):
        self.payload = payload

    def secured_mode(self):
        return True

    def hosted_llm_request(self, method, path, *, bearer, body=None, timeout=None):
        return SimpleNamespace(status_code=200, json=lambda: self.payload)


def test_the_connection_test_lists_the_gateways_models_as_plain_names():
    payload = {"data": [{"id": "knovas-llm-v1"}, {"id": "knovas-llm-v1-large"}, {"id": "<b>x</b>"}, {"id": 3}]}
    result = providers.knovas_llm_connection_test(_Gateway(payload), "key-not-real", "knovas-llm-v1")
    assert result["ok"] is True
    assert result["models"] == ["knovas-llm-v1", "knovas-llm-v1-large"]
    listed = {"data": [{"id": "knovas-llm-v1"}, {"id": "knovas-llm-v1-large"}]}
    missing = providers.knovas_llm_connection_test(_Gateway(listed), "key-not-real", "other-model")
    assert missing["ok"] is False and missing["outcome"] == "model_unknown"
    assert missing["models"] == ["knovas-llm-v1", "knovas-llm-v1-large"]
    other = providers.knovas_llm_connection_test(_Gateway({"status": "ok"}), "key-not-real", "knovas-llm-v1")
    assert other["ok"] is True and "models" not in other


def test_the_settings_page_shows_them_under_the_release_list():
    script = (WEB / "static" / "js" / "platform_settings.js").read_text(encoding="utf-8")
    assert '[data-key="assistant.knovas_llm_models"]' in script
    assert "innerHTML" not in script


# --- the confirmation part -----------------------------------------------------------------------------------------


def test_the_dialog_part_escapes_what_it_is_given(workbench_app):
    with workbench_app.test_request_context():
        parts = workbench_app.jinja_env.get_template("_parts.html").module
        html = str(parts.confirm_dialog("d1", "<b>T</b>", "a & b", "/x", "tok"))
    assert "<b>T</b>" not in html and "&lt;b&gt;T&lt;/b&gt;" in html and "a &amp; b" in html
    assert re.search(r'<dialog class="k-dialog" id="d1"', html)
    assert 'formmethod="dialog"' in html and 'name="csrf_token" value="tok"' in html


def test_the_dialog_script_never_writes_markup_and_never_calls_the_browser():
    script = (WEB / "static" / "js" / "confirm_dialog.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script
    assert "window.confirm" not in script and "alert(" not in script
    assert "showModal" in script and "KnovasConfirm" in script


@pytest.mark.parametrize("template, before", [
    ("builder/_base.html", "js/builder/builder.js"),
    ("ontology.html", "js/point_cloud_mockup.js"),
    ("ask.html", "js/ask.js"),
])
def test_every_page_that_asks_loads_the_dialog_script_first(template, before):
    text = (WEB / "templates" / template).read_text(encoding="utf-8")
    assert "js/confirm_dialog.js" in text
    assert text.index("js/confirm_dialog.js") < text.index(before)
