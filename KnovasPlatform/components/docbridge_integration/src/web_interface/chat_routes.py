"""The AI center chat (SS-1242 E11 M1, C7-C10; SS-1239 O13 for children): ``/chat``.

Open WebUI style (Siran, 8 Dec 2026): on the left the person's projects, each with its pinned orchestrator chat
(«Projekt-Chat», a thread of kind ``orch``) and its threads grouped «Braucht dich», «Du bist dran», «Läuft»,
«Beendet»; in the middle the open chat (messages oldest first, the person's on the right, the model's text as a safe
Markdown subset, one grey line per tool call, the card at the bottom); on the right the checklist, the cost and what
the thread read. Any thread can be opened and written to (``POST /v1/threads/{id}/messages``).

Built on the thread view (``agents_view_routes``, E12): the same caller token per request, the same German
refusals, the same grant rules; nothing about a chat is stored here beyond E12's start record. What this module adds:

    GET    /chat                                   the page (``PLATFORM_CHAT_ENABLED``; off: 404, no menu entry)
    GET    /chat/api/projects                      the person's own Project nodes (E2: ``created_by`` = the person)
    POST   /chat/api/projects                      «Neues Projekt»: one Project node written as the person
    GET    /chat/api/processes                     «Abläufe»: the Brain's processes as the person sees them
    GET    /chat/api/processes/<node id>           one of them with its steps
                                                   (``agents_view.processes``; nothing is kept here)
    GET    /chat/api/threads                       the list (``?project=``); signs at once for a queued child (O13)
    POST   /chat/api/threads                       start a chat, an orchestrator chat or a task thread
    POST   /chat/api/threads/<id>/messages         a message; then the thread grant at once (review P1-9)
    PATCH  /chat/api/threads/<id>/model            model and effort for the next turn (admins only)
    GET    /chat/api/models                        the administrator's offers (model, efforts, default)
    GET|POST /chat/api/admin/offers, DELETE .../<id>   «KI-Modelle» for Platform administrators (Siran, 10 Dec 2026:
                                                   only administrators register endpoints, models and effort)

Reads of a thread (show, transcript, reads), answers and stop stay at ``/ki-threads/api/*``.

Siran's rules (10 Dec 2026): normal chats with sources, no deterministic checks on answers; only administrators add
model endpoints, and only they pick model or effort inside a chat. Logs: route templates, statuses and exception
classes only; never a message, a name or a key.
"""
from __future__ import annotations

import os
import logging
import re
import secrets
import time
import unicodedata
from datetime import date
from typing import Any, Callable, Dict, Optional

from flask import Flask, abort, jsonify, render_template, request

from agents_view.client import thread_path

logger = logging.getLogger(__name__)

SWITCH_ENV = "PLATFORM_CHAT_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})
MAX_PROJECT_NAME = 120
MAX_MESSAGE = 8000
MAX_CHILD_NUDGES = 5            # queued children signed at once per list read (O13); the job covers the rest
KINDS = ("chat", "orch", "task")

#: The chat's own refusals, in German (the thread view's REASONS_DE covers the rest).
REASONS_DE = {
    "ended": "Der Thread ist beendet. Eine Fortsetzung kommt mit dem nächsten Ausbau.",
    "card_needs_answer": "Der Thread wartet auf Ihre Antwort auf der Karte oben.",
    "inbox_full": "Der Thread hat noch viele ungelesene Nachrichten. Bitte warten Sie, bis er sie liest.",
    "text_invalid": "Die Nachricht ist leer oder zu lang (höchstens 8000 Zeichen).",
    "orchestrator_exists": "Dieses Projekt hat schon einen Projekt-Chat.",
    "model_not_offered": "Dieses Modell ist nicht freigegeben.",
    "effort_invalid": "Diese Denkstufe kennt das Modell nicht.",
    "not_admin": "Nur Administratoren dürfen das.",
    "kind_invalid": "Diese Art von Chat gibt es nicht.",
    # artifacts and thread status (Siran, 12 Dec 2026)
    "version_conflict": "Das Artefakt wurde inzwischen geändert. Bitte neu laden und Ihre Änderung erneut einfügen.",
    "title_invalid": "Bitte einen Titel mit höchstens 200 Zeichen.",
    "content_invalid": "Das Artefakt ist leer oder zu lang (höchstens 200 000 Zeichen).",
    "version_invalid": "Die Version fehlt. Bitte neu laden.",
    "status_invalid": "Diesen Status gibt es nicht.",
}

PROCESSES_UNAVAILABLE = "Die Abläufe sind gerade nicht lesbar: das Brain antwortet nicht."
PROCESS_UNKNOWN = "Diesen Ablauf gibt es nicht, oder Sie dürfen ihn nicht sehen."

MAX_ARTIFACT = 200_000
MAX_ARTIFACT_BODY = 1024 * 1024
_FILE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def artifact_file_name(title: str) -> str:
    """A safe download name from the artifact's title: ASCII letters, digits, dot, dash, underscore; ``.md``."""
    plain = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode("ascii")
    stem = _FILE_NAME.sub("-", plain).strip("-.")[:80] or "artefakt"
    return stem + ".md"

#: Content Security Policy of the chat page (E11 review P1-13): no remote image, no remote fetch, no form elsewhere.
CSP = ("default-src 'self'; img-src 'self' data:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; "
       "base-uri 'self'; object-src 'none'")


def chat_enabled(environ=None) -> bool:
    import os

    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV, "")).strip().lower() in ON_VALUES


def project_key(name: str, *, token: Optional[str] = None) -> str:
    """``PROJ-<slug>-<6 random>`` within E2's pattern ``^PROJ-[a-z0-9-]+$``."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:40].strip("-") or "projekt"
    return f"PROJ-{slug}-{token or secrets.token_hex(3)}"


def _type_and_attributes(client: Any, type_name: str) -> tuple:
    type_id = None
    for t in client.graph_node_types() or []:
        if isinstance(t, dict) and str(t.get("name") or "") == type_name:
            type_id = str(t.get("id") or t.get("node_type_id") or "") or None
    if type_id is None:
        return None, {}
    attrs = {}
    for a in client.graph_schema(type_id) or []:
        if isinstance(a, dict) and a.get("name"):
            attrs[str(a["name"])] = str(a.get("id") or a.get("attribute_id") or "")
    return type_id, attrs


def create_project(client: Any, *, name: str, person: str, today: Optional[date] = None) -> Dict[str, str]:
    """Write one Project node as the signed-in person (the client carries their principal): the node, then its facts
    ``key``, ``status`` active, ``created_by`` the person, ``created_on`` today (E2, SS-1233). A missing type or a
    refused write raises ``LookupError``; a node whose facts fail is removed again (all or nothing)."""
    type_id, attrs = _type_and_attributes(client, "Project")
    if type_id is None or not all(attrs.get(a) for a in ("key", "status", "created_by")):
        raise LookupError("project_type_missing")
    key = project_key(name)
    node = client.graph_create_node(name, node_type_id=type_id)
    # The Core answers {"node": {...}} (as approved_writes.py and builder/run_event.py read it); a bare id is kept
    # for older answers. Reading only the top level left a Project node without facts behind (12 Dec 2026).
    body = node or {}
    inner = body.get("node") or (body.get("data") or {}).get("node") or body
    node_id = str(inner.get("id") or inner.get("node_id") or "")
    if not node_id:
        raise LookupError("node_refused")
    facts = [("key", key), ("status", "active"), ("created_by", person)]
    if attrs.get("created_on"):
        facts.append(("created_on", (today or date.today()).isoformat()))
    try:
        for label, value in facts:
            if client.graph_add_fact(node_id, attribute_id=attrs[label], value=value) is None:
                raise LookupError("fact_refused")
    except Exception:
        try:
            client.graph_delete_node(node_id)
        except Exception as exc:  # noqa: BLE001 - logged by class; the half node shows no key, so nobody owns it
            logger.warning("Chat: half-written project not removed (%s)", type(exc).__name__)
        raise
    return {"key": key, "name": name, "status": "active"}


def install_chat(app: Flask, view: Dict[str, Any], *, page_context: Callable[[], Dict[str, Any]],
                 environ=None) -> Optional[Dict[str, Any]]:
    """Register ``/chat`` on top of the thread view's helpers; None while ``PLATFORM_CHAT_ENABLED`` is off."""
    if not chat_enabled(environ):
        return None
    from agents_view.grants import child_grants_enabled, linked_parent, sign_and_put
    from agents_view.people import projects_of
    from agents_view.processes import read_process, read_processes
    from web_interface import agents_view_routes as av

    relay, person_or_404, person_key = view["relay"], view["person_or_404"], view["person_key"]
    is_admin, json_body, grant_now, _uuid = view["is_admin"], view["json_body"], view["grant_now"], view["uuid"]
    api_client, starts, agents, tokens = view["api_client"], view["starts"], view["agents"], view["tokens"]
    children = child_grants_enabled(environ)
    av.REASONS_DE.update({k: v for k, v in REASONS_DE.items() if k not in av.REASONS_DE})

    def person_or_409():
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return user, None, (jsonify({"reason": "no_person",
                                         "text": "Ihr Konto ist keiner Person im Brain zugeordnet."}), 409)
        return user, key, None

    @app.after_request
    def _chat_csp(resp):
        if request.path == "/chat" or request.path.startswith("/chat/"):
            resp.headers["Content-Security-Policy"] = CSP
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    @app.route("/chat", methods=["GET"], endpoint="chat")
    def chat_page():
        user = person_or_404()
        key = person_key(user)
        return render_template("chat.html", **page_context(), active_nav="chat", has_person=key is not None,
                               chat_is_admin=is_admin(user),
                               me_name=(getattr(user, "display_name", None) or getattr(user, "email", "") or ""),
                               has_inbox=bool(_inbox_path()),
                               # the morning start has its own switch (morning_routes, installed after the chat)
                               has_morning="chat_morning_show" in app.view_functions,
                               # «Demo zurücksetzen» (AIC-E11): its own switch (demo_reset_routes, installed last)
                               has_demo_reset="chat_demo_reset" in app.view_functions,
                               # a demo's opening line, sent once when a fresh conversation opens (Siran, 13 Dec 2026)
                               chat_welcome=os.environ.get("CHAT_WELCOME_PROMPT", "").strip())

    def _inbox_path():
        # Local demo only (branch local/platform-live): mail is not a source yet (demo/kanzlei decision D-B4), so a
        # demo instance reads incoming client e-mails from a JSON file (PLATFORM_DEMO_INBOX). Unset: no inbox.
        import os
        path = (os.environ.get("PLATFORM_DEMO_INBOX") or "").strip()
        return path if path and os.path.isfile(path) else None

    @app.route("/chat/api/inbox", methods=["GET"], endpoint="chat_inbox")
    def inbox():
        user = person_or_404()
        path = _inbox_path()
        if not path:
            return jsonify({"mails": []})
        import json as _json
        with open(path, encoding="utf-8") as fh:
            mails = _json.load(fh).get("mails", [])
        me = (getattr(user, "email", "") or "").lower()
        mine = [m for m in mails if not m.get("to") or str(m.get("to")).lower() == me]
        resp = jsonify({"mails": mine})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/chat/api/projects", methods=["GET"], endpoint="chat_projects")
    def list_projects():
        user, key, refusal = person_or_409()
        if refusal:
            return refusal
        try:
            projects = projects_of(api_client, key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Chat: projects unreadable (%s)", type(exc).__name__)
            return jsonify({"reason": "projects_unavailable",
                            "text": av.REASONS_DE["projects_unavailable"]}), 503
        resp = jsonify({"projects": projects})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/chat/api/projects", methods=["POST"], endpoint="chat_projects_create")
    def new_project():
        user, key, refusal = person_or_409()
        if refusal:
            return refusal
        name = json_body().get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > MAX_PROJECT_NAME:
            return jsonify({"reason": "name_invalid",
                            "text": f"Bitte einen Namen mit höchstens {MAX_PROJECT_NAME} Zeichen."}), 422
        try:
            project = create_project(api_client, name=name.strip(), person=key)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Chat: project not created (%s)", type(exc).__name__)
            return jsonify({"reason": "project_refused",
                            "text": "Das Projekt konnte im Brain nicht angelegt werden."}), 502
        return jsonify(project), 201

    @app.route("/chat/api/processes", methods=["GET"], endpoint="chat_processes")
    def list_processes():
        # «Abläufe» (the mini Peter, 20 Dec 2026): read from the Brain inside this request, as the signed-in person.
        person_or_404()
        try:
            found = read_processes(api_client)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Chat: processes unreadable (%s)", type(exc).__name__)
            return jsonify({"reason": "processes_unavailable", "text": PROCESSES_UNAVAILABLE}), 503
        resp = jsonify({"processes": found})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/chat/api/processes/<process_id>", methods=["GET"], endpoint="chat_process")
    def show_process(process_id: str):
        # One sheet: this process's facts and its own steps' facts, nothing else (the Brain counts a read per node).
        person_or_404()
        try:
            found = read_process(api_client, process_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Chat: process unreadable (%s)", type(exc).__name__)
            return jsonify({"reason": "processes_unavailable", "text": PROCESSES_UNAVAILABLE}), 503
        if found is None:
            return jsonify({"reason": "process_unknown", "text": PROCESS_UNKNOWN}), 404
        resp = jsonify(found)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/chat/api/threads", methods=["GET"], endpoint="chat_threads")
    def list_threads():
        params = {k: request.args[k] for k in ("state", "project", "status") if request.args.get(k)}
        resp = relay("GET", "/threads", "/threads", params=params or None, **view["demo_view"]("threads"))
        if children and not isinstance(resp, tuple) and resp.status_code == 200:
            nudge_children(resp.get_json(silent=True) or {})
        return resp

    def nudge_children(payload: Dict[str, Any]) -> None:
        """O13: a queued thread with a parent link that this Platform did not start gets its grant now, not at the
        job's next round. The link is read back as the person (``linked_parent``), as the job does."""
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return
        n = 0
        for t in payload.get("threads") or []:
            if n >= MAX_CHILD_NUDGES:
                break
            if not isinstance(t, dict) or t.get("state") != "queued" or not (t.get("started_by") or
                                                                           t.get("handed_from")):
                continue
            tid = str(t.get("id") or "")
            if starts.pair(tid) is not None:
                continue
            n += 1
            try:
                if linked_parent(agents=agents, tokens=tokens, thread_id=tid, account=str(user.id), person=key,
                                 started=starts.pair):
                    conn = view["connect"]()
                    try:
                        from identity.users import UserRepository

                        sign_and_put(agents=agents, tokens=tokens, repo=UserRepository(conn), user=user, person=key,
                                     thread_id=tid)
                    finally:
                        conn.close()
            except Exception as exc:  # noqa: BLE001 - the job signs it at its next round anyway
                logger.warning("Chat: child grant not signed now (%s)", type(exc).__name__)

    # -- artifacts (Siran, 12 Dec 2026): Markdown files the threads saved, listed apart from the threads ------------

    @app.route("/chat/api/artifacts", methods=["GET"], endpoint="chat_artifacts")
    def list_artifacts():
        params = {}
        if request.args.get("project"):
            params["project"] = request.args["project"]
        if request.args.get("thread"):
            params["thread"] = _uuid(request.args["thread"])
        return relay("GET", "/artifacts", "/artifacts", params=params or None, **view["demo_view"]("artifacts"))

    def artifact_path(artifact_id: str) -> str:
        return "/artifacts/" + _uuid(artifact_id)

    @app.route("/chat/api/artifacts/<artifact_id>", methods=["GET"], endpoint="chat_artifact")
    def show_artifact(artifact_id):
        return relay("GET", artifact_path(artifact_id), "/artifacts/{id}")

    @app.route("/chat/api/artifacts/<artifact_id>", methods=["PUT"], endpoint="chat_artifact_edit")
    def edit_artifact(artifact_id):
        if (request.content_length or 0) > MAX_ARTIFACT_BODY:      # 200,000 characters, UTF-8 and JSON escaped
            abort(413)
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400)
        title, content, version = body.get("title"), body.get("content"), body.get("version")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 200:
            return jsonify({"reason": "title_invalid", "text": REASONS_DE["title_invalid"]}), 422
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_ARTIFACT:
            return jsonify({"reason": "content_invalid", "text": REASONS_DE["content_invalid"]}), 422
        if isinstance(version, bool) or not isinstance(version, int):
            return jsonify({"reason": "version_invalid", "text": REASONS_DE["version_invalid"]}), 422
        return relay("PUT", artifact_path(artifact_id), "/artifacts/{id}",
                     body={"title": title.strip(), "content": content, "version": version})

    @app.route("/chat/api/artifacts/<artifact_id>", methods=["DELETE"], endpoint="chat_artifact_delete")
    def delete_artifact(artifact_id):
        # the person deletes their own artifact (Siran, 13 Dec 2026)
        return relay("DELETE", artifact_path(artifact_id), "/artifacts/{id}")

    @app.route("/chat/api/artifacts/<artifact_id>/download", methods=["GET"], endpoint="chat_artifact_download")
    def download_artifact(artifact_id):
        resp = relay("GET", artifact_path(artifact_id), "/artifacts/{id}")
        if isinstance(resp, tuple) or resp.status_code != 200:
            return resp
        art = resp.get_json(silent=True) or {}
        out = app.response_class(str(art.get("content") or ""), mimetype="text/markdown")
        out.headers["Content-Disposition"] = f'attachment; filename="{artifact_file_name(art.get("title"))}"'
        out.headers["Cache-Control"] = "no-store"
        out.headers["X-Content-Type-Options"] = "nosniff"
        return out

    @app.route("/chat/api/threads", methods=["POST"], endpoint="chat_threads_start")
    def start():
        user = person_or_404()
        body = json_body()
        kind = body.get("kind", "chat")
        if kind not in KINDS:
            return jsonify({"reason": "kind_invalid", "text": REASONS_DE["kind_invalid"]}), 422
        out = {k: body[k] for k in ("project", "goal", "checklist") if k in body}
        out["kind"] = kind
        if is_admin(user):                       # only administrators pick model or effort (Siran, 10 Dec 2026)
            out.update({k: body[k] for k in ("model", "effort") if body.get(k)})
        return view["start_relayed"](out)

    @app.route("/chat/api/threads/<thread_id>/messages", methods=["POST"], endpoint="chat_message")
    def message(thread_id):
        body = json_body()
        text = body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE:
            return jsonify({"reason": "text_invalid", "text": REASONS_DE["text_invalid"]}), 422
        seen = body.get("seen_question_id")
        tid = _uuid(thread_id)
        resp = relay("POST", thread_path(tid, "/messages"), "/threads/{id}/messages",
                     body={"text": text, "seen_question_id": seen if isinstance(seen, str) and seen else None})
        if not isinstance(resp, tuple) and 200 <= resp.status_code < 300:
            user = person_or_404()
            key = person_key(user)
            if key is not None:
                grant_now(user, key, tid)          # a waiting chat holds no grant; it answers at once (P1-9)
        return resp

    @app.route("/chat/api/threads/<thread_id>/model", methods=["PATCH"], endpoint="chat_model")
    def set_model(thread_id):
        body = json_body()
        out = {k: body[k] for k in ("model", "effort") if body.get(k)}
        return relay("PATCH", thread_path(_uuid(thread_id), "/model"), "/threads/{id}/model", body=out, admin=True)

    @app.route("/chat/api/models", methods=["GET"], endpoint="chat_models")
    def models():
        return relay("GET", "/models", "/models")

    @app.route("/chat/api/admin/offers", methods=["GET"], endpoint="chat_offers")
    def offers():
        return relay("GET", "/admin/offers", "/admin/offers", admin=True)

    @app.route("/chat/api/admin/offers", methods=["POST"], endpoint="chat_offers_add")
    def add_offer():
        body = json_body()
        out = {k: body[k] for k in ("provider", "url", "model", "key", "efforts", "default_effort", "notes",
                                    "price_in", "price_out", "max_tokens", "is_default") if k in body}
        return relay("POST", "/admin/offers", "/admin/offers", body=out, admin=True)

    @app.route("/chat/api/admin/offers/<offer_id>", methods=["DELETE"], endpoint="chat_offers_delete")
    def delete_offer(offer_id):
        return relay("DELETE", f"/admin/offers/{_uuid(offer_id)}", "/admin/offers/{id}", admin=True)

    @app.route("/ki-modelle", methods=["GET"], endpoint="ki_modelle")
    def offers_page():
        user = person_or_404()
        if not is_admin(user):
            abort(404)
        return render_template("ki_modelle.html", **page_context(), active_nav="ki_modelle",
                               has_person=person_key(user) is not None)

    return {"started": time.time()}
