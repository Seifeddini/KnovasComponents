"""The Brain follows the Platform's people and roles (DEC-0094 point 4, workstream WS6; contracts C1 and C2).

- The hook (``identity.people_changes``): every audit row goes through ``identity.audit._insert``; a row of a people
  change hands its id to the app's dispatcher, which sends one ``repository_dispatch`` ``platform-people-changed``
  per burst, only for rows a connection of its own sees (committed), never raising into the request.
- People: creating, deactivating and activating a person write their audit row in the change's transaction; a row
  that cannot be written undoes the change.
- The export (``GET /internal/brain/people-export``): 404 while its token is unset, 401 for a wrong or missing one,
  else the records stream of the brain-runner's ``records`` source with ids, kinds and function keys only.

The dispatcher's own tests run on stand-ins; the rest on the real identity database (skipped without it), with a
stand-in for GitHub: nothing here reaches the network.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import datetime, timezone

import pytest

from conftest import platform_db_reachable
from identity import people_changes as PC
from identity.people_changes import PeopleDispatcher, Target

TOKEN = "ghp_made_up_dispatch_token_0123456789"
EXPORT_TOKEN = "made-up-export-token-0123456789abcdef"
AT = datetime(2026, 12, 5, 10, 15, 30, tzinfo=timezone.utc)

needs_db = pytest.mark.skipif(not platform_db_reachable(), reason="No PostgreSQL at the identity test DSN")


class _Posts:
    """A stand-in for requests.post: records each call, answers with the status given (or raises)."""

    def __init__(self, status=204, raises=None):
        self.calls = []
        self.status = status
        self.raises = raises

    def __call__(self, url, **kw):
        self.calls.append({"url": url, **kw})
        if self.raises is not None:
            raise self.raises

        class _Answer:
            status_code = self.status
        return _Answer()


class _Rows:
    """A stand-in database: the ids in ``committed`` are visible, with their action and time."""

    def __init__(self):
        self.committed = {}
        self.opened = 0
        self.fail = None

    def connect(self):
        self.opened += 1
        if self.fail is not None:
            raise self.fail
        rows = self

        class _Conn:
            def execute(self, sql, params):
                wanted = set(params[0])

                class _Cursor:
                    def fetchall(self_inner):
                        return [(i, a, t) for i, (a, t) in sorted(rows.committed.items()) if i in wanted]
                return _Cursor()

            def close(self):
                pass
        return _Conn()


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _dispatcher(rows, posts, *, target=Target("acme/handbook", TOKEN), clock=None, **kw):
    return PeopleDispatcher(target=lambda: target, connect=rows.connect, post=posts, background=False,
                            clock=clock or _Clock(), **kw)


# -- the dispatcher ------------------------------------------------------------------------------------------------


class TestOneDispatchPerCommittedBurst:
    def test_nothing_noted_sends_nothing_and_reads_nothing(self):
        rows, posts = _Rows(), _Posts()
        assert _dispatcher(rows, posts).flush() == "idle"
        assert posts.calls == [] and rows.opened == 0

    def test_a_committed_change_sends_exactly_one_dispatch_with_c1s_payload(self):
        rows, posts = _Rows(), _Posts()
        d = _dispatcher(rows, posts)
        rows.committed[7] = ("role.member_added", AT)
        d.note(7)
        assert d.flush() == "sent"
        [call] = posts.calls
        assert call["url"] == "https://api.github.com/repos/acme/handbook/dispatches"
        assert call["json"] == {"event_type": "platform-people-changed",
                                "client_payload": {"reason": "role.member_added", "at": "2026-12-05T10:15:30Z"}}
        assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert call["headers"]["Accept"] == "application/vnd.github+json"
        assert call["timeout"] == PC.TIMEOUT_SECONDS
        assert d.flush() == "idle" and len(posts.calls) == 1          # once, not again

    def test_a_burst_is_one_dispatch_naming_the_newest_change(self):
        rows, posts = _Rows(), _Posts()
        d = _dispatcher(rows, posts)
        for i in range(1, 13):
            rows.committed[i] = ("role.member_added", AT)
            d.note(i)
        rows.committed[13] = ("role.created", AT.replace(second=31))
        d.note(13)
        d.note(13)                                                    # the same row twice is one change
        assert d.flush() == "sent"
        assert len(posts.calls) == 1
        assert posts.calls[0]["json"]["client_payload"] == {"reason": "role.created", "at": "2026-12-05T10:15:31Z"}

    def test_a_rolled_back_change_never_sends_and_is_dropped_after_the_waiting_time(self):
        rows, posts, clock = _Rows(), _Posts(), _Clock()
        d = _dispatcher(rows, posts, clock=clock)
        d.note(9)                                                     # its row never becomes visible
        assert d.flush() == "waiting" and d.pending() == 1
        clock.now += PC.PENDING_SECONDS + 1
        assert d.flush() == "waiting" and d.pending() == 0
        assert posts.calls == []

    def test_a_change_still_in_its_transaction_is_sent_once_it_commits(self):
        rows, posts, clock = _Rows(), _Posts(), _Clock()
        d = _dispatcher(rows, posts, clock=clock)
        d.note(4)
        assert d.flush() == "waiting" and posts.calls == []
        clock.now += 5
        rows.committed[4] = ("user.disabled", AT)
        assert d.flush() == "sent" and len(posts.calls) == 1

    def test_only_people_actions_with_outcome_ok_count_even_if_noted(self):
        rows, posts = _Rows(), _Posts()
        d = _dispatcher(rows, posts)
        rows.committed[3] = ("settings.changed", AT)
        d.note(3)
        assert d.flush() == "waiting" and posts.calls == []

    def test_the_payload_holds_the_action_and_the_time_only(self):
        rows, posts = _Rows(), _Posts()
        d = _dispatcher(rows, posts)
        rows.committed[1] = ("agent.created", AT)
        d.note(1)
        d.flush()
        assert set(posts.calls[0]["json"]) == {"event_type", "client_payload"}
        assert set(posts.calls[0]["json"]["client_payload"]) == {"reason", "at"}


class TestOffWhileUnset:
    def test_without_a_target_nothing_is_read_or_sent_and_the_ids_are_dropped(self):
        rows, posts = _Rows(), _Posts()
        d = _dispatcher(rows, posts, target=None)
        rows.committed[1] = ("user.created", AT)
        d.note(1)
        assert d.flush() == "off"
        assert posts.calls == [] and rows.opened == 0 and d.pending() == 0

    @pytest.mark.parametrize("env, on", [
        ({}, False),
        ({"BRAIN_SYNC_DISPATCH_TOKEN": TOKEN}, False),
        ({"BRAIN_SYNC_DISPATCH_REPO": "acme/handbook"}, False),
        ({"BRAIN_SYNC_DISPATCH_TOKEN": TOKEN, "BRAIN_SYNC_DISPATCH_REPO": "not a repository"}, False),
        ({"BRAIN_SYNC_DISPATCH_TOKEN": TOKEN, "BRAIN_SYNC_DISPATCH_REPO": "acme/handbook"}, True),
    ])
    def test_the_settings_switch_it_on_only_with_a_token_and_a_repository(self, tmp_path, env, on):
        import platform_settings as ps

        class _Config:
            config_path = None

            def get(self, key, default=None):
                return default
        resolver = ps.Resolver(_Config(), tenant="t", store=None, environ=env,
                               box=ps.SecretBox(None, "no key in this test"))
        target = PC.settings_target(resolver)()
        assert (target is not None) is on
        if on:
            assert target == Target("acme/handbook", TOKEN) and TOKEN not in repr(target)

    def test_the_repository_has_no_product_default(self):
        import platform_settings as ps

        assert ps.REGISTRY[PC.SETTING_REPOSITORY].fallback == ""
        assert ps.REGISTRY[PC.SETTING_TOKEN].kind == "secret"
        assert ps.REGISTRY["brain_sync.people_export_token"].kind == "secret"


class TestNeverRaises:
    def test_a_refused_or_failed_send_is_tried_again_at_most_three_times(self, caplog):
        rows, posts = _Rows(), _Posts(status=401)
        d = _dispatcher(rows, posts)
        rows.committed[1] = ("role.deleted", AT)
        d.note(1)
        caplog.set_level(logging.DEBUG)
        assert [d.flush() for _ in range(4)] == ["failed", "failed", "failed", "idle"]
        assert len(posts.calls) == PC.SEND_ATTEMPTS
        assert TOKEN not in caplog.text and "HTTP 401" in caplog.text

    def test_a_network_error_is_logged_by_its_class_and_sent_in_the_next_round(self, caplog):
        rows, posts = _Rows(), _Posts(raises=ConnectionError(f"proxy said no to {TOKEN}"))
        d = _dispatcher(rows, posts)
        rows.committed[1] = ("role.created", AT)
        d.note(1)
        caplog.set_level(logging.DEBUG)
        assert d.flush() == "failed"
        posts.raises = None
        assert d.flush() == "sent" and len(posts.calls) == 2
        assert "ConnectionError" in caplog.text and TOKEN not in caplog.text

    def test_an_unreadable_database_or_setting_waits_and_raises_nothing(self):
        rows, posts = _Rows(), _Posts()
        rows.fail = RuntimeError("connection refused")
        d = _dispatcher(rows, posts)
        d.note(1)
        assert d.flush() == "waiting" and d.pending() == 1

        def broken():
            raise RuntimeError("settings")
        d2 = PeopleDispatcher(target=broken, connect=rows.connect, post=posts, background=False)
        d2.note(2)
        assert d2.flush() == "off" and posts.calls == []

    def test_noted_raises_nothing_whatever_it_is_given(self, monkeypatch):
        PC.noted("user.created", "ok", 1)                     # no app context: nothing happens
        PC.noted("user.created", "ok", None)
        PC.noted("settings.changed", "ok", 1)
        from flask import Flask

        app = Flask("t")

        class _Broken:
            def note(self, row_id):
                raise RuntimeError("full")
        app.extensions[PC.EXTENSION] = _Broken()
        with app.app_context():
            PC.noted("user.created", "ok", 1)                 # logged, not raised

    def test_noted_hands_over_only_people_changes_with_outcome_ok(self):
        from flask import Flask

        app = Flask("t")
        got = []

        class _Keep:
            def note(self, row_id):
                got.append(row_id)
        app.extensions[PC.EXTENSION] = _Keep()
        with app.app_context():
            PC.noted("role.member_added", "ok", 1)
            PC.noted("role.deleted", "error", 2)
            PC.noted("user.password_reset", "ok", 3)
            PC.noted("user.access_groups_changed", "ok", 4)
            PC.noted("agent.role_added", "ok", 5)
        assert got == [1, 5]


def test_the_thread_waits_for_the_burst_and_sends_once():
    rows, posts = _Rows(), _Posts()
    d = PeopleDispatcher(target=lambda: Target("acme/handbook", TOKEN), connect=rows.connect, post=posts,
                         window=0.3)
    try:
        for i in range(1, 6):
            rows.committed[i] = ("role.member_added", AT)
            d.note(i)
            time.sleep(0.02)
        deadline = time.monotonic() + 5
        while not posts.calls and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.5)
        assert len(posts.calls) == 1
        assert d.pending() == 0
    finally:
        d.stop()


# -- on the real database: the audit insert, the people page, the agents --------------------------------------------


@pytest.fixture
def stand_in(identity_app):
    """The app's dispatcher replaced by one that runs no thread and posts to a stand-in; GitHub is never reached."""
    from identity.webauth import IdentityGate

    posts = _Posts()
    gate = IdentityGate()
    d = PeopleDispatcher(target=lambda: Target("acme/handbook", TOKEN), connect=gate.open_connection, post=posts,
                         background=False)
    identity_app.extensions[PC.EXTENSION] = d
    return d, posts


def _csrf_from(html: str) -> str:
    marker = 'name="csrf_token" value="'
    start = html.index(marker) + len(marker)
    return html[start:html.index('"', start)]


def _sign_in(client, email, password="korrektes-pferd-batterie"):
    page = client.get("/login")
    return client.post("/login", data={"login_name": email, "password": password,
                                       "csrf_token": _csrf_from(page.data.decode("utf-8"))})


def _post(client, path, **fields):
    page = client.get("/admin/people")
    fields["csrf_token"] = _csrf_from(page.data.decode("utf-8"))
    return client.post(path, data=fields, follow_redirects=False)


@pytest.fixture
def admin(identity_repo):
    user = identity_repo.create(email="chef@kanzlei.ch", display_name="Chef Muster",
                                password="korrektes-pferd-batterie")
    identity_repo.grant_role(user.id, "admin")
    return identity_repo.get(user.id)


@pytest.fixture
def member(identity_repo):
    user = identity_repo.create(email="anwalt@kanzlei.ch", display_name="Anwalt Beispiel",
                                password="korrektes-pferd-batterie")
    identity_repo.grant_role(user.id, "member")
    return identity_repo.get(user.id)


@pytest.fixture
def as_admin(identity_client, admin):
    _sign_in(identity_client, "chef@kanzlei.ch")
    return identity_client


def _rows(conn, action):
    return conn.execute("SELECT target_id, detail FROM audit_log WHERE action = %s ORDER BY id", (action,)).fetchall()


@needs_db
class TestTheHookOnTheDatabase:
    def test_a_committed_audit_row_sends_and_a_rolled_back_one_never(self, identity_app, stand_in, platform_db):
        from identity import audit

        d, posts = stand_in
        with identity_app.app_context():
            with platform_db.transaction():
                audit.record_or_raise(platform_db, action="role.renamed", target_type="role", target_id="r-1")
            with pytest.raises(RuntimeError):
                with platform_db.transaction():
                    audit.record_or_raise(platform_db, action="role.deleted", target_type="role", target_id="r-2")
                    raise RuntimeError("undone")
        assert d.pending() == 2
        assert d.flush() == "sent"
        assert [c["json"]["client_payload"]["reason"] for c in posts.calls] == ["role.renamed"]
        assert d.pending() == 1                                       # the undone one, until the waiting time ends
        assert d.flush() == "waiting" and len(posts.calls) == 1

    def test_a_best_effort_row_of_another_action_is_not_noted(self, identity_app, stand_in, platform_db):
        from identity import audit

        d, posts = stand_in
        with identity_app.app_context():
            audit.record(platform_db, action="user.password_reset", target_type="user", target_id="u-1")
            audit.record(platform_db, action="role.deleted", target_type="role", target_id="r-1", outcome="error")
        assert d.pending() == 0 and d.flush() == "idle"

    def test_a_role_change_on_the_page_sends_once(self, as_admin, stand_in, member, identity_repo):
        from identity.roles import RoleStore

        d, posts = stand_in
        role = RoleStore(identity_repo._conn).create_role(name="Partner", functions={"approver"})
        response = _post(as_admin, f"/admin/roles/{role.id}/members/add", user_id=str(member.id))
        assert response.status_code == 200
        assert d.flush() == "sent"
        assert [c["json"]["client_payload"]["reason"] for c in posts.calls] == ["role.member_added"]

    def test_a_refused_change_writes_no_row_and_sends_nothing(self, as_admin, stand_in, member):
        d, posts = stand_in
        response = _post(as_admin, "/admin/people/roles", user_id=str(member.id), role_id=str(uuid.uuid4()))
        assert response.status_code == 400                           # an unknown role: nothing written
        assert d.pending() == 0 and d.flush() == "idle" and posts.calls == []

    def test_an_agents_account_and_its_roles_send(self, identity_app, stand_in, admin, platform_db):
        from identity.agents import AgentStore
        from identity.roles import RoleStore

        d, posts = stand_in
        with identity_app.app_context():
            store = AgentStore(platform_db)
            agent = store.create_agent(name="Claude Code", by=admin.id)
            store.add_to_role(RoleStore(platform_db).mitglied().id, agent.id, by=admin.id)
            store.revoke_agent(agent.id, by=admin.id)
        assert {a for a, in platform_db.execute(
            "SELECT action FROM audit_log WHERE target_type = 'agent'").fetchall()} >= {
            "agent.created", "agent.role_added", "agent.revoked"}
        assert d.pending() == 3 and d.flush() == "sent" and len(posts.calls) == 1

    def test_the_request_stands_when_the_dispatcher_breaks(self, as_admin, identity_app, member, identity_repo):
        class _Broken:
            def note(self, row_id):
                raise RuntimeError("the dispatcher is broken")
        identity_app.extensions[PC.EXTENSION] = _Broken()
        response = _post(as_admin, "/admin/people/disable", user_id=str(member.id))
        assert response.status_code == 200
        assert not identity_repo.get(member.id).is_active


@needs_db
class TestPeopleWriteTheirRowInTheirTransaction:
    def test_creating_a_person_writes_one_row_by_id_without_the_address(self, as_admin, stand_in, platform_db,
                                                                       identity_repo):
        from identity.roles import RoleStore

        d, posts = stand_in
        _post(as_admin, "/admin/people/create", email="neu@kanzlei.ch", display_name="Neu Person",
              password="korrektes-pferd-batterie")
        created = identity_repo.get_by_email("neu@kanzlei.ch")
        [(target, detail)] = _rows(platform_db, "user.created")
        assert target == str(created.id)
        assert detail == {"roles": [str(RoleStore(platform_db).mitglied().id)]}
        assert "neu@kanzlei.ch" not in json.dumps(detail) and "Neu Person" not in json.dumps(detail)
        assert created.roles == frozenset({"member"})
        assert d.flush() == "sent" and posts.calls[0]["json"]["client_payload"]["reason"] == "user.created"

    def test_a_row_that_cannot_be_written_leaves_no_account(self, as_admin, identity_repo, monkeypatch):
        from identity import audit

        real = audit.record_or_raise

        def refusing(conn, **kw):
            if kw.get("action") == "user.created":
                raise RuntimeError("audit_log is full")
            return real(conn, **kw)
        monkeypatch.setattr(audit, "record_or_raise", refusing)
        response = _post(as_admin, "/admin/people/create", email="neu@kanzlei.ch", display_name="Neu",
                         password="korrektes-pferd-batterie")
        assert response.status_code == 500
        assert identity_repo.get_by_email("neu@kanzlei.ch") is None

    def test_deactivating_writes_its_row_with_the_sessions_ended(self, as_admin, member, platform_db, stand_in):
        d, posts = stand_in
        _post(as_admin, "/admin/people/disable", user_id=str(member.id))
        [(target, detail)] = _rows(platform_db, "user.disabled")
        assert target == str(member.id) and set(detail) == {"sessions_revoked"}
        assert d.flush() == "sent"

    def test_a_deactivation_whose_row_fails_is_undone(self, as_admin, member, identity_repo, monkeypatch):
        from identity import audit

        monkeypatch.setattr(audit, "record_or_raise", lambda conn, **kw: (_ for _ in ()).throw(RuntimeError("x")))
        response = _post(as_admin, "/admin/people/disable", user_id=str(member.id))
        assert response.status_code == 500
        assert identity_repo.get(member.id).is_active

    def test_activating_writes_its_row(self, as_admin, member, platform_db, stand_in):
        d, posts = stand_in
        _post(as_admin, "/admin/people/disable", user_id=str(member.id))
        _post(as_admin, "/admin/people/enable", user_id=str(member.id))
        assert [t for t, _ in _rows(platform_db, "user.enabled")] == [str(member.id)]
        assert d.flush() == "sent" and len(posts.calls) == 1        # two changes, one burst


# -- the export -----------------------------------------------------------------------------------------------------

EXPORT = "/internal/brain/people-export"


def _messages(response):
    return [json.loads(line) for line in response.get_data(as_text=True).splitlines() if line.strip()]


@needs_db
class TestTheExportsDoor:
    def test_without_its_token_the_address_does_not_exist(self, identity_client, monkeypatch):
        monkeypatch.delenv("BRAIN_PEOPLE_EXPORT_TOKEN", raising=False)
        assert identity_client.get(EXPORT).status_code == 404
        assert identity_client.get(EXPORT, headers={"Authorization": f"Bearer {EXPORT_TOKEN}"}).status_code == 404

    @pytest.mark.parametrize("header", [None, "Bearer wrong-token", f"Basic {EXPORT_TOKEN}", f"Bearer {EXPORT_TOKEN}x",
                                        "Bearer"])
    def test_a_missing_or_wrong_token_is_refused_and_reads_nothing(self, identity_client, monkeypatch, header):
        monkeypatch.setenv("BRAIN_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
        response = identity_client.get(EXPORT, headers={"Authorization": header} if header else {})
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"].startswith("Bearer")
        assert "record" not in response.get_data(as_text=True)

    def test_a_signed_in_administrator_without_the_token_is_refused_too(self, as_admin, monkeypatch):
        monkeypatch.setenv("BRAIN_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
        assert as_admin.get(EXPORT).status_code == 401

    def test_it_is_read_only(self, identity_client, monkeypatch, platform_db):
        monkeypatch.setenv("BRAIN_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
        before = platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0]
        auth = {"Authorization": f"Bearer {EXPORT_TOKEN}"}
        assert identity_client.get(EXPORT, headers=auth).status_code == 200
        refused = identity_client.post(EXPORT, headers=auth)          # no POST route: the gate sends it to sign in
        assert refused.status_code != 200 and b'"type":"record"' not in refused.data
        assert platform_db.execute("SELECT count(*) FROM audit_log").fetchone()[0] == before

    def test_the_token_compare_is_constant_time(self):
        import inspect

        from web_interface import brain_people_routes

        assert "hmac.compare_digest" in inspect.getsource(brain_people_routes)


@needs_db
class TestTheExportsShape:
    @pytest.fixture
    def world(self, identity_repo, admin, member, platform_db):
        from identity.agents import AgentStore
        from identity.roles import RoleStore

        roles = RoleStore(platform_db)
        partner = roles.create_role(name="Partner Geheim", functions={"approver", "ingestion_manager"},
                                    core_group_id="grp-partner")
        roles.add_member(partner.id, member.id)
        gone = identity_repo.create(email="weg@kanzlei.ch", display_name="Weg Gegangen",
                                    password="korrektes-pferd-batterie")
        identity_repo.disable(gone.id)
        agents = AgentStore(platform_db)
        bot = agents.create_agent(name="Agent Geheimname", by=admin.id)
        agents.add_to_role(partner.id, bot.id, by=admin.id)
        return {"partner": partner, "gone": gone, "bot": bot, "assistant": agents.assistant(),
                "administration": roles.administration(), "mitglied": roles.mitglied()}

    @pytest.fixture
    def export(self, identity_client, monkeypatch, world):
        monkeypatch.setenv("BRAIN_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
        response = identity_client.get(EXPORT, headers={"Authorization": f"Bearer {EXPORT_TOKEN}"})
        assert response.status_code == 200
        assert response.mimetype == "application/x-ndjson" and response.headers["Cache-Control"] == "no-store"
        return response

    def test_every_message_is_a_valid_stream_message_of_one_source(self, export):
        from knovas_connector_kit import contracts

        messages = _messages(export)
        assert all(contracts.valid("stream-message.schema.json", m) for m in messages)
        assert {m["source"] for m in messages} == {"platform-people"}
        assert [m["type"] for m in messages][-2:] == ["generation", "state"]
        records = [m for m in messages if m["type"] == "record"]
        gen, state = messages[-2], messages[-1]
        assert gen["payload"]["complete"] is True and gen["payload"]["counts"] == {"record": len(records)}
        assert state["state"] == {"seen": {m["external_id"]: m["version"] for m in records}}
        assert len({m["external_id"] for m in records}) == len(records)

    def test_roles_then_people_then_agents_with_their_fields_and_links(self, export, world, admin, member):
        records = [m for m in _messages(export) if m["type"] == "record"]
        kinds = [m["payload"]["record_kind"] for m in records]
        assert kinds == sorted(kinds, key=lambda k: k != "platform_role")
        by_id = {m["external_id"]: m["payload"] for m in records}
        partner = by_id[f"role:{world['partner'].id}"]
        assert partner["fields"] == {"id": str(world["partner"].id), "key": str(world["partner"].id), "kind": "custom",
                                     "core_group_id": "grp-partner", "functions": ["approver", "ingestion_manager"]}
        assert by_id[f"role:{world['administration'].id}"]["fields"]["key"] == "administration"
        assert by_id[f"role:{world['mitglied'].id}"]["fields"]["key"] == "mitglied"
        person = by_id[f"user:{member.id}"]
        assert person["record_kind"] == "platform_user"
        assert person["fields"] == {"id": str(member.id), "kind": "human", "active": True}
        assert {link["external_id"] for link in person["links"]} == {f"role:{world['mitglied'].id}",
                                                                      f"role:{world['partner'].id}"}
        assert all(link["relation"] == "member_of" for m in records for link in m["payload"]["links"])
        assert by_id[f"user:{world['gone'].id}"]["fields"]["active"] is False
        bot = by_id[f"agent:{world['bot'].id}"]
        assert bot["fields"] == {"id": str(world["bot"].id), "kind": "agent", "active": True}
        assert bot["links"] == [{"relation": "member_of", "external_id": f"role:{world['partner'].id}"}]
        assert by_id[f"agent:{world['assistant'].id}"]["fields"]["kind"] == "agent"
        assert all(sorted(m["payload"]["computed"]) == sorted(m["payload"]["fields"]) for m in records)

    def test_no_name_address_or_role_name_is_in_it(self, export):
        body = export.get_data(as_text=True)
        for text in ("kanzlei.ch", "Chef Muster", "Anwalt Beispiel", "Weg Gegangen", "Partner Geheim",
                     "Agent Geheimname", "Knovas Assistent", "Administration", "Mitglied", "@"):
            assert text not in body, text

    def test_a_membership_change_moves_the_persons_version(self, identity_client, monkeypatch, world, member,
                                                          platform_db):
        from identity.roles import RoleStore

        monkeypatch.setenv("BRAIN_PEOPLE_EXPORT_TOKEN", EXPORT_TOKEN)
        auth = {"Authorization": f"Bearer {EXPORT_TOKEN}"}

        def version():
            m = next(m for m in _messages(identity_client.get(EXPORT, headers=auth))
                     if m.get("external_id") == f"user:{member.id}")
            return m["version"]
        first = version()
        assert version() == first                                    # the same data, the same version
        RoleStore(platform_db).remove_member(world["partner"].id, member.id)
        assert version() != first

    def test_the_brain_runner_reads_it_as_a_record_source(self, export):
        sources = pytest.importorskip("brain_runner.sources")
        from brain_runner.extractors import extract

        src = sources.RecordSource([json.loads(line) for line in export.get_data(as_text=True).splitlines()])
        assert src.incomplete() is None
        roles = list(extract(src, {"extractor": "records", "glob": "role:*", "select": "@",
                                   "options": {"record_kind": "platform_role"}}))
        users = list(extract(src, {"extractor": "records", "glob": "user:*", "select": "@",
                                   "options": {"record_kind": "platform_user"}}))
        assert len(roles) == 3 and all(r["record_kind"] == "platform_role" for r in roles)
        assert {u["fields"]["kind"] for u in users} == {"human"}


def test_the_export_and_the_hook_name_the_contract():
    """C1 and C2 as KnowledgeBase's workflow and mapping read them."""
    from identity import people_export
    from web_interface import brain_people_routes

    assert PC.EVENT_TYPE == "platform-people-changed"
    assert people_export.SOURCE_KEY == "platform-people"
    assert brain_people_routes.ENDPOINTS == ("brain_people.people_export",)
