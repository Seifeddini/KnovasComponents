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
from typing import Any, Callable, Dict, Optional

from flask import Flask, abort, jsonify, render_template, request

from agents_view import view_enabled
from agents_view.client import AgentsClient, thread_path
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
    from agents_view.grants import GrantJob, renew_once, renew_seconds, sign_and_put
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

    def person_key(user) -> Optional[str]:
        try:
            return directory.person_for(user.email, reader=str(user.id))
        except Exception as exc:  # noqa: BLE001 - the Brain is not readable: no person, said plainly
            logger.warning("KI-Threads: persons unreadable (%s)", type(exc).__name__)
            return None

    def relay(method: str, path: str, template: str, *, body=None, params=None):
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return jsonify({"reason": "no_person", "text": "Ihr Konto ist keiner Person im Brain zugeordnet."}), 409
        token = tokens.caller(subject=str(user.id), person=key)
        status, payload, etag = agents.call(method, path, token=token, body=body, params=params,
                                            etag=request.headers.get("If-None-Match"), template=template)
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
        return relay("GET", "/threads", "/threads", params=params or None)

    @app.route("/ki-threads/api/threads", methods=["POST"], endpoint="ki_threads_start")
    def start_thread():
        body = json_body()
        out = {k: body[k] for k in ("project", "goal", "checklist", "endpoint") if k in body}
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

    @app.route("/ki-threads/api/threads/<thread_id>", methods=["GET"], endpoint="ki_threads_show")
    def show_thread(thread_id):
        return relay("GET", thread_path(_uuid(thread_id)), "/threads/{id}")

    @app.route("/ki-threads/api/threads/<thread_id>/transcript", methods=["GET"], endpoint="ki_threads_transcript")
    def transcript(thread_id):
        return relay("GET", thread_path(_uuid(thread_id), "/transcript"), "/threads/{id}/transcript")

    @app.route("/ki-threads/api/threads/<thread_id>/answer", methods=["POST"], endpoint="ki_threads_answer")
    def answer(thread_id):
        body = json_body()
        out = {k: body[k] for k in ("question_id", "option", "answer", "form", "confirm", "digest", "budget_chf")
               if k in body}
        tid = _uuid(thread_id)
        resp = relay("POST", thread_path(tid, "/answer"), "/threads/{id}/answer", body=out)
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
        named, hidden = [], 0
        deadline = time.monotonic() + NAMES_DEADLINE_SECONDS
        for node_id in (payload.get("nodes") or [])[:MAX_NAMED_READS]:
            left = deadline - time.monotonic()
            name = None
            if left > 0.2:                             # past the panel's deadline a node is counted, not named
                try:
                    name = api_client.graph_node_name(str(node_id), min(NAME_TIMEOUT_SECONDS, left))
                except Exception:  # noqa: BLE001
                    name = None
            if name:
                named.append({"id": str(node_id), "name": name})
            else:
                hidden += 1
        out = jsonify({"named": named, "hidden": hidden + max(0, len(payload.get("nodes") or []) - MAX_NAMED_READS),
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
            return renew_once(agents=agents, tokens=tokens, users=lambda: users_of(conn), started=starts.pair)
        finally:
            conn.close()

    job = GrantJob(connect=connect, interval=renew_seconds(environ), round_=one_round)
    job.start()
    state = {"agents": agents, "directory": directory, "grant_job": job, "starts": starts}
    app.extensions["agents_view"] = state
    return state
