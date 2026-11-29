"""delete_all_documents tells every answer of the purge apart (SS-1099, SS-1166).

Knovas answers ``DELETE /secured/delete_all_documents`` (Secure_API.md,
"Delete all documents"): 200 when every step succeeded; 500
``TENANT_PURGE_INCOMPLETE`` when it passed the point of no return -- the
documents are gone from search -- but a step still failed (``failed_steps``
names categories such as ``document_fields`` or ``search_index``); 503
``TENANT_PURGE_BUSY`` with ``Retry-After`` when it stopped before deleting
anything. Any other error says what was removed in ``documents_removed`` on a
current Knovas, and nothing on an older one.

Each answer is one exception type here, and the request goes out exactly once
whatever comes back (a destructive call is never replayed). "Nothing deleted"
is said only when it is known: an answer that says so (``documents_removed:
false``, BUSY, a 4xx), or a request that provably never left. Everything else
is "outcome open". Real-socket cases are in test_tenant_purge_wire.py.
"""

from __future__ import annotations

import json

import pytest
import requests
import urllib3

from knovas_client import (
    DEFAULT_PURGE_READ_TIMEOUT_SECONDS,
    MAX_PURGE_READ_TIMEOUT_SECONDS,
    MIN_PURGE_READ_TIMEOUT_SECONDS,
    PURGE_CONNECT_TIMEOUT_SECONDS,
    KnovasAPIClient,
    TenantPurgeBusy,
    TenantPurgeError,
    TenantPurgeFailed,
    TenantPurgeIncomplete,
    TenantPurgeOutcomeOpen,
)

TENANT = "3136bc47-db86-4d8c-aa16-6cef3a244c15"


class _Config:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)

    def get_bool(self, key, default=False):
        value = self._v.get(key, default)
        return value if isinstance(value, bool) else str(value).lower() in ("true", "1", "yes", "on")

    def get_int(self, key, default=0):
        try:
            return int(self._v.get(key, default))
        except (TypeError, ValueError):
            return default


def _client(**extra):
    values = {
        "api.base_url": "https://knovas.test",
        "api.use_secured_api": True,
        "api.allow_legacy_api_fallback": False,
        "api.cert_path": "/certs/client.crt",
        "api.key_path": "/certs/client.key",
        "api.ca_cert_path": "/certs/ca.crt",
        "api.customer_id": TENANT,
        "api.cert_auto_renew_enabled": False,
        "api.rate_limit.requests_per_second": 0,
        "api.http_read_timeout": 5,
        **extra,
    }
    return KnovasAPIClient(config_loader=_Config(values))


def _response(status, body=None, headers=None, raw_body=None):
    response = requests.Response()
    response.status_code = status
    if raw_body is not None:
        response._content = raw_body
    else:
        response._content = b"" if body is None else json.dumps(body).encode("utf-8")
    response._content_consumed = True
    response.headers.update(headers or {})
    response.url = "https://knovas.test/secured/delete_all_documents"
    return response


class _Session:
    """Answers every request with ``answer`` (a Response, or an exception to raise)."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.cert = self.verify = None

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    def close(self):
        pass


def _purge(answer, **extra):
    client = _client(**extra)
    client._session = _Session(answer)
    return client, client._session


def _raises(answer, cls):
    client, session = _purge(answer)
    with pytest.raises(cls) as caught:
        client.delete_all_documents(TENANT)
    assert len(session.calls) == 1, "a purge is sent exactly once, whatever comes back"
    return caught.value


INCOMPLETE_BODY = {
    "status": "error",
    "error_code": "TENANT_PURGE_INCOMPLETE",
    "error": "The purge did not finish. Your documents were removed from search, but these "
             "records were not all deleted: document_fields, uploads. Send the request "
             "again: repeating it is safe, and it also deletes what you uploaded since "
             "this request.",
    "incomplete": True,
    "documents_removed": True,
    "failed_steps": ["document_fields", "uploads"],
}
BUSY_BODY = {
    "status": "error",
    "error_code": "TENANT_PURGE_BUSY",
    "error": "1 upload(s) of this tenant are still being stored; nothing was deleted. Retry in a minute.",
    "documents_removed": False,
}
INTERNAL = {"status": "error", "error_code": "INTERNAL_ERROR",
            "error": "Weaviate tenant was deleted but could not be recreated: boom."}


class TestComplete:
    def test_a_200_returns_the_summary(self):
        body = {"status": "success", "message": "All documents deleted successfully",
                "weaviate_tenant_reset": True, "postgres_rows_deleted": {"documents": 12}}
        client, session = _purge(_response(200, body))
        assert client.delete_all_documents(TENANT) == body
        assert len(session.calls) == 1
        assert session.calls[0]["stream"] is True, "the status is known before the body is read"

    @pytest.mark.parametrize("raw", [b"<html>ok</html>", b"", b"[1, 2]", b"\xff\xfe"])
    def test_a_200_whose_body_cannot_be_read_is_complete_with_an_empty_summary(self, raw):
        client, _ = _purge(_response(200, raw_body=raw))
        assert client.delete_all_documents(TENANT) == {}

    def test_zero_rows_is_still_complete(self):
        body = {"status": "success", "postgres_rows_deleted": {"documents": 0}}
        client, _ = _purge(_response(200, body))
        assert client.delete_all_documents(TENANT)["postgres_rows_deleted"] == {"documents": 0}


class TestIncomplete:
    def test_it_says_the_documents_are_gone_and_names_the_categories(self):
        exc = _raises(_response(500, INCOMPLETE_BODY), TenantPurgeIncomplete)
        assert exc.documents_removed is True
        assert exc.failed_steps == ["document_fields", "uploads"]
        assert (exc.status, exc.error_code) == (500, "TENANT_PURGE_INCOMPLETE")

    def test_the_search_index_category_is_kept(self):
        """After the point of no return a failed index reset is incomplete, not an error."""
        body = {**INCOMPLETE_BODY, "failed_steps": ["search_index"]}
        assert _raises(_response(500, body), TenantPurgeIncomplete).failed_steps == ["search_index"]

    @pytest.mark.parametrize("steps, expected", [
        ("document_records", ["unbekannt"]),            # a string is not a list of steps
        ([{"step": "document_records"}], ["unbekannt"]),  # objects are not steps
        ([], ["unbekannt"]),
        (None, ["unbekannt"]),
        (["uploads", 7, {"x": 1}], ["uploads", "unbekannt"]),  # what was dropped is said
        (["uploads", "  ", "uploads"], ["uploads", "unbekannt"]),
    ])
    def test_failed_steps_are_a_list_of_strings_and_never_empty(self, steps, expected):
        body = {**INCOMPLETE_BODY, "failed_steps": steps}
        assert _raises(_response(500, body), TenantPurgeIncomplete).failed_steps == expected

    def test_a_step_name_is_capped(self):
        body = {**INCOMPLETE_BODY, "failed_steps": ["x" * 500]}
        (step,) = _raises(_response(500, body), TenantPurgeIncomplete).failed_steps
        assert len(step) <= 100

    def test_an_explicit_false_is_honoured(self):
        body = {**INCOMPLETE_BODY, "documents_removed": False}
        assert _raises(_response(500, body), TenantPurgeIncomplete).documents_removed is False

    def test_any_error_that_says_the_documents_are_gone_is_incomplete(self):
        body = {**INTERNAL, "documents_removed": True}
        exc = _raises(_response(500, body), TenantPurgeIncomplete)
        assert exc.documents_removed is True and exc.failed_steps == ["unbekannt"]


class TestAnOlderKnovas:
    """Before SS-1099 Knovas answered 200 'All documents deleted successfully'
    with -1 for a table it failed to purge (FND-0266)."""

    def test_a_failed_table_in_a_200_is_incomplete(self):
        body = {"status": "success", "weaviate_tenant_reset": True,
                "postgres_rows_deleted": {"documents": 12, "document_ratings": -1,
                                          "write_back_change_sets": -1}}
        exc = _raises(_response(200, body), TenantPurgeIncomplete)
        assert exc.documents_removed is True
        assert exc.failed_steps == ["postgres:document_ratings", "postgres:write_back_change_sets"]

    def test_its_internal_error_leaves_the_outcome_open(self):
        """An older Knovas sends no documents_removed. Its INTERNAL_ERROR may
        mean 'tenant deleted but not recreated': the documents are gone."""
        exc = _raises(_response(500, INTERNAL), TenantPurgeOutcomeOpen)
        assert exc.documents_removed is None
        assert exc.reason == "error_answer"
        assert (exc.status, exc.error_code) == (500, "INTERNAL_ERROR")


class TestBusy:
    def test_it_says_nothing_was_deleted_and_when_to_retry(self):
        exc = _raises(_response(503, BUSY_BODY, {"Retry-After": "30"}), TenantPurgeBusy)
        assert exc.documents_removed is False
        assert exc.retry_after == 30
        assert (exc.status, exc.error_code) == (503, "TENANT_PURGE_BUSY")

    @pytest.mark.parametrize("header", [None, "", "soon", "-5", "Wed, 21 Oct 2026 07:28:00 GMT"])
    def test_without_a_usable_retry_after_it_waits_a_minute(self, header):
        headers = {} if header is None else {"Retry-After": header}
        assert _raises(_response(503, BUSY_BODY, headers), TenantPurgeBusy).retry_after == 60

    def test_a_retry_after_beyond_an_hour_is_capped(self):
        exc = _raises(_response(503, BUSY_BODY, {"Retry-After": "86400"}), TenantPurgeBusy)
        assert exc.retry_after == 3600


class TestFailedOnlyWhenKnown:
    @pytest.mark.parametrize("status, body", [
        (500, {**INTERNAL, "documents_removed": False}),   # a current Knovas says so
        (503, {"status": "error", "error_code": "SERVICE_UNAVAILABLE", "error": "x",
               "documents_removed": False}),
        (500, {**BUSY_BODY}),                              # wrong status, but it says false
        (400, {"status": "error", "error": "confirm_client_id does not match"}),
        (403, {"status": "error", "error": "certificate revoked"}),
        (404, None),
        (429, {"status": "error", "error_code": "RATE_LIMITED", "error": "slow down"}),
    ])
    def test_an_answer_that_says_nothing_was_deleted(self, status, body):
        exc = _raises(_response(status, body), TenantPurgeFailed)
        assert exc.documents_removed is False
        assert exc.status == status

    @pytest.mark.parametrize("error", [
        requests.exceptions.ConnectTimeout("connect timed out"),
        requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(
            None, "/secured/delete_all_documents",
            urllib3.exceptions.NewConnectionError(None, "Connection refused"))),
        requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(
            None, "/secured/delete_all_documents",
            urllib3.exceptions.NameResolutionError("knovas.test", None, OSError("dns")))),
        requests.exceptions.ConnectionError(urllib3.exceptions.MaxRetryError(
            None, "/secured/delete_all_documents",
            urllib3.exceptions.ConnectTimeoutError(None, "connect timed out"))),
        requests.exceptions.ProxyError(urllib3.exceptions.MaxRetryError(
            None, "/secured/delete_all_documents",
            urllib3.exceptions.ProxyError("proxy refused", OSError("refused")))),
        requests.exceptions.MissingSchema("no scheme"),
        requests.exceptions.InvalidURL("bad url"),
    ])
    def test_a_request_that_provably_never_left(self, error):
        exc = _raises(error, TenantPurgeFailed)
        assert exc.documents_removed is False
        assert exc.status is None

    def test_a_refused_principal_is_never_sent(self, monkeypatch):
        """_with_principal fails closed before anything is sent."""
        client, session = _purge(_response(200, {"status": "success"}))

        def refuse(data, *_args, **_kwargs):
            raise PermissionError("No authenticated user for this request")

        monkeypatch.setattr(client, "_with_principal", refuse)
        with pytest.raises(TenantPurgeFailed):
            client.delete_all_documents(TENANT)
        assert session.calls == []


class TestOutcomeOpen:
    @pytest.mark.parametrize("status, body", [
        (500, None),
        (500, {"status": "error", "error": "Failed to delete all documents"}),
        (503, {"status": "error", "error_code": "SERVICE_UNAVAILABLE", "error": "down"}),
        (504, None),
        (502, {"message": "bad gateway"}),
        (503, None),
        # Only 200 is complete: anything else that is not an error answer is open.
        (202, {"status": "accepted"}),
        (204, None),
        (301, None),
    ])
    def test_an_answer_that_does_not_say(self, status, body):
        exc = _raises(_response(status, body), TenantPurgeOutcomeOpen)
        assert exc.documents_removed is None
        assert exc.status == status

    def test_a_gateway_answer_is_no_answer_from_knovas(self):
        assert _raises(_response(504, None), TenantPurgeOutcomeOpen).reason == "no_answer"
        assert _raises(_response(500, INTERNAL), TenantPurgeOutcomeOpen).reason == "error_answer"

    def test_a_read_timeout(self):
        client, session = _purge(requests.exceptions.ReadTimeout("read timed out"))
        with pytest.raises(TenantPurgeOutcomeOpen) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.reason == "no_answer"
        assert caught.value.timeout_seconds == client.purge_read_timeout
        assert len(session.calls) == 1, "a timed-out purge must not be sent again"

    @pytest.mark.parametrize("error", [
        requests.exceptions.ConnectionError(
            urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError())),
        requests.exceptions.ConnectionError(urllib3.exceptions.ReadTimeoutError(
            None, "/secured/delete_all_documents", "Read timed out.")),
        requests.exceptions.ChunkedEncodingError("Connection broken: IncompleteRead"),
        # TLS: a server that closes after the request arrived (no close_notify).
        requests.exceptions.SSLError(urllib3.exceptions.MaxRetryError(
            None, "/secured/delete_all_documents",
            urllib3.exceptions.SSLError("EOF occurred in violation of protocol"))),
        requests.exceptions.SSLError("record layer failure"),
        requests.exceptions.ConnectionError("something else"),
        requests.exceptions.RequestException("unknown"),
        RuntimeError("a bug below requests"),
    ])
    def test_anything_that_may_have_been_sent(self, error):
        exc = _raises(error, TenantPurgeOutcomeOpen)
        assert exc.documents_removed is None
        assert exc.reason == "no_answer"

    def test_every_outcome_is_a_tenant_purge_error(self):
        for cls in (TenantPurgeIncomplete, TenantPurgeBusy, TenantPurgeFailed,
                    TenantPurgeOutcomeOpen):
            assert issubclass(cls, TenantPurgeError)


class TestTheReadTimeout:
    """Knovas may wait about 20 s for uploads in flight before it deletes
    anything, then deletes; the client's ordinary read timeout is not meant
    for that (SS-1166). That it ends before nginx gives up is
    test_web_timeouts.py's."""

    def test_the_purge_uses_its_own_read_timeout_and_a_short_connect(self):
        client, session = _purge(_response(200, {"status": "success"}))
        client.delete_all_documents(TENANT)
        assert session.calls[0]["timeout"] == (PURGE_CONNECT_TIMEOUT_SECONDS,
                                               client.purge_read_timeout)

    def test_the_default_outlasts_the_wait(self):
        assert _client().purge_read_timeout == DEFAULT_PURGE_READ_TIMEOUT_SECONDS
        assert DEFAULT_PURGE_READ_TIMEOUT_SECONDS >= 20 + 60
        assert MIN_PURGE_READ_TIMEOUT_SECONDS > 20
        assert (MIN_PURGE_READ_TIMEOUT_SECONDS <= DEFAULT_PURGE_READ_TIMEOUT_SECONDS
                <= MAX_PURGE_READ_TIMEOUT_SECONDS)

    def test_the_config_sets_it(self):
        assert _client(**{"api.purge_read_timeout": "120"}).purge_read_timeout == 120

    def test_the_environment_wins(self, monkeypatch):
        monkeypatch.setenv("SEMANTIX_PURGE_READ_TIMEOUT", "100")
        assert _client(**{"api.purge_read_timeout": "120"}).purge_read_timeout == 100

    @pytest.mark.parametrize("value, expected", [
        ("5", MIN_PURGE_READ_TIMEOUT_SECONDS),
        ("0", MIN_PURGE_READ_TIMEOUT_SECONDS),
        ("999", MAX_PURGE_READ_TIMEOUT_SECONDS),
        (str(MAX_PURGE_READ_TIMEOUT_SECONDS + 1), MAX_PURGE_READ_TIMEOUT_SECONDS),
        (str(MAX_PURGE_READ_TIMEOUT_SECONDS), MAX_PURGE_READ_TIMEOUT_SECONDS),
    ])
    def test_the_environment_is_clamped(self, monkeypatch, value, expected):
        monkeypatch.setenv("SEMANTIX_PURGE_READ_TIMEOUT", value)
        assert _client().purge_read_timeout == expected

    def test_the_config_is_clamped_too(self):
        assert _client(**{"api.purge_read_timeout": "600"}).purge_read_timeout == \
            MAX_PURGE_READ_TIMEOUT_SECONDS

    def test_other_calls_keep_the_ordinary_timeout(self):
        assert _client().http_read_timeout == 5

    def test_the_shipped_config_names_the_setting(self):
        from pathlib import Path

        config = (Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(
            encoding="utf-8")
        assert (f'purge_read_timeout: "${{SEMANTIX_PURGE_READ_TIMEOUT:-'
                f'{DEFAULT_PURGE_READ_TIMEOUT_SECONDS}}}"') in config
