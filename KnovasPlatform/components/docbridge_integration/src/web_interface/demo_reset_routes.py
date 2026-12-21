"""«Demo zurücksetzen»: one route for the demo installs (BET-2026-12-ai-center, AIC-E11, SS-1242).

    POST /chat/api/demo/reset      the signed-in person's own view starts again: their open threads are stopped,
                                   the moment is stored, the chat's lists leave out what came before, and a fresh
                                   morning brief is started (when the morning start is installed)

Installed on top of the chat (``install_demo_reset``); None while ``PLATFORM_DEMO_RESET_ENABLED`` is off. Behind the
app's sign-in and its X-CSRF-Token gate like every other POST of the chat. What is kept and why: ``agents_view.
demo_reset``. Logged: counts, outcomes and exception classes only.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from flask import Flask, jsonify

from agents_view import demo_reset
from agents_view.client import thread_path

logger = logging.getLogger(__name__)

FAILED_DE = "Das Zurücksetzen hat nicht geklappt."
OPEN_STATES = ("queued", "running", "waiting")
NO_PERSON_DE = "Ihr Konto ist keiner Person im Brain zugeordnet."


def install_demo_reset(app: Flask, view: Dict[str, Any], *, environ=None) -> Optional[Dict[str, Any]]:
    if view.get("chat") is None or not demo_reset.enabled(environ):
        return None
    agents, tokens, connect = view["agents"], view["tokens"], view["connect"]
    person_or_404, person_key = view["person_or_404"], view["person_key"]

    @app.route("/chat/api/demo/reset", methods=["POST"], endpoint="chat_demo_reset")
    def reset():
        user = person_or_404()
        key = person_key(user)
        if key is None:
            return jsonify({"reason": "no_person", "text": NO_PERSON_DE}), 409
        token = tokens.caller(subject=str(user.id), person=key)
        # (a) the person's own threads, as the person (the Agents service lists only theirs, at most 100 a read):
        # read per open state, so an open thread behind a hundred ended ones is stopped too
        open_threads = []
        for state in OPEN_STATES:
            status, payload, _ = agents.call("GET", "/threads", token=token, params={"state": state},
                                             template="/threads")
            if status != 200:
                return jsonify({"reason": "unavailable", "text": FAILED_DE}), 503
            open_threads.extend((payload or {}).get("threads") or [])

        def stop(thread_id: str) -> int:
            got, _, _ = agents.call("POST", thread_path(thread_id, "/stop"), token=token, body={},
                                    template="/threads/{id}/stop")
            return got

        counts = demo_reset.stop_unfinished(open_threads, stop)
        # (b) the moment; without it nothing is hidden, so the reset did not happen
        try:
            conn = connect()
            try:
                demo_reset.mark_reset(conn, user.id, demo_reset.now_utc())
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Demo reset: time not stored (%s)", type(exc).__name__)
            return jsonify({"reason": "not_stored", "text": FAILED_DE, "stopped": counts["stopped"]}), 500
        # (c) a fresh brief, best effort: the reset stands without it, and the page offers «Jetzt schreiben»
        brief = None
        morning = view.get("morning")
        if morning is not None:
            try:
                brief = morning["start"](user, day=morning["today_of"](user), again=True).get("outcome")
            except Exception as exc:  # noqa: BLE001
                logger.warning("Demo reset: brief not started (%s)", type(exc).__name__)
                brief = "failed"
        logger.info("Demo reset: %d stopped, %d not stopped, brief %s", counts["stopped"], counts["failed"],
                    brief or "-")
        resp = jsonify({"ok": True, "stopped": counts["stopped"], "brief": brief})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    return {"installed": True}
