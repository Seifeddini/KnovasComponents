"""PMVP-26: the Knovas Assistent through the language model Knovas hosts (assistant.providers, provider knovas_llm).

The other side is not built yet, so every call here goes to a fake: a real HTTPS server on 127.0.0.1 that requires
a client certificate (tests/fake_knovas_llm.py), reached by the real ``KnovasAPIClient``. What is pinned:

- the request: the route, the tenant's certificate, the key as ``Authorization: Bearer``, the ordered body with the
  person's pseudonym as ``user``, and nothing about the person beyond it: no principal assertion, no actor, no
  signature header, whoever is signed in;
- the answer: the text without ``<think>`` blocks; its usage handed on once;
- the errors: 429 busy, everything else failed, with a reason code and the status, never the answer's text; never
  retried; the answer's deadline;
- what is never sent: without a key, a pseudonym or a certificate;
- the logs: one line per call, and no key, question, passage, answer or pseudonym in any line at DEBUG;
- the whole service with ``assistant.provider = knovas_llm`` (the order's first acceptance point), and that the
  providers ``knovas`` and ``anthropic`` use neither the pseudonym nor the usage count.

Nothing here reaches Knovas, Anthropic or any address but 127.0.0.1. This file is ASCII-only.
"""
from __future__ import annotations

import contextlib
import json
import logging
import time
import types
from pathlib import Path

import pytest
import requests
from cryptography.fernet import Fernet

import fake_knovas_llm as fake
import platform_settings as ps
from assistant import core, providers
from assistant.core import Deadline, make_service
from assistant.errors import CoreBusy, CoreFailed
from assistant.service import BUSY_TEXT, FAILED_TEXT, AssistantService
from experiments.search import SearchIntegration
from identity.assertion import AssertionVerifier
from identity.broker_key import load_or_create_signer, public_pem
from identity.pseudonyms import pseudonym_of
from knovas_client import ACTOR_FIELD, ASSERTION_FIELD, HOSTED_LLM_PATHS, KnovasAPIClient, _route_name

KEY = "knovas-llm-test-not-a-key"                 # obviously fake; never a real key in a test
USER_ID = "44444444-4444-4444-4444-444444444444"
OTHER_ID = "55555555-5555-5555-5555-555555555555"
SECRET = bytes(range(32))
PSEUDONYM = pseudonym_of(SECRET, USER_ID)
QUESTION = "Welche Kuendigungsfrist gilt im Mandat Hardturm?"
PASSAGE_1 = "Die Kuendigungsfrist betraegt drei Monate zum Monatsende."
PASSAGE_2 = "Die Frist beginnt mit dem Zugang der Kuendigung."
ERROR_BODY = "FEHLERTEXT-DER-GEGENSEITE-31337"


def st(statement, source, quote):
    return json.dumps({"statement": statement, "source": source, "quote": quote})


STATEMENT_1 = st("Die Kuendigungsfrist betraegt drei Monate.", 1, "Kuendigungsfrist betraegt drei Monate")
STATEMENT_2 = st("Sie beginnt mit dem Zugang der Kuendigung.", 2, "beginnt mit dem Zugang der Kuendigung")
ANSWER = STATEMENT_1 + "\n" + STATEMENT_2
THINKING = "GEDANKEN-DES-MODELLS-4711"
#: Everything no log line may hold (the order's rule), plus the other side's error text.
NEVER_LOGGED = (KEY, QUESTION, PASSAGE_1, PASSAGE_2, "Kuendigungsfrist", "drei Monate", THINKING, PSEUDONYM,
                USER_ID, ERROR_BODY)
MESSAGES = [{"role": "user", "content": "Frage?"}]


def _hit(pointer, snippet):
    return {"pointer": pointer, "cosine_similarity": 0.8, "snippet": snippet,
            "top_chunks": [{"chunk_uuid": f"c-{pointer}", "page_number": 4, "sentence_number": 9,
                            "snippet": snippet}]}


HITS = [_hit("Mandate/Hardturm/vertrag.pdf", PASSAGE_1), _hit("Mandate/Hardturm/brief.pdf", PASSAGE_2)]


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    return fake.make_pki(tmp_path_factory.mktemp("pki"))


@pytest.fixture
def llm(pki):
    server = fake.FakeKnovasLlm(pki)
    server.chat = fake.Answer(payload=fake.chat_payload(ANSWER))
    yield server
    server.stop()


@pytest.fixture
def client(llm):
    return fake.real_client(llm)


class _Usage:
    """Stands in for the usage count: records every call."""

    def __init__(self, error=None):
        self.calls, self.error = [], error

    def __call__(self, **counted):
        self.calls.append(counted)
        if self.error is not None:
            raise self.error


def _generate(client, **kw):
    kw.setdefault("api_key", KEY)
    kw.setdefault("pseudonym", lambda: PSEUDONYM)
    return providers.make_knovas_llm_generate(client, **kw)


def _call(generate, *, messages=None, max_tokens=1536, system="Regeln"):
    return generate(system_instruction=system, messages=messages or MESSAGES, max_tokens=max_tokens)


def _lines(caplog):
    """The provider's own line of each call."""
    return [r.getMessage() for r in caplog.records
            if r.name == "assistant.providers" and "knovas_llm model=" in r.getMessage()]


# --- the request --------------------------------------------------------------------------------------


def test_the_request_is_the_ordered_shape_and_nothing_else(llm, client):
    history = [{"role": "user", "content": "Erste Frage?"}, {"role": "assistant", "content": "Erste Antwort."},
               {"role": "user", "content": "Frage?", "extra": "never sent"}]
    _call(_generate(client), messages=history, max_tokens=900)
    (sent,) = llm.requests
    assert (sent.method, sent.path) == ("POST", "/llm/v1/chat/completions")
    assert sent.body == {
        "model": "knovas-llm-v1",
        "messages": [{"role": "system", "content": "Regeln"},
                     {"role": "user", "content": "Erste Frage?"},
                     {"role": "assistant", "content": "Erste Antwort."},
                     {"role": "user", "content": "Frage?"}],
        "max_tokens": 900,
        "user": PSEUDONYM,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    assert "stream" not in sent.body and "cache_salt" not in sent.body and "temperature" not in sent.body


def test_the_request_carries_the_certificate_and_the_key(llm, client):
    _call(_generate(client))
    (sent,) = llm.requests
    assert sent.client_cn == fake.TENANT                    # the tenant's client certificate, as on /secured/*
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["content-type"] == "application/json"
    assert "x-api-key" not in sent.headers
    assert not [name for name in sent.headers if "signature" in name or "assertion" in name or "actor" in name]


def test_without_the_client_certificate_the_host_is_not_reached(llm, pki):
    bare = fake.real_client(llm)
    bare._session = requests.Session()                      # no certificate presented
    bare._session.verify = pki.ca_cert
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(bare))
    assert caught.value.reason == "knovas_llm_no_connection" and llm.requests == []


class _Broker:
    """A principal broker that would sign the person into a call: here it must never be asked."""

    def __init__(self):
        self.asked = 0

    def current_user(self):
        self.asked += 1
        return types.SimpleNamespace(id=USER_ID, roles=("member",))

    def assertion_for(self, user):
        self.asked += 1
        return "ASSERTION-OF-THE-PERSON"


def test_no_assertion_no_actor_and_no_person_travel_whoever_is_signed_in(llm, client):
    from identity.agents import AgentPrincipal

    broker = _Broker()
    client.attach_principal_broker(broker)
    principal = AgentPrincipal(agent_id=OTHER_ID, on_behalf_of=USER_ID)
    with client.asserting_for(principal):                   # as the pages run every answer (RB-6)
        _call(_generate(client))
    (sent,) = llm.requests
    assert ASSERTION_FIELD not in sent.body and ACTOR_FIELD not in sent.body
    assert "?" not in sent.path
    assert broker.asked == 0
    everything = sent.raw.decode("utf-8") + json.dumps(sent.headers)
    for hidden in ("ASSERTION-OF-THE-PERSON", USER_ID, OTHER_ID, "principal", "on_behalf_of"):
        assert hidden not in everything
    assert sent.body["user"] == PSEUDONYM


def test_the_clients_own_api_key_is_not_sent(llm, pki):
    legacy = fake.real_client(llm, **{"api.api_key": "LEGACY-CLIENT-KEY", "api.auth_type": "bearer"})
    _call(_generate(legacy))
    (sent,) = llm.requests
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert "LEGACY-CLIENT-KEY" not in json.dumps(sent.headers)


def test_the_certificate_and_its_renewal_are_the_clients(llm, client, pki, monkeypatch):
    checked = []
    monkeypatch.setattr(client, "_ensure_certificate_freshness", lambda: checked.append(1))
    _call(_generate(client))
    assert checked == [1]                                   # the client's own renewal check, once per request
    assert client._session.cert == (pki.client_cert, pki.client_key)
    assert not hasattr(providers, "cert_path")              # no second place for certificates


def test_the_key_and_the_model_are_read_on_every_call(llm, client):
    values = {"key": KEY, "model": "knovas-llm-v1"}
    generate = _generate(client, api_key=lambda: values["key"], model=lambda: values["model"])
    _call(generate)
    values.update(key="zweiter-schluessel", model="knovas-llm-v2")
    _call(generate)
    first, second = llm.requests
    assert (first.headers["authorization"], first.body["model"]) == (f"Bearer {KEY}", "knovas-llm-v1")
    assert (second.headers["authorization"], second.body["model"]) == ("Bearer zweiter-schluessel", "knovas-llm-v2")


def test_an_empty_model_setting_is_the_default_model(llm, client):
    _call(_generate(client, model=lambda: "  "))
    assert llm.requests[0].body["model"] == providers.DEFAULT_KNOVAS_LLM_MODEL == "knovas-llm-v1"


def test_two_people_send_different_pseudonyms_and_one_person_always_the_same(llm, client):
    for person in (USER_ID, OTHER_ID, USER_ID):
        _call(_generate(client, pseudonym=lambda person=person: pseudonym_of(SECRET, person)))
    first, other, again = (r.body["user"] for r in llm.requests)
    assert first == again == PSEUDONYM and other != first
    assert all(len(p) == 64 and p == p.lower() and int(p, 16) >= 0 for p in (first, other))


# --- the answer ---------------------------------------------------------------------------------------


def test_the_answer_is_the_content(llm, client):
    assert _call(_generate(client)) == ANSWER


@pytest.mark.parametrize("content, expected", [
    (f"<think>{THINKING}</think>{ANSWER}", ANSWER),
    (f"<think>\n{THINKING}\nmehr\n</think>\n\n{ANSWER}\n", ANSWER),
    (f"{STATEMENT_1}\n<think>{THINKING}</think>\n{STATEMENT_2}", STATEMENT_1 + "\n\n" + STATEMENT_2),
    (f"<think>a</think><think>{THINKING}</think>{ANSWER}", ANSWER),
    (f"{ANSWER}<think>{THINKING}", ANSWER),                               # cut off inside its thinking
    (f"<think>{THINKING}", ""),
    (f"<think></think>{ANSWER}", ANSWER),
    (ANSWER, ANSWER),
])
def test_a_think_block_never_reaches_the_service(llm, client, content, expected):
    llm.chat = fake.Answer(payload=fake.chat_payload(content))
    got = _call(_generate(client))
    assert got == expected and THINKING not in got and "<think>" not in got


def test_strip_thinking_takes_time_in_proportion_to_the_text():
    text = "<think>" * 200_000                                # no block ever closes
    started = time.monotonic()
    assert providers.strip_thinking(text) == ""
    assert time.monotonic() - started < 2.0


def test_thinking_is_switched_off_in_every_request(llm, client):
    _call(_generate(client))
    assert llm.requests[0].body["chat_template_kwargs"] == {"enable_thinking": False}


# --- usage --------------------------------------------------------------------------------------------


def test_the_usage_of_an_answer_is_counted_once(llm, client):
    usage = _Usage()
    llm.chat = fake.Answer(payload=fake.chat_payload(ANSWER, prompt_tokens=1234, completion_tokens=56))
    _call(_generate(client, record_usage=usage))
    assert usage.calls == [{"provider": "knovas_llm", "model": "knovas-llm-v1", "input_tokens": 1234,
                            "output_tokens": 56}]


@pytest.mark.parametrize("prompt, completion", [(None, None), ("12", 3.5), (-1, True)])
def test_a_count_the_answer_does_not_name_is_zero(llm, client, prompt, completion):
    usage = _Usage()
    llm.chat = fake.Answer(payload=fake.chat_payload(ANSWER, prompt_tokens=prompt, completion_tokens=completion))
    assert _call(_generate(client, record_usage=usage)) == ANSWER
    assert [(c["input_tokens"], c["output_tokens"]) for c in usage.calls] == [(0, 0)]


def test_an_answer_without_usage_still_counts_as_a_request(llm, client):
    usage = _Usage()
    payload = fake.chat_payload(ANSWER)
    del payload["usage"]
    llm.chat = fake.Answer(payload=payload)
    _call(_generate(client, record_usage=usage))
    assert len(usage.calls) == 1


def test_a_count_that_cannot_be_written_does_not_take_the_answer_and_is_reported(llm, client, caplog):
    caplog.set_level(logging.DEBUG)
    usage = _Usage(error=RuntimeError(f"the row was {PSEUDONYM} {QUESTION}"))
    assert _call(_generate(client, record_usage=usage)) == ANSWER
    reported = [r for r in caplog.records if "usage not recorded" in r.getMessage()]
    assert len(reported) == 1 and reported[0].levelno == logging.ERROR
    assert "RuntimeError" in reported[0].getMessage()
    assert PSEUDONYM not in caplog.text and QUESTION not in caplog.text


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_a_failed_call_counts_nothing(llm, client, status):
    usage = _Usage()
    llm.chat = fake.Answer(status=status, payload={"error": ERROR_BODY})
    with pytest.raises((CoreBusy, CoreFailed)):
        _call(_generate(client, record_usage=usage))
    assert usage.calls == []


# --- the errors ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("status, kind, reason", [
    (401, CoreFailed, "knovas_llm_key_refused"),
    (403, CoreFailed, "knovas_llm_forbidden"),
    (400, CoreFailed, "knovas_llm_http_error"),
    (404, CoreFailed, "knovas_llm_http_error"),
    (429, CoreBusy, "knovas_llm_busy"),
    (500, CoreFailed, "knovas_llm_http_error"),
    (502, CoreFailed, "knovas_llm_http_error"),
    (503, CoreFailed, "knovas_llm_http_error"),
    (529, CoreFailed, "knovas_llm_http_error"),
    (302, CoreFailed, "knovas_llm_http_error"),
])
def test_only_429_is_busy_and_every_error_is_a_code_and_a_status(llm, client, status, kind, reason):
    llm.chat = fake.Answer(status=status, payload={"error": {"message": ERROR_BODY}})
    with pytest.raises((CoreBusy, CoreFailed)) as caught:
        _call(_generate(client))
    error = caught.value
    assert type(error) is kind and error.reason == reason and error.status == status
    assert str(error) == f"{reason} (HTTP {status})"
    assert ERROR_BODY not in repr(error) and KEY not in repr(error)
    assert error.__cause__ is None and error.__context__ is None
    assert len(llm.requests) == 1                           # never retried


@pytest.mark.parametrize("answer", [
    fake.Answer(raw=b"<html>kein JSON " + ERROR_BODY.encode() + b"</html>"),
    fake.Answer(payload=["keine", "antwort"]),
    fake.Answer(payload={"choices": []}),
    fake.Answer(payload={"choices": [{"message": {"content": None}}]}),
    fake.Answer(payload={"choices": [{"message": {"content": ["teil"]}}]}),
    fake.Answer(payload={"choices": "x"}),
])
def test_an_answer_that_is_not_the_expected_shape_fails(llm, client, answer):
    llm.chat = answer
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client))
    assert (caught.value.reason, caught.value.status) == ("knovas_llm_malformed", 200)
    assert ERROR_BODY not in repr(caught.value) and len(llm.requests) == 1


def test_a_timeout_fails_as_a_timeout_within_the_time_left(llm, client):
    llm.chat = fake.Answer(payload=fake.chat_payload(ANSWER), delay=3.0)
    ends = time.monotonic() + 0.4
    started = time.monotonic()
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, time_left=lambda: ends - time.monotonic()))
    assert caught.value.reason == "knovas_llm_timeout" and caught.value.status is None
    assert time.monotonic() - started < 2.0                 # by the wall clock, not when the server answers
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert len(llm.requests) == 1


def test_with_no_time_left_nothing_is_sent(llm, client):
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, time_left=lambda: 0.0))
    assert caught.value.reason == "knovas_llm_timeout" and llm.requests == []


def test_no_connection_fails_without_a_retry(pki):
    server = fake.FakeKnovasLlm(pki)
    gone = fake.real_client(server)
    server.stop()
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(gone))
    assert caught.value.reason == "knovas_llm_no_connection" and caught.value.status is None
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_an_error_outside_the_http_library_carries_none_of_its_text():
    class Broken:
        def secured_mode(self):
            return True

        def hosted_llm_request(self, *args, **kwargs):
            raise UnicodeEncodeError("latin-1", f"Bearer {KEY}", 0, 1, "the header holds the key")

    with pytest.raises(CoreFailed) as caught:
        _call(_generate(Broken()))
    assert caught.value.reason == "knovas_llm_error" and KEY not in repr(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


# --- what is never sent -------------------------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "   ", "schl\u00fcssel-mit-umlaut", "zwei teile", "zeile\nzwei", 4711])
def test_without_a_usable_key_nothing_is_sent(llm, client, key):
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, api_key=key))
    assert caught.value.reason == "knovas_llm_key_missing" and llm.requests == []


@pytest.mark.parametrize("person", [
    None, "", USER_ID, "mia@kanzlei.ch", "Mia Muster", PSEUDONYM.upper(), PSEUDONYM[:-1], PSEUDONYM + "0", 4711,
])
def test_without_a_pseudonym_of_the_right_form_nothing_is_sent(llm, client, person):
    """Nobody signed in gives None; an id, an address or a name in its place would be a wiring fault."""
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, pseudonym=lambda: person))
    assert caught.value.reason == "knovas_llm_no_pseudonym" and llm.requests == []


def test_without_a_pseudonym_source_nothing_is_sent(llm, client):
    with pytest.raises(CoreFailed) as caught:
        _call(providers.make_knovas_llm_generate(client, api_key=KEY))
    assert caught.value.reason == "knovas_llm_no_pseudonym" and llm.requests == []


def test_a_pseudonym_that_cannot_be_made_sends_nothing_and_carries_no_text(llm, client):
    def broken():
        raise RuntimeError(f"no secret for {USER_ID}")

    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, pseudonym=broken))
    assert caught.value.reason == "knovas_llm_no_pseudonym" and llm.requests == []
    assert caught.value.__cause__ is None and caught.value.__context__ is None


@pytest.mark.parametrize("model", ["zwei worte", "modell\nzwei", "x" * 101, "-fuehrt"])
def test_a_model_name_that_is_not_a_name_sends_nothing(llm, client, model):
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(client, model=model))
    assert caught.value.reason == "knovas_llm_model_unknown" and llm.requests == []


def test_without_the_secured_api_there_is_no_certificate_and_nothing_is_sent(llm):
    legacy = KnovasAPIClient(config_loader=fake.StubConfig({
        "api.base_url": "http://127.0.0.1:9", "api.customer_id": fake.TENANT,
        "api.rate_limit.requests_per_second": 0, "api.cert_auto_renew_enabled": False}))
    with pytest.raises(CoreFailed) as caught:
        _call(_generate(legacy))
    assert caught.value.reason == "secured_api_required" and llm.requests == []


# --- the client's part --------------------------------------------------------------------------------


def test_the_client_sends_only_the_two_routes_of_the_hosted_model(llm, client):
    assert HOSTED_LLM_PATHS == {("POST", "/llm/v1/chat/completions"), ("GET", "/llm/v1/models")}
    for method, path in (("POST", "/llm/v1/models"), ("GET", "/llm/v1/chat/completions"),
                         ("POST", "/secured/query"), ("POST", "/llm/v1/chat/completions/../../secured/query"),
                         ("DELETE", "/llm/v1/models")):
        with pytest.raises(ValueError):
            client.hosted_llm_request(method, path, bearer=KEY, body={})
    assert llm.requests == []


def test_the_client_refuses_without_the_secured_api(llm):
    legacy = KnovasAPIClient(config_loader=fake.StubConfig({
        "api.base_url": "http://127.0.0.1:9", "api.rate_limit.requests_per_second": 0}))
    with pytest.raises(RuntimeError):
        legacy.hosted_llm_request("GET", "/llm/v1/models", bearer=KEY)


def test_the_client_returns_the_answer_whatever_its_status_and_logs_no_body(llm, client, caplog):
    caplog.set_level(logging.DEBUG)
    llm.chat = fake.Answer(status=500, payload={"error": ERROR_BODY})
    response = client.hosted_llm_request("POST", "/llm/v1/chat/completions", bearer=KEY, body={"user": PSEUDONYM})
    assert response.status_code == 500
    assert ERROR_BODY not in caplog.text and KEY not in caplog.text and PSEUDONYM not in caplog.text


def test_no_answer_names_the_route_and_never_the_address_or_the_key(pki):
    server = fake.FakeKnovasLlm(pki)
    gone = fake.real_client(server)
    address = server.base_url
    server.stop()
    with pytest.raises(requests.exceptions.ConnectionError) as caught:
        gone.hosted_llm_request("POST", "/llm/v1/chat/completions", bearer=KEY, body={"user": PSEUDONYM})
    text = str(caught.value)
    assert text == "Knovas API POST /llm/v1/chat/completions: no answer (ConnectionError)"
    assert address not in text and KEY not in text and caught.value.__cause__ is None


def test_a_log_line_names_these_routes_as_they_are():
    assert _route_name("https://host:8443/llm/v1/chat/completions") == "/llm/v1/chat/completions"
    assert _route_name("/llm/v1/models?x=1") == "/llm/v1/models"


# --- the logs -----------------------------------------------------------------------------------------


@pytest.fixture
def app_log_levels():
    """The loggers as the app holds them at LOG_LEVEL=DEBUG (FU-39, FU-43), and put back afterwards."""
    from web_interface.app import QUIET_LOGGERS, URLLIB3_LOGGERS, _hold_quiet_loggers

    names = ("",) + tuple(QUIET_LOGGERS) + tuple(URLLIB3_LOGGERS)
    saved = {name: logging.getLogger(name).level for name in names}
    logging.getLogger().setLevel(logging.DEBUG)
    _hold_quiet_loggers(logging.DEBUG)
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


def test_the_http_librarys_loggers_stay_at_info_or_above(app_log_levels):
    assert logging.getLogger("urllib3").getEffectiveLevel() >= logging.INFO
    assert logging.getLogger("urllib3.connectionpool").getEffectiveLevel() >= logging.INFO


def test_one_line_per_call_names_the_model_the_tokens_the_time_and_the_outcome(llm, client, caplog):
    caplog.set_level(logging.DEBUG)
    llm.chat = fake.Answer(payload=fake.chat_payload(ANSWER, prompt_tokens=1234, completion_tokens=56))
    _call(_generate(client))
    (line,) = _lines(caplog)
    for part in ("model=knovas-llm-v1", "outcome=ok", "status=200", "prompt_tokens=1234", "completion_tokens=56",
                 " ms="):
        assert part in line
    assert int(line.rsplit("ms=", 1)[1]) >= 0


def _outcomes(llm, pki):
    """Every kind of outcome once: (what the fake answers or None, the generate's extra arguments, the outcome)."""
    return [
        (fake.Answer(payload=fake.chat_payload(f"<think>{THINKING}</think>{ANSWER}")), {}, "ok"),
        (fake.Answer(status=401, payload={"error": ERROR_BODY}), {}, "key_refused"),
        (fake.Answer(status=403, payload={"error": ERROR_BODY}), {}, "forbidden"),
        (fake.Answer(status=400, payload={"error": ERROR_BODY}), {}, "http_error"),
        (fake.Answer(status=429, payload={"error": ERROR_BODY}), {}, "busy"),
        (fake.Answer(status=500, payload={"error": ERROR_BODY}), {}, "http_error"),
        (fake.Answer(status=503, raw=ERROR_BODY.encode()), {}, "http_error"),
        (fake.Answer(raw=ERROR_BODY.encode()), {}, "malformed"),
        (fake.Answer(payload=fake.chat_payload(ANSWER), delay=2.0), {"time_left": "short"}, "timeout"),
        (None, {"api_key": None}, "not_sent"),
        (None, {"pseudonym": lambda: USER_ID}, "not_sent"),
    ]


def test_every_outcome_writes_one_line_and_nothing_of_the_content_or_the_key(llm, client, pki, caplog,
                                                                            app_log_levels):
    """The order's rule: never the key, the question, a passage, the answer or the pseudonym, at any level."""
    caplog.set_level(logging.DEBUG)
    messages = [{"role": "user", "content": f"Numbered passages:\n[1] {PASSAGE_1}\n[2] {PASSAGE_2}\n{QUESTION}"}]
    seen = []
    for answer, extra, outcome in _outcomes(llm, pki):
        caplog.clear()
        if answer is not None:
            llm.chat = answer
        if extra.get("time_left") == "short":
            ends = time.monotonic() + 0.3
            extra = {"time_left": lambda: ends - time.monotonic()}
        with contextlib.suppress(CoreBusy, CoreFailed):
            _call(_generate(client, record_usage=_Usage(), **extra), messages=messages, system=f"Regeln {QUESTION}")
        (line,) = _lines(caplog)
        assert f"outcome={outcome} " in line and "model=knovas-llm-v1" in line and " ms=" in line
        seen.append(outcome)
        for hidden in NEVER_LOGGED:
            assert hidden not in caplog.text, (outcome, hidden)
        for record in caplog.records:
            assert record.exc_info is None, outcome          # no traceback either
    assert set(seen) == {"ok", "key_refused", "forbidden", "http_error", "busy", "malformed", "timeout", "not_sent"}


def test_no_connection_writes_one_line_without_the_address_or_the_key(pki, caplog, app_log_levels):
    caplog.set_level(logging.DEBUG)
    server = fake.FakeKnovasLlm(pki)
    gone = fake.real_client(server)
    address = server.base_url.split("//", 1)[1]
    server.stop()
    with pytest.raises(CoreFailed):
        _call(_generate(gone), messages=[{"role": "user", "content": QUESTION}])
    (line,) = _lines(caplog)
    assert "outcome=no_connection" in line
    for hidden in NEVER_LOGGED + (address,):
        assert hidden not in caplog.text


# --- the whole service --------------------------------------------------------------------------------


class _Config:
    def __init__(self, path: Path):
        self.config_path = str(path)

    def get(self, key, default=None):
        return default


class _MemoryStore:
    """The settings' page layer in memory (what SettingStore does, without a database)."""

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


class _Admin:
    id = "00000000-0000-0000-0000-000000000001"
    email = "admin@example.test"
    roles = frozenset({"admin"})


@pytest.fixture
def settings(tmp_path):
    raw = (Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(encoding="utf-8")
    path = tmp_path / "config.yaml"
    path.write_text(raw, encoding="utf-8")
    store = _MemoryStore()
    resolver = ps.Resolver(_Config(path), tenant="tenant-a", store=lambda: store, environ={},
                           box=ps.SecretBox(Fernet.generate_key().decode()))
    resolver.store = store
    return resolver


def _save(resolver, **values):
    resolver.save(_Admin(), {f"assistant.{k}": v for k, v in values.items()}, roles=("admin",))


@pytest.fixture
def split():
    return SearchIntegration(settings=types.SimpleNamespace(pointer_prefix="experiments"),
                             connection=lambda: None, current_user=lambda: None, enabled=False).split


class _Signer:
    """The Platform's broker as the client asks it: signs the person into the Core's search."""

    def __init__(self, key_dir):
        self._signer = load_or_create_signer(key_dir)

    def current_user(self):
        return types.SimpleNamespace(id=USER_ID, roles=("member",))

    def assertion_for(self, user):
        return self._signer.mint(subject=str(user.id), tenant=fake.TENANT, groups=["litigation"],
                                 roles=list(user.roles))


@pytest.fixture
def key_dir(tmp_path):
    path = tmp_path / "broker"
    path.mkdir()
    return path


@pytest.fixture
def signed_client(llm, key_dir):
    client = fake.real_client(llm)
    client.attach_principal_broker(_Signer(key_dir))
    return client


def _on(settings, **more):
    _save(settings, enabled="an", provider="knovas_llm", knovas_llm_api_key=KEY, **more)


def test_with_knovas_llm_the_assistant_answers_a_question_against_the_fake_server(llm, signed_client, settings,
                                                                                  split, key_dir):
    """The order's first acceptance point: the request carries the certificate, the key and the pseudonym, but no
    assertion; the search before it is the person's own, with the assertion."""
    _on(settings)
    llm.hits = HITS
    llm.chat = fake.Answer(payload=fake.chat_payload(f"<think>{THINKING}</think>\n{ANSWER}",
                                                     prompt_tokens=1500, completion_tokens=90))
    usage = _Usage()
    service = make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM, usage=usage)
    assert isinstance(service, AssistantService)
    reply = service.answer(QUESTION)

    assert reply.status == "answered"
    assert [s.text for s in reply.sentences] == ["Die Kuendigungsfrist betraegt drei Monate.",
                                                 "Sie beginnt mit dem Zugang der Kuendigung."]
    assert [p.pointer for p in reply.passages] == ["Mandate/Hardturm/vertrag.pdf", "Mandate/Hardturm/brief.pdf"]

    (search,) = llm.sent(fake.QUERY_PATH)
    kid = (key_dir / "broker_ed25519.kid").read_text().strip()
    verified = AssertionVerifier({kid: public_pem(key_dir)}).verify(search.body[ASSERTION_FIELD], tenant=fake.TENANT)
    assert verified.subject == USER_ID                       # the search is the person's own (POST-02)

    (chat,) = llm.sent(fake.CHAT_PATH)
    assert chat.client_cn == fake.TENANT                     # the certificate
    assert chat.headers["authorization"] == f"Bearer {KEY}"  # the key
    assert chat.body["user"] == PSEUDONYM                    # the pseudonym
    assert ASSERTION_FIELD not in chat.body and ACTOR_FIELD not in chat.body      # no assertion
    assert USER_ID not in chat.raw.decode("utf-8")
    assert set(chat.body) == {"model", "messages", "max_tokens", "user", "chat_template_kwargs"}
    assert [m["role"] for m in chat.body["messages"]] == ["system", "user"]
    assert PASSAGE_1 in chat.body["messages"][1]["content"] and QUESTION in chat.body["messages"][1]["content"]
    assert usage.calls == [{"provider": "knovas_llm", "model": "knovas-llm-v1", "input_tokens": 1500,
                            "output_tokens": 90}]


def test_the_model_of_the_settings_is_the_one_asked(llm, signed_client, settings, split):
    _on(settings, knovas_llm_model="knovas-llm-v2")
    llm.hits = HITS
    make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM).answer(QUESTION)
    assert llm.sent(fake.CHAT_PATH)[0].body["model"] == "knovas-llm-v2"


@pytest.mark.parametrize("status, text, shown", [
    (401, FAILED_TEXT, "failed"), (403, FAILED_TEXT, "failed"), (400, FAILED_TEXT, "failed"),
    (429, BUSY_TEXT, "busy"), (500, FAILED_TEXT, "failed"), (503, FAILED_TEXT, "failed"),
])
def test_an_error_becomes_the_expected_message_and_writes_no_content(llm, signed_client, settings, split, status,
                                                                    text, shown, caplog, app_log_levels):
    caplog.set_level(logging.DEBUG)
    _on(settings)
    llm.hits = HITS
    llm.chat = fake.Answer(status=status, payload={"error": ERROR_BODY})
    reply = make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM,
                         usage=_Usage()).answer(QUESTION)
    assert (reply.status, reply.message) == (shown, text)
    assert reply.sentences == [] and len(llm.sent(fake.CHAT_PATH)) == 1
    for hidden in NEVER_LOGGED:
        assert hidden not in caplog.text, hidden


def test_a_timeout_reads_as_busy_and_writes_no_content(llm, signed_client, settings, split, monkeypatch, caplog,
                                                       app_log_levels):
    caplog.set_level(logging.DEBUG)
    _on(settings)
    llm.hits = HITS
    llm.chat = fake.Answer(payload=fake.chat_payload(ANSWER), delay=3.0)
    monkeypatch.setattr(core, "MIN_GENERATE_SECONDS", 0.2)   # so that a test can run out of time in a second
    started = time.monotonic()
    reply = make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM,
                         deadline=Deadline(1.0)).answer(QUESTION)
    assert (reply.status, reply.message) == ("busy", BUSY_TEXT)     # as with anthropic: a timeout is busy (D1)
    assert time.monotonic() - started < 2.5
    for hidden in NEVER_LOGGED:
        assert hidden not in caplog.text, hidden


def test_without_a_key_every_answer_fails_and_the_model_is_not_asked(llm, signed_client, settings, split):
    _save(settings, enabled="an", provider="knovas_llm")
    llm.hits = HITS
    reply = make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM).answer(QUESTION)
    assert reply.status == "failed" and llm.sent(fake.CHAT_PATH) == []


def test_without_a_signed_in_person_nothing_is_asked_of_the_model(llm, signed_client, settings, split):
    _on(settings)
    llm.hits = HITS
    for nobody in (None, lambda: None):
        reply = make_service(settings, signed_client, split=split, pseudonym=nobody).answer(QUESTION)
        assert reply.status == "failed"
    assert llm.sent(fake.CHAT_PATH) == []


@pytest.mark.parametrize("mode", ["brain_graph"])
def test_the_brain_modes_stay_with_anthropic(llm, signed_client, settings, split, mode):
    """<<Wissensgraph>> stays with anthropic; <<Brain-Werkzeuge>> takes knovas_llm too since 2026-12-03
    (BET-2026-12-llm-hosting, tests/test_assistant_knovas_llm_brain.py)."""
    refusal = providers.brain_mcp_refusal(settings, {"assistant.mode": mode, "assistant.provider": "knovas_llm"})
    assert refusal == {"brain_graph": providers.BRAIN_GRAPH_NEEDS_ANTHROPIC}[mode]      # the page refuses the save
    _on(settings, mode=mode)                                  # a deployment could still pin it: then nothing is sent
    assert providers.settings_problems(settings)[providers.SETTING_MODE] == refusal
    reply = make_service(settings, signed_client, split=split, pseudonym=lambda: PSEUDONYM).answer(QUESTION)
    assert reply.status == "failed" and llm.requests == []


@pytest.mark.parametrize("provider", ["knovas", "anthropic"])
def test_the_other_providers_use_neither_the_pseudonym_nor_the_usage_count(settings, split, provider):
    """``knovas`` and ``anthropic`` behave as before: what PMVP-26 added is never called for them."""
    from test_assistant_core import _Core
    from test_assistant_providers import FakeAnthropic

    def never(*args, **kwargs):
        raise AssertionError("a provider other than knovas_llm asked for a pseudonym or counted usage")

    _save(settings, enabled="an", provider=provider, anthropic_api_key="sk-ant-test-not-a-key")
    core_fake = _Core()
    client = KnovasAPIClient(config_loader=fake.StubConfig({
        "api.base_url": "https://core.test", "api.customer_id": fake.TENANT, "api.cert_path": "client.crt",
        "api.key_path": "client.key", "api.ca_cert_path": "ca.crt", "api.cert_auto_renew_enabled": False,
        "api.rate_limit.requests_per_second": 0, "web.doc_fields.ui": "off"}))
    client._session = types.SimpleNamespace(request=core_fake.request)
    claude = FakeAnthropic()
    reply = make_service(settings, client, split=split, anthropic_client=claude, pseudonym=never,
                         usage=never).answer("Welche Frist?")
    assert reply.status == "answered"
    asked = [s["url"].rsplit("/", 1)[-1] for s in core_fake.sent]
    assert asked == (["query", "generate"] if provider == "knovas" else ["query"])
    assert len(claude.requests) == (0 if provider == "knovas" else 1)
    assert not [s for s in core_fake.sent if "/llm/v1/" in s["url"]]
