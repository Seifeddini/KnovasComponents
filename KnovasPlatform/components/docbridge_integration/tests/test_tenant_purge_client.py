"""delete_all_documents tells every answer of the purge apart (SS-1099, SS-1166).

Knovas answers ``DELETE /secured/delete_all_documents`` in four ways
(Secure_API.md, "Delete all documents"): 200 when every step succeeded; 500
``TENANT_PURGE_INCOMPLETE`` when the search index was reset -- the documents
are gone -- but a database, write-back or Redis step still failed; 503
``TENANT_PURGE_BUSY`` with ``Retry-After`` when it stopped before deleting
anything; any other error when nothing reliable was deleted. Before this the
client raised one HTTPError for all three failures, and the console told an
administrator whose documents were gone that nothing had been deleted.

Each answer is one exception type here, the request goes out exactly once
whatever comes back (a destructive call is never replayed), and a call that
got no answer is not reported as one that deleted nothing.
"""

from __future__ import annotations

import json

import pytest
import requests
import urllib3

from knovas_client import (
    DEFAULT_PURGE_READ_TIMEOUT_SECONDS,
    MIN_PURGE_READ_TIMEOUT_SECONDS,
    PURGE_CONNECT_TIMEOUT_SECONDS,
    KnovasAPIClient,
    TenantPurgeBusy,
    TenantPurgeError,
    TenantPurgeFailed,
    TenantPurgeIncomplete,
    TenantPurgeUnanswered,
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


def _response(status, body=None, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = b"" if body is None else json.dumps(body).encode("utf-8")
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


INCOMPLETE_BODY = {
    "status": "error",
    "error_code": "TENANT_PURGE_INCOMPLETE",
    "error": "The purge did not finish. Your documents were removed from search, but these "
             "steps still failed after their retries: postgres:document_ratings, "
             "redis:queued_jobs. Send the request again; repeating it is safe.",
    "incomplete": True,
    "documents_removed": True,
    "failed_steps": ["postgres:document_ratings", "redis:queued_jobs"],
}
BUSY_BODY = {
    "status": "error",
    "error_code": "TENANT_PURGE_BUSY",
    "error": "1 upload(s) of this tenant are still being stored; nothing was deleted. Retry in a minute.",
    "documents_removed": False,
}


class TestEveryAnswerIsItsOwnOutcome:
    def test_a_complete_purge_returns_the_summary(self):
        body = {"status": "success", "message": "All documents deleted successfully",
                "weaviate_tenant_reset": True, "postgres_rows_deleted": {"documents": 12}}
        client, session = _purge(_response(200, body))
        assert client.delete_all_documents(TENANT) == body
        assert len(session.calls) == 1

    def test_incomplete_says_the_documents_are_gone_and_names_the_steps(self):
        client, session = _purge(_response(500, INCOMPLETE_BODY))
        with pytest.raises(TenantPurgeIncomplete) as caught:
            client.delete_all_documents(TENANT)
        exc = caught.value
        assert exc.documents_removed is True
        assert exc.failed_steps == ["postgres:document_ratings", "redis:queued_jobs"]
        assert (exc.status, exc.error_code) == (500, "TENANT_PURGE_INCOMPLETE")
        assert len(session.calls) == 1, "an incomplete purge is finished by a person, not replayed"

    def test_busy_says_nothing_was_deleted_and_when_to_retry(self):
        client, session = _purge(_response(503, BUSY_BODY, {"Retry-After": "30"}))
        with pytest.raises(TenantPurgeBusy) as caught:
            client.delete_all_documents(TENANT)
        exc = caught.value
        assert exc.documents_removed is False
        assert exc.retry_after == 30
        assert (exc.status, exc.error_code) == (503, "TENANT_PURGE_BUSY")
        assert len(session.calls) == 1

    @pytest.mark.parametrize("header", [None, "", "soon", "-5", "Wed, 21 Oct 2026 07:28:00 GMT"])
    def test_busy_without_a_usable_retry_after_waits_a_minute(self, header):
        headers = {} if header is None else {"Retry-After": header}
        client, _ = _purge(_response(503, BUSY_BODY, headers))
        with pytest.raises(TenantPurgeBusy) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.retry_after == 60

    def test_a_retry_after_beyond_an_hour_is_capped(self):
        client, _ = _purge(_response(503, BUSY_BODY, {"Retry-After": "86400"}))
        with pytest.raises(TenantPurgeBusy) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.retry_after == 3600

    @pytest.mark.parametrize("status, body", [
        (500, {"status": "error", "error_code": "INTERNAL_ERROR",
               "error": "Weaviate tenant reset failed"}),
        (400, {"status": "error", "error": "confirm_client_id does not match"}),
        (403, {"status": "error", "error": "certificate revoked"}),
        # A 503 without the purge's code is the gateway's: secure-api never saw it.
        (503, {"status": "error", "error_code": "SERVICE_UNAVAILABLE", "error": "down"}),
        (500, None),
        # The code alone does not make the outcome: the status has to match it.
        (500, {**BUSY_BODY}),
    ])
    def test_any_other_error_is_failed_with_nothing_deleted(self, status, body):
        client, session = _purge(_response(status, body))
        with pytest.raises(TenantPurgeFailed) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.documents_removed is False
        assert caught.value.status == status
        assert len(session.calls) == 1

    @pytest.mark.parametrize("status", [502, 504])
    def test_a_gateway_error_leaves_the_outcome_open(self, status):
        """502/504 come from a proxy in front of secure-api: the purge may be
        running behind it, so 'nothing deleted' would be a guess."""
        client, session = _purge(_response(status, None))
        with pytest.raises(TenantPurgeUnanswered) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.documents_removed is None
        assert caught.value.status == status
        assert len(session.calls) == 1

    def test_a_read_timeout_leaves_the_outcome_open(self):
        client, session = _purge(requests.exceptions.ReadTimeout("read timed out"))
        with pytest.raises(TenantPurgeUnanswered) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.documents_removed is None
        assert caught.value.timeout_seconds == client.purge_read_timeout
        assert len(session.calls) == 1, "a timed-out purge must not be sent again"

    def test_a_connection_dropped_after_sending_leaves_the_outcome_open(self):
        dropped = requests.exceptions.ConnectionError(
            urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError()))
        client, session = _purge(dropped)
        with pytest.raises(TenantPurgeUnanswered):
            client.delete_all_documents(TENANT)
        assert len(session.calls) == 1

    @pytest.mark.parametrize("error", [
        requests.exceptions.ConnectTimeout("connect timed out"),
        requests.exceptions.ConnectionError("Failed to establish a new connection"),
        requests.exceptions.SSLError("handshake failure"),
    ])
    def test_a_connection_that_never_opened_deleted_nothing(self, error):
        client, session = _purge(error)
        with pytest.raises(TenantPurgeFailed) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.documents_removed is False
        assert caught.value.status is None
        assert len(session.calls) == 1

    def test_every_outcome_is_a_tenant_purge_error(self):
        for cls in (TenantPurgeIncomplete, TenantPurgeBusy, TenantPurgeFailed,
                    TenantPurgeUnanswered):
            assert issubclass(cls, TenantPurgeError)


class TestAnOlderKnovas:
    """Before SS-1099 Knovas answered 200 'All documents deleted successfully'
    with -1 for a table it failed to purge (FND-0266). A Platform released
    before that fix reaches production must not call that a complete purge."""

    def test_a_failed_table_in_a_200_is_incomplete(self):
        body = {"status": "success", "message": "All documents deleted successfully",
                "weaviate_tenant_reset": True,
                "postgres_rows_deleted": {"documents": 12, "document_ratings": -1,
                                          "write_back_change_sets": -1}}
        client, _ = _purge(_response(200, body))
        with pytest.raises(TenantPurgeIncomplete) as caught:
            client.delete_all_documents(TENANT)
        assert caught.value.documents_removed is True
        assert caught.value.failed_steps == ["postgres:document_ratings",
                                             "postgres:write_back_change_sets"]

    def test_zero_rows_is_still_complete(self):
        body = {"status": "success", "weaviate_tenant_reset": True,
                "postgres_rows_deleted": {"documents": 0}}
        client, _ = _purge(_response(200, body))
        assert client.delete_all_documents(TENANT)["postgres_rows_deleted"] == {"documents": 0}


class TestTheReadTimeout:
    """The purge may wait about 20 s for uploads in flight before it deletes
    anything, then deletes; the client's ordinary read timeout is not meant
    for that (SS-1166)."""

    def test_the_purge_uses_its_own_read_timeout_and_a_short_connect(self):
        client, session = _purge(_response(200, {"status": "success"}))
        client.delete_all_documents(TENANT)
        assert session.calls[0]["timeout"] == (PURGE_CONNECT_TIMEOUT_SECONDS,
                                               client.purge_read_timeout)

    def test_the_default_outlasts_the_wait(self):
        assert _client().purge_read_timeout == DEFAULT_PURGE_READ_TIMEOUT_SECONDS
        # 20 s of waiting for uploads in flight, then the deletion itself. That
        # it ends before gunicorn and nginx give up is test_web_timeouts.py's.
        assert DEFAULT_PURGE_READ_TIMEOUT_SECONDS >= 20 + 60

    def test_the_config_sets_it(self):
        assert _client(**{"api.purge_read_timeout": "240"}).purge_read_timeout == 240

    def test_the_environment_wins(self, monkeypatch):
        monkeypatch.setenv("SEMANTIX_PURGE_READ_TIMEOUT", "200")
        assert _client(**{"api.purge_read_timeout": "240"}).purge_read_timeout == 200

    def test_it_never_drops_below_the_wait(self, monkeypatch):
        monkeypatch.setenv("SEMANTIX_PURGE_READ_TIMEOUT", "5")
        assert _client().purge_read_timeout == MIN_PURGE_READ_TIMEOUT_SECONDS
        assert MIN_PURGE_READ_TIMEOUT_SECONDS > 20

    def test_other_calls_keep_the_ordinary_timeout(self):
        assert _client().http_read_timeout == 5

    def test_the_shipped_config_names_the_setting(self):
        from pathlib import Path

        config = (Path(__file__).resolve().parents[1] / "config" / "config.yaml").read_text(
            encoding="utf-8")
        assert (f'purge_read_timeout: "${{SEMANTIX_PURGE_READ_TIMEOUT:-'
                f'{DEFAULT_PURGE_READ_TIMEOUT_SECONDS}}}"') in config
