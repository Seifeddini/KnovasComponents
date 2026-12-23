"""The pages «KI-Threads» and «Meine KI-Zugänge» (SS-1243 S1, S4, S5, S7, S8, S9, S15).

``/ki-threads`` shows the signed-in person's threads (list, cards, checklist, transcript, what the thread read) and
lets the person start one in one of their projects, answer its question and stop it. ``/ki-zugaenge`` lists, adds and
removes the person's own model endpoints (the key is sent once to the Agents service, which encrypts it; the
Platform never stores or shows it). The browser talks only to the JSON routes under ``/ki-threads/api`` and
``/ki-zugaenge/api``; each one signs a fresh caller token for the person and relays one call to the Agents service
(``agents_view.client``). Nothing of a thread is stored here: only, when a start succeeds, the ids of the thread,
the account and the Person (``agents_view.starts``), so the grant job signs only for threads this Platform started.

Switched by ``AGENTS_VIEW_ENABLED`` (off: every address is 404 and the menu has no entry). Without a single Brain
Person for the account's e-mail, the page says so and offers nothing.

What the panel «Gelesen» shows: the ids of the nodes the thread's reads returned (from the Agents service), named
with the person's *own* reads (``graph_node_name`` sends the person's principal token): a node the person may not
see is counted, never named.
"""
from __future__ import annotations

import logging
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, Optional

from flask import Flask, abort, jsonify, render_template, request

from agents_view import demo_reset, view_enabled
from agents_view.client import AgentsClient, thread_path
from agents_view.approved_writes import ApprovedWrites, CoreGraph, card_changes
from agents_view.people import PersonDirectory, projects_of

logger = logging.getLogger(__name__)

MAX_BODY_BYTES = 64 * 1024
NAME_TIMEOUT_SECONDS = 2.0
NAMES_DEADLINE_SECONDS = 5.0      # the whole «Gelesen» panel, however many names (review fix)
MAX_NAMED_READS = 20

#: German texts for the Agents service's refusals; anything else is the generic text.
REASONS_DE = {
    "not_your_project": "Das Projekt gehört nicht Ihnen.",
    "project_archived": "Das Projekt ist archiviert.",
    "no_model_endpoint": "Für Ihren Mandanten ist kein Sprachmodell eingerichtet.",
    "projects_unavailable": "Die Projekte sind gerade nicht lesbar. Bitte später nochmals.",
    "question_changed": "Die Frage hat sich inzwischen geändert. Die Seite zeigt die neue.",
    "not_waiting": "Der Thread wartet nicht mehr auf eine Antwort.",
    "digest_mismatch": "Die Änderungen haben sich geändert. Bitte prüfen Sie sie nochmals.",
    "too_many_requests": "Zu viele Anfragen. Bitte einen Moment warten.",
    "already_used": "Diese Anfrage wurde schon gesendet. Bitte die Seite neu laden.",
    "budget_invalid": "Dieser Betrag ist nicht möglich.",
    "thread_ended": "Der Thread ist beendet.",
    "already_ended": "Der Thread ist beendet.",
    "personal_endpoints_off": "Eigene Zugänge sind für Ihren Mandanten nicht freigeschaltet.",
    "caller_unverified": "Ihre Anmeldung konnte bei Knovas nicht bestätigt werden.",
}
GENERIC_DE = "Der KI-Dienst ist gerade nicht erreichbar."

#: SS-1599 (E15): why an approved change set was not written, in German (the reason words of approved_writes).
WRITE_REASONS_DE = {
    "source_owned": "Ein Knoten wird von einer Quelle gepflegt; ändern Sie ihn dort.",
    "use_process_door": "Prozesse werden nur über die Prozess-Tür geändert.",
    "protected_kind": "Modellregeln können nur Administratoren ändern.",
    "bookkeeping": "Dieser Wert wird vom System gepflegt.",
    "node_missing": "Ein genannter Knoten existiert nicht (oder ist für Sie nicht sichtbar).",
    "node_ambiguous": "Ein Schlüssel ist doppelt vergeben; bitte zuerst bereinigen.",
    "node_exists": "Ein Knoten mit diesem Schlüssel existiert schon.",
    "type_missing": "Ein Typ fehlt in der Ontologie.",
    "parent_missing": "Der Obertyp fehlt in der Ontologie.",
    "attribute_missing": "Das Feld fehlt am Typ.",
    "relation_exists": "Diese Beziehung gibt es schon; ändern statt neu anlegen.",
    "reparent_not_available": "Typen verschieben ist auf diesem Server noch nicht eingeschaltet.",
    "forbidden": "Dafür fehlen Ihnen die Rechte.",
    "agent_cannot_administer": "Dafür fehlen Ihnen die Rechte.",
    "conflict": "Der Brain hat sich inzwischen geändert.",
    "core_unavailable": "Knovas ist gerade nicht erreichbar.",
    "core_429": "Der Brain ist gerade ausgelastet. Lassen Sie sich die Änderungen in ein paar Minuten nochmals vorlegen.",
    "rollback_incomplete": "Der Fehler konnte nicht vollständig rückgängig gemacht werden. Bitte prüfen.",
}
#: A write went out and no answer came back: neither "written" nor "not written" would be true.
UNANSWERED_DE = ("Der Brain hat auf eine Änderung nicht geantwortet. Sie kann trotzdem geschrieben sein. Bitte prüfen "
                 "Sie die betroffenen Einträge, bevor Sie die Änderungen nochmals bestätigen.")
#: One approval per thread at a time, across the web server's workers: a session advisory lock of the platform database.
_APPROVE_LOCK = "ki-threads:approve:"


@contextmanager
def approving(connect: Callable[[], Any], thread_id: str) -> Iterator[bool]:
    """Hold the thread's approval lock for the block; yields False, without waiting, when another approval has it.

    It is held from before the open card is read until the answer is relayed, so a second click finds either the lock
    taken or the card answered, and an approved set is written once. A connection that ends releases it."""
    conn = connect()
    try:
        name = _APPROVE_LOCK + thread_id
        row = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (name,)).fetchone()
        held = bool(row and row[0])
        try:
            yield held
        finally:
            if held:
                try:
                    conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (name,))
                except Exception as exc:  # noqa: BLE001 - the write and its answer stand; the lock ends with conn
                    logger.warning("KI-Threads: approval lock not released (%s)", type(exc).__name__)
    finally:
        conn.close()


def write_text_de(outcome: Dict[str, Any]) -> str:
    if outcome.get("status") == "applied":
        return f"{outcome.get('steps_applied', 0)} Änderungen im Brain übernommen."
    if outcome.get("unanswered"):
        return UNANSWERED_DE
    reason = WRITE_REASONS_DE.get(str(outcome.get("reason")), "Die Änderungen konnten nicht geschrieben werden.")
    if outcome.get("reason") == "rollback_incomplete":
        return reason
    return "Nichts geschrieben. " + reason


#: SS-1612 (E16): the page review's outcomes in German.
PAGE_REASONS_DE = {
    "digest_mismatch": "Die Seite hat sich geändert. Bitte sehen Sie sich die Vorschau nochmals an.",
    "page_invalid": "Die vorgeschlagene Seite ist nicht gültig und wurde nicht gespeichert.",
    "forbidden": "Diese Seite ist stillgelegt.",
    "platform_error": "Die Seite konnte nicht gespeichert werden.",
}


def page_text_de(outcome: Dict[str, Any]) -> str:
    if outcome.get("status") == "saved":
        return f"Gespeichert unter «Seiten» (Version {outcome.get('version')})."
    return PAGE_REASONS_DE.get(str(outcome.get("reason")), PAGE_REASONS_DE["platform_error"])


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        abort(404)


def install_agents_view(app: Flask, *, gate: Any, api_client: Any, tokens: Any,
                        page_context: Callable[[], Dict[str, Any]], connect: Callable[[], Any],
                        environ=None, starts: Any = None) -> Optional[Dict[str, Any]]:
    """Register the pages and the grant job; None (nothing registered) while the switch is off."""
    if gate is None or not view_enabled(environ):
        return None
    from agents_view.grants import GrantJob, child_grants_enabled, renew_once, renew_seconds, sign_and_put
    from agents_view.starts import ThreadStarts
    from identity.users import UserRepository

    agents = AgentsClient(api_client)
    directory = PersonDirectory(lambda: api_client)
    starts = starts if starts is not None else ThreadStarts(connect)
    users_of = (lambda conn: UserRepository(conn))

    def grant_now(user, key: str, thread_id: str) -> None:
        """Sign and put the thread's grant at once (start, answer), for a thread this Platform started for this
        account and person only. Best effort: the job signs it at the next round anyway."""
        try:
            if starts.pair(thread_id) != (str(user.id), key):
                return
            conn = connect()
            try:
                sign_and_put(agents=agents, tokens=tokens, repo=users_of(conn), user=user, person=key,
                             thread_id=thread_id)
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("KI-Threads: grant not signed now (%s)", type(exc).__name__)

    def person_or_404():
        user = gate.current_user()
        if user is None or not getattr(user, "is_active", False):
            abort(404)
        return user

    def is_admin(user) -> bool:
        return "admin" in (getattr(user, "roles", None) or ())

    def person_key(user) -> Optional[str]:
        try:
            return directory.person_for(user.email, reader=str(user.id))
        except Exception as exc:  # noqa: BLE001 - the Brain is not readable: no person, said plainly
            logger.warning("KI-Threads: persons unreadable (%s)", type(exc).__name__)
            return None

    def relay(method: str, path: str, template: str, *, body=None, params=None, admin: bool = False,
              mark: Optional[str] = None, shape: Optional[Callable[[Any], Any]] = None):
        """One call as the person. ``mark`` (a demo reset's token) is put into the ETag the browser gets and taken
        off what it sends back, so a validator from before the reset never earns a 304; ``shape`` changes a 2xx
        payload before it is answered (the reset's filter)."""
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return jsonify({"reason": "no_person", "text": "Ihr Konto ist keiner Person im Brain zugeordnet."}), 409
        if admin and not is_admin(user):
            abort(404)
        token = tokens.caller(subject=str(user.id), person=key, admin=admin)
        sent = request.headers.get("If-None-Match")
        if mark is not None:
            from agents_view.demo_reset import mark_etag, unmark_etag

            sent = unmark_etag(sent, mark)
        status, payload, etag = agents.call(method, path, token=token, body=body, params=params,
                                            etag=sent, template=template)
        if mark is not None:
            etag = mark_etag(etag, mark)
        if status == 304:
            resp = app.response_class(status=304)
            if etag:
                resp.headers["ETag"] = etag
            return resp
        if status == 599 or status >= 500:
            return jsonify({"reason": "unavailable", "text": GENERIC_DE}), 503
        if status >= 400:
            reason = (payload or {}).get("reason") if isinstance(payload, dict) else None
            return jsonify({"reason": reason or "refused", "text": REASONS_DE.get(reason or "", GENERIC_DE)}), status
        if shape is not None and payload is not None:
            payload = shape(payload)
        resp = jsonify(payload if payload is not None else {})
        resp.status_code = status
        if etag:
            resp.headers["ETag"] = etag
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def json_body() -> Dict[str, Any]:
        if (request.content_length or 0) > MAX_BODY_BYTES:
            abort(413)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400)
        return body

    # -- pages ------------------------------------------------------------------------------------------------

    @app.route("/ki-threads", methods=["GET"], endpoint="ki_threads")
    def ki_threads_page():
        user = person_or_404()
        key = person_key(user)
        projects = []
        if key is not None:
            try:
                projects = projects_of(api_client, key)
            except Exception as exc:  # noqa: BLE001
                logger.warning("KI-Threads: projects unreadable (%s)", type(exc).__name__)
        return render_template("ki_threads.html", **page_context(), active_nav="ki_threads",
                               has_person=key is not None, projects=projects)

    @app.route("/ki-zugaenge", methods=["GET"], endpoint="ki_zugaenge")
    def ki_zugaenge_page():
        user = person_or_404()
        return render_template("ki_zugaenge.html", **page_context(), active_nav="ki_zugaenge",
                               has_person=person_key(user) is not None)

    # -- the JSON routes the pages' script calls --------------------------------------------------------------

    @app.route("/ki-threads/api/threads", methods=["GET"], endpoint="ki_threads_list")
    def list_threads():
        params = {k: request.args[k] for k in ("state", "project") if request.args.get(k)}
        return relay("GET", "/threads", "/threads", params=params or None, **demo_view("threads"))

    def demo_view(field: str) -> Dict[str, Any]:
        """While the demo reset is on and the person has reset: the list's filter and the ETag token (relay's
        ``shape`` and ``mark``). Nothing otherwise, and nothing when the time is not readable (the list shows all)."""
        if not demo_reset.enabled(environ):
            return {}
        user = person_or_404()
        try:
            conn = connect()
            try:
                since = demo_reset.reset_time(conn, user.id)
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - a demo aid: the list then shows everything
            logger.warning("Demo reset: time unreadable (%s)", type(exc).__name__)
            return {}
        if since is None:
            return {}

        def shape(payload):
            if isinstance(payload, dict) and isinstance(payload.get(field), list):
                payload = {**payload, field: demo_reset.visible(payload[field], since)}
                if field == "threads" and "waiting" in payload:
                    payload["waiting"] = sum(1 for t in payload["threads"]
                                             if isinstance(t, dict) and t.get("state") == "waiting")
            return payload

        return {"shape": shape, "mark": demo_reset.stamp(since)}

    def start_relayed(out: Dict[str, Any]):
        """Relay a start and, on 201, record (thread, account, person) and sign its grant at once (S13)."""
        resp = relay("POST", "/threads", "/threads", body=out)
        if not isinstance(resp, tuple) and resp.status_code == 201:
            user = person_or_404()
            key = person_key(user)
            thread_id = (resp.get_json(silent=True) or {}).get("id")
            if key is not None and isinstance(thread_id, str):
                try:
                    starts.record(thread_id, str(user.id), key)
                except Exception as exc:  # noqa: BLE001 - the thread runs; it reads with no grant until recorded
                    logger.warning("KI-Threads: start not recorded (%s)", type(exc).__name__)
                else:
                    grant_now(user, key, str(uuid.UUID(thread_id)))
        return resp

    @app.route("/ki-threads/api/threads", methods=["POST"], endpoint="ki_threads_start")
    def start_thread():
        body = json_body()
        return start_relayed({k: body[k] for k in ("project", "goal", "checklist", "endpoint") if k in body})

    @app.route("/ki-threads/api/threads/<thread_id>", methods=["GET"], endpoint="ki_threads_show")
    def show_thread(thread_id):
        return relay("GET", thread_path(_uuid(thread_id)), "/threads/{id}")

    @app.route("/ki-threads/api/threads/<thread_id>/transcript", methods=["GET"], endpoint="ki_threads_transcript")
    def transcript(thread_id):
        return relay("GET", thread_path(_uuid(thread_id), "/transcript"), "/threads/{id}/transcript")

    def approved_write(tid: str, out: Dict[str, Any]):
        """SS-1599 (E15) S3, DEC-0104: before a confirm of a ``confirm_write`` card is relayed, write the approved
        change set as the signed-in person (this request's principal note, no agent named) and add the outcome.
        Returns a refusal response, or None when the answer can be relayed. A card that is not the one approved
        (question or digest) writes nothing."""
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return jsonify({"reason": "no_person", "text": "Ihr Konto ist keiner Person im Brain zugeordnet."}), 409
        status, view, _ = agents.call("GET", thread_path(tid), token=tokens.caller(subject=str(user.id), person=key),
                                      template="/threads/{id}")
        if status != 200:
            return jsonify({"reason": "unavailable", "text": GENERIC_DE}), 503
        q = (view or {}).get("open_question") or {}
        if q.get("kind") != "confirm_write":
            return None                                       # another card: relayed as before
        changes = card_changes(view, out.get("question_id"), out.get("digest"))
        if changes is None:
            return jsonify({"reason": "digest_mismatch", "text": REASONS_DE["digest_mismatch"]}), 409
        writes = ApprovedWrites(CoreGraph(api_client), writer=key)
        outcome = writes.apply(changes)
        logger.info("KI-Threads: approved write %s on thread %s -> %s (%s, %d of %d)", writes.change_id, tid,
                    outcome["status"], outcome.get("reason", "-"), outcome.get("steps_applied", 0), len(changes))
        out["outcome"] = outcome
        return None

    def load_draft(user, thread_id: str, digest: str) -> Optional[Dict[str, Any]]:
        """SS-1612 (E16 S3): a page the thread proposed, read from the Agents service as this person (their thread
        only). None when it is not there or not theirs."""
        key = person_key(user)
        if key is None:
            return None
        status, draft, _ = agents.call("GET", thread_path(_uuid(thread_id), f"/pages/{digest}"),
                                       token=tokens.caller(subject=str(user.id), person=key),
                                       template="/threads/{id}/pages/{digest}")
        return draft if status == 200 and isinstance(draft, dict) else None

    def page_save(tid: str, out: Dict[str, Any]):
        """SS-1612 (E16 S3): before a «save» of a ``page_review`` card is relayed, store exactly the page the person
        saw (the open card's digest, recomputed from the draft) as a new page or the next version of this thread's
        page, record it in the Brain as the person, and add the outcome. Returns a refusal response, or None."""
        from custom_views.page_store import PageError, PageStore, check_draft, record_in_brain
        from identity import audit as audit_log

        user = person_or_404()
        key = person_key(user)
        if key is None:
            return jsonify({"reason": "no_person", "text": "Ihr Konto ist keiner Person im Brain zugeordnet."}), 409
        status, view, _ = agents.call("GET", thread_path(tid), token=tokens.caller(subject=str(user.id), person=key),
                                      template="/threads/{id}")
        if status != 200:
            return jsonify({"reason": "unavailable", "text": GENERIC_DE}), 503
        q = (view or {}).get("open_question") or {}
        if q.get("kind") != "page_review":
            return None                                       # another card: relayed as before
        digest = q.get("page")
        if str(q.get("question_id") or "") != str(out.get("question_id")) or out.get("digest") != digest:
            return jsonify({"reason": "digest_mismatch", "text": PAGE_REASONS_DE["digest_mismatch"]}), 409
        try:
            try:
                draft = check_draft(load_draft(user, tid, digest), digest)
            except PageError:
                out["outcome"] = {"status": "refused", "reason": "page_invalid"}
                return None
            conn = connect()
            try:
                pages = PageStore(conn, audit=audit_log.record)
                try:
                    saved = pages.save(user, person=key, thread_id=tid, draft=draft)
                except PageError as exc:
                    out["outcome"] = {"status": "refused", "reason": exc.reason}
                    return None
                brain = record_in_brain(pages, saved["id"], lambda: ApprovedWrites(CoreGraph(api_client), writer=key))
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - nothing saved is reported as such, never as saved
            logger.warning("KI-Threads: page not saved on thread %s (%s)", tid, type(exc).__name__)
            out["outcome"] = {"status": "failed", "reason": "platform_error"}
            return None
        logger.info("KI-Threads: page %s v%d saved from thread %s (brain %s)", saved["id"], saved["version"], tid,
                    brain.get("status"))
        out["outcome"] = {"status": "saved", "page_id": saved["id"], "version": saved["version"]}
        out["_page"] = {"view_id": saved["view_id"], "brain": brain}
        return None

    @app.route("/ki-threads/api/threads/<thread_id>/answer", methods=["POST"], endpoint="ki_threads_answer")
    def answer(thread_id):
        body = json_body()
        out = {k: body[k] for k in ("question_id", "option", "answer", "form", "confirm", "digest", "budget_chf",
                                    "save") if k in body}
        tid = _uuid(thread_id)
        if out.get("confirm") is not True and out.get("save") is not True:
            return answered(tid, out)
        person_or_404()
        with approving(connect, tid) as mine:
            if not mine:
                return jsonify({"reason": "already_used", "text": REASONS_DE["already_used"]}), 409
            return answered(tid, out)

    def answered(tid: str, out: Dict[str, Any]):
        """Do what an approval asks for, then relay the answer with its outcome."""
        if out.get("confirm") is True:
            refused = approved_write(tid, out)
            if refused is not None:
                return refused
        if out.get("save") is True:
            refused = page_save(tid, out)
            if refused is not None:
                return refused
        resp = relay("POST", thread_path(tid, "/answer"), "/threads/{id}/answer",
                     body={k: v for k, v in out.items() if not k.startswith("_")})
        if "outcome" in out and not isinstance(resp, tuple) and 200 <= resp.status_code < 300:
            payload = resp.get_json(silent=True) or {}
            if "save" in out:
                payload["page"] = {**out["outcome"], **out.get("_page", {}), "text": page_text_de(out["outcome"])}
            else:
                payload["write"] = {**out["outcome"], "text": write_text_de(out["outcome"])}
            resp = jsonify(payload)
        if not isinstance(resp, tuple) and 200 <= resp.status_code < 300:
            user = person_or_404()
            key = person_key(user)
            if key is not None:
                grant_now(user, key, tid)              # a waiting thread holds no grant; it goes on at once
        return resp

    @app.route("/ki-threads/api/threads/<thread_id>/stop", methods=["POST"], endpoint="ki_threads_stop")
    def stop(thread_id):
        return relay("POST", thread_path(_uuid(thread_id), "/stop"), "/threads/{id}/stop", body={})

    @app.route("/ki-threads/api/threads/<thread_id>/reads", methods=["GET"], endpoint="ki_threads_reads")
    def reads(thread_id):
        resp = relay("GET", thread_path(_uuid(thread_id), "/reads"), "/threads/{id}/reads")
        if isinstance(resp, tuple) or resp.status_code != 200:
            return resp
        payload = resp.get_json() or {}
        # hidden: Knovas answered that the person may not see the node (404) or it has no name; unnamed: its name was
        # not read (past the deadline, a timeout or another error, or past MAX_NAMED_READS). A slow Brain must not
        # read as "not allowed" (20 Dec 2026).
        named, hidden, unnamed = [], 0, 0
        deadline = time.monotonic() + NAMES_DEADLINE_SECONDS
        for node_id in (payload.get("nodes") or [])[:MAX_NAMED_READS]:
            left = deadline - time.monotonic()
            if left <= 0.2:                            # past the panel's deadline a node is counted, not named
                unnamed += 1
                continue
            try:
                name = api_client.graph_node_name(str(node_id), min(NAME_TIMEOUT_SECONDS, left))
            except Exception:  # noqa: BLE001
                unnamed += 1
                continue
            if name:
                named.append({"id": str(node_id), "name": name})
            else:
                hidden += 1
        unnamed += max(0, len(payload.get("nodes") or []) - MAX_NAMED_READS)
        out = jsonify({"named": named, "hidden": hidden, "unnamed": unnamed,
                       "distinct": payload.get("distinct", 0), "calls": payload.get("calls", 0),
                       "cut": bool(payload.get("cut"))})
        out.headers["Cache-Control"] = "no-store"
        return out

    @app.route("/ki-zugaenge/api/endpoints", methods=["GET"], endpoint="ki_zugaenge_list")
    def list_endpoints():
        return relay("GET", "/endpoints", "/endpoints")

    @app.route("/ki-zugaenge/api/endpoints", methods=["POST"], endpoint="ki_zugaenge_add")
    def add_endpoint():
        body = json_body()
        out = {k: body[k] for k in ("provider", "url", "model", "key", "price_in", "price_out", "max_tokens")
               if k in body}
        return relay("POST", "/endpoints", "/endpoints", body=out)

    @app.route("/ki-zugaenge/api/endpoints/<endpoint_id>", methods=["DELETE"], endpoint="ki_zugaenge_delete")
    def delete_endpoint(endpoint_id):
        return relay("DELETE", f"/endpoints/{_uuid(endpoint_id)}", "/endpoints/{id}")

    # -- the grant job (S13) ----------------------------------------------------------------------------------

    rounds = {"n": 0}

    def one_round():
        conn = connect()          # its own connection: the job runs outside any request
        try:
            rounds["n"] += 1
            if rounds["n"] % 288 == 1:                 # about once a day at the default interval
                starts.forget_old()
            return renew_once(agents=agents, tokens=tokens, users=lambda: users_of(conn), started=starts.pair,
                              children=child_grants_enabled(environ))
        finally:
            conn.close()

    job = GrantJob(connect=connect, interval=renew_seconds(environ), round_=one_round)
    job.start()
    state = {"agents": agents, "directory": directory, "grant_job": job, "starts": starts, "relay": relay,
             "person_or_404": person_or_404, "person_key": person_key, "is_admin": is_admin, "json_body": json_body,
             "grant_now": grant_now, "start_relayed": start_relayed, "tokens": tokens, "api_client": api_client,
             "uuid": _uuid, "connect": connect, "load_draft": load_draft, "demo_view": demo_view,
             "brain_writes": lambda key: ApprovedWrites(CoreGraph(api_client), writer=key)}
    app.extensions["agents_view"] = state
    # The AI center chat (SS-1242 E11 M1, C7-C10): only with its own switch, on top of this view.
    from web_interface.chat_routes import install_chat

    state["chat"] = install_chat(app, state, page_context=page_context, environ=environ)
    # The morning start (the mini Peter's step 4): only with its own switch, on top of the chat.
    from web_interface.morning_routes import install_morning

    install_morning(app, state, environ=environ)
    # «Demo zurücksetzen» (AIC-E11): only with its own switch, on top of the chat (and the morning start, if on).
    from web_interface.demo_reset_routes import install_demo_reset

    install_demo_reset(app, state, environ=environ)
    return state
