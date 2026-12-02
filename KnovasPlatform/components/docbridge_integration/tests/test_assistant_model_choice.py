"""PMVP-25 follow-up: the model and the effort a chat of the Knovas Assistent chooses, and the default effort.

The settings hold the defaults (``assistant.model`` or the catalog's selection; ``assistant.effort``, medium). The ask
forms offer the connection's models and, with Claude, the efforts; the server checks what a form sends
(``assistant.choice.resolve``: a value that is not offered is refused with 400 and nothing is asked), passes the
choice to that request only (``core.make_service(..., choice=...)``) and stores it with the chat, so a follow-up keeps
it (migration 0030). A model that takes no effort (Haiku 4.5) is asked without one. No test reaches Anthropic or
OpenAI. ASCII-only.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

pytest.importorskip("flask")

from cryptography.fernet import Fernet  # noqa: E402
from flask import g  # noqa: E402

import conftest  # noqa: E402
import platform_settings as ps  # noqa: E402
from assistant import backends, providers  # noqa: E402
from assistant.choice import Choice, ChoiceRefused, offer, resolve  # noqa: E402
from assistant.core import make_service  # noqa: E402
from assistant.service import Passage, Reply, Sentence  # noqa: E402
from test_assistant_backends import ADMIN, KEY, ROLES, _Config, _MemoryStore  # noqa: E402
from test_assistant_brain_graph import FakeAnthropic, message, text  # noqa: E402
from web_interface import assistant_routes  # noqa: E402

needs_db = pytest.mark.skipif(not conftest.platform_db_reachable(), reason="No PostgreSQL for the Platform's tests")

CONFIG = Path(__file__).resolve().parents[1] / "config" / "config.yaml"
OLD = "claude-haiku-4-5"


@pytest.fixture(autouse=True)
def no_real_anthropic(monkeypatch):
    def refuse(**kwargs):
        raise AssertionError("a test tried to build a real Anthropic client")

    monkeypatch.setattr(providers, "_sdk_client", refuse)


@pytest.fixture
def resolver(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    store = _MemoryStore()
    found = ps.Resolver(_Config(path), tenant="tenant-a", store=lambda: store, environ={},
                        box=ps.SecretBox(Fernet.generate_key().decode()))
    found.store = store
    return found


def _claude_on(resolver, **values):
    resolver.save(ADMIN, {"assistant.enabled": "an", "assistant.provider": "anthropic",
                          "assistant.anthropic_api_key": KEY, **values}, roles=ROLES)


def _asked(resolver, choice=None):
    fake = FakeAnthropic(message(text('{"no_answer": true}')))
    service = make_service(resolver, object(), split=lambda answer: (answer, []), anthropic_client=fake,
                           choice=choice)
    service._generate(system_instruction="Regeln", messages=[{"role": "user", "content": "Frage?"}], max_tokens=32)
    return fake.requests[0]


# --- the setting ---------------------------------------------------------------------------------------------------


def test_the_default_effort_is_a_setting_with_exactly_claudes_efforts():
    setting = ps.REGISTRY["assistant.effort"] if isinstance(ps.REGISTRY, dict) else next(
        s for s in ps.REGISTRY if s.key == "assistant.effort")
    assert setting.kind == "choice" and setting.scope == "installation"
    assert tuple(setting.choices) == providers.ANTHROPIC_EFFORTS == ("low", "medium", "high", "xhigh", "max")
    assert setting.fallback == providers.ANTHROPIC_EFFORT == "medium"
    assert '${ASSISTANT_EFFORT:-medium}' in CONFIG.read_text(encoding="utf-8")


def test_the_defaults_come_from_the_settings(resolver):
    _claude_on(resolver, **{"assistant.model": "claude-sonnet-5-5", "assistant.effort": "high"})
    found = offer(resolver)
    assert found.ids() == providers.ANTHROPIC_MODELS and found.model == "claude-sonnet-5-5"
    assert found.efforts == providers.ANTHROPIC_EFFORTS and found.effort == "high"
    assert [m.id for m in found.models if not m.effort] == [OLD]
    assert resolve(found) == Choice(model="claude-sonnet-5-5", effort="high")
    request = _asked(resolver)
    assert request["model"] == "claude-sonnet-5-5" and request["output_config"] == {"effort": "high"}


def test_without_a_saved_effort_it_is_medium_as_before(resolver):
    _claude_on(resolver)
    assert offer(resolver).effort == "medium"
    assert _asked(resolver)["output_config"] == {"effort": "medium"}


def test_nothing_to_choose_with_the_knovas_model_or_the_assistant_off(resolver):
    assert offer(resolver) is None                                       # off by default
    resolver.save(ADMIN, {"assistant.enabled": "an"}, roles=ROLES)       # on, provider knovas
    assert offer(resolver) is None
    assert resolve(None, "claude-opus-5-5", "max") == Choice()             # a form's values change nothing then


def test_openai_offers_its_connections_models_and_no_effort(resolver):
    resolver.save(ADMIN, {"assistant.enabled": "an", "assistant.provider": "openai"}, roles=ROLES)
    found = offer(resolver)
    assert found.ids() == backends.DEFAULT_OPENAI_MODELS and found.efforts == ()
    assert resolve(found, "gpt-4.1-mini") == Choice(model="gpt-4.1-mini", effort="")
    with pytest.raises(ChoiceRefused):
        resolve(found, "gpt-4.1", "high")


def test_a_model_an_administrator_added_is_offered_and_asked(resolver):
    backends.add_model(resolver, ADMIN, "anthropic", model_id="claude-custom-1", label="Eigenes Modell")
    backends.select_model(resolver, ADMIN, "anthropic", "claude-custom-1", roles=ROLES)
    _claude_on(resolver)
    found = offer(resolver)
    assert "claude-custom-1" in found.ids() and found.model == "claude-custom-1"
    assert dict((m.id, m.label) for m in found.models)["claude-custom-1"] == "Eigenes Modell"
    assert _asked(resolver, Choice(model="claude-sonnet-5-5", effort="low"))["model"] == "claude-sonnet-5-5"


# --- what a form may send ------------------------------------------------------------------------------------------


def test_an_unknown_model_or_effort_is_refused(resolver):
    _claude_on(resolver)
    found = offer(resolver)
    for model, effort in (("gpt-4.1", None), ("claude-opus-5-5 ", "turbo"), ("CLAUDE-OPUS-5-5", None),
                          (None, "medium; DROP"), ("claude-opus-5-5", "ultra")):
        with pytest.raises(ChoiceRefused):
            resolve(found, model, effort)


def test_a_missing_field_is_the_chats_choice_while_offered_else_the_default(resolver):
    _claude_on(resolver, **{"assistant.effort": "high"})
    found = offer(resolver)
    stored = Choice(model="claude-haiku-5-5", effort="low")
    assert resolve(found, None, None, stored) == stored
    assert resolve(found, "", "", stored) == stored
    assert resolve(found, None, "max", stored) == Choice(model="claude-haiku-5-5", effort="max")
    assert resolve(found, None, None, Choice(model="claude-gone-1", effort="gone")) == Choice(
        model="claude-opus-5-5", effort="high")


def test_a_model_that_takes_no_effort_is_asked_without_one(resolver):
    _claude_on(resolver)
    found = offer(resolver)
    assert resolve(found, OLD, "max") == Choice(model=OLD, effort="")
    request = _asked(resolver, Choice(model=OLD, effort="max"))
    assert request["model"] == OLD and "output_config" not in request and "fallbacks" not in request


def test_every_claude_path_takes_the_chosen_effort():
    assert providers.model_fields("claude-opus-5-5", effort="xhigh")["output_config"] == {"effort": "xhigh"}
    assert providers.model_fields("claude-opus-5-5", effort="nonsense")["output_config"] == {"effort": "medium"}
    assert providers.model_fields(OLD, effort="max") == {}
    fake = FakeAnthropic(message(text('{"no_answer": true}')))
    providers.make_brain_mcp_ask(api_key=KEY, model="claude-sonnet-5-5", gateway_key="knovas_gw_test-0123456789",
                                 client_factory=fake, effort=lambda: "low")(
        system_instruction="Regeln", messages=[{"role": "user", "content": "Frage"}], max_tokens=1536,
        deadline_at=time.monotonic() + 100, min_seconds=1)
    fake2 = FakeAnthropic(message(text("ok")))
    providers.make_brain_graph_turn(api_key=KEY, model="claude-haiku-5-5", client_factory=fake2, effort="max")(
        system_instruction="Regeln", messages=[{"role": "user", "content": "Frage"}], tools=[],
        tool_choice={"type": "auto"}, max_tokens=1536, deadline_at=time.monotonic() + 100, min_seconds=1)
    assert fake.requests[0]["output_config"] == {"effort": "low"}
    assert fake2.requests[0]["output_config"] == {"effort": "max"}


# --- the pages -----------------------------------------------------------------------------------------------------


QUESTION = "Welche Frist gilt?"
PASSAGES = [Passage(number=1, pointer="mandate/Mietvertrag.pdf", title="Mietvertrag.pdf", page=7,
                    text="Die Frist betraegt drei Monate.", sentence=1)]


class _Service:
    """The assistant as the pages call it; records the choice each answer was built with."""

    def __init__(self):
        self.calls = []

    def answer(self, question, history=(), *, search_text=None):
        self.calls.append(g.get("assistant_choice"))
        return Reply(status="answered", sentences=[Sentence(text="Drei Monate.", refs=(1,), quote="drei Monate")],
                     passages=list(PASSAGES), removed=0)


@pytest.fixture
def claude_on(monkeypatch):
    monkeypatch.setenv(assistant_routes.SWITCH_ENV, "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "anthropic")
    monkeypatch.setenv("ASSISTANT_MODEL", "claude-opus-5-5")
    monkeypatch.setenv("ASSISTANT_EFFORT", "medium")


@pytest.fixture
def service(workbench_app, claude_on):
    fake = _Service()
    workbench_app.extensions[assistant_routes.EXTENSION]["service"] = lambda: fake
    return fake


def _post(client, url, **fields):
    return client._client.post(url, data={"question": QUESTION, "csrf_token": client._token, **fields})


def _chat_id(response):
    assert response.status_code == 303, response.status_code
    return re.search(r"/fragen/([0-9a-f-]{36})", response.headers["Location"]).group(1)


def _selected(page, name):
    select = re.search(rf'<select name="{name}"[^>]*>(.*?)</select>', page, flags=re.S)
    assert select, name
    return re.search(r'<option value="([^"]+)"[^>]*\bselected\b', select.group(1)).group(1)


@needs_db
def test_a_chat_keeps_its_choice_and_a_follow_up_may_change_it(alice_client, service, platform_db):
    chat_id = _chat_id(_post(alice_client, "/fragen", model="claude-sonnet-5-5", effort="high"))
    assert service.calls == [Choice(model="claude-sonnet-5-5", effort="high")]
    row = platform_db.execute("SELECT model, effort FROM assistant_chats WHERE id = %s", (chat_id,)).fetchone()
    assert row == ("claude-sonnet-5-5", "high")
    page = alice_client.get(f"/fragen/{chat_id}").get_data(as_text=True)
    assert _selected(page, "model") == "claude-sonnet-5-5" and _selected(page, "effort") == "high"

    _chat_id(_post(alice_client, f"/fragen/{chat_id}"))                   # a form without the lists: the chat's
    assert service.calls[-1] == Choice(model="claude-sonnet-5-5", effort="high")
    _chat_id(_post(alice_client, f"/fragen/{chat_id}", model="claude-haiku-4-5", effort="max"))
    assert service.calls[-1] == Choice(model="claude-haiku-4-5", effort="")
    row = platform_db.execute("SELECT model, effort FROM assistant_chats WHERE id = %s", (chat_id,)).fetchone()
    assert row == ("claude-haiku-4-5", None)


@needs_db
def test_a_model_or_effort_that_is_not_offered_is_refused_and_nothing_is_asked(alice_client, service, platform_db):
    for fields in ({"model": "gpt-4.1"}, {"effort": "turbo"}, {"model": "<script>"}):
        refused = _post(alice_client, "/fragen", **fields)
        assert refused.status_code == 400
        assert "steht nicht zur Wahl" in refused.get_data(as_text=True)
        assert "&lt;script&gt;" not in refused.get_data(as_text=True).split("<select")[0][-200:]
    assert service.calls == []
    assert platform_db.execute("SELECT count(*) FROM assistant_chats").fetchone()[0] == 0
    chat_id = _chat_id(_post(alice_client, "/fragen"))
    assert _post(alice_client, f"/fragen/{chat_id}", effort="ultra").status_code == 400
    assert len(service.calls) == 1


@needs_db
def test_the_search_page_and_a_new_chat_preselect_the_defaults(alice_client, service, monkeypatch):
    monkeypatch.setenv("ASSISTANT_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("ASSISTANT_EFFORT", "xhigh")
    page = alice_client.get("/").get_data(as_text=True)
    form = page[page.index('id="askForm"'):page.index("</form>", page.index('id="askForm"'))]
    assert _selected(form, "model") == "claude-haiku-5-5" and _selected(form, "effort") == "xhigh"
    assert '<option value="claude-haiku-4-5" data-effort="nein"' in form
    _chat_id(_post(alice_client, "/fragen"))
    assert service.calls == [Choice(model="claude-haiku-5-5", effort="xhigh")]


@needs_db
def test_with_the_knovas_model_no_list_is_drawn_and_nothing_is_chosen(alice_client, service, monkeypatch):
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas")
    page = alice_client.get("/").get_data(as_text=True)
    assert 'name="model"' not in page and 'name="effort"' not in page
    _chat_id(_post(alice_client, "/fragen", model="claude-opus-5-5", effort="max"))
    assert service.calls == [Choice()]


@needs_db
def test_the_real_service_is_built_with_the_requests_choice(workbench_app, claude_on, monkeypatch):
    import assistant.core as core

    seen = {}

    def fake_make_service(settings, client, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(core, "make_service", fake_make_service)
    with workbench_app.test_request_context("/fragen", method="POST"):
        g.assistant_choice = Choice(model="claude-sonnet-5-5", effort="low")
        workbench_app.extensions[assistant_routes.EXTENSION]["service"]()
    assert seen["choice"] == Choice(model="claude-sonnet-5-5", effort="low")


@needs_db
def test_the_default_effort_is_saved_on_the_settings_page_and_audited(identity_client, identity_repo, platform_db,
                                                                     identity_app):
    from identity import audit

    admin = identity_repo.create(email="chef@kanzlei.ch", display_name="Chef", password=conftest.PASSWORD)
    identity_repo.grant_role(admin.id, "admin")
    client = conftest._signed_in(identity_app, "chef@kanzlei.ch")
    saved = client.post("/api/settings/platform", json={"values": {"assistant.effort": "xhigh"}})
    assert saved.status_code == 200, saved.get_json()
    assert identity_app.extensions["platform_settings"].value("assistant.effort") == "xhigh"
    assert client.post("/api/settings/platform", json={"values": {"assistant.effort": "turbo"}}).status_code == 400
    rows = [r for r in audit.recent(platform_db, action="settings.changed") if r["detail"]["key"] == "assistant.effort"]
    assert len(rows) == 1 and rows[0]["detail"]["new"] == "xhigh"
