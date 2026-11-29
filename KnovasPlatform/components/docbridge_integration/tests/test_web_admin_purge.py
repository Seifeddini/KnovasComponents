"""'Gesamten Bestand loeschen' says what happened, on both paths (SS-1099, SS-1166).

``execute_corpus_purge`` is called from the Dokumente route (an administrator
acting alone) and from the Freigaben tab (a second person confirmed). Both
say the same thing for each of Knovas's answers and leave the same record:

- complete: ``documents.purged_all``; the request is executed;
- incomplete: ``documents.purge_incomplete`` with the open step categories;
  the page says the documents are gone and that the purge must run again;
  the request stays approved, so it can;
- busy: ``documents.purge_refused`` (denied); this request deleted nothing;
- outcome open: ``documents.purge_outcome_open``; "ob geloescht wurde, ist
  offen";
- failed: ``documents.purge_failed``; nothing deleted, today's message.

Every entry says how the purge was reached (``via``: alone or approval) and
names categories, never a document. The route answers with a redirect
(Post/Redirect/Get), so the page after it is not inside the purge's wait and
a reload does not send the purge again. A request left approved shows its
last attempt, so an old approval is not run blindly.
"""

from __future__ import annotations

import html as html_lib
from types import SimpleNamespace

import pytest

from knovas_client import (
    TenantPurgeBusy,
    TenantPurgeFailed,
    TenantPurgeIncomplete,
    TenantPurgeOutcomeOpen,
)

STEPS = ["document_fields", "uploads"]
COMPLETE = {"status": "success", "message": "All documents deleted successfully",
            "weaviate_tenant_reset": True, "postgres_rows_deleted": {"documents": 3}}


def _incomplete(steps=None, removed=True):
    return TenantPurgeIncomplete("The purge did not finish.",
                                 list(STEPS if steps is None else steps),
                                 documents_removed=removed)


def _busy(seconds=30):
    return TenantPurgeBusy("1 upload(s) still being stored", seconds)


def _open(reason="no_answer", status=None, code=None, timeout=150):
    return TenantPurgeOutcomeOpen("no answer", reason=reason, status=status,
                                  error_code=code, timeout_seconds=timeout)


def _failed(code="INTERNAL_ERROR"):
    return TenantPurgeFailed("Weaviate tenant reset failed", status=500, error_code=code)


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


def _run(answer, via="alone"):
    from web_interface.admin_documents import execute_corpus_purge

    return execute_corpus_purge(_Client(answer), PAYLOAD, actor=ACTOR, conn=None, via=via)


def _refused(answer, via="alone"):
    from web_interface.guarded import ExecutionFailed

    with pytest.raises(ExecutionFailed) as caught:
        _run(answer, via)
    return caught.value


class TestExecuteCorpusPurge:
    def test_complete(self, audited):
        result = _run(COMPLETE)
        assert result["purged"] is True and not result.get("incomplete")
        (row,) = audited
        assert row["action"] == "documents.purged_all"
        assert row["detail"]["via"] == "alone"

    def test_incomplete_is_recorded_with_its_open_categories(self, audited):
        result = _run(_incomplete(), via="approval")
        assert result["purged"] is False
        assert result["incomplete"] is True and result["documents_removed"] is True
        assert result["failed_steps"] == STEPS
        (row,) = audited
        assert row["action"] == "documents.purge_incomplete"
        assert row["outcome"] == "error"
        assert row["target_type"] == "tenant" and row["target_id"] == "tenant-a"
        assert row["detail"] == {"result": "incomplete", "failed_steps": STEPS,
                                 "documents_removed": True, "via": "approval"}

    def test_the_incomplete_text_says_both_facts_in_german(self, audited):
        text = _run(_incomplete())["failed_message"]
        assert text.startswith("Die Dokumente sind aus der Suche entfernt")
        assert "nicht vollständig" in text and "erneut ausführen" in text
        assert "offen: Dokumentfelder, Uploads" in text
        assert "document_fields" not in text, "a known category reads in German"
        assert "seither hochgeladen" in text, "a re-run also deletes newer uploads"

    def test_every_known_category_has_a_label(self, audited):
        from web_interface.admin_documents import PURGE_STEP_LABELS

        for category in ("document_records", "document_fields", "knowledge_graph_links",
                         "source_links", "change_sets", "uploads", "summaries",
                         "search_index", "unbekannt"):
            assert PURGE_STEP_LABELS.get(category), category

    def test_an_unknown_category_is_shown_verbatim(self, audited):
        text = _run(_incomplete(["postgres:document_ratings", "<b>neu</b>"]))["failed_message"]
        assert "postgres:document_ratings" in text and "<b>neu</b>" in text

    def test_an_empty_step_list_never_reads_as_nothing_left(self, audited):
        result = _run(_incomplete([]))
        assert result["failed_steps"] == ["unbekannt"]
        assert audited[0]["detail"]["failed_steps"] == ["unbekannt"]

    def test_incomplete_with_documents_still_in_search(self, audited):
        text = _run(_incomplete(removed=False))["failed_message"]
        assert "aus der Suche entfernt" not in text
        assert "nicht vollständig" in text
        assert audited[0]["detail"]["documents_removed"] is False

    def test_busy_says_this_request_deleted_nothing(self, audited):
        exc = _refused(_busy(30))
        assert (exc.status, exc.outcome) == (503, "busy")
        assert exc.text.startswith("Diese Anfrage hat nichts gelöscht")
        assert "Dokumentliste" in exc.text, "an earlier purge may still be deleting"
        assert "in 30 Sekunden erneut versuchen" in exc.text
        (row,) = audited
        assert row["action"] == "documents.purge_refused"
        assert row["outcome"] == "denied"
        assert row["detail"] == {"result": "busy", "documents_removed": False,
                                 "retry_after": 30, "via": "alone"}

    def test_no_answer_leaves_the_outcome_open(self, audited):
        exc = _refused(_open())
        assert (exc.status, exc.outcome) == (504, "open")
        assert "innerhalb von 150 Sekunden" in exc.text
        assert "ist offen" in exc.text and "NICHT" not in exc.text
        assert "erneut ausführen oder Knovas kontaktieren" in exc.text
        assert "seither hochgeladen" in exc.text
        (row,) = audited
        assert row["action"] == "documents.purge_outcome_open"
        assert row["outcome"] == "error"
        assert row["detail"] == {"result": "open", "reason": "no_answer",
                                 "documents_removed": None, "http_status": None,
                                 "error_code": None, "timeout_seconds": 150,
                                 "via": "alone"}

    def test_an_error_answer_that_does_not_say_leaves_it_open(self, audited):
        """An older Knovas's INTERNAL_ERROR may follow a deleted search index."""
        exc = _refused(_open(reason="error_answer", status=500, code="INTERNAL_ERROR",
                             timeout=None))
        assert exc.outcome == "open"
        assert "HTTP 500" in exc.text and "ist offen" in exc.text
        assert audited[0]["detail"]["error_code"] == "INTERNAL_ERROR"

    @pytest.mark.parametrize("answer", [RuntimeError("a bug in a fake"), KeyError("x")])
    def test_an_unknown_exception_leaves_it_open(self, audited, answer):
        assert _refused(answer).outcome == "open"
        assert audited[0]["action"] == "documents.purge_outcome_open"

    def test_failed_keeps_todays_message(self, audited):
        from web_interface.admin_documents import PURGE_FAILED_TEXT

        exc = _refused(_failed())
        assert (exc.status, exc.outcome) == (502, "failed")
        assert exc.text == PURGE_FAILED_TEXT
        (row,) = audited
        assert row["action"] == "documents.purge_failed"
        assert row["outcome"] == "error"
        assert row["detail"] == {"result": "failed", "documents_removed": False,
                                 "http_status": 500, "error_code": "INTERNAL_ERROR",
                                 "via": "alone"}

    def test_a_confirmation_refused_before_sending_is_failed(self, audited):
        assert _refused(ValueError("Die Bestaetigung entspricht nicht ...")).outcome == "failed"
        assert audited[0]["detail"]["http_status"] is None

    def test_an_error_code_is_kept_only_as_a_code(self, audited):
        _refused(_failed(code="<script>alert(1)</script>"))
        assert audited[0]["detail"]["error_code"] is None

    def test_no_entry_names_a_document(self, audited):
        allowed = {"message", "weaviate_tenant_reset", "postgres_rows_deleted", "result",
                   "reason", "failed_steps", "documents_removed", "http_status",
                   "error_code", "timeout_seconds", "retry_after", "via"}
        for answer in (COMPLETE, _incomplete(), _busy(), _open(), _failed()):
            try:
                _run(answer)
            except Exception:  # noqa: BLE001 - only the record matters here
                pass
        assert len(audited) == 5
        for row in audited:
            assert set(row["detail"]) <= allowed, row["detail"]

    def test_the_call_is_made_once(self, audited):
        from web_interface.admin_documents import execute_corpus_purge
        from web_interface.guarded import ExecutionFailed

        for answer in (COMPLETE, _incomplete(), _busy(), _open(), _failed()):
            client = _Client(answer)
            try:
                execute_corpus_purge(client, PAYLOAD, actor=ACTOR, conn=None, via="alone")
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


def _text(response):
    return html_lib.unescape(response.data.decode("utf-8"))


PURGE_ACTIONS = ("documents.purged_all", "documents.purge_incomplete",
                 "documents.purge_refused", "documents.purge_outcome_open",
                 "documents.purge_failed")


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

    def _post_purge(self, console, *, signed_in=False):
        from _console import post_form, sign_in

        if not signed_in:
            sign_in(console, "chef@kanzlei.ch")
        return post_form(console, "/admin/documents/purge", page="/admin/documents",
                         confirm_client_id="tenant-a")

    def _purge(self, console, *, signed_in=False):
        """POST, check it is a redirect to the inventory, then load that page."""
        r = self._post_purge(console, signed_in=signed_in)
        assert r.status_code == 303, r.status_code
        assert r.headers["Location"].endswith("/admin/documents")
        page = console.get(r.headers["Location"])
        assert page.status_code == 200
        return page

    def _only(self, db, action):
        for other in PURGE_ACTIONS:
            assert len(_audit(db, other)) == (1 if other == action else 0), other
        (row,) = _audit(db, action)
        return row

    # -- the route: an administrator acting alone (the bypass is on) ------

    def test_route_complete(self, console, people, platform_db):
        client = _answer(COMPLETE)
        page = _text(self._purge(console))
        assert "Der gesamte Dokumentbestand dieses Mandanten wurde geloescht." in page
        assert client.purge_calls == 1
        assert self._only(platform_db, "documents.purged_all")[1]["via"] == "alone"
        assert len(_audit(platform_db, "approval.bypassed")) == 1

    def test_the_message_is_shown_once(self, console, people, platform_db):
        _answer(COMPLETE)
        self._purge(console)
        again = _text(console.get("/admin/documents"))
        assert "wurde geloescht" not in again

    def test_route_incomplete(self, console, people, platform_db):
        _answer(_incomplete())
        page = _text(self._purge(console))
        assert "Die Dokumente sind aus der Suche entfernt" in page
        assert "nicht vollständig" in page and "erneut ausführen" in page
        assert "NICHT geloescht" not in page
        row = self._only(platform_db, "documents.purge_incomplete")
        assert row[0] == "error"
        assert row[1] == {"result": "incomplete", "failed_steps": STEPS,
                          "documents_removed": True, "via": "alone"}
        assert row[2:] == ("chef@kanzlei.ch", "tenant-a")
        assert len(_audit(platform_db, "approval.bypassed")) == 1

    def test_an_unknown_category_is_escaped_on_the_page(self, console, people):
        _answer(_incomplete(["<b>neu</b>"]))
        raw = self._purge(console).data.decode("utf-8")
        assert "&lt;b&gt;neu&lt;/b&gt;" in raw and "<b>neu</b>" not in raw

    def test_route_incomplete_then_again_completes(self, console, people, platform_db):
        client = _answer(_incomplete(), COMPLETE)
        self._purge(console)
        page = _text(self._purge(console, signed_in=True))
        assert "wurde geloescht" in page
        assert client.purge_calls == 2
        assert len(_audit(platform_db, "documents.purge_incomplete")) == 1
        assert len(_audit(platform_db, "documents.purged_all")) == 1

    def test_route_busy(self, console, people, platform_db):
        _answer(_busy(45))
        page = _text(self._purge(console))
        assert "Diese Anfrage hat nichts gelöscht" in page
        assert "in 45 Sekunden erneut versuchen" in page
        row = self._only(platform_db, "documents.purge_refused")
        assert row[0] == "denied" and row[1]["via"] == "alone"
        assert _audit(platform_db, "approval.bypassed") == []

    def test_route_outcome_open_leaves_a_trace_of_acting_alone(self, console, people,
                                                                platform_db):
        _answer(_open())
        page = _text(self._purge(console))
        assert "ist offen" in page and "NICHT geloescht" not in page
        row = self._only(platform_db, "documents.purge_outcome_open")
        assert row[1]["via"] == "alone", "a solo purge with no answer is on record as solo"
        assert row[2] == "chef@kanzlei.ch"

    def test_route_failed(self, console, people, platform_db):
        from web_interface.admin_documents import PURGE_FAILED_TEXT

        _answer(_failed())
        assert PURGE_FAILED_TEXT in _text(self._purge(console))
        assert self._only(platform_db, "documents.purge_failed")[0] == "error"
        assert _audit(platform_db, "approval.bypassed") == []

    def test_a_wrong_confirmation_never_reaches_the_purge(self, console, people, platform_db):
        from _console import post_form, sign_in

        client = _answer()
        sign_in(console, "chef@kanzlei.ch")
        r = post_form(console, "/admin/documents/purge", page="/admin/documents",
                      confirm_client_id="tenant-b")
        assert r.status_code == 400
        assert client.purge_calls == 0
        for action in PURGE_ACTIONS:
            assert _audit(platform_db, action) == [], action

    # -- the Freigaben tab: queued by the admin, confirmed by an approver --

    @pytest.fixture
    def queued(self, console, people, platform_db, identity_repo):
        """Strict mode: the admin's purge is queued; returns the request id."""
        from identity.approvals import ApprovalService

        ApprovalService(platform_db, identity_repo).set_admin_bypass(False, by=people["admin"])
        page = _text(self._purge(console))
        assert "Zur Freigabe eingereicht" in page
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

    def _approved_row(self, console, request_id):
        page = _text(console.get("/admin/approvals"))
        marker = f"/admin/approvals/{request_id}/execute"
        assert marker in page, "the request is still approved and can be carried out"
        return page[page.rfind("<tr", 0, page.index(marker)):page.index(marker)]

    def test_approvals_complete(self, console, queued, platform_db):
        _answer(COMPLETE)
        assert "Freigegeben und ausgefuehrt." in _text(self._approve(console, queued))
        assert _status(platform_db, queued) == "executed"
        row = self._only(platform_db, "documents.purged_all")
        assert row[2] == "pruefer@kanzlei.ch", "the executor is the person who confirmed"
        assert row[1]["via"] == "approval"

    def test_approvals_incomplete_stays_approved_and_a_second_run_finishes(
        self, console, queued, platform_db
    ):
        client = _answer(_incomplete(), COMPLETE)
        page = _text(self._approve(console, queued))
        assert "Die Dokumente sind aus der Suche entfernt" in page
        assert "nicht vollständig" in page and "erneut ausführen" in page
        assert "Dokument(e) konnten nicht geaendert werden" not in page
        assert _status(platform_db, queued) == "approved"
        row = self._only(platform_db, "documents.purge_incomplete")
        assert row[1]["via"] == "approval"
        assert "Letzter Versuch" in self._approved_row(console, queued)
        assert "unvollständig" in self._approved_row(console, queued)

        assert "Freigegeben und ausgefuehrt." in _text(self._execute(console, queued))
        assert client.purge_calls == 2
        assert _status(platform_db, queued) == "executed"
        assert len(_audit(platform_db, "documents.purged_all")) == 1

    def test_approvals_incomplete_without_named_steps_is_still_not_executed(
        self, console, queued, platform_db
    ):
        """The request stays approved because the purge is incomplete, not
        because some list happens to be non-empty."""
        _answer(_incomplete([]))
        self._approve(console, queued)
        assert _status(platform_db, queued) == "approved"

    @pytest.mark.parametrize("answer, action, label", [
        (_busy(30), "documents.purge_refused", "abgewiesen"),
        (_open(), "documents.purge_outcome_open", "Ausgang offen"),
        (_failed(), "documents.purge_failed", "fehlgeschlagen"),
    ], ids=["busy", "open", "failed"])
    def test_approvals_refused_stays_approved_and_shows_the_last_attempt(
        self, console, queued, platform_db, answer, action, label
    ):
        _answer(answer)
        page = _text(self._approve(console, queued))
        assert _status(platform_db, queued) == "approved"
        assert "Die Anfrage bleibt unter" in page
        assert self._only(platform_db, action)[1]["via"] == "approval"
        row = self._approved_row(console, queued)
        assert "Letzter Versuch" in row and label in row

    def test_approvals_busy_wording(self, console, queued):
        _answer(_busy(30))
        page = _text(self._approve(console, queued))
        assert "Diese Anfrage hat nichts gelöscht" in page
        assert "in 30 Sekunden erneut versuchen" in page

    def test_approvals_open_wording(self, console, queued):
        _answer(_open())
        page = _text(self._approve(console, queued))
        assert "ist offen" in page and "NICHT geloescht" not in page

    def test_approvals_failed_wording(self, console, queued):
        from web_interface.admin_documents import PURGE_FAILED_TEXT

        _answer(_failed())
        assert PURGE_FAILED_TEXT in _text(self._approve(console, queued))
