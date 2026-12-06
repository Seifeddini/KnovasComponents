"""Platform users and roles reach the Brain when they change (DEC-0094, workstream WS6; BET-2026-11-client-zero).

Three parts, each against the real identity database:

1. Every change of people or roles writes its audit row in the change's own transaction: creating, deactivating and
   re-activating a person (and the first administrator at boot) now do so too; a row that cannot be written keeps
   nothing.
2. The hook (``identity.people_dispatch``): once such a change commits, one ``repository_dispatch``
   ``platform-people-changed``; never for a change rolled back, a burst coalesced into one, off when unset, and the
   request never fails or waits on it.
3. The export (``GET /api/platform-people/v1/stream``): 404 unless its token is set, the token checked, the people and
   roles as a record stream the Brain's runner reads (connector protocol 2.0), no address or name in it.

GitHub is never called: the HTTP call is a recording stand-in.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

import pytest

import conftest
from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable

pytestmark = pytest.mark.skipif(not platform_db_reachable(), reason=f"No PostgreSQL at {PLATFORM_DB_TEST_DSN}")

from identity import audit, bootstrap, people_dispatch, people_export  # noqa: E402
from identity.agents import AgentStore  # noqa: E402
from identity.roles import RoleStore  # noqa: E402
from identity.users import UserRepository  # noqa: E402

REPO = "Knovas-GmbH/brain-sync-test"
TOKEN = "ghp_test-dispatch-token-0123456789"
EXPORT_TOKEN = "export-token-for-tests-0123456789abcdef"
SCHEMA = (Path(__file__).resolve().parents[4] / "KnovasConnectorKit" / "src" / "knovas_connector_kit" / "contracts"
          / "v2" / "stream-message.schema.json")


class Answer:
    def __init__(self, status_code):
        self.status_code = status_code


class GitHub:
    """Every call the dispatcher makes, recorded; answered with the next of ``answers`` (default 204)."""

    def __init__(self, *answers):
        self.calls = []
        self.answers = list(answers)
        self.lock = threading.Lock()

    def __call__(self, url, json=None, headers=None, timeout=None):
        with self.lock:
            self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
            answer = self.answers.pop(0) if self.answers else 204
        if isinstance(answer, BaseException):
            raise answer
        return Answer(answer)


class ManualTimer:
    """A timer that never fires by itself: the test fires it with ``dispatcher.flush()``."""

    made = 0

    def __init__(self, delay, fn):
        ManualTimer.made += 1
        self.delay, self.fn, self.daemon = delay, fn, False

    def start(self):
        pass

    def cancel(self):
        pass


def _connect(platform_db):
    """A connection of the dispatcher's own, to the test's schema."""
    import psycopg

    schema = platform_db.execute("SELECT current_schema()").fetchone()[0]
    return lambda: psycopg.connect(f"{PLATFORM_DB_TEST_DSN}?options=-csearch_path%3D{schema}", autocommit=True)


@pytest.fixture
def github():
    return GitHub()


@pytest.fixture
def dispatcher(platform_db, github):
    d = people_dispatch.PeopleDispatcher(repo=REPO, token=TOKEN, connect=_connect(platform_db), post=github,
                                        timer=ManualTimer, sleep=lambda _s: None)
    people_dispatch.install(d)
    yield d
    people_dispatch.install(None)


@pytest.fixture(autouse=True)
def _nothing_installed_after():
    yield
    people_dispatch.install(None)


def _row(conn, action="role.member_added"):
    audit.record_or_raise(conn, action=action, target_type="role", target_id=str(uuid.uuid4()),
                          detail={"user_id": str(uuid.uuid4())})


# === 1. audit rows in the change's transaction =========================================================================

_REFUSE = """
CREATE FUNCTION ws6_no_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit refused'; END $$;
CREATE TRIGGER ws6_no_audit BEFORE INSERT ON audit_log FOR EACH ROW
WHEN (NEW.action = '{action}') EXECUTE FUNCTION ws6_no_audit();
"""


def _refuse(conn, action):
    conn.execute(_REFUSE.format(action=action))


class _Console:
    """The real app, an administrator signed in, and the people page's forms."""

    def __init__(self, app, conn):
        self.conn, self.repo = conn, UserRepository(conn)
        chef = self.repo.create(email="chef@kanzlei.ch", display_name="Chefin Quarzlicht", password=conftest.PASSWORD)
        self.repo.grant_role(chef.id, "admin")
        self.chef = self.repo.get(chef.id)
        self.client = app.test_client()
        page = self.client.get("/login")
        self.client.post("/login", data={"login_name": "chef@kanzlei.ch", "password": conftest.PASSWORD,
                                         "csrf_token": conftest._csrf_from(page.data.decode("utf-8"))})
        with self.client.session_transaction() as sess:
            self.token = sess.get("csrf_token")

    def post(self, path, **fields):
        return self.client.post(path, data={**fields, "csrf_token": self.token})

    def person(self, email):
        user = self.repo.create(email=email, display_name="Xaver Quarzwald", password=conftest.PASSWORD)
        self.repo.grant_role(user.id, "member")
        return self.repo.get(user.id)

    def actions(self, action):
        return self.conn.execute("SELECT count(*) FROM audit_log WHERE action = %s", (action,)).fetchone()[0]


@pytest.fixture
def console(identity_app, platform_db):
    return _Console(identity_app, platform_db)


def test_creating_a_person_whose_row_cannot_be_written_keeps_no_account(console):
    _refuse(console.conn, "user.created")
    answer = console.post("/admin/people/create", email="neu@kanzlei.ch", display_name="Neu",
                          password=conftest.PASSWORD)
    assert answer.status_code == 500
    assert console.repo.get_by_email("neu@kanzlei.ch") is None
    console.conn.execute("DROP TRIGGER ws6_no_audit ON audit_log")
    assert console.post("/admin/people/create", email="neu@kanzlei.ch", display_name="Neu",
                        password=conftest.PASSWORD).status_code == 200
    created = console.repo.get_by_email("neu@kanzlei.ch")
    assert created is not None and "member" in created.roles and console.actions("user.created") == 1


def test_deactivating_a_person_whose_row_cannot_be_written_keeps_the_account_and_its_sessions(console, identity_app):
    member = console.person("anwalt@kanzlei.ch")
    other = identity_app.test_client()
    page = other.get("/login")
    other.post("/login", data={"login_name": "anwalt@kanzlei.ch", "password": conftest.PASSWORD,
                               "csrf_token": conftest._csrf_from(page.data.decode("utf-8"))})
    assert other.get("/").status_code == 200
    _refuse(console.conn, "user.disabled")
    assert console.post("/admin/people/disable", user_id=str(member.id)).status_code == 500
    assert console.repo.get(member.id).is_active
    assert other.get("/").status_code == 200                                  # the session lives on, as the account
    console.conn.execute("DROP TRIGGER ws6_no_audit ON audit_log")
    assert console.post("/admin/people/disable", user_id=str(member.id)).status_code == 200
    assert not console.repo.get(member.id).is_active and console.actions("user.disabled") == 1
    assert other.get("/").status_code == 302


def test_re_activating_a_person_whose_row_cannot_be_written_keeps_the_account_disabled(console):
    member = console.person("anwalt@kanzlei.ch")
    assert console.post("/admin/people/disable", user_id=str(member.id)).status_code == 200
    _refuse(console.conn, "user.enabled")
    assert console.post("/admin/people/enable", user_id=str(member.id)).status_code == 500
    assert not console.repo.get(member.id).is_active
    console.conn.execute("DROP TRIGGER ws6_no_audit ON audit_log")
    assert console.post("/admin/people/enable", user_id=str(member.id)).status_code == 200
    assert console.repo.get(member.id).is_active and console.actions("user.enabled") == 1


def test_the_first_administrator_and_its_row_are_one_transaction(platform_db, tmp_path):
    _refuse(platform_db, "bootstrap.admin_created")
    with pytest.raises(Exception):
        bootstrap.ensure_admin(platform_db, email="chef@kanzlei.ch", secret_path=tmp_path / "pw")
    assert UserRepository(platform_db).list_all() == []                       # the next start tries again
    assert not (tmp_path / "pw").exists()
    platform_db.execute("DROP TRIGGER ws6_no_audit ON audit_log")
    assert bootstrap.ensure_admin(platform_db, email="chef@kanzlei.ch", secret_path=tmp_path / "pw") is True


def test_every_change_the_export_shows_writes_a_row_the_hook_listens_to():
    """The actions of the people page, the Rollen page, the agents and the boot: each one in the hook's list."""
    written = {"user.created", "user.disabled", "user.enabled", "user.roles_changed", "bootstrap.admin_created",
               "role.created", "role.renamed", "role.functions_changed", "role.member_added", "role.member_removed",
               "role.deleted", "agent.created", "agent.revoked", "agent.role_added", "agent.role_removed"}
    assert written == people_dispatch.ACTIONS
    assert not {"role.core_group_linked", "user.password_reset", "user.access_groups_changed",
                "user.sessions_revoked", "settings.changed"} & people_dispatch.ACTIONS


# === 2. the hook ======================================================================================================


def test_off_when_the_repository_or_the_token_is_unset():
    connect = lambda: None  # noqa: E731
    assert people_dispatch.from_env({}, connect=connect) is None
    assert people_dispatch.from_env({people_dispatch.REPO_ENV: REPO}, connect=connect) is None
    assert people_dispatch.from_env({people_dispatch.TOKEN_ENV: TOKEN}, connect=connect) is None
    assert people_dispatch.from_env({people_dispatch.REPO_ENV: "not a repository", people_dispatch.TOKEN_ENV: TOKEN},
                                    connect=connect) is None
    on = people_dispatch.from_env({people_dispatch.REPO_ENV: f" {REPO} ", people_dispatch.TOKEN_ENV: TOKEN},
                                  connect=connect)
    assert on is not None and on.repo == REPO and TOKEN not in repr(on)


def test_off_a_change_touches_nothing_but_its_own_row(platform_db):
    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"the hook touched the connection ({name}) while off")

    people_dispatch.install(None)
    people_dispatch.note(Untouchable(), "role.created")                          # off: not even the connection
    with platform_db.transaction():
        _row(platform_db)
    assert platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 1


def test_a_committed_change_sends_one_event_after_its_commit(platform_db, dispatcher, github):
    with platform_db.transaction():
        _row(platform_db)
    assert github.calls == []                                                  # never on the request's thread
    dispatcher.flush()
    assert len(github.calls) == 1
    call = github.calls[0]
    assert call["url"] == f"https://api.github.com/repos/{REPO}/dispatches"
    assert call["json"] == {"event_type": "platform-people-changed", "client_payload": {"changes": 1}}
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call["headers"]["Accept"] == "application/vnd.github+json"
    assert 0 < call["timeout"] <= 10


def test_a_change_rolled_back_sends_nothing(platform_db, dispatcher, github):
    with pytest.raises(RuntimeError):
        with platform_db.transaction():
            _row(platform_db)
            raise RuntimeError("the change does not stand")
    dispatcher.flush()
    assert github.calls == []
    assert platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0] == 0


def test_a_change_still_running_waits_for_its_commit(platform_db, dispatcher, github):
    with platform_db.transaction():
        _row(platform_db)
        dispatcher.flush()                                                     # the worker asks before the commit
        assert github.calls == []
    dispatcher.flush()
    assert [c["json"]["client_payload"] for c in github.calls] == [{"changes": 1}]


def test_a_row_written_outside_a_transaction_is_committed_already(platform_db, dispatcher, github):
    _row(platform_db)                                                          # autocommit
    dispatcher.flush()
    assert len(github.calls) == 1


def test_actions_the_export_does_not_show_send_nothing(platform_db, dispatcher, github):
    for action in ("role.core_group_linked", "user.password_reset", "user.access_groups_changed"):
        _row(platform_db, action)
    audit.record(platform_db, action="role.deleted", outcome="error", target_type="role")   # the Core kept its group
    dispatcher.flush()
    assert github.calls == []


def test_a_burst_sends_one_event(platform_db, github):
    d = people_dispatch.PeopleDispatcher(repo=REPO, token=TOKEN, connect=_connect(platform_db), post=github,
                                        delay=0.3, sleep=lambda _s: None)
    people_dispatch.install(d)
    for _ in range(5):
        with platform_db.transaction():
            _row(platform_db)
    deadline = time.monotonic() + 5
    while not github.calls and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.4)
    assert [c["json"]["client_payload"] for c in github.calls] == [{"changes": 5}]


def test_github_is_asked_again_after_a_5xx_or_no_answer_and_never_after_a_4xx(platform_db, dispatcher):
    retried = GitHub(502, ConnectionError("down"), 204)
    dispatcher._post = retried
    _row(platform_db)
    dispatcher.flush()
    assert len(retried.calls) == 3
    refused = GitHub(401)
    dispatcher._post = refused
    _row(platform_db)
    dispatcher.flush()
    assert len(refused.calls) == 1


def test_the_request_never_fails_on_the_hook(platform_db, github, caplog):
    class Broken:
        @property
        def info(self):
            raise OSError("no status")

    d = people_dispatch.PeopleDispatcher(repo=REPO, token=TOKEN, connect=lambda: (_ for _ in ()).throw(OSError()),
                                        post=github, timer=ManualTimer, sleep=lambda _s: None, wait_limit=0)
    people_dispatch.install(d)
    people_dispatch.note(Broken(), "role.created")                             # no raise
    with platform_db.transaction():
        _row(platform_db)                                                      # the status cannot be asked later
    d.flush()
    assert github.calls == []                                                  # unknown is not sent; logged
    assert TOKEN not in caplog.text


def test_a_change_through_the_pages_reaches_github_once_committed(platform_db, tmp_path, monkeypatch):
    """The real app: the people page, the Rollen page and the agents page, with the hook configured by its
    variables; GitHub is a recording stand-in for requests.post."""
    github = GitHub()
    monkeypatch.setenv(people_dispatch.REPO_ENV, REPO)
    monkeypatch.setenv(people_dispatch.TOKEN_ENV, TOKEN)
    monkeypatch.setattr("requests.post", github)
    app = conftest._identity_app(platform_db, tmp_path, monkeypatch)
    d = people_dispatch.installed()
    assert d is not None and d.repo == REPO
    d.flush()
    github.calls.clear()                                                       # the boot's first administrator
    console = _Console(app, platform_db)
    d.flush()
    github.calls.clear()                                                       # the test's own administrator

    assert console.post("/admin/people/create", email="neu@kanzlei.ch", display_name="Neu",
                        password=conftest.PASSWORD).status_code == 200
    neu = console.repo.get_by_email("neu@kanzlei.ch")
    store = RoleStore(platform_db)
    role = store.create_role(name="Einlesen Test", functions={"ingestion_manager"})
    d.flush()
    github.calls.clear()
    assert console.post(f"/admin/roles/{role.id}/members/add", user_id=str(neu.id)).status_code == 200
    assert console.post("/admin/people/disable", user_id=str(neu.id)).status_code == 200
    assert console.post("/admin/agents/create", name="Claude Code Test", on_behalf_of="").status_code == 200
    d.flush()
    assert [c["json"] for c in github.calls] == [{"event_type": "platform-people-changed",
                                                 "client_payload": {"changes": 3}}]
    github.calls.clear()

    _refuse(platform_db, "user.enabled")                                       # a change that does not stand
    assert console.post("/admin/people/enable", user_id=str(neu.id)).status_code == 500
    assert console.post("/admin/people/sign-out", user_id=str(neu.id)).status_code == 200   # not a people change
    d.flush()
    assert github.calls == []


# === 3. the export ====================================================================================================


@pytest.fixture
def export_client(identity_app, monkeypatch):
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
    return identity_app.test_client()


def _stream(client, token=EXPORT_TOKEN, query=""):
    return client.get(f"/api/platform-people/v1/stream{query}", headers={"Authorization": f"Bearer {token}"})


def _messages(answer):
    return [json.loads(line) for line in answer.data.decode("utf-8").splitlines() if line.strip()]


def test_the_export_is_404_unless_its_token_is_set(identity_app, monkeypatch):
    monkeypatch.delenv("PLATFORM_PEOPLE_EXPORT_TOKEN", raising=False)
    client = identity_app.test_client()
    assert _stream(client, token="anything").status_code == 404
    assert client.get("/api/platform-people/v1/stream").status_code == 404
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", "  ")
    assert _stream(client, token="  ").status_code == 404


def test_the_export_refuses_a_missing_or_wrong_token(export_client):
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": f"Basic {EXPORT_TOKEN}"},
                    {"Authorization": f"Bearer {EXPORT_TOKEN}x"}):
        answer = export_client.get("/api/platform-people/v1/stream", headers=headers)
        assert answer.status_code == 401
        assert answer.headers["WWW-Authenticate"].startswith("Bearer")
        assert EXPORT_TOKEN not in answer.data.decode("utf-8")


def test_the_token_is_compared_in_constant_time(monkeypatch):
    from web_interface import people_export_routes as routes

    seen = []
    real = routes.hmac.compare_digest
    monkeypatch.setattr(routes.hmac, "compare_digest", lambda a, b: seen.append((len(a), len(b))) or real(a, b))
    assert routes.token_matches(EXPORT_TOKEN, EXPORT_TOKEN) and not routes.token_matches("short", EXPORT_TOKEN)
    assert seen == [(32, 32), (32, 32)]                                         # digests: equal lengths always
    assert not routes.token_matches(None, EXPORT_TOKEN) and not routes.token_matches("x", "")


def test_a_browser_session_is_never_what_opens_the_export(console, monkeypatch):
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
    answer = console.client.get("/api/platform-people/v1/stream")             # signed in as an administrator
    assert answer.status_code == 401
    assert "Set-Cookie" not in answer.headers


def test_the_export_is_the_people_and_roles_as_a_record_stream(console, platform_db, monkeypatch):
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
    zora = console.person("  Zora.Zwiebel@Kanzlei.CH ")
    store = RoleStore(platform_db)
    role = store.create_role(name="Mandat Zwiebel", description="Akten der Mandantin", functions={"approver"})
    store.add_member(role.id, zora.id)
    agent = AgentStore(platform_db).create_agent(name="Claude Code Test", by=console.chef.id)
    AgentStore(platform_db).add_to_role(role.id, agent.id)
    console.post("/admin/people/disable", user_id=str(zora.id))

    answer = _stream(console.client)
    assert answer.status_code == 200 and answer.mimetype == "application/x-ndjson"
    assert answer.headers["Cache-Control"] == "no-store" and "Set-Cookie" not in answer.headers
    messages = _messages(answer)
    text = answer.data.decode("utf-8")
    for secret in ("Quarzwald", "Quarzlicht", "argon2", "Claude Code Test", "display_name"):
        assert secret not in text, secret                                      # no name, password or agent name

    records = [m for m in messages if m["type"] == "record"]
    assert [m["type"] for m in messages[-2:]] == ["generation", "state"]
    assert {m["source"] for m in messages} == {"platform-people"}
    assert [m["external_id"] for m in records] == sorted(m["external_id"] for m in records)
    by_key = {m["external_id"]: m for m in records}

    roles = [m for m in records if m["payload"]["record_kind"] == "role"]
    assert {m["payload"]["fields"]["kind"] for m in roles} == {"administration", "mitglied", "custom"}
    mine = by_key[f"role:{role.id}"]
    assert mine["payload"]["fields"] == {"name": "Mandat Zwiebel", "description": "Akten der Mandantin",
                                         "kind": "custom", "functions": ["approver"]}
    # a person's account carries its e-mail address, trimmed and lower-cased (the Brain matches it to a Person by it)
    assert by_key[f"user:{zora.id}"]["payload"]["fields"] == {"email": "zora.zwiebel@kanzlei.ch", "status": "disabled"}
    assert by_key[f"user:{console.chef.id}"]["payload"]["fields"] == {"email": "chef@kanzlei.ch", "status": "active"}
    assert by_key[f"agent:{agent.id}"]["payload"]["fields"] == {"kind": "external", "status": "active"}  # no address
    assistant = AgentStore(platform_db).assistant()
    assert by_key[f"agent:{assistant.id}"]["payload"]["fields"]["kind"] == "assistant"
    member = by_key[f"membership:{role.id}:user:{zora.id}"]
    assert member["payload"]["fields"] == {"role": f"role:{role.id}", "member": f"user:{zora.id}"}
    assert member["payload"]["links"] == [{"relation": "role", "external_id": f"role:{role.id}"},
                                          {"relation": "member", "external_id": f"user:{zora.id}"}]
    assert f"membership:{role.id}:agent:{agent.id}" in by_key and f"membership:{role.id}:agent:{assistant.id}" in by_key

    # each record's version is its row's time (updated_at; added_at for a membership), in UTC
    updated = platform_db.execute("SELECT updated_at FROM tenant_roles WHERE id = %s", (role.id,)).fetchone()[0]
    assert mine["version"] == updated.astimezone(people_export.timezone.utc).isoformat()
    assert all(m["version"].endswith("+00:00") for m in records)

    generation = messages[-2]["payload"]
    assert generation["complete"] is True
    assert generation["counts"] == {k: sum(1 for m in records if m["payload"]["record_kind"] == k)
                                    for k in ("role", "user", "agent", "membership")}
    assert messages[-1]["state"] == {"generation": generation["id"]}
    assert _messages(_stream(console.client)) == messages                     # the same read, the same messages


def test_the_export_follows_the_schema_the_runner_checks(console, monkeypatch):
    jsonschema = pytest.importorskip("jsonschema")
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for message in _messages(_stream(console.client)):
        jsonschema.validate(message, schema)


def test_the_export_carries_the_source_key_asked_for(console, monkeypatch):
    monkeypatch.setenv("PLATFORM_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
    assert {m["source"] for m in _messages(_stream(console.client, query="?source=people-test"))} == {"people-test"}
    assert _stream(console.client, query="?source=Bad%20Key").status_code == 400


def test_the_export_reads_one_snapshot_and_writes_nothing(platform_db):
    before = platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0]
    messages = people_export.read_stream(platform_db)
    assert platform_db.info.transaction_status == 0                            # idle: its transaction is closed
    assert platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before
    kinds = [m["payload"]["record_kind"] for m in messages if m["type"] == "record"]
    assert kinds.count("role") == 2 and kinds.count("agent") == 1             # Administration, Mitglied; the assistant
    with pytest.raises(ValueError):
        people_export.read_stream(platform_db, "Not A Key")
