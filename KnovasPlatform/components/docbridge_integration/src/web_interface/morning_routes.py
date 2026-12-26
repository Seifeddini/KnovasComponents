"""The morning start's job and its two routes (BET-2026-12-ai-center, the mini Peter's step 4).

    POST /chat/api/morgenbrief          the signed-in person's brief of today, now: started, or the one that exists
                                        (``{"again": true}`` writes a new one)
    POST /chat/api/morgenbrief/alle     administrators: today's brief for every account that has signed in, now
    GET  /chat/api/morgenbrief          when the brief starts by itself, as the person reads it from the Brain

Installed on top of the chat (``install_morning``); None while ``PLATFORM_MORNING_BRIEF_ENABLED`` is off. What a
brief covers and when it starts is the Brain's process ``PROC-morgenbrief`` (``agents_view.morning``).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from flask import Flask, abort, jsonify

from agents_view import morning

logger = logging.getLogger(__name__)

DEFINITION_CACHE_SECONDS = 900.0
DAYS_DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")

TEXT_DE = {
    morning.STARTED: "Knovas schreibt Ihren Morgenbrief.",
    morning.EXISTS: "Ihr Morgenbrief von heute liegt bereit.",
    morning.NO_PERSON: "Ihr Konto ist keiner Person im Brain zugeordnet.",
    morning.NO_PROCESS: "Im Brain gibt es keinen Ablauf «Morgenbrief», den Knovas ausführen kann.",
    morning.REFUSED: "Der Morgenbrief konnte nicht gestartet werden.",
    morning.FAILED: "Knovas ist gerade nicht erreichbar. Bitte später nochmals.",
}


def install_morning(app: Flask, view: Dict[str, Any], *, environ=None) -> Optional[Dict[str, Any]]:
    if view.get("chat") is None or not morning.enabled(environ):
        return None
    from identity.users import UserRepository
    from web_interface.chat_routes import create_project

    api_client, agents, tokens, directory = view["api_client"], view["agents"], view["tokens"], view["directory"]
    starts, connect, grant_now = view["starts"], view["connect"], view["grant_now"]
    person_or_404, is_admin, json_body = view["person_or_404"], view["is_admin"], view["json_body"]
    cache: Dict[str, tuple] = {}            # account id -> (read at, Definition | None)
    done: Dict[str, Any] = {}

    def definition_for(user, *, fresh: bool = False):
        uid = str(user.id)
        at, definition = cache.get(uid, (float("-inf"), None))
        if fresh or time.monotonic() - at >= DEFINITION_CACHE_SECONDS:
            with api_client.asserting_for(user):
                definition = morning.read_definition(api_client)
            cache[uid] = (time.monotonic(), definition)
        return definition

    def start(user, *, day, again: bool = False):
        return morning.start_for(user, day=day, api_client=api_client, agents=agents, tokens=tokens,
                                 directory=directory, starts=starts, grant=grant_now,
                                 create_project=create_project, again=again, definition=definition_for(user))

    def schedule_for(user):
        definition = definition_for(user)
        return definition.schedule if definition is not None else None

    def all_users():
        conn = connect()
        try:
            used = morning.signed_in(conn)
            users = [u for u in UserRepository(conn).list_all() if str(u.id) in used]
            return sorted(users, key=lambda u: not is_admin(u))       # one after another, administrators first
        finally:
            conn.close()

    def one_round(force: bool = False):
        # The job's thread has no request: the client signs each read for the person inside an application context.
        with app.app_context():
            return _round(force)

    def _round(force: bool):
        return morning.run_round(users=all_users, now=morning.utc_now(), done=done, start=start,
                                 schedule_for=schedule_for, force=force)

    def today_of(user):
        definition = definition_for(user, fresh=True)
        zone = definition.schedule.zone if definition is not None and definition.schedule else morning.DEFAULT_ZONE
        return morning.utc_now().astimezone(ZoneInfo(zone)).date()

    @app.route("/chat/api/morgenbrief", methods=["GET"], endpoint="chat_morning_show")
    def show():
        user = person_or_404()
        try:
            definition = definition_for(user)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Morning brief: definition unreadable (%s)", type(exc).__name__)
            return jsonify({"reason": morning.FAILED, "text": TEXT_DE[morning.FAILED]}), 503
        schedule = definition.schedule if definition is not None else None
        resp = jsonify({"process": morning.PROCESS_KEY if definition is not None else None,
                        "name": definition.name if definition is not None else None,
                        "schedule": None if schedule is None else {
                            "tage": [DAYS_DE[d] for d in sorted(schedule.days)],
                            "zeit": f"{schedule.hour:02d}:{schedule.minute:02d}", "zeitzone": schedule.zone}})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/chat/api/morgenbrief", methods=["POST"], endpoint="chat_morning_start")
    def start_mine():
        user = person_or_404()
        again = json_body().get("again") is True
        try:
            out = start(user, day=today_of(user), again=again)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Morning brief: not started (%s)", type(exc).__name__)
            out = {"outcome": morning.FAILED}
        outcome = out["outcome"]
        status = {morning.STARTED: 201, morning.EXISTS: 200, morning.NO_PERSON: 409, morning.NO_PROCESS: 409,
                  morning.REFUSED: 502}.get(outcome, 503)
        return jsonify({"outcome": outcome, "thread": out.get("thread"), "text": TEXT_DE[outcome]}), status

    @app.route("/chat/api/morgenbrief/alle", methods=["POST"], endpoint="chat_morning_all")
    def start_all():
        user = person_or_404()
        if not is_admin(user):
            abort(404)
        cache.clear()
        return jsonify(one_round(force=True))

    job = morning.MorningJob(connect=connect, round_=one_round)
    job.start()
    # the demo reset starts a fresh brief through the same start as the button (demo_reset_routes)
    state = {"job": job, "round": one_round, "done": done, "start": start, "today_of": today_of}
    view["morning"] = state
    return state
