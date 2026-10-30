"""Chat: the page, its API and the client call behind it.

Off by default, and off means off: no navigation entry, the page goes back to
the search and the API refuses. On, /api/chat turns Deep Chat's body into
Knovas' /secured/llm/generate body and the answer back into Deep Chat's.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import requests

pytest.importorskip("flask")

from test_knovas_client_hardening import FakeSession, make_secured_client  # noqa: E402

TESTING_PATH = Path(__file__).resolve().parents[3] / "mock_knovas_api" / "testing.py"


def _app(tmp_path, monkeypatch, *, chat: str | None):
    monkeypatch.setenv("WEB_SECRET_KEY", "test-secret-key-for-chat")
    if chat is None:
        monkeypatch.delenv("CHAT_ENABLED", raising=False)
    else:
        monkeypatch.setenv("CHAT_ENABLED", chat)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        'web:\n'
        '  secret_key: "${WEB_SECRET_KEY}"\n'
        '  chat_enabled: "${CHAT_ENABLED:-false}"\n'
        '  login:\n'
        '    enabled: false\n'
        'identity:\n'
        '  enabled: false\n'
        'api:\n'
        '  base_url: "http://example.test"\n',
        encoding="utf-8",
    )
    from conftest import DummyFileHandler, DummyKnovasClient
    from web_interface import app as web_app

    monkeypatch.setattr(web_app, "KnovasAPIClient", DummyKnovasClient)
    monkeypatch.setattr(web_app, "AutoDocFileHandler", DummyFileHandler)
    flask_app = web_app.create_app(str(config_path))
    flask_app.config.update(TESTING=True)
    return flask_app.test_client(), DummyKnovasClient.last_instance


def _csrf(client):
    client.get("/")
    with client.session_transaction() as sess:
        return sess["csrf_token"]


class Generate:
    """Stands in for KnovasAPIClient.llm_generate."""

    def __init__(self, answer=None, error=None):
        self.answer = answer if answer is not None else {"content": "Antwort", "model": "m"}
        self.error = error
        self.calls = []

    def __call__(self, messages, timeout=None):
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        return self.answer


def _http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status}", response=response)


class TestChatOff:
    def test_it_is_off_by_default(self, tmp_path, monkeypatch):
        client, _ = _app(tmp_path, monkeypatch, chat=None)
        assert 'href="/chat"' not in client.get("/").data.decode("utf-8")
        assert client.get("/chat").status_code in (301, 302)

    def test_its_api_is_refused(self, tmp_path, monkeypatch):
        client, knovas = _app(tmp_path, monkeypatch, chat="false")
        knovas.llm_generate = generate = Generate()
        response = client.post("/api/chat", headers={"X-CSRF-Token": _csrf(client)},
                               json={"messages": [{"role": "user", "text": "Hallo"}]})
        assert response.status_code == 404
        assert generate.calls == []


class TestChatOn:
    def test_navigation_and_page(self, tmp_path, monkeypatch):
        client, _ = _app(tmp_path, monkeypatch, chat="true")
        assert 'href="/chat"' in client.get("/").data.decode("utf-8")
        page = client.get("/chat")
        assert page.status_code == 200
        html = page.data.decode("utf-8")
        assert "vendor/deep-chat-2.5.1.bundle.js" in html
        assert 'aria-current="page"' in html

    def test_a_post_without_csrf_token_is_refused(self, tmp_path, monkeypatch):
        client, knovas = _app(tmp_path, monkeypatch, chat="true")
        knovas.llm_generate = generate = Generate()
        response = client.post("/api/chat", json={"messages": [{"role": "user", "text": "Hallo"}]})
        assert response.status_code == 403
        assert generate.calls == []

    def test_the_conversation_goes_to_knovas_and_the_answer_comes_back(self, tmp_path, monkeypatch):
        client, knovas = _app(tmp_path, monkeypatch, chat="true")
        knovas.llm_generate = generate = Generate({"content": "Guten Tag", "model": "m"})
        response = client.post(
            "/api/chat",
            headers={"X-CSRF-Token": _csrf(client)},
            json={"messages": [
                {"role": "user", "text": "Hallo"},
                {"role": "ai", "text": "Wie kann ich helfen?"},
                {"role": "user", "files": [{"name": "a.pdf"}]},
                {"role": "user", "text": "Fasse zusammen"},
            ]},
        )
        assert response.status_code == 200
        assert response.get_json() == {"text": "Guten Tag"}
        assert generate.calls == [[
            {"role": "user", "content": "Hallo"},
            {"role": "assistant", "content": "Wie kann ich helfen?"},
            {"role": "user", "content": "Fasse zusammen"},
        ]]

    def test_a_long_chat_sends_its_last_32_turns(self, tmp_path, monkeypatch):
        client, knovas = _app(tmp_path, monkeypatch, chat="true")
        knovas.llm_generate = generate = Generate()
        turns = [{"role": "user" if i % 2 == 0 else "ai", "text": f"t{i}"} for i in range(41)]
        client.post("/api/chat", headers={"X-CSRF-Token": _csrf(client)}, json={"messages": turns})
        sent = generate.calls[0]
        assert len(sent) == 32
        assert sent[-1] == {"role": "user", "content": "t40"}

    @pytest.mark.parametrize("body", [
        None,
        {"messages": "Hallo"},
        {"messages": []},
        {"messages": [{"role": "user", "text": "Hallo"}, {"role": "ai", "text": "Antwort"}]},
    ])
    def test_an_unusable_body_is_refused_before_knovas(self, tmp_path, monkeypatch, body):
        client, knovas = _app(tmp_path, monkeypatch, chat="true")
        knovas.llm_generate = generate = Generate()
        response = client.post("/api/chat", headers={"X-CSRF-Token": _csrf(client)}, json=body)
        assert response.status_code == 400
        assert "error" in response.get_json()
        assert generate.calls == []

    @pytest.mark.parametrize("error, says", [
        (_http_error(503), "nicht erreichbar"),
        (_http_error(400), "zu lang"),
        (_http_error(500), "nicht erzeugt"),
        (requests.ConnectionError("boom"), "nicht erzeugt"),
    ])
    def test_a_failure_reads_as_a_german_error(self, tmp_path, monkeypatch, error, says):
        client, knovas = _app(tmp_path, monkeypatch, chat="true")
        knovas.llm_generate = Generate(error=error)
        response = client.post("/api/chat", headers={"X-CSRF-Token": _csrf(client)},
                               json={"messages": [{"role": "user", "text": "Hallo"}]})
        assert response.status_code == 502
        assert says in response.get_json()["error"]
        assert "boom" not in response.get_json()["error"]


class TestClientLlmGenerate:
    def test_against_the_mock(self):
        if not TESTING_PATH.is_file():
            pytest.skip("mock_knovas_api is not in this checkout")
        testing = importlib.util.module_from_spec(
            importlib.util.spec_from_file_location("knovas_mock_testing", TESTING_PATH))
        testing.__spec__.loader.exec_module(testing)
        client = make_secured_client(base_url="https://knovas.test")
        client._session = testing.WsgiSession(testing.load_mock_app())

        answer = client.llm_generate([{"role": "user", "content": "Hallo"}])
        assert answer["status"] == "success"
        assert "Mock-Antwort" in answer["content"]

        with pytest.raises(requests.HTTPError) as refused:
            client.llm_generate([{"role": "system", "content": "x"}])
        assert refused.value.response.status_code == 400

    def test_a_timeout_is_not_retried(self):
        """Billed per token: a retry would bill the same answer twice."""
        calls = []

        def responder(method, url, **kw):
            calls.append((method, url, kw.get("timeout")))
            raise requests.exceptions.ReadTimeout("slow")

        client = make_secured_client(base_url="https://knovas.test")
        client._session = FakeSession(responder)
        with pytest.raises(requests.exceptions.ReadTimeout):
            client.llm_generate([{"role": "user", "content": "Hallo"}], timeout=120)
        assert calls == [("POST", "https://knovas.test/secured/llm/generate", 120)]
