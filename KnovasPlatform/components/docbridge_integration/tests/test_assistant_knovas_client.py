"""PMVP-20: what KnovasAPIClient sends and keeps for the Knovas Assistent.

``llm_generate`` (POST /secured/llm/generate): the body, the person's
assertion, one request and no retry, 429/503 -> CoreBusy, everything else ->
CoreFailed, and no response body in a log line. And the passage text of a
/secured/query hit, kept in the row as ``snippet`` only when asked for, so
the search page's rows are what they were.

Asserted on what leaves the process (the fake session), as in
test_knovas_client_assertion.py.
"""
from __future__ import annotations

import json
import logging

import pytest
import requests

from assistant.errors import CoreBusy, CoreFailed
from identity.assertion import AssertionVerifier
from identity.broker_key import load_or_create_signer, public_pem
from knovas_client import (
    ASSERTION_FIELD,
    KnovasAPIClient,
    _snippet_from_hit,
    _snippet_with_location,
)

TENANT = "tenant-a"
USER_ID = "22222222-2222-2222-2222-222222222222"
SECRET = "GENERIERTER-TEXT-IM-FEHLERKOERPER-31337"


class _StubConfig:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)

    def get_bool(self, key, default=False):
        return bool(self._v.get(key, default))

    def get_int(self, key, default=0):
        return int(self._v.get(key, default))


SECURED = {
    "api.base_url": "https://core.test",
    "api.customer_id": TENANT,
    "api.cert_path": "client.crt",
    "api.key_path": "client.key",
    "api.ca_cert_path": "ca.crt",
    "api.cert_auto_renew_enabled": False,
    "api.rate_limit.requests_per_second": 0,
    "web.doc_fields.ui": "off",
}


class _User:
    id = USER_ID
    roles = ("member",)


class _Broker:
    def __init__(self, signer, user):
        self._signer, self._user = signer, user

    def current_user(self):
        return self._user

    def assertion_for(self, user):
        return self._signer.mint(subject=str(user.id), tenant=TENANT, groups=["litigation"],
                                 roles=list(user.roles))


def _response(status, payload=None, *, text=None, url="https://core.test/secured/llm/generate"):
    resp = requests.Response()
    resp.status_code = status
    resp.reason = "test"
    resp.url = url
    body = text if text is not None else json.dumps(payload)
    resp._content = body.encode("utf-8")
    resp.headers["Content-Type"] = "application/json"
    return resp


class _Session:
    """Records every request; answers with ``answers`` in turn (a Response or an exception)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.sent = []

    def request(self, **kw):
        self.sent.append(kw)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def key_dir(tmp_path):
    path = tmp_path / "broker"
    path.mkdir()
    return path


@pytest.fixture
def signer(key_dir):
    return load_or_create_signer(key_dir)


@pytest.fixture
def verifier(key_dir, signer):
    kid = (key_dir / "broker_ed25519.kid").read_text().strip()
    return AssertionVerifier({kid: public_pem(key_dir)})


@pytest.fixture
def client(signer):
    c = KnovasAPIClient(config_loader=_StubConfig(SECURED))
    c.attach_principal_broker(_Broker(signer, _User()))
    return c


def _wire(client, monkeypatch, *answers):
    session = _Session(*answers)
    monkeypatch.setattr(client._session, "request", session.request)
    return session


OK = {"status": "success", "message": "Generation complete", "content": "Drei Monate [1].",
      "model": "some-model", "prompt_tokens": 120, "completion_tokens": 9}
MESSAGES = [{"role": "user", "content": "Frage?"}, {"role": "assistant", "content": "Antwort."},
            {"role": "user", "content": "Quellen ... Frage: Und?"}]


# --- llm_generate: what goes out ------------------------------------------------------------------


def test_the_body_and_the_assertion_go_out_once(client, monkeypatch, verifier):
    session = _wire(client, monkeypatch, _response(200, OK))
    result = client.llm_generate(MESSAGES, system_instruction="Regeln", max_tokens=700,
                                 temperature=0.2)
    assert len(session.sent) == 1
    sent = session.sent[0]
    assert sent["method"] == "POST"
    assert sent["url"] == "https://core.test/secured/llm/generate"
    body = sent["json"]
    assert body["messages"] == MESSAGES
    assert body["system_instruction"] == "Regeln"
    assert body["max_tokens"] == 700
    assert body["temperature"] == 0.2
    assert set(body) == {"messages", "system_instruction", "max_tokens", "temperature",
                         ASSERTION_FIELD}
    assert verifier.verify(body[ASSERTION_FIELD], tenant=TENANT).subject == USER_ID
    assert sent["allow_redirects"] is False
    assert result == {"content": "Drei Monate [1].", "model": "some-model",
                      "prompt_tokens": 120, "completion_tokens": 9}


def test_optional_fields_are_left_out(client, monkeypatch):
    session = _wire(client, monkeypatch, _response(200, OK))
    client.llm_generate([{"role": "user", "content": "x", "extra": "nicht senden"}])
    body = session.sent[0]["json"]
    assert set(body) == {"messages", "max_tokens", ASSERTION_FIELD}
    assert body["messages"] == [{"role": "user", "content": "x"}]
    assert body["max_tokens"] == 512


def test_nobody_signed_in_sends_nothing(signer, monkeypatch):
    c = KnovasAPIClient(config_loader=_StubConfig(SECURED))
    c.attach_principal_broker(_Broker(signer, None))
    session = _wire(c, monkeypatch, _response(200, OK))
    with pytest.raises(PermissionError):
        c.llm_generate(MESSAGES)
    assert session.sent == []


def test_a_generation_waits_longer_than_a_search(client, monkeypatch):
    session = _wire(client, monkeypatch, _response(200, OK))
    client.llm_generate(MESSAGES)
    assert session.sent[0]["timeout"] == 120
    client.llm_generate(MESSAGES, timeout=7)
    assert session.sent[1]["timeout"] == 7


def test_the_timeout_and_the_endpoint_follow_the_config(signer, monkeypatch):
    c = KnovasAPIClient(config_loader=_StubConfig({
        **SECURED, "api.llm_generate_timeout": 45,
        "api.endpoints.llm_generate": "/v2/secured/llm/generate"}))
    c.attach_principal_broker(_Broker(signer, _User()))
    session = _wire(c, monkeypatch, _response(200, OK))
    c.llm_generate(MESSAGES)
    assert session.sent[0]["timeout"] == 45
    assert session.sent[0]["url"] == "https://core.test/v2/secured/llm/generate"


# --- llm_generate: what comes back ----------------------------------------------------------------


def test_an_envelope_nesting_the_result_under_data_is_read(client, monkeypatch):
    nested = {"status": "success", "message": "ok",
              "data": {"content": "Text [2].", "model": "m", "prompt_tokens": 1,
                       "completion_tokens": 2}}
    _wire(client, monkeypatch, _response(200, nested))
    assert client.llm_generate(MESSAGES)["content"] == "Text [2]."


def test_missing_token_counts_are_none(client, monkeypatch):
    _wire(client, monkeypatch, _response(200, {"status": "success", "content": "x",
                                                "prompt_tokens": "viele"}))
    assert client.llm_generate(MESSAGES) == {"content": "x", "model": None,
                                             "prompt_tokens": None, "completion_tokens": None}


@pytest.mark.parametrize("status", [429, 503])
def test_busy_is_core_busy_and_not_retried(client, monkeypatch, status):
    session = _wire(client, monkeypatch, _response(status, {"status": "error", "message": SECRET}))
    with pytest.raises(CoreBusy) as caught:
        client.llm_generate(MESSAGES)
    assert caught.value.status == status
    assert len(session.sent) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 500, 502, 504])
def test_any_other_http_error_is_core_failed(client, monkeypatch, status):
    session = _wire(client, monkeypatch, _response(status, {"status": "error", "message": SECRET}))
    with pytest.raises(CoreFailed) as caught:
        client.llm_generate(MESSAGES)
    assert not isinstance(caught.value, CoreBusy)
    assert caught.value.status == status
    assert len(session.sent) == 1


@pytest.mark.parametrize("exc", [requests.exceptions.ReadTimeout("read timed out"),
                                 requests.exceptions.ConnectTimeout("connect timed out"),
                                 requests.exceptions.ConnectionError("reset"),
                                 requests.exceptions.SSLError("bad cert")])
def test_transport_failures_are_core_failed_and_not_retried(client, monkeypatch, exc):
    session = _wire(client, monkeypatch, exc)
    with pytest.raises(CoreFailed):
        client.llm_generate(MESSAGES)
    assert len(session.sent) == 1


@pytest.mark.parametrize("answer", [
    _response(200, text="<html>kein JSON</html>"),
    _response(200, ["eine", "Liste"]),
    _response(200, {"status": "error", "content": "x"}),
    _response(200, {"content": "ohne Status"}),
    _response(200, {"status": "success", "message": "ohne Inhalt"}),
    _response(200, {"status": "success", "content": None}),
    _response(200, {"status": "success", "content": {"text": "kein String"}}),
])
def test_a_malformed_envelope_is_core_failed(client, monkeypatch, answer):
    _wire(client, monkeypatch, answer)
    with pytest.raises(CoreFailed):
        client.llm_generate(MESSAGES)


def test_no_body_question_or_answer_reaches_a_log_line(client, monkeypatch, caplog):
    question = [{"role": "user", "content": "FRAGE-IM-PROMPT-4711"}]
    answers = [
        _response(200, {**OK, "content": "ANTWORT-TEXT-0815", "model": "MODELLNAME-X"}),
        _response(429, {"status": "error", "message": SECRET}),
        _response(503, text=SECRET),
        _response(500, {"status": "error", "message": SECRET}),
        _response(400, {"status": "error", "message": SECRET, "field": "messages"}),
        _response(200, text=SECRET),
        requests.exceptions.ReadTimeout(SECRET),
    ]
    with caplog.at_level(logging.DEBUG):
        for answer in answers:
            _wire(client, monkeypatch, answer)
            try:
                client.llm_generate(question, system_instruction="REGELN-IM-SYSTEM-99")
            except (CoreBusy, CoreFailed):
                pass
    logged = "\n".join(
        r.getMessage() + " " + (r.exc_text or "") + " " + str(r.__dict__) for r in caplog.records)
    for token in (SECRET, "FRAGE-IM-PROMPT", "ANTWORT-TEXT", "REGELN-IM-SYSTEM", "MODELLNAME-X"):
        assert token not in logged, token
    assert "HTTP 429" in logged and "HTTP 500" in logged


def test_the_raised_error_does_not_carry_the_body(client, monkeypatch):
    _wire(client, monkeypatch, _response(500, {"status": "error", "message": SECRET}))
    with pytest.raises(CoreFailed) as caught:
        client.llm_generate(MESSAGES)
    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


# --- the passage text of a /secured/query hit ---------------------------------------------------------


HIT = {
    "pointer": "Mandate/Mueller/vertrag.pdf",
    "title": "vertrag",
    "cosine_similarity": 0.81,
    "snippet": "Die Kuendigungsfrist betraegt drei Monate zum Monatsende.",
    "text": "Die Kuendigungsfrist betraegt drei Monate zum Monatsende.",
    "top_chunks": [
        {"chunk_uuid": "c-1", "page_number": 2, "sentence_number": 14, "cosine_similarity": 0.81,
         "snippet": "Die Kuendigungsfrist betraegt drei Monate zum Monatsende."},
        {"chunk_uuid": "c-2", "page_number": 3, "sentence_number": 20, "cosine_similarity": 0.7,
         "snippet": "Die Frist beginnt mit dem Zugang."},
    ],
}


def test_the_snippet_is_read_where_the_core_puts_it():
    assert _snippet_from_hit(HIT) == HIT["snippet"]
    # Only on the chunks (a hit whose row-level copy is missing): the first chunk's.
    only_chunks = {k: v for k, v in HIT.items() if k not in ("snippet", "text")}
    assert _snippet_from_hit(only_chunks) == HIT["top_chunks"][0]["snippet"]
    camel = {"pointer": "p", "topChunks": [{"snippet": "  aus den topChunks gelesen  "}]}
    assert _snippet_from_hit(camel) == "aus den topChunks gelesen"


def test_only_the_snippet_key_is_passage_text():
    """Not ``text``/``content``: GI-QUERY-04 serves original_text only as
    ``snippet`` (or, on a chunk, as ``original_text``)."""
    assert _snippet_from_hit({"pointer": "p", "text": "BM25 ohne Ziffern", "content": "x",
                              "top_chunks": [{"page_number": 1, "text": "y"}]}) is None
    assert _snippet_from_hit({"pointer": "p", "snippet": "   ", "top_chunks": "kaputt"}) is None


def _query_answer(*hits, nested=False):
    if nested:
        return {"status": "success", "data": {"results": list(hits), "result_count": len(hits)}}
    return {"status": "success", "results": list(hits), "result_count": len(hits)}


SNIPPET_KEYS = ("snippet", "snippet_page_number", "snippet_sentence_number")


def test_search_keeps_the_snippet_only_when_asked(client, monkeypatch):
    plain_hit = {"pointer": "Akten/ohne.pdf", "cosine_similarity": 0.5}
    session = _wire(client, monkeypatch,
                    _response(200, _query_answer(HIT, plain_hit), url="https://core.test/secured/query"))
    with client.keeping_snippets():
        with_text = client.search_documents("Kuendigungsfrist", limit=5)["results"]
    page_rows = client.search_documents("Kuendigungsfrist", limit=5)["results"]

    assert with_text[0]["snippet"] == HIT["snippet"]
    assert (with_text[0]["snippet_page_number"], with_text[0]["snippet_sentence_number"]) == (2, 14)
    assert not set(SNIPPET_KEYS) & set(with_text[1])
    # The search page's rows are what they were: none of the three keys.
    assert all(not set(SNIPPET_KEYS) & set(row) for row in page_rows)
    assert [{k: v for k, v in r.items() if k not in SNIPPET_KEYS} for r in with_text] == page_rows
    # And the question Knovas receives is the same.
    first, second = (dict(s["json"]) for s in session.sent)
    first.pop(ASSERTION_FIELD), second.pop(ASSERTION_FIELD)
    assert first == second == {"Input": "Kuendigungsfrist", "limit": 5}
    assert session.sent[0]["url"] == "https://core.test/secured/query"


def test_a_nested_query_answer_keeps_the_snippet(client, monkeypatch):
    _wire(client, monkeypatch,
          _response(200, _query_answer(HIT, nested=True), url="https://core.test/secured/query"))
    with client.keeping_snippets():
        rows = client.search_documents("Frist", limit=5)["results"]
    assert rows[0]["snippet"] == HIT["snippet"]
    assert rows[0]["doc_id"] == HIT["pointer"]


def test_keeping_snippets_is_per_thread_and_ends_with_the_block(client, monkeypatch):
    import threading

    _wire(client, monkeypatch,
          _response(200, _query_answer(HIT), url="https://core.test/secured/query"))
    other = {}

    def search_page_request():
        other["rows"] = client.search_documents("Frist", limit=5)["results"]

    with client.keeping_snippets():
        with client.keeping_snippets():
            pass
        inside = client.search_documents("Frist", limit=5)["results"]
        thread = threading.Thread(target=search_page_request)
        thread.start()
        thread.join()
    after = client.search_documents("Frist", limit=5)["results"]
    assert "snippet" in inside[0]
    assert "snippet" not in other["rows"][0]
    assert "snippet" not in after[0]


def test_an_error_inside_the_block_still_ends_it(client, monkeypatch):
    _wire(client, monkeypatch,
          _response(200, _query_answer(HIT), url="https://core.test/secured/query"))
    with pytest.raises(RuntimeError):
        with client.keeping_snippets():
            raise RuntimeError("x")
    assert "snippet" not in client.search_documents("Frist", limit=5)["results"][0]


def test_search_documents_takes_what_it_took():
    """The fakes mirror its signature (test_knovas_client_doc_fields); keeping
    the passage text added no parameter, the node passages (SS-963) added
    ``include_nodes``."""
    import inspect

    params = list(inspect.signature(KnovasAPIClient.search_documents).parameters)
    assert params == ["self", "query", "limit", "filters", "where", "return_fields", "include_nodes"]


# --- rework 1, rule 5: the page comes from the snippet's own chunk --------------------------------

FIRST_CHUNK_WITHOUT_TEXT = {
    "pointer": "Mandate/Mueller/vertrag.pdf",
    "cosine_similarity": 0.9,
    # The best chunk is an auto summary: ranked first, no snippet (GI-QUERY-04).
    "snippet": "Die Frist beginnt mit dem Zugang.",
    "top_chunks": [
        {"chunk_uuid": "c-0", "page_number": 1, "sentence_number": 1, "cosine_similarity": 0.9},
        {"chunk_uuid": "c-1", "pageNumber": 7, "sentenceNumber": 31, "cosine_similarity": 0.8,
         "snippet": "Die Frist beginnt mit dem Zugang."},
    ],
}


def test_the_snippet_comes_with_its_own_chunks_location():
    assert _snippet_with_location(FIRST_CHUNK_WITHOUT_TEXT) == (
        "Die Frist beginnt mit dem Zugang.", {"page_number": 7, "sentence_number": 31})
    # A row-level snippet that no chunk carries: the text, and no location.
    assert _snippet_with_location({"pointer": "p", "snippet": "nur oben im Treffer",
                                   "top_chunks": [{"page_number": 3}]}) == ("nur oben im Treffer", {})
    assert _snippet_with_location({"pointer": "p"}) is None


def test_a_row_keeps_the_page_of_its_snippet_not_of_the_first_chunk(client, monkeypatch):
    _wire(client, monkeypatch, _response(200, _query_answer(FIRST_CHUNK_WITHOUT_TEXT),
                                         url="https://core.test/secured/query"))
    with client.keeping_snippets():
        (row,) = client.search_documents("Frist", limit=5)["results"]
    assert row["page_number"] == 1  # the row's own location is untouched
    assert (row["snippet_page_number"], row["snippet_sentence_number"]) == (7, 31)


# --- PMVP-20 passages: the longest text of one chunk, at least three words ------------------------

# Shaped like the demo tenant's answers (2026-11-21): sentence-sized chunks, a snippet on the first
# three, the reranker's order, no page for a .docx. The texts are invented here.
SHORT_FIRST = {
    "pointer": "Mandate/Keller/mietvertrag.docx",
    "cosine_similarity": 0.52,
    "snippet": "Aktenzeichen: 2023-041",
    "top_chunks": [
        {"uuid": "c-a", "chunk_uuid": "c-a", "page_number": None, "sentence_number": 6,
         "sentence_number_end": 6, "cosine_similarity": 0.5185, "rerank_score": 4.79,
         "snippet": "Aktenzeichen: 2023-041"},
        {"uuid": "c-b", "chunk_uuid": "c-b", "page_number": 2, "sentence_number": 15,
         "sentence_number_end": 15, "cosine_similarity": 0.5044, "rerank_score": 4.73,
         "snippet": "Die Mieterin kuendigt per Ende Juni."},
        {"uuid": "c-c", "chunk_uuid": "c-c", "page_number": 3, "sentence_number": 2,
         "cosine_similarity": 0.5, "rerank_score": None},
    ],
}

LONG_TEXT = " ".join(f"Satz{n} der Kuendigungsfrist von drei Monaten." for n in range(60))  # ~2,700


def test_a_passage_has_at_least_as_many_words_as_the_least_quote():
    from assistant.check import MIN_QUOTE_WORDS
    from knovas_client import MIN_PASSAGE_WORDS

    assert MIN_PASSAGE_WORDS == MIN_QUOTE_WORDS


def test_the_chunks_full_text_is_preferred_over_its_snippet():
    hit = {"pointer": "p", "snippet": "Die Frist betraegt drei Monate.",
           "top_chunks": [{"chunk_uuid": "c-1", "page_number": 4, "sentence_number": 9,
                           "snippet": "Die Frist betraegt drei Monate.",
                           "original_text": "Die Frist betraegt drei Monate. Sie beginnt mit dem Zugang."}]}
    assert _snippet_with_location(hit) == (
        "Die Frist betraegt drei Monate. Sie beginnt mit dem Zugang.",
        {"page_number": 4, "sentence_number": 9})


def test_the_snippets_of_one_chunk_are_joined_in_order():
    hit = {"pointer": "p", "top_chunks": [
        {"chunk_uuid": "c-1", "page_number": 4, "sentence_number": 9, "rerank_score": 5.0,
         "snippet": "Die Frist betraegt drei Monate."},
        {"chunk_uuid": "c-2", "page_number": 8, "sentence_number": 40, "rerank_score": 4.0,
         "snippet": "Ein anderer Abschnitt der Akte."},
        {"chunk_uuid": "c-1", "page_number": 4, "sentence_number": 9, "rerank_score": 3.0,
         "snippet": "Sie beginnt mit dem Zugang."},
        {"chunk_uuid": "c-1", "page_number": 4, "sentence_number": 9, "rerank_score": 2.0,
         "snippet": "Die Frist betraegt drei Monate."},
    ]}
    assert _snippet_with_location(hit) == (
        "Die Frist betraegt drei Monate. \u2026 Sie beginnt mit dem Zugang.",
        {"page_number": 4, "sentence_number": 9})


def test_never_text_of_two_chunks():
    hit = {"pointer": "p", "top_chunks": [
        {"chunk_uuid": "c-1", "page_number": 1, "rerank_score": 5.0, "snippet": "Der Vertrag beginnt am Montag."},
        {"chunk_uuid": "c-2", "page_number": 2, "rerank_score": 4.0, "snippet": "Die Frist betraegt drei Monate."},
        {"page_number": 3, "snippet": "Ein Chunk ohne seine Kennung."},
        {"page_number": 4, "snippet": "Noch ein Chunk ohne Kennung."},
    ]}
    assert _snippet_with_location(hit) == ("Der Vertrag beginnt am Montag.", {"page_number": 1})
    # Without an id each entry is a chunk of its own: never joined with another.
    no_ids = {"pointer": "p", "top_chunks": hit["top_chunks"][2:]}
    assert _snippet_with_location(no_ids) == ("Ein Chunk ohne seine Kennung.", {"page_number": 3})


def test_the_best_ranked_chunk_with_three_words_gives_text_and_page():
    # The first chunk has two words: the next one gives text, page and sentence.
    assert _snippet_with_location(SHORT_FIRST) == (
        "Die Mieterin kuendigt per Ende Juni.",
        {"page_number": 2, "sentence_number": 15, "sentence_number_end": 15})
    # The reranker's score decides, not the order of the list nor the stage-1 cosine.
    reordered = dict(SHORT_FIRST, top_chunks=[
        dict(SHORT_FIRST["top_chunks"][1], rerank_score=4.0, cosine_similarity=0.9),
        dict(SHORT_FIRST["top_chunks"][1], chunk_uuid="c-d", uuid="c-d", page_number=5,
             sentence_number=30, sentence_number_end=31, rerank_score=6.0, cosine_similarity=0.1,
             snippet="Der Vermieter verzichtet auf die Kaution."),
    ])
    assert _snippet_with_location(reordered) == (
        "Der Vermieter verzichtet auf die Kaution.",
        {"page_number": 5, "sentence_number": 30, "sentence_number_end": 31})
    # Unscored chunks come after every scored one, in the order Knovas sent them.
    unscored_first = dict(SHORT_FIRST, top_chunks=[
        {"chunk_uuid": "u-1", "page_number": 9, "snippet": "Ohne Score aber lang genug."},
        dict(SHORT_FIRST["top_chunks"][1]),
    ])
    assert _snippet_with_location(unscored_first)[1]["page_number"] == 2


def test_the_page_is_that_of_the_passages_chunk_in_the_row(client, monkeypatch):
    _wire(client, monkeypatch, _response(200, _query_answer(SHORT_FIRST),
                                         url="https://core.test/secured/query"))
    with client.keeping_snippets():
        (row,) = client.search_documents("Kuendigung", limit=5)["results"]
    assert row["snippet"] == "Die Mieterin kuendigt per Ende Juni."
    assert (row["snippet_page_number"], row["snippet_sentence_number"]) == (2, 15)
    assert row["page_number"] is None  # the row's own location is untouched


def test_text_of_fewer_than_three_words_is_not_a_passage(client, monkeypatch):
    numbers_only = {"pointer": "Akten/a.docx", "snippet": "1.",
                    "top_chunks": [{"chunk_uuid": "c-1", "snippet": "1."},
                                   {"chunk_uuid": "c-2", "snippet": "2023-03-09"},
                                   {"chunk_uuid": "c-3", "snippet": "\u2026 \u2013 \u2026"}]}
    assert _snippet_with_location(numbers_only) is None
    assert _snippet_with_location({"pointer": "p", "snippet": "zwei Woerter"}) is None
    assert _snippet_with_location({"pointer": "p", "snippet": "genau drei Woerter"}) == (
        "genau drei Woerter", {})
    _wire(client, monkeypatch, _response(200, _query_answer(numbers_only, HIT),
                                         url="https://core.test/secured/query"))
    with client.keeping_snippets():
        rows = client.search_documents("Frist", limit=5)["results"]
    assert not set(SNIPPET_KEYS) & set(rows[0])
    assert rows[1]["snippet"] == HIT["snippet"]


def test_the_passage_is_cut_at_a_word():
    from knovas_client import _cut_passage

    text = "eins zwei drei vier fuenf sechs"
    assert _cut_passage(text, 100) == text
    assert _cut_passage(text, 20) == "eins zwei drei vier\u2026"      # exactly 20
    assert _cut_passage(text, 18) == "eins zwei drei\u2026"           # not inside "vier"
    assert _cut_passage("Donaudampfschifffahrt ist lang", 10) == "Donaudamp\u2026"
    assert _cut_passage("eins zwei\ndrei vier", 14) == "eins zwei\u2026"  # a line break ends a word too
    hit = {"pointer": "p", "top_chunks": [{"chunk_uuid": "c-1", "page_number": 2,
                                           "original_text": LONG_TEXT}]}
    text, location = _snippet_with_location(hit)
    assert len(LONG_TEXT) > 1_200 >= len(text) > 1_100
    assert text.endswith("\u2026") and LONG_TEXT.startswith(text[:-1])
    assert LONG_TEXT[len(text) - 1].isspace()  # the word before the mark is whole
    assert location == {"page_number": 2}


def test_assistant_passage_chars_sets_the_limit(client, monkeypatch, caplog):
    # A chunk with a location: one without makes an older INFO line log the raw chunks (FU-09).
    hit = {"pointer": "p", "snippet": "Satz0 der Kuendigungsfrist",
           "top_chunks": [{"chunk_uuid": "c-1", "sentence_number": 3, "original_text": LONG_TEXT}]}
    _wire(client, monkeypatch, _response(200, _query_answer(hit), url="https://core.test/secured/query"))

    def passage():
        with client.keeping_snippets():
            return client.search_documents("Frist", limit=5)["results"][0]["snippet"]

    monkeypatch.setenv("ASSISTANT_PASSAGE_CHARS", "300")
    assert 250 < len(passage()) <= 300
    with caplog.at_level(logging.DEBUG):
        for wrong in ("99", "1.5e3", "abc", "-500"):
            monkeypatch.setenv("ASSISTANT_PASSAGE_CHARS", wrong)
            assert 1_100 < len(passage()) <= 1_200
    warnings = [r.getMessage() for r in caplog.records if "ASSISTANT_PASSAGE_CHARS" in r.getMessage()]
    assert len(warnings) == 4
    # No passage text in any log line of those searches.
    assert not any("Satz" in r.getMessage() or "Kuendigung" in r.getMessage() for r in caplog.records)
    monkeypatch.delenv("ASSISTANT_PASSAGE_CHARS")
    assert 1_100 < len(passage()) <= 1_200


def test_outside_the_block_the_search_page_rows_are_unchanged(client, monkeypatch):
    """The setting is not even read, and a hit with chunk text gives the row it always gave."""
    import knovas_client

    def not_here():
        raise AssertionError("read outside keeping_snippets()")

    long_hit = {"pointer": "Akten/lang.pdf", "cosine_similarity": 0.7, "snippet": "Satz0 der Kuendigungsfrist",
                "top_chunks": [{"chunk_uuid": "c-1", "page_number": 4, "sentence_number": 2,
                                "original_text": LONG_TEXT, "snippet": "Satz0 der Kuendigungsfrist"}]}
    _wire(client, monkeypatch, _response(200, _query_answer(long_hit, SHORT_FIRST, HIT),
                                         url="https://core.test/secured/query"))
    monkeypatch.setenv("ASSISTANT_PASSAGE_CHARS", "abc")
    monkeypatch.setattr(knovas_client, "_passage_chars", not_here)
    page_rows = client.search_documents("Frist", limit=5)["results"]
    assert all(not set(SNIPPET_KEYS) & set(row) for row in page_rows)
    assert [row["doc_id"] for row in page_rows] == [long_hit["pointer"], SHORT_FIRST["pointer"], HIT["pointer"]]
    assert [row["page_number"] for row in page_rows] == [4, None, 2]
    assert all(LONG_TEXT not in json.dumps(row) for row in page_rows)
