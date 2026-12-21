"""BET-2026-12-ai-center, the mini Peter's step 4: the morning start (agents_view/morning.py and its routes).

The Brain's process ``PROC-morgenbrief`` decides when a brief starts and what it covers; the Platform starts one
``task`` thread per person and day, as that person. The Agents service and the Core are fakes.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace

from agents_view import morning
from agents_view.people import PersonDirectory
from test_agents_view import ANNA, FakeApi, FakeStarts, fact, make_app, tokens

TRIGGER = {"art": "zeitplan", "tage": ["Mo", "Di", "Mi", "Do", "Fr"], "zeit": "07:00", "zeitzone": "Europe/Zurich"}
MONDAY = date(2026, 12, 21)


def at(hour, minute=0, day=21):
    return datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc)      # Zurich is UTC+1 in December


class Brain:
    """Person, Project, Process and ProcessStep nodes; Project nodes can be written (as the chat writes them)."""

    def __init__(self, *, process=True, runnable="yes", trigger=TRIGGER, auftrag="Lies die Fristen der Person.",
                 projects=()):
        self.types = {"Person": "t-person", "Project": "t-project", "Process": "t-process",
                      "ProcessStep": "t-step"}
        self.nodes = {name: [] for name in self.types}
        self.facts, self.created, self.readers, self.reader, self.edges, self.batches = {}, [], [], None, [], []
        self._add("Person", "PERS-anna", [fact("email", "anna@firma.ch"), fact("key", "PERS-anna")])
        for key, owner, status, name in projects:
            self._add("Project", name, [fact("key", key), fact("created_by", owner), fact("status", status)])
        if process:
            facts = [fact("key", "PROC-morgenbrief"), fact("runnable", runnable), fact("auftrag", auftrag)]
            if trigger is not None:
                facts.append(fact("trigger", json.dumps(trigger)))
            self._add("Process", "Morgenbrief", facts)
            for order, slug, name, performer in ((2, "pruefen", "Fälliges prüfen", "agent"),
                                                 (1, "lesen", "Brain lesen", "agent"),
                                                 (3, "schreiben", "Brief schreiben", "agent_confirmed"),
                                                 (4, "gelesen", "Brief lesen", "person")):
                self._add("ProcessStep", f"Morgenbrief: {name}",
                          [fact("key", f"STEP-morgenbrief-{slug}"), fact("order", str(order)),
                           fact("performer", performer)])
            self._add("ProcessStep", "Mahnen: Liste lesen", [fact("key", "STEP-mahnen-lesen"), fact("order", "1"),
                                                             fact("performer", "agent")])

    def _add(self, type_name, name, facts):
        nid = f"n{len(self.facts)}"
        self.nodes[type_name].append({"id": nid, "name": name})
        self.facts[nid] = facts
        if type_name == "ProcessStep" and name.startswith("Morgenbrief: "):
            self.edges.append({"node_lo": self.nodes["Process"][0]["id"], "node_hi": nid, "relation": "has_step"})
        return nid

    def graph_edges(self, node_id=None, relation=None):
        return [e for e in self.edges if node_id in (e["node_lo"], e["node_hi"]) and e["relation"] == relation]

    def graph_node_types(self):
        return [{"id": i, "name": n} for n, i in self.types.items()]

    def graph_nodes(self, node_type_id=None, q=None):
        self.readers.append(self.reader)
        return list(self.nodes[{i: n for n, i in self.types.items()}[node_type_id]])

    def graph_facts_batch(self, ids):
        self.batches.append(list(ids))
        return 200, {"data": {"facts_by_node": {i: self.facts.get(i) for i in ids}}}

    def graph_schema(self, type_id):
        if type_id != "t-project":
            return []
        return [{"id": f"a-{n}", "name": n} for n in ("key", "status", "created_by", "created_on")]

    def graph_create_node(self, name, node_type_id=None):
        nid = self._add("Project", name, [])
        self.created.append(name)
        return {"node": {"id": nid}}

    def graph_add_fact(self, node_id, attribute_id=None, value=None):
        self.facts[node_id].append(fact(attribute_id[2:], value))
        return {"ok": True}

    def graph_delete_node(self, node_id):
        self.nodes["Project"] = [n for n in self.nodes["Project"] if n["id"] != node_id]

    @contextmanager
    def asserting_for(self, user):
        before, self.reader = self.reader, str(user.id)
        try:
            yield
        finally:
            self.reader = before


class Agents:
    def __init__(self, threads=(), post=(201, {"id": "thread-1"}), get=200):
        self.threads, self.post, self.get, self.calls, self.refuse_first = list(threads), post, get, [], 0

    def call(self, method, path, *, token, body=None, params=None, etag=None, template=""):
        self.calls.append((method, path, body, params))
        if method == "GET":
            return self.get, {"threads": self.threads}, None
        if self.refuse_first:
            self.refuse_first -= 1
            return 403, {"reason": "not_your_project"}, None
        return self.post[0], self.post[1], None

    @property
    def posted(self):
        return [body for method, _, body, _ in self.calls if method == "POST"]


def start(brain, agents, *, user=ANNA, day=MONDAY, again=False, starts=None, grants=None):
    from web_interface.chat_routes import create_project
    return morning.start_for(user, day=day, api_client=brain, agents=agents, tokens=tokens(),
                             directory=PersonDirectory(lambda: brain),
                             starts=starts if starts is not None else FakeStarts(),
                             grant=lambda u, person, thread: (grants if grants is not None else []).append(
                                 (str(u.id), person, thread)),
                             create_project=create_project, again=again, pause=lambda seconds: None)


# ── the schedule the Brain holds ─────────────────────────────────────────────

class TestSchedule:
    def test_read_from_the_trigger_fact(self):
        s = morning.schedule_from(json.dumps(TRIGGER))
        assert (sorted(s.days), s.hour, s.minute, s.zone) == ([0, 1, 2, 3, 4], 7, 0, "Europe/Zurich")

    def test_anything_not_understood_is_no_schedule(self):
        for bad in (None, "", "kein json", {"art": "ereignis"}, {**TRIGGER, "tage": []}, {**TRIGGER, "tage": ["Mon"]},
                    {**TRIGGER, "zeit": "25:00"}, {**TRIGGER, "zeit": "sieben"}, {**TRIGGER, "zeitzone": "Mars/Nord"}):
            assert morning.schedule_from(bad) is None

    def test_due_from_its_time_on_its_days_in_its_zone(self):
        s = morning.schedule_from(TRIGGER)
        assert s.due_on(at(5, 59)) is None                    # 06:59 in Zurich
        assert s.due_on(at(6, 0)) == MONDAY                   # 07:00
        assert s.due_on(at(16)) == MONDAY
        assert s.due_on(at(10, day=20)) is None               # Sunday
        assert s.due_on(at(23, 30, day=20)) is None           # Monday 00:30 in Zurich: before its time


# ── the definition ───────────────────────────────────────────────────────────

class TestDefinition:
    def test_name_instruction_schedule_and_the_assistants_steps_in_order(self):
        d = morning.read_definition(Brain())
        assert d.name == "Morgenbrief" and d.auftrag == "Lies die Fristen der Person."
        assert d.schedule.hour == 7
        assert d.steps == ("Brain lesen", "Fälliges prüfen", "Brief schreiben")       # not the person's step

    def test_only_the_briefs_own_steps_are_read(self):       # the Core admits a facts read per node id
        brain = Brain()
        morning.read_definition(brain)
        other = next(n["id"] for n in brain.nodes["ProcessStep"] if n["name"].startswith("Mahnen"))
        assert all(other not in batch for batch in brain.batches)

    def test_no_process_not_runnable_or_no_instruction_is_none(self):
        assert morning.read_definition(Brain(process=False)) is None
        assert morning.read_definition(Brain(runnable="no")) is None
        assert morning.read_definition(Brain(auftrag=" ")) is None

    def test_without_a_trigger_it_can_still_be_asked_for(self):
        assert morning.read_definition(Brain(trigger=None)).schedule is None

    def test_the_goal_opens_with_the_title_the_today_screen_looks_for(self):
        goal = morning.goal_text(morning.read_definition(Brain()), person_name="Anna Muster",
                                 person_key="PERS-anna", day=MONDAY)
        assert goal.split("\n")[0] == "Morgenbrief 21.12.2026"
        assert "Anna Muster (PERS-anna)" in goal and "Montag, 21. Dezember 2026 (2026-12-21)" in goal
        assert goal.endswith("Lies die Fristen der Person.")
        long = morning.Definition("M", "x" * 9000, None, ())
        assert len(morning.goal_text(long, person_name="", person_key="PERS-a", day=MONDAY)) == morning.MAX_GOAL


# ── one person's start ───────────────────────────────────────────────────────

class TestStart:
    def test_starts_a_task_thread_as_the_person_and_signs_its_grant(self):
        brain, agents, starts, grants = Brain(), Agents(), FakeStarts(), []
        out = start(brain, agents, starts=starts, grants=grants)
        assert out == {"outcome": "started", "thread": "thread-1"}
        body = agents.posted[0]
        assert body["kind"] == "task" and body["goal"].startswith("Morgenbrief 21.12.2026\n")
        assert body["checklist"] == ["Brain lesen", "Fälliges prüfen", "Brief schreiben"]
        assert brain.created == ["Morgenbrief"] and body["project"].startswith("PROJ-")
        assert starts.rows == {"thread-1": ("acc-1", "PERS-anna")} and grants == [("acc-1", "PERS-anna", "thread-1")]
        assert set(brain.readers) == {"acc-1"}                # every Brain read was made as the person

    def test_the_persons_project_is_used_again(self):
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        start(brain, agents := Agents())
        assert brain.created == [] and agents.posted[0]["project"] == "PROJ-mb"

    def test_a_brief_of_today_is_not_written_twice(self):
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        agents = Agents(threads=[{"id": "t-old", "title": "Morgenbrief 20.12.2026"},
                                 {"id": "t-today", "title": "Morgenbrief 21.12.2026"}])
        assert start(brain, agents) == {"outcome": "exists", "thread": "t-today"}
        assert agents.posted == []
        assert start(brain, agents, again=True)["outcome"] == "started" and len(agents.posted) == 1

    def test_a_brief_whose_title_is_not_cut_yet_is_found_by_its_goal(self):     # 20 Dec 2026: a second brief was written
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        agents = Agents(threads=[{"id": "t-today", "title": None, "goal": "Morgenbrief 21.12.2026\n\nPerson: …"}])
        assert start(brain, agents) == {"outcome": "exists", "thread": "t-today"} and agents.posted == []

    def test_of_several_briefs_of_the_day_the_newest_counts(self):               # 21 Dec 2026: a brief written again
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        agents = Agents(threads=[{"id": "t-first", "title": "Morgenbrief 21.12.2026", "created_at": "2026-12-21T06:00:36Z"},
                                 {"id": "t-again", "title": "Morgenbrief 21.12.2026", "created_at": "2026-12-21T07:50:00Z"}])
        assert start(brain, agents) == {"outcome": "exists", "thread": "t-again"}

    def test_a_project_the_service_cannot_read_yet_is_asked_again(self):         # 20 Dec 2026: 403 right after writing it
        agents = Agents()
        agents.refuse_first = 2
        assert start(Brain(), agents)["outcome"] == "started" and len(agents.posted) == 3
        agents.refuse_first = 3
        assert start(Brain(), agents, again=True)["outcome"] == "refused"

    def test_no_person_and_no_process_start_nothing(self):
        stranger = SimpleNamespace(id="acc-9", email="fremd@firma.ch", is_active=True)
        agents = Agents()
        assert start(Brain(), agents, user=stranger) == {"outcome": "no_person"}
        assert start(Brain(process=False), agents) == {"outcome": "no_process"}
        assert agents.calls == []

    def test_an_unreadable_thread_list_starts_nothing(self):          # better no brief than two
        agents = Agents(get=503)
        assert start(Brain(), agents) == {"outcome": "failed"} and agents.posted == []

    def test_a_refused_start_is_said(self):
        out = start(Brain(), Agents(post=(403, {"reason": "not_your_project"})))
        assert out == {"outcome": "refused", "reason": "not_your_project"}

    def test_a_grant_that_fails_leaves_the_thread_started(self):      # the grant job signs it at its next round
        def broken(*_):
            raise RuntimeError("down")
        from web_interface.chat_routes import create_project
        brain = Brain()
        out = morning.start_for(ANNA, day=MONDAY, api_client=brain, agents=Agents(), tokens=tokens(),
                                directory=PersonDirectory(lambda: brain), starts=FakeStarts(), grant=broken,
                                create_project=create_project)
        assert out["outcome"] == "started"


# ── the round ────────────────────────────────────────────────────────────────

class TestRound:
    def run(self, now, done, *, users=None, outcome="started", schedule=morning.schedule_from(TRIGGER), force=False):
        calls = []

        def start_(user, *, day):
            calls.append((str(user.id), day))
            if isinstance(outcome, Exception):
                raise outcome
            return {"outcome": outcome}
        counts = morning.run_round(users=lambda: users or [ANNA], now=now, done=done, start=start_,
                                   schedule_for=lambda user: schedule, force=force)
        return counts, calls

    def test_nothing_before_the_time_then_once_a_day(self):
        done = {}
        assert self.run(at(5, 30), done)[1] == []
        assert self.run(at(6, 0), done)[1] == [("acc-1", MONDAY)]
        assert self.run(at(6, 1), done)[1] == [] and self.run(at(15), done)[1] == []
        assert self.run(at(6, 0, day=22), done)[1] == [("acc-1", date(2026, 12, 22))]

    def test_a_refusal_or_failure_is_tried_again_the_next_minute(self):
        done = {}
        for bad in ("refused", "failed", RuntimeError("x")):
            counts, calls = self.run(at(6, 0), done, outcome=bad)
            assert len(calls) == 1 and done == {}
        assert counts["failed"] == 1

    def test_inactive_accounts_and_people_without_the_process_get_none(self):
        off = SimpleNamespace(id="acc-2", email="x@firma.ch", is_active=False)
        assert self.run(at(8), {}, users=[off])[1] == []
        counts, calls = self.run(at(8), {}, schedule=None)
        assert calls == [] and counts["no_process"] == 1

    def test_force_starts_today_whatever_the_time(self):
        done = {"acc-1": MONDAY}
        assert self.run(at(3), done, force=True)[1] == [("acc-1", MONDAY)]
        assert self.run(at(10, day=20), {}, force=True)[1] == [("acc-1", date(2026, 12, 20))]   # a Sunday


# ── the routes ───────────────────────────────────────────────────────────────

ON = {"PLATFORM_CHAT_ENABLED": "true", "PLATFORM_MORNING_BRIEF_ENABLED": "true"}


class Api(FakeApi):
    @contextmanager
    def asserting_for(self, user):
        from flask import current_app
        current_app.name                 # as the real client: signing for a person needs the application context
        with self.brain.asserting_for(user):
            yield


def app_with(brain, answers=None, user=ANNA, env=ON, monkeypatch=None):
    api = Api(answers or {}, brain)
    if monkeypatch is not None:
        monkeypatch.setattr(morning.MorningJob, "start", lambda self: None)
    return make_app(api, user, env=env), api


class TestRoutes:
    def test_off_registers_nothing(self, monkeypatch):
        app, _ = app_with(Brain(), env={"PLATFORM_CHAT_ENABLED": "true"}, monkeypatch=monkeypatch)
        assert app.test_client().get("/chat/api/morgenbrief").status_code == 404

    def test_shows_when_the_brief_starts_as_the_brain_says(self, monkeypatch):
        app, _ = app_with(Brain(), monkeypatch=monkeypatch)
        got = app.test_client().get("/chat/api/morgenbrief").get_json()
        assert got == {"process": "PROC-morgenbrief", "name": "Morgenbrief",
                       "schedule": {"tage": ["Mo", "Di", "Mi", "Do", "Fr"], "zeit": "07:00",
                                    "zeitzone": "Europe/Zurich"}}

    def test_no_process_is_said(self, monkeypatch):
        app, _ = app_with(Brain(process=False), monkeypatch=monkeypatch)
        client = app.test_client()
        assert client.get("/chat/api/morgenbrief").get_json()["process"] is None
        resp = client.post("/chat/api/morgenbrief", json={})
        assert resp.status_code == 409 and "Morgenbrief" in resp.get_json()["text"]

    def test_the_person_starts_their_own_brief(self, monkeypatch):
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        answers = {("GET", "/threads"): (200, {"threads": []}), ("POST", "/threads"): (201, {"id": "thread-7"})}
        app, api = app_with(brain, answers, monkeypatch=monkeypatch)
        monkeypatch.setattr(morning, "utc_now", lambda: at(9))
        resp = app.test_client().post("/chat/api/morgenbrief", json={})
        assert resp.status_code == 201 and resp.get_json()["thread"] == "thread-7"
        sent = [kw["json"] for method, _, kw in api.sent if method == "POST" and kw["url"].endswith("/threads")]
        assert sent[0]["goal"].startswith("Morgenbrief 21.12.2026\n") and sent[0]["project"] == "PROJ-mb"

    def test_only_administrators_start_everyones(self, monkeypatch):
        app, _ = app_with(Brain(), monkeypatch=monkeypatch)
        assert app.test_client().post("/chat/api/morgenbrief/alle", json={}).status_code == 404

    def test_the_jobs_round_runs_without_a_request(self, monkeypatch):     # 20 Dec 2026: every round failed outside one
        from identity import users
        brain = Brain(projects=[("PROJ-mb", "PERS-anna", "active", "Morgenbrief")])
        api = Api({("GET", "/threads"): (200, {"threads": []}), ("POST", "/threads"): (201, {"id": "thread-7"})}, brain)
        monkeypatch.setattr(morning.MorningJob, "start", lambda self: None)
        monkeypatch.setattr(users.UserRepository, "list_all", lambda self: [ANNA, SimpleNamespace(
            id="acc-2", email="nie@firma.ch", is_active=True)])
        monkeypatch.setattr(morning, "signed_in", lambda conn: frozenset({"acc-1"}))
        monkeypatch.setattr(morning, "utc_now", lambda: at(9))
        captured = {}
        import web_interface.morning_routes as routes
        real = routes.install_morning
        monkeypatch.setattr(routes, "install_morning",
                            lambda app, view, environ=None: captured.setdefault("state", real(app, view, environ=environ)))
        make_app(api, ANNA, env=ON)
        counts = captured["state"]["round"]()
        assert counts["started"] == 1 and counts["failed"] == 0 and counts["no_person"] == 0   # acc-2 never signed in


def test_only_accounts_with_a_session_have_signed_in():
    conn = SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchall=lambda: [("u1",), ("u2",)]))
    assert morning.signed_in(conn) == frozenset({"u1", "u2"})
