"""MOCK_LLM_UPSTREAM: the mock plays the hosted language model's entrance (PMVP-26).

On the server the secured gateway relays exactly `POST /llm/v1/chat/completions` and `GET /llm/v1/models` to
LiteLLM. The mock does the same to the upstream the variable names, so the Platform's provider ``knovas_llm`` can
be tried against a LiteLLM in a test environment without changing the Platform.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

MOCK_DIR = Path(__file__).resolve().parents[1]
TESTING = MOCK_DIR / "testing.py"

if not TESTING.is_file():  # pragma: no cover - a checkout without the mock
    pytest.skip("mock_knovas_api/testing.py is not in this checkout", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("knovas_mock_testing", TESTING)
testing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(testing)

ANSWER = {"choices": [{"message": {"role": "assistant", "content": "Antwort"}}],
          "usage": {"prompt_tokens": 7, "completion_tokens": 2}}


@pytest.fixture
def upstream():
    """A stand-in for LiteLLM: records each request, answers what ``reply`` holds."""
    seen, reply = [], {"status": 200, "body": ANSWER}

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                         "body": self.rfile.read(length) if length else b""})
            data = json.dumps(reply["body"]).encode("utf-8")
            self.send_response(reply["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"url": f"http://127.0.0.1:{server.server_port}", "seen": seen, "reply": reply}
    server.shutdown()


def _client():
    return testing.load_mock_app().test_client()


@pytest.mark.parametrize("method, path", [("post", "/llm/v1/chat/completions"), ("get", "/llm/v1/models")])
def test_without_the_variable_both_paths_are_unknown(method, path, monkeypatch):
    monkeypatch.delenv("MOCK_LLM_UPSTREAM", raising=False)
    assert getattr(_client(), method)(path, json={}).status_code == 404


def test_a_chat_request_goes_to_the_upstream_with_its_body_and_key(upstream, monkeypatch):
    monkeypatch.setenv("MOCK_LLM_UPSTREAM", upstream["url"] + "/")
    body = {"model": "test-modell", "messages": [{"role": "user", "content": "Frage"}]}
    answer = _client().post("/llm/v1/chat/completions", json=body,
                            headers={"Authorization": "Bearer sk-tenant", "X-Other": "kept back"})
    assert answer.status_code == 200 and answer.get_json() == ANSWER
    (call,) = upstream["seen"]
    assert call["method"] == "POST" and call["path"] == "/v1/chat/completions"
    assert json.loads(call["body"]) == body
    assert call["headers"]["Authorization"] == "Bearer sk-tenant"
    assert "X-Other" not in call["headers"]


def test_the_models_list_is_relayed(upstream, monkeypatch):
    monkeypatch.setenv("MOCK_LLM_UPSTREAM", upstream["url"])
    upstream["reply"]["body"] = {"data": [{"id": "test-modell"}]}
    answer = _client().get("/llm/v1/models", headers={"Authorization": "Bearer sk-tenant"})
    assert answer.status_code == 200 and answer.get_json() == {"data": [{"id": "test-modell"}]}
    assert upstream["seen"][0]["path"] == "/v1/models"


@pytest.mark.parametrize("status", [401, 429, 500])
def test_the_upstreams_refusal_comes_back_as_it_is(status, upstream, monkeypatch):
    monkeypatch.setenv("MOCK_LLM_UPSTREAM", upstream["url"])
    upstream["reply"].update(status=status, body={"error": {"message": "nein"}})
    answer = _client().post("/llm/v1/chat/completions", json={"model": "m"})
    assert answer.status_code == status and answer.get_json() == {"error": {"message": "nein"}}


def test_an_unreachable_upstream_is_502(monkeypatch):
    monkeypatch.setenv("MOCK_LLM_UPSTREAM", "http://127.0.0.1:9")
    answer = _client().post("/llm/v1/chat/completions", json={"model": "m"})
    assert answer.status_code == 502 and answer.get_json()["error"]["code"] == "llm_upstream_unreachable"


def test_the_request_log_keeps_no_prompt(upstream, monkeypatch):
    monkeypatch.setenv("MOCK_LLM_UPSTREAM", upstream["url"])
    app = testing.load_mock_app()
    app.test_client().post("/llm/v1/chat/completions", json={"messages": [{"content": "Geheim"}]})
    (logged,) = [r for r in testing.mock_state(app).requests if r["path"].startswith("/llm/")]
    assert logged["body"] == b"" and logged["json"] is None
