"""'Gesamten Bestand loeschen' says what happened, on both paths (SS-1099, SS-1166).

Knovas answers the purge in four ways (tests/test_tenant_purge_client.py),
and the console used to read three of them as one: "Der Bestand wurde NICHT
geloescht". For an incomplete purge that was false -- the documents are gone
from search -- and no audit entry recorded it, although the audit log is the
only trace left that the corpus is gone.

``execute_corpus_purge`` is called from the Dokumente route (an administrator
acting alone) and from the Freigaben tab (a second person confirmed). Both
must say the same thing for each answer and leave the same record:

- complete: ``documents.purged_all``; the request is executed;
- incomplete: ``documents.purge_incomplete`` with the open steps; the page
  says the documents are gone and that the purge must run again; the
  request stays approved, so it can;
- busy: nothing deleted, nothing audited; retry in N seconds;
- unanswered: the outcome is open; ``documents.purge_unanswered``;
- failed: nothing deleted; today's message.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from knovas_client import (
    TenantPurgeBusy,
    TenantPurgeFailed,
    TenantPurgeIncomplete,
    TenantPurgeUnanswered,
)

STEPS = ["postgres:document_ratings", "redis:queued_jobs"]
COMPLETE = {"status": "success", "message": "All documents deleted successfully",
            "weaviate_tenant_reset": True, "postgres_rows_deleted": {"documents": 3}}


def _incomplete():
    return TenantPurgeIncomplete("The purge did not finish.", list(STEPS))


def _busy(seconds=30):
    return TenantPurgeBusy("1 upload(s) still being stored", seconds)


def _unanswered():
    return TenantPurgeUnanswered("no answer within 150 s", timeout_seconds=150)


def _failed():
    return TenantPurgeFailed("Weaviate tenant reset failed", status=500,
                             error_code="INTERNAL_ERROR")


# ── execute_corpus_purge on its own ────────────────────────────────────────


class _Client:
    customer_id = "tenant-a"

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def delete_all_documents(self, confirm):
        self.calls += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        return dict(self.answer)


@pytest.fixture
def audited(monkeypatch):
    from identity import audit

    rows = []
    monkeypatch.setattr(audit, "record", lambda conn, **kw: rows.append(kw))
    return rows


ACTOR = SimpleNamespace(id="u-1", email="chef@kanzlei.ch", roles=frozenset({"admin"}))
PAYLOAD = {"action": "purge_all_documents", "confirm_client_id": "tenant-a"}


def _run(answer):
    from web_interface.admin_documents import execute_corpus_purge

    return execute_corpus_purge(_Client(answer), PAYLOAD, actor=ACTOR, conn=None)


class TestExecuteCorpusPurge:
    def test_a_complete_purge_is_recorded_as_purged_all(self, audited):
        result = _run(COMPLETE)
        assert result["purged"] is True
        assert not result.get("failed")
        assert [r["action"] for r in audited] == ["documents.purged_all"]

    def test_an_incomplete_purge_is_recorded_with_its_open_steps(self, audited):
        result = _run(_incomplete())
        assert result["purged"] is False
        assert result["incomplete"] is True and result["documents_removed"] is True
        assert result["failed_steps"] == STEPS
        # A non-empty `failed` keeps an approved request approved and
        # retryable (admin_approvals' executor contract): repeating the purge
        # is what finishes it.
        assert result["failed"] == STEPS
        (row,) = audited
        assert row["action"] == "documents.purge_incomplete"
        assert row["outcome"] == "error"
        assert row["target_type"] == "tenant" and row["target_id"] == "tenant-a"
        assert row["detail"] == {"failed_steps": STEPS, "documents_removed": True}

    def test_the_incomplete_text_says_both_facts(self, audited):
        text = _run(_incomplete())["failed_message"]
        assert "Die Dokumente sind aus der Suche entfernt" in text
        assert "nicht vollstaendig" in text
        assert "erneut ausfuehren" in text
        assert "postgres:document_ratings" in text

    def test_busy_deleted_nothing_and_says_when_to_retry(self, audited):
        from web_interface.guarded import ExecutionFailed

        with pytest.raises(ExecutionFailed) as caught:
            _run(_busy(30))
        assert caught.value.status == 503
        assert caught.value.text.startswith("Nichts geloescht")
        assert "in 30 Sekunden erneut versuchen" in caught.value.text
        assert audited == [], "nothing was deleted, so there is nothing to record"

    def test_unanswered_leaves_the_outcome_open_and_records_the_attempt(self, audited):
        from web_interface.guarded import ExecutionFailed

        with pytest.raises(ExecutionFailed) as caught:
            _run(_unanswered())
        assert caught.value.status == 504
        assert "ist offen" in caught.value.text
        assert "NICHT geloescht" not in caught.value.text
        (row,) = audited
        assert row["action"] == "documents.purge_unanswered"
        assert row["outcome"] == "error"
        assert row["detail"] == {"documents_removed": None, "http_status": None,
                                 "timeout_seconds": 150}

    @pytest.mark.parametrize("answer", [_failed(), RuntimeError("backend down")])
    def test_failed_keeps_todays_message(self, audited, answer):
        from web_interface.admin_documents import PURGE_FAILED_TEXT
        from web_interface.guarded import ExecutionFailed

        with pytest.raises(ExecutionFailed) as caught:
            _run(answer)
        assert caught.value.status == 502
        assert caught.value.text == PURGE_FAILED_TEXT
        assert "NICHT geloescht" in PURGE_FAILED_TEXT
        assert audited == []

    @pytest.mark.parametrize("answer", [COMPLETE, _incomplete(), _unanswered()])
    def test_no_audit_entry_names_a_document(self, audited, answer):
        """Detail keys are a closed set of counts, flags and step names."""
        try:
            _run(answer)
        except Exception:  # noqa: BLE001 - only the record matters here
            pass
        allowed = {"message", "weaviate_tenant_reset", "postgres_rows_deleted",
                   "failed_steps", "documents_removed", "http_status", "timeout_seconds"}
        for row in audited:
            assert set(row["detail"]) <= allowed, row["detail"]

    def test_the_call_is_made_once(self, audited):
        from web_interface.admin_documents import execute_corpus_purge
        from web_interface.guarded import ExecutionFailed

        for answer in (COMPLETE, _incomplete(), _busy(), _unanswered(), _failed()):
            client = _Client(answer)
            try:
                execute_corpus_purge(client, PAYLOAD, actor=ACTOR, conn=None)
            except ExecutionFailed:
                pass
            assert client.calls == 1


# ── the real console: the Dokumente route and the Freigaben tab ───────────

from conftest import DummyKnovasClient, _identity_app, platform_db_reachable  # noqa: E402


class _PurgeClient(DummyKnovasClient):
    """DummyKnovasClient whose purge answers from ``answers``, in order."""

    def __init__(self, config):
        super().__init__(config)
        self.answers: list = []
        self.purge_calls = 0

    def delete_all_documents(self, confirm_client_id):
        self.purge_calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return dict(answer)


def _answer(*answers):
    client = DummyKnovasClient.last_instance
    assert isinstance(client, _PurgeClient)
    client.answers = list(answers)
    return client


def _audit(db, action):
    return db.execute(
        "SELECT outcome, detail, actor_email_snapshot, target_id FROM audit_log "
        "WHERE action = %s ORDER BY id", (action,),
    ).fetchall()


def _status(db, request_id):
    return db.execute("SELECT status FROM approval_requests WHERE id = %s",
                      (request_id,)).fetchone()[0]


def _html(response):
    import html

    return html.unescape(response.data.decode("utf-8"))


@pytest.mark.skipif(not platform_db_reachable(),
                    reason="No PostgreSQL at the identity test DSN")
class TestLive:
    @pytest.fixture
    def console(self, platform_db, tmp_path, monkeypatch):
        return _identity_app(platform_db, tmp_path, monkeypatch,
                             client_cls=_PurgeClient).test_client()

    @pytest.fixture
    def people(self, identity_repo):
        from _console import PASSWORD

        out = {}
        for email, role in (("chef@kanzlei.ch", "admin"), ("pruefer@kanzlei.ch", "approver")):
            user = identity_repo.create(email=email, display_name=email.split("@")[0],
                                        password=PASSWORD)
            identity_repo.grant_role(user.id, role)
            out[role] = identity_repo.get(user.id)
        return out

    def _purge(self, console, *, signed_in=False):
        from _console import post_form, sign_in

        if not signed_in:
            sign_in(console, "chef@kanzlei.ch")
        return post_form(console, "/admin/documents/purge", page="/admin/documents",
                         confirm_client_id="tenant-a")

    # -- the route: an administrator acting alone (the bypass is on) ------

    def test_route_complete(self, console, people, platform_db):
        client = _answer(COMPLETE)
        r = self._purge(console)
        assert r.status_code == 200
        assert "Der gesamte Dokumentbestand dieses Mandanten wurde geloescht." in _html(r)
        assert client.purge_calls == 1
        assert len(_audit(platform_db, "documents.purged_all")) == 1
        assert _audit(platform_db, "documents.purge_incomplete") == []
        assert len(_audit(platform_db, "approval.bypassed")) == 1

    def test_route_incomplete(self, console, people, platform_db):
        _answer(_incomplete())
        r = self._purge(console)
        page = _html(r)
        assert r.status_code == 502
        assert "Die Dokumente sind aus der Suche entfernt" in page
        assert "nicht vollstaendig" in page and "erneut ausfuehren" in page
        assert "NICHT geloescht" not in page
        (row,) = _audit(platform_db, "documents.purge_incomplete")
        assert row[0] == "error"
        assert row[1] == {"failed_steps": STEPS, "documents_removed": True}
        assert row[2:] == ("chef@kanzlei.ch", "tenant-a")
        assert _audit(platform_db, "documents.purged_all") == []
        # The purge ran, by one person: the bypass is on record too.
        assert len(_audit(platform_db, "approval.bypassed")) == 1

    def test_route_incomplete_then_again_completes(self, console, people, platform_db):
        client = _answer(_incomplete(), COMPLETE)
        self._purge(console)
        r = self._purge(console, signed_in=True)
        assert r.status_code == 200
        assert client.purge_calls == 2
        assert len(_audit(platform_db, "documents.purge_incomplete")) == 1
        assert len(_audit(platform_db, "documents.purged_all")) == 1

    def test_route_busy(self, console, people, platform_db):
        _answer(_busy(45))
        r = self._purge(console)
        page = _html(r)
        assert r.status_code == 503
        assert "Nichts geloescht" in page and "in 45 Sekunden erneut versuchen" in page
        for action in ("documents.purged_all", "documents.purge_incomplete",
                       "documents.purge_unanswered", "approval.bypassed"):
            assert _audit(platform_db, action) == [], action

    def test_route_unanswered(self, console, people, platform_db):
        _answer(_unanswered())
        r = self._purge(console)
        page = _html(r)
        assert r.status_code == 504
        assert "ist offen" in page and "NICHT geloescht" not in page
        assert len(_audit(platform_db, "documents.purge_unanswered")) == 1
        assert _audit(platform_db, "documents.purged_all") == []

    def test_route_failed(self, console, people, platform_db):
        from web_interface.admin_documents import PURGE_FAILED_TEXT

        _answer(_failed())
        r = self._purge(console)
        assert r.status_code == 502
        assert PURGE_FAILED_TEXT in _html(r)
        for action in ("documents.purged_all", "documents.purge_incomplete",
                       "documents.purge_unanswered", "approval.bypassed"):
            assert _audit(platform_db, action) == [], action

    # -- the Freigaben tab: queued by the admin, confirmed by an approver --

    @pytest.fixture
    def queued(self, console, people, platform_db, identity_repo):
        """Strict mode: the admin's purge is queued; returns the request id."""
        from identity.approvals import ApprovalService

        ApprovalService(platform_db, identity_repo).set_admin_bypass(False, by=people["admin"])
        r = self._purge(console)
        assert "Zur Freigabe eingereicht" in _html(r)
        assert DummyKnovasClient.last_instance.purge_calls == 0
        with console.session_transaction() as session:
            token = session.get("csrf_token")
        console.post("/logout", data={"csrf_token": token})
        (req,) = ApprovalService(platform_db, identity_repo).pending()
        return str(req.id)

    def _approve(self, console, request_id):
        from _console import post_form, sign_in

        sign_in(console, "pruefer@kanzlei.ch")
        return post_form(console, f"/admin/approvals/{request_id}/approve",
                         page="/admin/approvals")

    def _execute(self, console, request_id):
        from _console import post_form

        return post_form(console, f"/admin/approvals/{request_id}/execute",
                         page="/admin/approvals")

    def test_approvals_complete(self, console, queued, platform_db):
        _answer(COMPLETE)
        r = self._approve(console, queued)
        assert "Freigegeben und ausgefuehrt." in _html(r)
        assert _status(platform_db, queued) == "executed"
        (row,) = _audit(platform_db, "documents.purged_all")
        assert row[2] == "pruefer@kanzlei.ch", "the executor is the person who confirmed"

    def test_approvals_incomplete_stays_approved_and_a_second_run_finishes(
        self, console, queued, platform_db
    ):
        client = _answer(_incomplete(), COMPLETE)
        r = self._approve(console, queued)
        page = _html(r)
        assert "Die Dokumente sind aus der Suche entfernt" in page
        assert "nicht vollstaendig" in page and "erneut ausfuehren" in page
        assert "Dokument(e) konnten nicht geaendert werden" not in page
        assert "NICHT geloescht" not in page
        assert _status(platform_db, queued) == "approved"
        (row,) = _audit(platform_db, "documents.purge_incomplete")
        assert row[1] == {"failed_steps": STEPS, "documents_removed": True}
        assert _audit(platform_db, "documents.purged_all") == []

        r2 = self._execute(console, queued)
        assert "Freigegeben und ausgefuehrt." in _html(r2)
        assert client.purge_calls == 2
        assert _status(platform_db, queued) == "executed"
        assert len(_audit(platform_db, "documents.purged_all")) == 1

    def test_approvals_busy(self, console, queued, platform_db):
        _answer(_busy(30))
        page = _html(self._approve(console, queued))
        assert "Nichts geloescht" in page and "in 30 Sekunden erneut versuchen" in page
        assert _status(platform_db, queued) == "approved"
        for action in ("documents.purged_all", "documents.purge_incomplete",
                       "documents.purge_unanswered"):
            assert _audit(platform_db, action) == [], action

    def test_approvals_unanswered(self, console, queued, platform_db):
        _answer(_unanswered())
        page = _html(self._approve(console, queued))
        assert "ist offen" in page and "NICHT geloescht" not in page
        assert _status(platform_db, queued) == "approved"
        assert len(_audit(platform_db, "documents.purge_unanswered")) == 1

    def test_approvals_failed(self, console, queued, platform_db):
        from web_interface.admin_documents import PURGE_FAILED_TEXT

        _answer(_failed())
        page = _html(self._approve(console, queued))
        assert PURGE_FAILED_TEXT in page
        assert _status(platform_db, queued) == "approved"
        for action in ("documents.purged_all", "documents.purge_incomplete",
                       "documents.purge_unanswered"):
            assert _audit(platform_db, action) == [], action
