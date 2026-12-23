"""SS-1243 (E12): the Platform's side of the thread view.

identity/agents_caller.py (the three token types, their caps), agents_view/people.py (Person by e-mail, unique
match; the person's projects), agents_view/grants.py (one renewal round), web_interface/agents_view_routes.py
(switch, relay, refusals in German, the «Gelesen» panel named as the person, no storage). The Agents service and the
Core are fakes: nothing leaves the process.
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from flask import Flask

from identity.agents_caller import (AUDIENCE, CALLER_TYPE, GRANT_AUDIENCE, GRANT_TYPE, SERVICE_TYPE, THREAD_AGENT,
                                    AgentsTokens)
from identity.assertion import AssertionSigner

TENANT = "af639810-afc7-403f-8139-f6026d085c99"
THREAD = "6f1c0a52-58d4-4c8e-9f0e-2f8c9b1e2a33"
KEY = ed25519.Ed25519PrivateKey.generate()
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
SRC = Path(__file__).resolve().parents[1] / "src"


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def decode(token):
    h, p, s = token.split(".")
    KEY.public_key().verify(_unb64(s), f"{h}.{p}".encode())
    return json.loads(_unb64(h)), json.loads(_unb64(p))


def tokens(clock=time.time):
    return AgentsTokens(AssertionSigner(PEM, key_id="k1"), tenant=TENANT.replace("-", ""), clock=clock)


# ── tokens ──────────────────────────────────────────────────────────────────

class TestTokens:
    def test_caller_token(self):
        h, p = decode(tokens(lambda: 1000).caller(subject="acc-1", person="PERS-anna"))
        assert h == {"alg": "EdDSA", "typ": CALLER_TYPE, "kid": "k1"}
        assert p["aud"] == AUDIENCE and p["tid"] == TENANT and p["prs"] == "PERS-anna" and p["sub"] == "acc-1"
        assert p["exp"] - p["iat"] == 120 and len(p["jti"]) >= 16
        assert "grp" not in p and "email" not in json.dumps(p)

    def test_each_caller_token_has_its_own_jti(self):
        t = tokens()
        assert decode(t.caller(subject="a", person="PERS-a"))[1]["jti"] != decode(t.caller(subject="a", person="PERS-a"))[1]["jti"]

    def test_caps_and_shapes_are_refused(self):
        t = tokens()
        with pytest.raises(ValueError):
            t.caller(subject="a", person="PERS-a", lifetime_seconds=301)
        with pytest.raises(ValueError):
            t.caller(subject="a", person="anna@example.ch")
        with pytest.raises(ValueError):
            t.grant(subject="a", person="PERS-a", thread_id=THREAD, groups=[], lifetime_seconds=901)
        with pytest.raises(ValueError):
            t.grant(subject="a", person="PERS-a", thread_id="not-a-thread", groups=[])

    def test_service_token(self):
        h, p = decode(tokens().service())
        assert h["typ"] == SERVICE_TYPE and p["scope"] == "grants" and p["aud"] == AUDIENCE and "prs" not in p

    def test_grant(self):
        h, p = decode(tokens(lambda: 50).grant(subject="acc-1", person="PERS-anna", thread_id=THREAD,
                                               groups=["g2", "g1", "g1", ""], roles=["leser"]))
        assert h["typ"] == GRANT_TYPE and p["aud"] == GRANT_AUDIENCE and p["thr"] == THREAD
        assert p["act"] == {"agent": THREAD_AGENT} and p["grp"] == ["g1", "g2"] and p["rol"] == ["leser"]
        assert p["exp"] - p["iat"] == 900


# ── people and projects ───────────────────────────────────────────────────────

def fact(label, value):
    return {"label": label, "value": value}


class FakeBrain:
    def __init__(self, persons, projects=()):
        self.reads = 0
        self.nodes = {"Person": [], "Project": []}
        self.facts = {}
        for i, (email, key) in enumerate(persons):
            nid = f"p{i}"
            self.nodes["Person"].append({"id": nid, "name": key})
            self.facts[nid] = [fact("email", email), fact("key", key)]
        for i, (key, owner, status) in enumerate(projects):
            nid = f"j{i}"
            self.nodes["Project"].append({"id": nid, "name": f"Projekt {key}"})
            self.facts[nid] = [fact("key", key), fact("created_by", owner), fact("status", status)]

    def graph_node_types(self):
        return [{"id": "t-person", "name": "Person"}, {"id": "t-project", "name": "Project"}]

    def graph_nodes(self, node_type_id=None, q=None):
        self.reads += 1
        return list(self.nodes["Person" if node_type_id == "t-person" else "Project"])

    def graph_facts_batch(self, ids):
        return 200, {"data": {"facts_by_node": {i: self.facts.get(i) for i in ids}}}


class TestPeople:
    def test_unique_match_by_trimmed_lowercased_email(self):
        from agents_view.people import PersonDirectory

        d = PersonDirectory(lambda: FakeBrain([("anna@firma.ch", "PERS-anna")]))
        assert d.person_for("  Anna@Firma.CH ") == "PERS-anna"
        assert d.person_for("bob@firma.ch") is None

    def test_two_persons_with_one_address_is_nobody(self):
        from agents_view.people import PersonDirectory

        d = PersonDirectory(lambda: FakeBrain([("a@f.ch", "PERS-a"), ("a@f.ch", "PERS-b")]))
        assert d.person_for("a@f.ch") is None

    def test_cached_for_five_minutes(self):
        from agents_view.people import PersonDirectory

        brain, now = FakeBrain([("a@f.ch", "PERS-a")]), [0.0]
        d = PersonDirectory(lambda: brain, clock=lambda: now[0])
        d.person_for("a@f.ch"); d.person_for("a@f.ch")
        assert brain.reads == 1
        now[0] = 301
        d.person_for("a@f.ch")
        assert brain.reads == 2

    def test_one_key_on_two_persons_is_nobody_and_rejected_facts_do_not_count(self):  # review fix
        from agents_view.people import PersonDirectory

        assert PersonDirectory(lambda: FakeBrain([("a@f.ch", "PERS-a"), ("b@f.ch", "PERS-a")])).person_for("a@f.ch") is None
        brain = FakeBrain([("a@f.ch", "PERS-a")])
        brain.facts["p0"][0]["curation_status"] = "rejected"
        assert PersonDirectory(lambda: brain).person_for("a@f.ch") is None

    def test_cached_per_reader(self):  # review fix: one person's view never answers another's lookup
        from agents_view.people import PersonDirectory

        brain = FakeBrain([("a@f.ch", "PERS-a")])
        d = PersonDirectory(lambda: brain)
        d.person_for("a@f.ch", reader="acc-1"); d.person_for("a@f.ch", reader="acc-1")
        d.person_for("a@f.ch", reader="acc-2")
        assert brain.reads == 2

    def test_a_brain_that_is_down_is_not_asked_again_for_30_seconds(self):  # review fix
        from agents_view.people import PersonDirectory

        brain, now = FakeBrain([("a@f.ch", "PERS-a")]), [0.0]
        d = PersonDirectory(lambda: brain, clock=lambda: now[0])
        assert d.person_for("a@f.ch") == "PERS-a"
        down = {"on": True}
        real = brain.graph_nodes

        def nodes(**kw):
            if down["on"]:
                brain.reads += 1
                raise ConnectionError("down")
            return real(**kw)
        brain.graph_nodes = nodes
        now[0] = 301
        assert d.person_for("a@f.ch") == "PERS-a"          # stale map while the Brain is down
        reads = brain.reads
        now[0] = 320
        assert d.person_for("a@f.ch") == "PERS-a" and brain.reads == reads   # not asked again within 30 s
        fresh = PersonDirectory(lambda: brain, clock=lambda: now[0])
        with pytest.raises(ConnectionError):
            fresh.person_for("a@f.ch")
        with pytest.raises(LookupError):
            fresh.person_for("a@f.ch")                     # backing off, no second read

    def test_projects_are_the_persons_own(self):
        from agents_view.people import projects_of

        brain = FakeBrain([], [("PROJ-a", "PERS-anna", "active"), ("PROJ-b", "Claude on behalf of PERS-anna", "archived"),
                               ("PROJ-c", "PERS-bob", "active"), ("PROJ-d", "x PERS-anna", "active")])
        got = projects_of(brain, "PERS-anna")
        assert [p["key"] for p in got] == ["PROJ-a", "PROJ-b"]


# ── the grant job ─────────────────────────────────────────────────────────────

class FakeAgents:
    """``kinds``: thread id -> its kind in the row read back before signing (absent: a row without a kind)."""

    def __init__(self, due, kinds=None):
        self.due, self.calls, self.kinds = due, [], kinds or {}

    def call(self, method, path, *, token, body=None, params=None, etag=None, template=""):
        self.calls.append((method, path, token, body))
        if method == "GET" and template == "/threads/{id}":
            tid = path.rsplit("/", 1)[1]
            return 200, {"id": tid, **({"kind": self.kinds[tid]} if tid in self.kinds else {})}, None
        if method == "GET":
            return 200, {"threads": self.due}, None
        return 200, {"stored": True}, None


class FakeUsers:
    def __init__(self, users, groups):
        self.users, self.groups = users, groups

    def get(self, ident):
        return self.users.get(ident)

    def access_groups_of(self, ident):
        return self.groups.get(ident, ())


class TestGrantJob:
    def test_signs_for_the_starting_account_and_skips_the_rest(self):
        from agents_view.grants import renew_once

        t2, t3, t4 = (str(uuid.uuid4()) for _ in range(3))
        agents = FakeAgents([{"id": THREAD, "person": "PERS-anna", "account": "acc-1"},
                             {"id": t2, "person": "PERS-bob", "account": "acc-2"},       # disabled
                             {"id": t3, "person": "PERS-cleo", "account": None},         # started before S13
                             {"id": t4, "person": "PERS-dan", "account": "acc-4"}])      # 33 groups
        users = FakeUsers({"acc-1": SimpleNamespace(id="acc-1", is_active=True, roles=frozenset({"leser"})),
                           "acc-2": SimpleNamespace(id="acc-2", is_active=False, roles=frozenset()),
                           "acc-4": SimpleNamespace(id="acc-4", is_active=True, roles=frozenset())},
                          {"acc-1": ("g1",), "acc-4": tuple(f"g{i}" for i in range(33))})
        pairs = {THREAD: ("acc-1", "PERS-anna"), t2: ("acc-2", "PERS-bob"), t4: ("acc-4", "PERS-dan")}
        counts = renew_once(agents=agents, tokens=tokens(), users=lambda: users, started=pairs.get)
        assert counts == {"due": 4, "sent": 1, "skipped": 3, "failed": 0}
        (put,) = [c for c in agents.calls if c[0] == "PUT"]
        assert put[1] == f"/threads/{THREAD}/grant"
        assert decode(put[2])[0]["typ"] == SERVICE_TYPE
        _, grant = decode(put[3]["grant"])
        assert grant["thr"] == THREAD and grant["prs"] == "PERS-anna" and grant["grp"] == ["g1"] and grant["sub"] == "acc-1"

    def test_signs_only_what_the_platform_started_for_that_account_and_person(self):  # review fix P0-2
        from agents_view.grants import renew_once

        t2, t3 = str(uuid.uuid4()), str(uuid.uuid4())
        agents = FakeAgents([{"id": THREAD, "person": "PERS-boss", "account": "acc-1"},   # another person
                             {"id": t2, "person": "PERS-anna", "account": "acc-9"},       # another account
                             {"id": t3, "person": "PERS-anna", "account": "acc-1"}])      # never started here
        users = FakeUsers({"acc-1": SimpleNamespace(id="acc-1", is_active=True, roles=frozenset()),
                           "acc-9": SimpleNamespace(id="acc-9", is_active=True, roles=frozenset())}, {})
        pairs = {THREAD: ("acc-1", "PERS-anna"), t2: ("acc-1", "PERS-anna")}
        counts = renew_once(agents=agents, tokens=tokens(), users=lambda: users, started=pairs.get)
        assert counts == {"due": 3, "sent": 0, "skipped": 3, "failed": 0}
        assert [c for c in agents.calls if c[0] == "PUT"] == []

    def test_renew_interval_is_bounded(self):
        from agents_view.grants import renew_seconds

        assert renew_seconds({}) == 300 and renew_seconds({"AGENTS_GRANT_RENEW_SECONDS": "5000"}) == 600
        assert renew_seconds({"AGENTS_GRANT_RENEW_SECONDS": "x"}) == 300


class RowAgents(FakeAgents):
    """Answers the thread row read before signing with ``rows[thread id]``: (status, payload)."""

    def __init__(self, due, rows):
        super().__init__(due)
        self.rows = rows

    def call(self, method, path, *, token, body=None, params=None, etag=None, template=""):
        if method == "GET" and template == "/threads/{id}":
            self.calls.append((method, path, token, body))
            status, payload = self.rows.get(path.rsplit("/", 1)[1], (404, {"reason": "not_found"}))
            return status, payload, None
        return super().call(method, path, token=token, body=body, params=params, etag=etag, template=template)


ACTIVE = SimpleNamespace(id="acc-1", is_active=True, roles=frozenset())


class TestGrantNamesTheThreadsAgent:  # AIC-E11, SS-1242: a chat's grant was refused for naming the task agent
    def test_agent_of_kind(self):
        from identity.agents_caller import ORCHESTRATOR_AGENT, agent_of

        assert ORCHESTRATOR_AGENT == "AGENT-knovas-orchestrator"
        assert agent_of("orch") == ORCHESTRATOR_AGENT
        assert agent_of("task") == agent_of(None) == agent_of("chat") == THREAD_AGENT

    def test_grant_refuses_an_unknown_agent(self):
        from identity.agents_caller import ORCHESTRATOR_AGENT

        t = tokens()
        for agent in ("AGENT-other", "", None):
            with pytest.raises(ValueError):
                t.grant(subject="a", person="PERS-a", thread_id=THREAD, groups=[], agent=agent)
        assert decode(t.grant(subject="a", person="PERS-a", thread_id=THREAD, groups=[],
                              agent=ORCHESTRATOR_AGENT))[1]["act"] == {"agent": ORCHESTRATOR_AGENT}

    def test_each_grant_names_the_agent_of_the_threads_kind(self):
        from agents_view.grants import renew_once
        from identity.agents_caller import ORCHESTRATOR_AGENT

        orch, task, bare = THREAD, str(uuid.uuid4()), str(uuid.uuid4())
        due = [{"id": t, "person": "PERS-anna", "account": "acc-1", "kind": "orch"} for t in (orch, task, bare)]
        agents = FakeAgents(due, kinds={orch: "orch", task: "task"})    # the due list's "orch" is never read
        users = FakeUsers({"acc-1": ACTIVE}, {})
        counts = renew_once(agents=agents, tokens=tokens(), users=lambda: users,
                            started=lambda t: ("acc-1", "PERS-anna"))
        assert counts == {"due": 3, "sent": 3, "skipped": 0, "failed": 0}
        got = {decode(c[3]["grant"])[1]["thr"]: decode(c[3]["grant"])[1]["act"]["agent"]
               for c in agents.calls if c[0] == "PUT"}
        assert got == {orch: ORCHESTRATOR_AGENT, task: THREAD_AGENT, bare: THREAD_AGENT}

    @pytest.mark.parametrize("answer", [(404, {"reason": "not_found"}), (500, {"id": THREAD, "kind": "orch"}),
                                        (200, {"id": str(uuid.uuid4()), "kind": "orch"}), (200, ["x"]),
                                        (200, {"kind": "orch"})])
    def test_an_unreadable_row_fails_and_puts_nothing(self, answer):
        from agents_view.grants import sign_and_put

        agents = RowAgents([], {THREAD: answer})
        got = sign_and_put(agents=agents, tokens=tokens(), repo=FakeUsers({}, {}), user=ACTIVE, person="PERS-anna",
                           thread_id=THREAD)
        assert got == "failed" and [c for c in agents.calls if c[0] == "PUT"] == []

    def test_the_row_is_read_as_that_account_and_person(self):
        from agents_view.grants import sign_and_put

        agents = RowAgents([], {THREAD: (200, {"id": THREAD, "kind": "orch"})})
        assert sign_and_put(agents=agents, tokens=tokens(), repo=FakeUsers({}, {}), user=ACTIVE, person="PERS-anna",
                            thread_id=THREAD) == "sent"
        (get,) = [c for c in agents.calls if c[0] == "GET"]
        assert get[1] == f"/threads/{THREAD}"
        h, p = decode(get[2])
        assert h["typ"] == CALLER_TYPE and p["sub"] == "acc-1" and p["prs"] == "PERS-anna" and "scope" not in p

    def test_inactive_and_too_many_groups_skip_before_any_read(self):
        from agents_view.grants import sign_and_put

        agents = RowAgents([], {THREAD: (200, {"id": THREAD, "kind": "orch"})})
        many = FakeUsers({}, {"acc-1": tuple(f"g{i}" for i in range(33))})
        assert sign_and_put(agents=agents, tokens=tokens(), repo=many, user=ACTIVE, person="PERS-anna",
                            thread_id=THREAD) == "skipped"
        assert sign_and_put(agents=agents, tokens=tokens(), repo=FakeUsers({}, {}), person="PERS-anna",
                            user=SimpleNamespace(id="acc-1", is_active=False, roles=frozenset()),
                            thread_id=THREAD) == "skipped"
        assert agents.calls == []

    def test_renewal_counts_an_unreadable_row_as_failed_and_goes_on(self):
        from agents_view.grants import renew_once

        gone, task = THREAD, str(uuid.uuid4())
        agents = RowAgents([{"id": gone, "person": "PERS-anna", "account": "acc-1"},
                            {"id": task, "person": "PERS-anna", "account": "acc-1"}],
                           {task: (200, {"id": task, "kind": "task"})})
        users = FakeUsers({"acc-1": ACTIVE}, {})
        counts = renew_once(agents=agents, tokens=tokens(), users=lambda: users,
                            started=lambda t: ("acc-1", "PERS-anna"))
        assert counts == {"due": 2, "sent": 1, "skipped": 0, "failed": 1}
        (put,) = [c for c in agents.calls if c[0] == "PUT"]
        assert put[1] == f"/threads/{task}/grant"


# ── the routes ────────────────────────────────────────────────────────────────

class FakeGate:
    def __init__(self, user):
        self.user = user

    def current_user(self):
        return self.user


class FakeApi:
    base_url = "https://api.knovas.test:8443"

    def __init__(self, answers, brain, names=None):
        self.answers, self.sent, self.brain, self.names = answers, [], brain, names or {}

    def _send(self, method, endpoint, **kw):
        self.sent.append((method, endpoint, kw))
        status, payload = self.answers.get((method, kw["url"].split("/agents/v1", 1)[1]), (404, {"reason": "not_found"}))
        return SimpleNamespace(status_code=status, json=lambda: payload, headers={"ETag": '"e1"'} if status == 200 else {})

    def graph_node_name(self, node_id, timeout):
        name = self.names.get(node_id)
        if isinstance(name, Exception):
            raise name
        return name

    def __getattr__(self, name):
        return getattr(self.brain, name)


class FakeStarts:
    def __init__(self):
        self.rows = {}

    def record(self, thread_id, account_id, person_key):
        self.rows[thread_id] = (account_id, person_key)

    def pair(self, thread_id):
        return self.rows.get(thread_id)

    def forget_old(self):
        return 0


def make_app(api, user, env=None, starts=None, connect=None):
    from web_interface.agents_view_routes import install_agents_view

    app = Flask(__name__, template_folder=str(SRC / "web_interface" / "templates"),
                static_folder=str(SRC / "web_interface" / "static"))
    app.add_url_rule("/", "index", lambda: "")
    app.add_url_rule("/einstellungen", "settings_page", lambda: "")
    app.config["TESTING"] = True
    state = install_agents_view(app, gate=FakeGate(user), api_client=api, tokens=tokens(),
                                page_context=lambda: {"app_title": "Knovas", "brand": "Knovas", "company_name": "K",
                                                      "csrf_token": "c", "asset_version": "1", "agents_view_nav": True},
                                connect=connect or (lambda: SimpleNamespace(close=lambda: None, execute=lambda *_a:
                                                                            SimpleNamespace(fetchone=lambda: (True,)))),
                                environ={"AGENTS_VIEW_ENABLED": "true", **(env or {})},
                                starts=starts if starts is not None else FakeStarts())
    if state:
        state["grant_job"].stop()
    return app


ANNA = SimpleNamespace(id="acc-1", email="anna@firma.ch", is_active=True, roles=frozenset())
BRAIN = FakeBrain([("anna@firma.ch", "PERS-anna")], [("PROJ-a", "PERS-anna", "active")])


class TestRoutes:
    def test_off_registers_nothing(self):
        from web_interface.agents_view_routes import install_agents_view

        app = Flask(__name__)
        assert install_agents_view(app, gate=FakeGate(ANNA), api_client=None, tokens=tokens(), page_context=dict,
                                   connect=lambda: None, environ={}) is None
        assert app.test_client().get("/ki-threads").status_code == 404

    def test_nobody_signed_in_is_404(self):
        app = make_app(FakeApi({}, BRAIN), None)
        assert app.test_client().get("/ki-threads/api/threads").status_code == 404

    def test_list_relays_with_a_caller_token_for_the_person(self):
        api = FakeApi({("GET", "/threads"): (200, {"threads": [], "waiting": 0})}, BRAIN)
        r = make_app(api, ANNA).test_client().get("/ki-threads/api/threads", headers={"If-None-Match": '"e0"'})
        assert r.status_code == 200 and r.headers["ETag"] == '"e1"' and r.headers["Cache-Control"] == "no-store"
        _, endpoint, kw = api.sent[0]
        assert endpoint == "/agents/v1/threads" and kw["url"] == "https://api.knovas.test:8443/agents/v1/threads"
        assert kw["headers"]["If-None-Match"] == '"e0"' and "Authorization" not in kw["headers"]
        _, p = decode(kw["headers"]["X-Knovas-Caller"])
        assert p["prs"] == "PERS-anna" and p["sub"] == "acc-1"

    def test_refusals_are_said_in_german(self):
        api = FakeApi({("POST", "/threads"): (403, {"reason": "not_your_project"})}, BRAIN)
        r = make_app(api, ANNA).test_client().post("/ki-threads/api/threads", json={"project": "PROJ-x", "goal": "g",
                                                                                     "access_groups": ["x"]})
        assert r.status_code == 403 and r.get_json()["text"] == "Das Projekt gehört nicht Ihnen."
        assert "access_groups" not in api.sent[0][2]["json"]           # only the start's own fields are relayed

    def test_service_errors_are_one_plain_503(self):
        api = FakeApi({("GET", "/threads"): (500, {"trace": "secret"})}, BRAIN)
        r = make_app(api, ANNA).test_client().get("/ki-threads/api/threads")
        assert r.status_code == 503 and "secret" not in r.get_data(as_text=True)

    def test_a_thread_id_must_be_a_uuid(self):
        api = FakeApi({}, BRAIN)
        assert make_app(api, ANNA).test_client().get("/ki-threads/api/threads/..%2Fendpoints").status_code == 404
        assert api.sent == []

    def test_without_a_person_nothing_is_relayed(self):
        api = FakeApi({}, FakeBrain([]))
        r = make_app(api, ANNA).test_client().get("/ki-threads/api/threads")
        assert r.status_code == 409 and r.get_json()["reason"] == "no_person" and api.sent == []

    def test_reads_are_named_as_the_person_and_hidden_ones_only_counted(self):
        a, b = str(uuid.uuid4()), str(uuid.uuid4())
        api = FakeApi({("GET", f"/threads/{THREAD}/reads"): (200, {"nodes": [a, b], "distinct": 2, "calls": 3,
                                                                    "cut": False})}, BRAIN, names={a: "Vertrag 2024"})
        got = make_app(api, ANNA).test_client().get(f"/ki-threads/api/threads/{THREAD}/reads").get_json()
        assert got == {"named": [{"id": a, "name": "Vertrag 2024"}], "hidden": 1, "unnamed": 0, "distinct": 2, "calls": 3,
                       "cut": False}

    def test_a_name_not_read_in_time_is_unnamed_not_hidden(self):  # 20 Dec 2026: a slow Brain read as "not allowed"
        a, b, c = (str(uuid.uuid4()) for _ in range(3))
        api = FakeApi({("GET", f"/threads/{THREAD}/reads"): (200, {"nodes": [a, b, c], "distinct": 3, "calls": 3,
                                                                    "cut": False})}, BRAIN,
                      names={a: "Vertrag 2024", b: TimeoutError("read timed out")})
        got = make_app(api, ANNA).test_client().get(f"/ki-threads/api/threads/{THREAD}/reads").get_json()
        assert got["named"] == [{"id": a, "name": "Vertrag 2024"}]
        assert got["hidden"] == 1 and got["unnamed"] == 1

    def test_answer_relays_only_answer_fields(self):
        api = FakeApi({("POST", f"/threads/{THREAD}/answer"): (200, {"state": "queued"})}, BRAIN)
        body = {"question_id": str(uuid.uuid4()), "option": 1, "person_key": "PERS-other"}
        r = make_app(api, ANNA).test_client().post(f"/ki-threads/api/threads/{THREAD}/answer", json=body)
        assert r.status_code == 200 and set(api.sent[0][2]["json"]) == {"question_id", "option"}

    def test_a_start_is_recorded_and_its_grant_signed_at_once(self, monkeypatch):  # review fix P0-2, P1-7
        import web_interface.agents_view_routes as routes
        from agents_view import grants

        put = []
        monkeypatch.setattr(grants, "sign_and_put", lambda **kw: put.append(kw) or "sent")
        starts = FakeStarts()
        api = FakeApi({("POST", "/threads"): (201, {"id": THREAD, "state": "queued"}),
                       ("POST", f"/threads/{THREAD}/answer"): (200, {"state": "queued"})}, BRAIN)
        c = make_app(api, ANNA, starts=starts).test_client()
        assert c.post("/ki-threads/api/threads", json={"project": "PROJ-a", "goal": "g"}).status_code == 201
        assert starts.rows == {THREAD: ("acc-1", "PERS-anna")}
        assert [(p["person"], p["thread_id"]) for p in put] == [("PERS-anna", THREAD)]
        c.post(f"/ki-threads/api/threads/{THREAD}/answer", json={"question_id": str(uuid.uuid4()), "option": 0})
        assert len(put) == 2                                            # an answered thread goes on at once
        other = str(uuid.uuid4())
        api.answers[("POST", f"/threads/{other}/answer")] = (200, {"state": "queued"})
        c.post(f"/ki-threads/api/threads/{other}/answer", json={"question_id": str(uuid.uuid4()), "option": 0})
        assert len(put) == 2                                            # not started here: nothing signed
        assert routes is not None

    def test_the_reads_panel_names_at_most_twenty(self):  # review fix: bounded panel
        ids = [str(uuid.uuid4()) for _ in range(30)]
        api = FakeApi({("GET", f"/threads/{THREAD}/reads"): (200, {"nodes": ids, "distinct": 30, "calls": 30,
                                                                    "cut": False})}, BRAIN,
                      names={i: "N" for i in ids})
        got = make_app(api, ANNA).test_client().get(f"/ki-threads/api/threads/{THREAD}/reads").get_json()
        assert len(got["named"]) == 20 and got["hidden"] == 0 and got["unnamed"] == 10

    def test_pages_render(self):
        api = FakeApi({}, BRAIN)
        c = make_app(api, ANNA).test_client()
        page = c.get("/ki-threads").get_data(as_text=True)
        assert "KI-Threads" in page and "PROJ-a" in page and "ki_threads.js" in page
        assert "Meine KI-Zugänge" in c.get("/ki-zugaenge").get_data(as_text=True)


def test_the_view_stores_nothing():
    """No file, no cache of thread content: the modules never write SQL or open files. The one exception is
    ``agents_view/starts.py``: ids of the threads this Platform started (review fix P0-2)."""
    starts = (SRC / "agents_view" / "starts.py").read_text(encoding="utf-8")
    assert "INSERT INTO agent_thread_starts (thread_id, account_id, person)" in starts and "goal" not in starts
    for path in [SRC / "web_interface" / "agents_view_routes.py",
                 *(p for p in (SRC / "agents_view").glob("*.py") if p.name != "starts.py")]:
        text = path.read_text(encoding="utf-8")
        for word in ("INSERT", "UPDATE ", "CREATE TABLE", "open(", "session["):
            assert word not in text, f"{path.name}: {word}"


def test_thread_starts_keep_ids_only_and_answer_the_pair(platform_db, identity_repo):  # review fix P0-2, migration 0029
    from agents_view.starts import ThreadStarts

    class _Conn:
        """The store closes each connection it gets; hand it the test's, kept open."""
        def __getattr__(self, name):
            return getattr(platform_db, name)

        def close(self):
            pass

    anna = identity_repo.create(email="anna@firma.ch", display_name="Anna", password="korrektes-pferd-batterie")
    starts = ThreadStarts(lambda: _Conn())
    starts.record(THREAD, str(anna.id), "PERS-anna")
    starts.record(THREAD, str(anna.id), "PERS-other")                 # a second record never changes the pair
    assert starts.pair(THREAD) == (str(anna.id), "PERS-anna")
    assert starts.pair(str(uuid.uuid4())) is None and starts.pair("not-a-uuid") is None
    with pytest.raises(Exception):
        starts.record(str(uuid.uuid4()), str(anna.id), "Anna Muster")  # only a PERS- key, never a name
    assert starts.forget_old() == 0
