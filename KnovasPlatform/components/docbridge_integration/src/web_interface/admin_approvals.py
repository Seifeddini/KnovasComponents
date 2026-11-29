"""The Freigaben tab: what is waiting for a second person, and who acted alone.

Pflichtenheft B5 (KC-B5-4). The queue lists pending requests with approve and
reject; an approver confirms someone else's request and the console then
carries the change out, once. The page also lists every administrator
bypass, because a control that quietly did not apply is worse than one a
buyer knows they lack (SS-338).

Plan: docs/superpowers/plans/2026-09-02-admin-approvals-tab.md
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from flask import render_template, request

from identity import audit
from identity.approvals import (
    GUARDED_KINDS,
    ApprovalError,
    ApprovalService,
    InvalidTransitionError,
    NotAnApproverError,
    RequestExpiredError,
    SelfApprovalError,
    UnknownRequestError,
)
from identity.ingestion_compiler import ProfileError, field_config_counts
from web_interface.guarded import ExecutionFailed

logger = logging.getLogger(__name__)

# After an executor's own sentence: where the request is now.
_STILL_APPROVED = "Die Anfrage bleibt unter 'Freigegeben, noch nicht ausgefuehrt'."

# An attempt that left a request approved, as audited (approval.execution_failed)
# and as its row shows it. Approved requests do not expire, so the row says how
# the last try ended: an old approval is not to be carried out blindly.
ATTEMPT_ACTION = "approval.execution_failed"
ATTEMPT_LABELS = {
    "incomplete": "unvollständig, erneut ausführen",
    "partial": "teilweise ausgeführt",
    "busy": "abgewiesen, nichts ausgeführt",
    "open": "Ausgang offen",
    "failed": "fehlgeschlagen",
    "stale": "nicht ausgeführt, veraltet",
}
# How far back the page looks for a last attempt.
_ATTEMPTS_READ = 500

KIND_LABELS = {
    "acl_change": "Zugriffsaenderung",
    "matter_delete": "Akte loeschen",
    "bulk_export": "Massenexport",
    "purge_all_documents": "Alle Dokumente loeschen",
    "ingestion_profile_change": "Ingestion-Profil aendern",
}

assert set(KIND_LABELS) == set(GUARDED_KINDS), "every guarded kind needs a label"


def _summary(kind: str, payload: Mapping[str, Any]) -> str:
    groups = ", ".join(str(g) for g in (payload.get("access_groups") or [])) or "offen"
    action = payload.get("action")
    if action == "document_acl":
        n = len(payload.get("pointers") or [])
        return f"{n} Dokument(e) -> {groups}"
    if action == "folder_rule_save":
        return f"Ordner {payload.get('pointer_prefix') or payload.get('rule_id')} -> {groups}"
    if action == "folder_rule_delete":
        return f"Ordnerregel {payload.get('rule_id')} loeschen"
    if action in ("role_data_add", "role_data_remove"):
        # RB-5: a role's data. A page, not a log: the folder or document may be named here (the payload holds it).
        what = {"source": "Quelle", "folder": "Ordner", "document": "Dokument"}.get(str(payload.get("kind")), "Daten")
        verb = "hinzufuegen" if action == "role_data_add" else "entfernen"
        text = f"Daten einer Rolle: {what} {payload.get('pointer') or '?'} {verb}"
        if payload.get("confirm") is True:
            text += " (Warnung bestaetigt)"
        return text + "; ausfuehren kann nur eine Person der Administration"
    if kind == "ingestion_profile_change":
        # KC-B5-4 asks for a readable diff. Without this an approver was
        # confirming a folder list, its walls, a schedule and a throughput
        # they could not see -- or a halt they could not tell apart from a
        # profile change except by target_ref. The keys are the ones
        # ``profile_to_json`` writes (identity/ingestion_profiles.py).
        if action == "stop":
            return "Abgleich anhalten"
        profile = payload.get("profile")
        if isinstance(profile, Mapping):
            sources = profile.get("sources") or []
            walled = sum(1 for s in sources if isinstance(s, Mapping) and s.get("access_groups"))
            types = ", ".join(str(t) for t in (profile.get("file_types") or [])) or "keine"
            text = (f"{len(sources)} Ordner ({walled} mit Zugriffsgruppen), "
                    f"{profile.get('schedule') or '?'}, {profile.get('throughput') or '?'}, "
                    f"{types}")
            # Document fields as counts only: a value or a template names a
            # client, and this line is shown to every approver.
            counts = field_config_counts([s for s in sources if isinstance(s, Mapping)])
            if counts["folders_with_fields"]:
                templates = counts["field_templates"]
                text += (f", {counts['folders_with_fields']} Ordner mit Feldern, "
                         f"{templates} {'Pfadvorlage' if templates == 1 else 'Pfadvorlagen'}")
            # The requester confirmed that a field change re-sends whole
            # folders (billed uploads); the approver confirms the same cost.
            resend = payload.get("reupload_folders")
            if isinstance(resend, int) and not isinstance(resend, bool) and resend > 0:
                text += f"; erneutes Senden aller Dokumente von {resend} Ordner(n)"
            return text
    return KIND_LABELS.get(kind, kind)


def attach_approval_routes(
    bp,
    gate,
    *,
    csrf_valid,
    csrf_token,
    page_context,
    require_approver,
    require_admin,
    executors: dict[str, Callable[[Mapping[str, Any], Any], Mapping[str, Any]]],
):
    """Mount the Freigaben routes on the admin blueprint.

    ``executors`` maps a guarded kind to ``fn(payload, actor) -> result``; an
    approved request of a kind with no executor stays ``approved`` and the
    page says so, rather than pretending it was carried out.

    The contract an executor must honour, since a third one's author will
    read this and not ``_execute``: return a dict. A non-empty ``failed``
    list in it means "approved, partly done" -- the request stays
    ``approved`` and retryable, so an executor may only put a key there when
    retrying the whole payload is harmless (``execute_acl_change`` collects
    per-pointer backend failures and ``set_document_access`` is idempotent).
    Anything else -- including an empty or absent ``failed`` -- marks the
    request executed. Raising surfaces as a failed execution and does not
    mark it, which is the right shape for a state that must not be retried
    blindly; do not signal that with a truthy ``failed``, because the page
    would then invite exactly the retry you meant to prevent.

    ``incomplete: True`` in the result also keeps the request ``approved`` --
    decided on that flag, not on a list that may be empty -- for an action
    that ran in part and finishes when run again (``execute_corpus_purge``).
    ``failed_message`` is then the sentence shown, as it is beside a non-empty
    ``failed``; raising ``ExecutionFailed`` carries the sentence for an action
    that did not run or whose outcome is open. Every attempt that leaves the
    request approved is audited (``approval.execution_failed``, with a code
    from ATTEMPT_LABELS), and the approved row shows the last one.
    """

    def _csrf_ok() -> bool:
        return csrf_valid(str(request.form.get("csrf_token", "") or ""))

    def _approvals() -> ApprovalService:
        return ApprovalService(gate.connection(), gate.users())

    def _fmt(ts) -> str:
        return ts.strftime("%d.%m.%Y %H:%M") if ts else ""

    def _page(error=None, notice=None, status=200):
        me = gate.current_user()
        service = _approvals()
        service.expire_stale()
        users = gate.users()
        pending = []
        for req in service.pending():
            requester = users.get(req.requested_by)
            pending.append({
                "id": str(req.id),
                "kind": req.kind,
                "kind_label": KIND_LABELS.get(req.kind, req.kind),
                "target_ref": req.target_ref,
                "requester_email": requester.email if requester else "?",
                "requested_at": _fmt(req.requested_at),
                "expires_at": _fmt(req.expires_at),
                "summary": _summary(req.kind, req.payload),
                "mine": bool(me and str(req.requested_by) == str(me.id)),
                "executable": req.kind in executors,
            })
        approved = []
        approved_requests = service.approved()
        last_attempts: dict[str, dict] = {}
        if approved_requests:
            for row in audit.recent(gate.connection(), action=ATTEMPT_ACTION,
                                    limit=_ATTEMPTS_READ):
                last_attempts.setdefault(str(row["target_id"]), row)
        for req in approved_requests:
            requester = users.get(req.requested_by)
            attempt = last_attempts.get(str(req.id))
            code = str(((attempt or {}).get("detail") or {}).get("result") or "")
            approved.append({
                "id": str(req.id),
                "kind": req.kind,
                "kind_label": KIND_LABELS.get(req.kind, req.kind),
                "target_ref": req.target_ref,
                "requester_email": requester.email if requester else "?",
                "approved_at": _fmt(req.approved_at),
                "summary": _summary(req.kind, req.payload),
                "executable": req.kind in executors,
                "last_attempt": {
                    "at": _fmt(attempt["occurred_at"]),
                    "by": attempt.get("actor_email") or "?",
                    "label": ATTEMPT_LABELS.get(code, code or "fehlgeschlagen"),
                } if attempt else None,
            })
        bypasses = [
            {**row, "occurred_at": _fmt(row["occurred_at"])}
            for row in audit.recent(gate.connection(), action="approval.bypassed", limit=25)
        ]
        return render_template(
            "admin_approvals.html",
            active_nav="admin",
            **page_context(),
            pending=pending,
            approved=approved,
            bypasses=bypasses,
            kind_labels=KIND_LABELS,
            bypass_enabled=service.admin_bypass_enabled(),
            can_toggle=bool(me and "admin" in me.roles),
            me=me,
            error=error,
            notice=notice,
            csrf_token=csrf_token(),
        ), status

    def _execute(req, me) -> tuple[str | None, str | None]:
        """Run the executor for one approved request. Returns (notice, error).

        Shared by ``approve()`` (execute right after confirming) and
        ``execute()`` (a retry on a request an earlier attempt left approved
        but not executed), so the two paths that can carry a change out
        cannot drift.
        """
        execute = executors.get(req.kind)
        if execute is None:
            return (
                "Freigegeben. Diese Art von Aenderung kann die Konsole noch nicht "
                "selbst ausfuehren; sie bleibt als freigegeben vermerkt."
            ), None

        def _attempt(code: str) -> None:
            audit.record(gate.connection(), action=ATTEMPT_ACTION, actor=me,
                         target_type=req.kind, target_id=str(req.id),
                         outcome="denied" if code == "busy" else "error",
                         detail={"kind": req.kind, "result": code})

        try:
            result = dict(execute(req.payload, me) or {})
        except ProfileError as exc:
            # The change no longer fits the current profile (stale): a retry
            # would fail the same way, so the person reads why.
            logger.warning("Freigegebene Anfrage %s nicht ausgefuehrt: %s", req.id,
                           type(exc).__name__)
            _attempt("stale")
            return None, f"Freigegeben, aber nicht ausgefuehrt: {exc}"
        except ExecutionFailed as exc:
            # The executor knows what happened (or that it is not known) and
            # has said so; the request stays approved for another attempt.
            logger.warning("Freigegebene Anfrage %s nicht ausgefuehrt (%s).", req.id,
                           exc.outcome)
            _attempt(exc.outcome if exc.outcome in ATTEMPT_LABELS else "failed")
            return None, f"Freigegeben. {exc.text} {_STILL_APPROVED}"
        except Exception as exc:  # noqa: BLE001 - surfaced, the request stays approved
            logger.warning("Freigegebene Anfrage %s nicht ausgefuehrt: %s", req.id, exc)
            _attempt("failed")
            return None, (
                "Freigegeben, aber die Ausfuehrung ist fehlgeschlagen. Unter "
                "'Freigegeben, noch nicht ausgefuehrt' kann sie erneut "
                "angestossen werden."
            )
        if result.get("incomplete"):
            # Ran in part (an incomplete purge): not executed, whatever the
            # result's lists say, so the person can finish it.
            _attempt("incomplete")
            text = str(result.get("failed_message") or
                       "Die Ausfuehrung ist nicht vollstaendig und kann erneut "
                       "angestossen werden.")
            return None, f"Freigegeben. {text} {_STILL_APPROVED}"
        failed = result.get("failed") or []
        if failed:
            _attempt("partial")
        if failed and result.get("failed_message"):
            return None, f"Freigegeben. {result['failed_message']} {_STILL_APPROVED}"
        if failed:
            # The executor did not raise, but not everything it touched
            # succeeded (e.g. execute_acl_change collects per-pointer
            # backend failures rather than raising). Do not mark this
            # executed: the request stays 'approved' and retryable, since
            # set_document_access is idempotent and a full retry re-applying
            # already-changed pointers is harmless.
            return None, (
                f"Freigegeben, aber {len(failed)} Dokument(e) konnten nicht "
                "geaendert werden. Unter 'Freigegeben, noch nicht ausgefuehrt' "
                "kann die Aenderung erneut angestossen werden."
            )
        try:
            _approvals().mark_executed(req.id, result, by=me)
        except InvalidTransitionError:
            # Someone else's approve/execute won the race in the moment
            # between our approved()/approve() read and this write. The
            # action already happened once; say that rather than implying
            # this attempt did something.
            return None, "Diese Anfrage wurde inzwischen von jemand anderem ausgefuehrt."
        return "Freigegeben und ausgefuehrt.", None

    @bp.route("/approvals")
    @require_approver
    def approvals():
        return _page()

    @bp.route("/approvals/<uuid:request_id>/approve", methods=["POST"])
    @require_approver
    def approve(request_id):
        csrf_ok = _csrf_ok()
        if not csrf_ok:
            return _page(error="Formular ist abgelaufen. Bitte erneut versuchen.", status=400)
        me = gate.current_user()
        service = _approvals()
        try:
            req = service.approve(request_id, me)
        except SelfApprovalError:
            return _page(error="Die eigene Anfrage kann man nicht selbst freigeben.", status=400)
        except NotAnApproverError:
            return _page(error="Dieses Konto darf nicht freigeben.", status=403)
        except (RequestExpiredError, InvalidTransitionError, UnknownRequestError) as exc:
            return _page(error=f"Anfrage nicht freigebbar: {exc}", status=400)

        notice, error = _execute(req, me)
        return _page(notice=notice, error=error)

    @bp.route("/approvals/<uuid:request_id>/execute", methods=["POST"])
    @require_approver
    def execute(request_id):
        csrf_ok = _csrf_ok()
        if not csrf_ok:
            return _page(error="Formular ist abgelaufen. Bitte erneut versuchen.", status=400)
        me = gate.current_user()
        req = next(
            (r for r in _approvals().approved() if str(r.id) == str(request_id)), None
        )
        if req is None:
            return _page(error=(
                "Diese Anfrage ist nicht freigegeben oder wurde bereits ausgefuehrt."
            ), status=400)
        notice, error = _execute(req, me)
        return _page(notice=notice, error=error)

    @bp.route("/approvals/<uuid:request_id>/reject", methods=["POST"])
    @require_approver
    def reject(request_id):
        csrf_ok = _csrf_ok()
        if not csrf_ok:
            return _page(error="Formular ist abgelaufen. Bitte erneut versuchen.", status=400)
        reason = str(request.form.get("reason", "") or "").strip()
        if not reason:
            return _page(error="Bitte eine Begruendung angeben.", status=400)
        me = gate.current_user()
        try:
            _approvals().reject(request_id, me, reason=reason)
        except SelfApprovalError:
            return _page(error="Die eigene Anfrage kann man nicht selbst ablehnen.", status=400)
        except ApprovalError as exc:
            return _page(error=f"Anfrage nicht ablehnbar: {exc}", status=400)
        return _page(notice="Abgelehnt.")

    @bp.route("/approvals/admin-bypass", methods=["POST"])
    @require_admin
    def set_bypass():
        csrf_ok = _csrf_ok()
        if not csrf_ok:
            return _page(error="Formular ist abgelaufen. Bitte erneut versuchen.", status=400)
        enabled = str(request.form.get("enabled", "") or "") == "1"
        me = gate.current_user()
        _approvals().set_admin_bypass(enabled, by=me)
        return _page(notice=(
            "Administratoren handeln jetzt ohne zweite Person; jede solche Handlung wird vermerkt."
            if enabled else
            "Administratoren muessen jetzt ebenfalls eine Freigabe einholen."
        ))

    return bp
