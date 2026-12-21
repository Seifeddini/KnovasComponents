"""BET-2026-12-ai-center (AIC-E11, SS-1242): «Demo zurücksetzen» for the demo installs (agents_view/demo_reset.py and
web_interface/demo_reset_routes.py). The founder (21 Dec 2026): after a showing, the screen as in the morning and a
fresh morning brief with the same tasks. The Agents service, the Brain and the settings table are fakes.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from flask import Flask

from agents_view import demo_reset, morning
from test_agents_view import ANNA, BRAIN, SRC, FakeApi, FakeStarts, decode, fact, tokens

ON = {"PLATFORM_CHAT_ENABLED": "true", "PLATFORM_DEMO_RESET_ENABLED": "true"}
BERT = SimpleNamespace(id="acc-2", email="anna@firma.ch", is_active=True, roles=frozenset())
T0 = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


# ── fakes ────────────────────────────────────────────────────────────────────

class Settings:
    """The Platform's ``settings`` table, enough for one key per account."""

    def __init__(self, fail_write=False):
        self.rows, self.fail_write, self.commits = {}, fail_write, 0

    def connect(self):
        return Conn(self)


class Conn:
    def __init__(self, store):
        self.store, self._row = store, None

    def execute(self, sql, params):
        if sql.startswith("SELECT"):
            value = self.store.rows.get(params[0])
            self._row = None if value is None else (json.loads(value),)
        else:
            if self.store.fail_write:
                raise RuntimeError("db down")
            self.store.rows[params[0]] = params[1]
        return self

    def fetchone(self):
        return self._row

    def commit(self):
        self.store.commits += 1

    def close(self):
        pass


class Agents(FakeApi):
    """Threads per state, a stop route, an artifact list; lists answer ETag "e1" and 304 to it."""

    def __init__(self, threads=(), artifacts=(), refuse_stop=(), brain=BRAIN):
        super().__init__({}, brain)
        self.threads, self.artifacts, self.refuse_stop = list(threads), list(artifacts), set(refuse_stop)

    def _send(self, method, endpoint, **kw):
        self.sent.append((method, endpoint, kw))
        path = kw["url"].split("/agents/v1", 1)[1]
        params = kw.get("params") or {}
        if method == "GET" and path in ("/threads", "/artifacts"):
            if kw["headers"].get("If-None-Match") == '"e1"':
                return SimpleNamespace(status_code=304, json=lambda: None, headers={"ETag": '"e1"'})
            if path == "/artifacts":
                payload = {"artifacts": list(self.artifacts)}
            else:
                rows = [t for t in self.threads if not params.get("state") or t["state"] == params["state"]]
                payload = {"threads": rows, "waiting": sum(1 for t in rows if t["state"] == "waiting")}
            return SimpleNamespace(status_code=200, json=lambda: payload, headers={"ETag": '"e1"'})
        if method == "POST" and path.endswith("/stop"):
            tid = path.split("/")[2]
            if tid in self.refuse_stop:
                return SimpleNamespace(status_code=409, json=lambda: {"reason": "already_ended"}, headers={})
            return SimpleNamespace(status_code=200, json=lambda: {"state": "stopped"}, headers={})
        return SimpleNamespace(status_code=404, json=lambda: {"reason": "not_found"}, headers={})

    @property
    def stops(self):
        return [kw["url"].split("/threads/")[1].split("/")[0] for m, _, kw in self.sent
                if m == "POST" and kw["url"].endswith("/stop")]


class Gate:
    def __init__(self, user):
        self.user = user

    def current_user(self):
        return self.user


def build(api, user=ANNA, env=ON, settings=None, gate=None):
    from web_interface.agents_view_routes import install_agents_view

    app = Flask(__name__, template_folder=str(SRC / "web_interface" / "templates"),
                static_folder=str(SRC / "web_interface" / "static"))
    app.config["TESTING"] = True
    settings = settings if settings is not None else Settings()
    state = install_agents_view(app, gate=gate or Gate(user), api_client=api, tokens=tokens(),
                                page_context=lambda: {"csrf_token": "c"}, connect=settings.connect,
                                environ={"AGENTS_VIEW_ENABLED": "true", **env}, starts=FakeStarts())
    state["grant_job"].stop()
    if state.get("morning"):
        state["morning"]["job"].stop()
    return app, state, settings


def thread(tid, state, created=T0):
    return {"id": tid, "state": state, "kind": "task", "created_at": iso(created)}


# ── the module ───────────────────────────────────────────────────────────────

class TestModule:
    def test_switch_takes_the_platforms_truthy_values_and_is_off_by_default(self):
        assert not demo_reset.enabled({})
        assert not demo_reset.enabled({"PLATFORM_DEMO_RESET_ENABLED": "nein"})
        assert all(demo_reset.enabled({"PLATFORM_DEMO_RESET_ENABLED": v}) for v in ("an", "true", " Ja ", "1"))

    def test_the_time_is_stored_per_account_in_settings(self):
        store = Settings()
        assert demo_reset.reset_time(store.connect(), "acc-1") is None
        text = demo_reset.mark_reset(store.connect(), "acc-1", T0)
        assert json.loads(store.rows["demo_reset:acc-1"]) == {"at": text} and store.commits == 1
        assert demo_reset.reset_time(store.connect(), "acc-1") == T0
        assert demo_reset.reset_time(store.connect(), "acc-2") is None

    def test_visible_keeps_rows_at_or_after_the_time_and_rows_without_a_date(self):
        rows = [{"id": "old", "created_at": iso(T0 - timedelta(seconds=1))}, {"id": "same", "created_at": iso(T0)},
                {"id": "new", "created_at": "2026-12-21T09:00:00+00:00"}, {"id": "undated"},
                {"id": "garbled", "created_at": "gestern"}]
        assert [r["id"] for r in demo_reset.visible(rows, T0)] == ["same", "new", "undated", "garbled"]
        assert demo_reset.visible(rows, None) == rows

    def test_stop_unfinished_skips_ended_counts_refusals_and_goes_on(self):
        sent = []

        def stop(tid):
            sent.append(tid)
            if tid == "b":
                raise RuntimeError("boom")
            return 409 if tid == "c" else 200
        rows = [thread("a", "running"), thread("b", "waiting"), thread("c", "queued"), thread("d", "done"),
                thread("e", "stopped"), thread("a", "running"), thread("f", "queued")]
        assert demo_reset.stop_unfinished(rows, stop) == {"stopped": 2, "failed": 2, "open": 4}
        assert sent == ["a", "b", "c", "f"]

    def test_the_etag_carries_the_reset_and_an_old_one_is_not_passed_on(self):
        token = demo_reset.stamp(T0)
        marked = demo_reset.mark_etag('"e1"', token)
        assert marked != '"e1"' and demo_reset.unmark_etag(marked, token) == '"e1"'
        assert demo_reset.unmark_etag('"e1"', token) is None
        assert demo_reset.unmark_etag(marked, demo_reset.stamp(T0 + timedelta(seconds=1))) is None


# ── the routes ───────────────────────────────────────────────────────────────

class TestSwitch:
    def test_off_the_route_is_404_and_the_page_has_no_control(self, monkeypatch):
        import web_interface.chat_routes as chat_routes
        seen = {}
        monkeypatch.setattr(chat_routes, "render_template", lambda name, **kw: seen.update(kw) or "")
        app, _, _ = build(Agents(), env={"PLATFORM_CHAT_ENABLED": "true"})
        client = app.test_client()
        assert client.post("/chat/api/demo/reset", json={}).status_code == 404
        assert client.get("/chat").status_code == 200 and seen["has_demo_reset"] is False

    def test_on_the_page_gets_the_flag(self, monkeypatch):
        import web_interface.chat_routes as chat_routes
        seen = {}
        monkeypatch.setattr(chat_routes, "render_template", lambda name, **kw: seen.update(kw) or "")
        app, _, _ = build(Agents())
        assert app.test_client().get("/chat").status_code == 200 and seen["has_demo_reset"] is True

    def test_the_template_draws_the_control_only_with_the_flag(self):
        page = (SRC / "web_interface" / "templates" / "chat.html").read_text(encoding="utf-8")
        assert 'data-demo-reset-api="{{ url_for(\'chat_demo_reset\') }}"' in page
        assert "{% if has_demo_reset %}" in page

    def test_nobody_signed_in_is_404(self):
        app, _, _ = build(Agents(), user=None)
        assert app.test_client().post("/chat/api/demo/reset", json={}).status_code == 404


class TestReset:
    def test_stops_the_persons_open_threads_stores_the_time_and_answers(self, monkeypatch):
        monkeypatch.setattr(demo_reset, "now_utc", lambda: T0)
        api = Agents([thread("t-run", "running"), thread("t-wait", "waiting"), thread("t-q", "queued"),
                      thread("t-done", "done"), thread("t-stop", "stopped")])
        app, _, settings = build(api)
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.status_code == 200 and resp.get_json() == {"ok": True, "stopped": 3, "brief": None}
        assert sorted(api.stops) == ["t-q", "t-run", "t-wait"]
        assert json.loads(settings.rows["demo_reset:acc-1"])["at"] == T0.isoformat()
        subjects = {decode(kw["headers"]["X-Knovas-Caller"])[1]["sub"] for _, _, kw in api.sent}
        assert subjects == {"acc-1"}                    # every call as the person: the service lists only theirs

    def test_one_failed_stop_does_not_stop_the_reset(self, monkeypatch):
        api = Agents([thread("a", "running"), thread("b", "running"), thread("c", "running")], refuse_stop={"b"})
        app, _, settings = build(api)
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.status_code == 200 and resp.get_json()["stopped"] == 2
        assert sorted(api.stops) == ["a", "b", "c"] and "demo_reset:acc-1" in settings.rows

    def test_a_time_not_stored_is_500_and_nothing_is_hidden(self):
        api = Agents([thread("a", "done")], artifacts=[{"id": "x", "created_at": iso(T0)}])
        app, _, settings = build(api, settings=Settings(fail_write=True))
        client = app.test_client()
        resp = client.post("/chat/api/demo/reset", json={})
        assert resp.status_code == 500 and resp.get_json()["text"] == "Das Zurücksetzen hat nicht geklappt."
        assert [t["id"] for t in client.get("/chat/api/threads").get_json()["threads"]] == ["a"]

    def test_threads_unreadable_is_503_and_nothing_is_stored(self):
        api = Agents()
        api._send = lambda method, endpoint, **kw: SimpleNamespace(status_code=503, json=lambda: {}, headers={})
        app, _, settings = build(api)
        assert app.test_client().post("/chat/api/demo/reset", json={}).status_code == 503
        assert settings.rows == {}

    def test_the_brief_is_started_again_for_the_person(self):
        app, state, _ = build(Agents())
        calls = []
        state["morning"] = {"start": lambda user, day, again: calls.append((user.id, day, again)) or
                            {"outcome": morning.STARTED, "thread": "t-new"}, "today_of": lambda user: "heute"}
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.get_json()["brief"] == "started" and calls == [("acc-1", "heute", True)]

    def test_a_brief_that_fails_is_said_and_the_reset_stands(self):
        app, state, settings = build(Agents())

        def boom(user, day, again):
            raise RuntimeError("brain down")
        state["morning"] = {"start": boom, "today_of": lambda user: "heute"}
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.status_code == 200 and resp.get_json()["brief"] == "failed" and settings.rows

    def test_with_the_real_morning_start_a_second_brief_of_the_day_is_written(self, monkeypatch):
        from test_morning import TRIGGER, Api, Brain, at
        monkeypatch.setattr(morning.MorningJob, "start", lambda self: None)
        monkeypatch.setattr(morning, "utc_now", lambda: at(9))
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        old = {"id": "brief-1", "state": "done", "kind": "task", "created_at": iso(at(6)),
               "title": "Morgenbrief 21.12.2026", "goal": "Morgenbrief 21.12.2026\n…", "project": "PROJ-mb"}
        api = Api({("GET", "/threads"): (200, {"threads": [old]}), ("POST", "/threads"): (201, {"id": "brief-2"})},
                  brain)
        assert TRIGGER["zeit"] == "07:00"
        app, _, _ = build(api, env={**ON, "PLATFORM_MORNING_BRIEF_ENABLED": "true"})
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.status_code == 200 and resp.get_json()["brief"] == "started"
        posted = [kw["json"] for m, _, kw in api.sent if m == "POST" and kw["url"].endswith("/threads")]
        assert len(posted) == 1 and posted[0]["goal"].startswith("Morgenbrief 21.12.2026\n")


class TestLists:
    def rows(self):
        return ([thread("old", "stopped", T0 - timedelta(hours=2)), thread("new", "running", T0 + timedelta(minutes=1))],
                [{"id": "a-old", "created_at": iso(T0 - timedelta(hours=1))},
                 {"id": "a-new", "created_at": iso(T0 + timedelta(minutes=2))}])

    def test_after_a_reset_both_lists_leave_out_what_came_before(self, monkeypatch):
        monkeypatch.setattr(demo_reset, "now_utc", lambda: T0)
        threads, arts = self.rows()
        app, _, _ = build(Agents(threads, arts))
        client = app.test_client()
        assert client.post("/chat/api/demo/reset", json={}).status_code == 200
        got = client.get("/chat/api/threads").get_json()
        assert [t["id"] for t in got["threads"]] == ["new"] and got["waiting"] == 0
        assert [a["id"] for a in client.get("/chat/api/artifacts").get_json()["artifacts"]] == ["a-new"]
        assert [t["id"] for t in client.get("/ki-threads/api/threads").get_json()["threads"]] == ["new"]

    def test_only_the_account_that_reset_sees_less(self, monkeypatch):
        monkeypatch.setattr(demo_reset, "now_utc", lambda: T0)
        threads, arts = self.rows()
        gate = Gate(ANNA)
        app, _, _ = build(Agents(threads, arts), gate=gate)
        client = app.test_client()
        client.post("/chat/api/demo/reset", json={})
        gate.user = BERT
        assert [t["id"] for t in client.get("/chat/api/threads").get_json()["threads"]] == ["old", "new"]
        assert len(client.get("/chat/api/artifacts").get_json()["artifacts"]) == 2

    def test_switch_off_shows_everything_even_with_a_stored_time(self):
        threads, arts = self.rows()
        settings = Settings()
        demo_reset.mark_reset(settings.connect(), "acc-1", T0)
        app, _, _ = build(Agents(threads, arts), env={"PLATFORM_CHAT_ENABLED": "true"}, settings=settings)
        resp = app.test_client().get("/chat/api/threads")
        assert len(resp.get_json()["threads"]) == 2 and resp.headers["ETag"] == '"e1"'

    def test_an_etag_from_before_the_reset_gets_the_new_list_not_304(self, monkeypatch):
        monkeypatch.setattr(demo_reset, "now_utc", lambda: T0)
        threads, arts = self.rows()
        api = Agents(threads, arts)
        app, _, _ = build(api)
        client = app.test_client()
        for url in ("/chat/api/threads", "/chat/api/artifacts"):
            before = client.get(url)
            assert before.headers["ETag"] == '"e1"'
            assert client.get(url, headers={"If-None-Match": '"e1"'}).status_code == 304
        client.post("/chat/api/demo/reset", json={})
        for url, field in (("/chat/api/threads", "threads"), ("/chat/api/artifacts", "artifacts")):
            after = client.get(url, headers={"If-None-Match": '"e1"'})
            assert after.status_code == 200 and len(after.get_json()[field]) == 1
            tag = after.headers["ETag"]
            assert tag != '"e1"'
            again = client.get(url, headers={"If-None-Match": tag})      # the new validator works as before
            assert again.status_code == 304 and again.headers["ETag"] == tag
        sent = [kw["headers"].get("If-None-Match") for m, _, kw in api.sent if m == "GET"]
        assert all(s in (None, '"e1"') for s in sent)                  # the service only ever sees its own ETag


# ── the processes a reset starts («Arbeit» pre-filled; the founder, 21 Dec 2026) ─────────────────────────────

MWST = "PROC-mwst-unterlagen-mahnen"


def mwst_brain(runnable="yes", auftrag="Stelle die Liste zusammen und entwirf die Schreiben. Verschicke nichts."):
    """The morning tests' Brain (Person PERS-anna, writable Project nodes) with one more process and its steps."""
    from test_morning import Brain
    brain = Brain(projects=[("PROJ-knovas-chat-1", "PERS-anna", "active", "Knovas-Chat")])
    pid = brain._add("Process", "MWST-Unterlagen mahnen",
                     [fact("key", MWST), fact("runnable", runnable), fact("auftrag", auftrag)])
    for order, name, performer in ((2, "Erinnerungen entwerfen", "agent"),
                                   (1, "Liste der fehlenden Unterlagen", "agent"),
                                   (3, "Freigabe durch die Sachbearbeitung", "person")):
        sid = brain._add("ProcessStep", f"MWST-Unterlagen mahnen: {name}",
                         [fact("order", str(order)), fact("performer", performer)])
        brain.edges.append({"node_lo": pid, "node_hi": sid, "relation": "has_step"})
    return brain


def start_mwst(brain, agents, *, key=MWST, grants=None):
    from web_interface.chat_routes import create_project
    return demo_reset.start_process(ANNA, key, person="PERS-anna", api_client=brain, agents=agents, tokens=tokens(),
                                    starts=FakeStarts(), grant=lambda u, person, thread: (
                                        grants if grants is not None else []).append((str(u.id), person, thread)),
                                    create_project=create_project, day=date(2026, 12, 21), pause=lambda s: None)


class TestProcesses:
    def test_the_keys_come_from_the_setting_only_process_keys_at_most_three(self):
        assert demo_reset.process_keys({}) == () and demo_reset.process_keys({demo_reset.PROCESSES_ENV: " "}) == ()
        env = {demo_reset.PROCESSES_ENV: " PROC-a, PROC-b PROC-a;Mahnen PROC-c,PROC-d"}
        assert demo_reset.process_keys(env) == ("PROC-a", "PROC-b", "PROC-c")

    def test_the_process_starts_as_a_job_of_the_person_with_its_steps_read_from_the_brain(self):
        from test_morning import Agents as Service
        brain, service, grants = mwst_brain(), Service(), []
        assert start_mwst(brain, service, grants=grants) == {"outcome": "started", "thread": "thread-1"}
        body = service.posted[0]
        assert body["kind"] == "task" and body["project"].startswith("PROJ-ablaufe-")
        assert body["checklist"] == ["Liste der fehlenden Unterlagen", "Erinnerungen entwerfen",
                                     "Freigabe durch die Sachbearbeitung"]
        goal = body["goal"]
        assert goal.startswith("MWST-Unterlagen mahnen\n\nPerson: PERS-anna (PERS-anna)\n")   # the job's title
        assert "Montag, 21. Dezember 2026" in goal and f"({MWST}, Typ Process)" in goal
        assert "ask_person" in goal and goal.endswith("Verschicke nichts.")
        assert set(brain.readers) == {"acc-1"} and brain.created == ["Abläufe"]   # read and written as the person
        assert grants == [("acc-1", "PERS-anna", "thread-1")]

    def test_the_project_is_written_once(self):
        from test_morning import Agents as Service
        brain = mwst_brain()
        start_mwst(brain, Service())
        start_mwst(brain, Service())
        assert brain.created == ["Abläufe"]

    def test_not_runnable_without_auftrag_or_not_seen_starts_nothing(self):
        from test_morning import Agents as Service
        for brain, key in ((mwst_brain(runnable="no"), MWST), (mwst_brain(auftrag=""), MWST),
                           (mwst_brain(), "PROC-andere")):
            service = Service()
            assert start_mwst(brain, service, key=key) == {"outcome": "no_process"}
            assert service.posted == [] and brain.created == []

    def test_a_new_project_the_service_cannot_read_yet_is_asked_again(self):
        from test_morning import Agents as Service
        service = Service()
        service.refuse_first = 1
        assert start_mwst(mwst_brain(), service)["outcome"] == "started" and len(service.posted) == 2

    def test_a_brain_that_does_not_answer_is_failed(self):
        from test_morning import Agents as Service
        brain = mwst_brain()
        brain.graph_facts_batch = lambda ids: (503, {})
        assert start_mwst(brain, Service()) == {"outcome": "failed"}

    def test_the_reset_starts_them_behind_its_answer_as_the_person(self, monkeypatch):
        import web_interface.demo_reset_routes as routes
        later, calls = [], []
        monkeypatch.setattr(routes, "run_later", lambda app, job: later.append(job))
        monkeypatch.setattr(demo_reset, "start_process", lambda user, key, **kw: calls.append(
            (user.id, key, kw["person"])) or {"outcome": "started", "thread": "t"})
        app, _, _ = build(Agents(), env={**ON, demo_reset.PROCESSES_ENV: f"{MWST}, PROC-honorarnote"})
        resp = app.test_client().post("/chat/api/demo/reset", json={})
        assert resp.status_code == 200
        assert resp.get_json() == {"ok": True, "stopped": 0, "brief": None, "processes": 2}
        assert calls == [] and len(later) == 1                       # nothing waits for the Brain's reads
        later[0]()
        assert calls == [("acc-1", MWST, "PERS-anna"), ("acc-1", "PROC-honorarnote", "PERS-anna")]

    def test_one_process_that_fails_does_not_keep_the_next_from_starting(self, monkeypatch):
        import web_interface.demo_reset_routes as routes
        monkeypatch.setattr(routes, "run_later", lambda app, job: job())
        calls = []

        def start(user, key, **kw):
            calls.append(key)
            if key == MWST:
                raise RuntimeError("brain down")
            return {"outcome": "started", "thread": "t"}
        monkeypatch.setattr(demo_reset, "start_process", start)
        app, _, _ = build(Agents(), env={**ON, demo_reset.PROCESSES_ENV: f"{MWST} PROC-honorarnote"})
        assert app.test_client().post("/chat/api/demo/reset", json={}).status_code == 200
        assert calls == [MWST, "PROC-honorarnote"]

    def test_the_job_runs_inside_an_application_context(self):
        import threading
        from flask import current_app
        import web_interface.demo_reset_routes as routes
        app, seen, done = Flask("t"), [], threading.Event()
        routes.run_later(app, lambda: seen.append(current_app.name) or done.set())
        assert done.wait(5) and seen == ["t"]
