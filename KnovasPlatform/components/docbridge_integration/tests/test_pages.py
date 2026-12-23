"""SS-1612 (AI center E16): «Seiten», pages built in the AI center.

custom_views/page_store.py (bundle checks, the Agents service's digest, versions, sharing approved per version,
retire, the Brain's Page node), the save on a ``page_review`` answer in web_interface/agents_view_routes.py, and the
custom views' routes serving pages (``page-<hex>``) and proposals under review (``draft-<thread>-<digest>``). The
Agents service and the Core are fakes: nothing leaves the process.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from conftest import _person, platform_db_reachable
from custom_views.page_store import (DraftViews, PageForbidden, PageInvalid, PageNotFound, PageStore, brain_key,
                                     build_view, check_draft, digest, draft_of, draft_view_id, page_id_of,
                                     page_view_id, record_in_brain)

needs_db = pytest.mark.skipif(not platform_db_reachable(), reason="No PostgreSQL at the identity test DSN")

MANIFEST = {"format": 1, "title": {"de": "Flüsse", "en": "Flows"}, "entry": "index.html", "scripts": ["app.js"],
            "roles": [], "reads": {"DataFlow": ["key", "name"]}}
FILES = {"index.html": '<div id="m"></div>', "app.js": "knovas.ready();"}
#: knovas_agents.pages.digest(MANIFEST, FILES) in the KnowledgeBase repository: both sides must agree byte for byte.
DIGEST = "b6ae693c455b1056271810fb3f4b76934d3d87564c8e7b6ca73afcac8225e131"
AGENT = "AGENT-knovas-thread-runtime"


def draft(manifest=None, files=None, coded_by=AGENT):
    m, f = manifest or MANIFEST, files or FILES
    return {"digest": digest(m, f), "manifest": m, "files": f, "coded_by": coded_by}


# ── the bundle ────────────────────────────────────────────────────────────────

class TestBundle:
    def test_the_digest_is_the_agents_services(self):
        assert digest(MANIFEST, FILES) == DIGEST
        assert digest(MANIFEST, dict(reversed(list(FILES.items())))) == DIGEST

    def test_a_page_becomes_a_view_with_the_platforms_roles(self):
        view = build_view("page-x", MANIFEST, FILES, roles=["member"])
        assert view.manifest.roles == ("member",) and view.manifest.reads == {"DataFlow": ("key", "name")}
        assert set(view.files) == {"view.json", "index.html", "app.js"}

    @pytest.mark.parametrize("manifest, files", [
        ({**MANIFEST, "links": {"hosts": ["evil.example"]}}, FILES),                  # no outside addresses
        (MANIFEST, {**FILES, "extra.js": "x"}),                                       # files beyond the manifest
        (MANIFEST, {"index.html": "<p>x</p>"}),                                        # a named file missing
        (MANIFEST, {**FILES, "index.html": "<script>alert(1)</script>"}),              # script in the entry
        (MANIFEST, {**FILES, "index.html": '<img src="https://evil.example/x.png">'}),  # an outside address
        ({**MANIFEST, "reads": {}}, FILES),                                            # reads nothing
        (MANIFEST, {**FILES, "app.js": "x" * (300 * 1024)}),                            # too large
    ])
    def test_what_a_folder_view_may_not_do_a_page_may_not_either(self, manifest, files):
        with pytest.raises(PageInvalid):
            build_view("page-x", manifest, files)

    def test_a_draft_is_checked_against_the_digest_the_person_saw(self):
        assert check_draft(draft(), DIGEST)["coded_by"] == AGENT
        with pytest.raises(PageInvalid):
            check_draft(draft(), "0" * 64)
        with pytest.raises(PageInvalid):
            check_draft({**draft(), "files": {**FILES, "app.js": "changed();"}}, DIGEST)
        with pytest.raises(PageInvalid):
            check_draft(draft(coded_by="PERS-anna"), DIGEST)
        with pytest.raises(PageInvalid):
            check_draft(None, DIGEST)

    def test_ids(self):
        pid, tid = str(uuid.uuid4()), str(uuid.uuid4())
        assert page_id_of(page_view_id(pid)) == pid and page_id_of("page-xyz") is None
        assert draft_of(draft_view_id(tid, DIGEST)) == (tid, DIGEST) and draft_of("draft-1-2") is None
        assert len(page_view_id(pid)) <= 40 and brain_key(pid) == "PAGE-" + pid


class TestDraftViews:
    def test_a_draft_is_loaded_once_per_person_and_checked(self):
        tid, calls = str(uuid.uuid4()), []

        def load(user, thread_id, digest_):
            calls.append((user.id, thread_id, digest_))
            return draft()

        drafts = DraftViews(load)
        anna = SimpleNamespace(id="a")
        view = drafts.view(draft_view_id(tid, DIGEST), anna)
        assert view is not None and view.manifest.title["de"] == "Flüsse"
        assert drafts.view(draft_view_id(tid, DIGEST), anna) is view and len(calls) == 1
        assert drafts.view(draft_view_id(tid, DIGEST), SimpleNamespace(id="b")) is not None and len(calls) == 2

    def test_a_draft_that_is_not_what_its_id_says_is_no_view(self):
        tid = str(uuid.uuid4())
        drafts = DraftViews(lambda user, thread_id, digest_: draft(files={**FILES, "app.js": "other();"}))
        assert drafts.view(draft_view_id(tid, DIGEST), SimpleNamespace(id="a")) is None
        assert DraftViews(lambda *a: None).view(draft_view_id(tid, DIGEST), SimpleNamespace(id="a")) is None


# ── the store ─────────────────────────────────────────────────────────────────

@pytest.fixture
def people(identity_repo):
    return SimpleNamespace(anna=_person(identity_repo, "anna@firma.ch", "Anna", "member"),
                           ben=_person(identity_repo, "ben@firma.ch", "Ben", "member"),
                           cleo=_person(identity_repo, "cleo@firma.ch", "Cleo", "approver"),
                           chef=_person(identity_repo, "chef@firma.ch", "Chef", "admin"))


@pytest.fixture
def store(platform_db):
    from identity import audit

    return PageStore(platform_db, audit=audit.record)


def _save(store, user, thread, d=None, person="PERS-anna"):
    d = d or draft()
    return store.save(user, person=person, thread_id=thread, draft=check_draft(d, d["digest"]))


@needs_db
class TestStore:
    def test_a_save_is_a_page_only_its_owner_sees(self, store, people):
        thread = str(uuid.uuid4())
        saved = _save(store, people.anna, thread)
        assert saved["created"] and saved["version"] == 1 and saved["status"] == "saved"
        assert [p["id"] for p in store.list_for(people.anna)] == [saved["id"]]
        assert store.list_for(people.ben) == [] and store.view(saved["view_id"], people.ben) is None
        view = store.view(saved["view_id"], people.anna)
        assert view.manifest.id == saved["view_id"] and view.manifest.title["de"] == "Flüsse"
        with pytest.raises(PageNotFound):
            store.get(saved["id"], people.ben)

    def test_the_same_thread_saves_versions_and_the_same_digest_once(self, store, people):
        thread = str(uuid.uuid4())
        first = _save(store, people.anna, thread)
        again = _save(store, people.anna, thread)
        assert again["id"] == first["id"] and again["version"] == 1 and not again["new_version"]
        second = _save(store, people.anna, thread, draft(files={**FILES, "app.js": "knovas.ready(); // v2"}))
        assert second["id"] == first["id"] and second["version"] == 2
        assert [v["version"] for v in store.versions(first["id"], people.anna)] == [2, 1]
        other = _save(store, people.anna, str(uuid.uuid4()))
        assert other["id"] != first["id"]

    def test_roll_back(self, store, people):
        thread = str(uuid.uuid4())
        page = _save(store, people.anna, thread)
        _save(store, people.anna, thread, draft(files={**FILES, "app.js": "v2();"}))
        assert store.roll_back(page["id"], people.anna, 1)["current_version"] == 1
        assert "knovas.ready();" in store.view(page["view_id"], people.anna).files["app.js"].data.decode()
        with pytest.raises(PageNotFound):
            store.roll_back(page["id"], people.anna, 9)
        with pytest.raises(PageNotFound):
            store.roll_back(page["id"], people.ben, 1)

    def test_sharing_is_approved_per_version_by_an_admin(self, store, people, platform_db):
        thread = str(uuid.uuid4())
        page = _save(store, people.anna, thread)
        with pytest.raises(PageInvalid):
            store.request_share(page["id"], people.anna, [])
        asked = store.request_share(page["id"], people.anna, ["member"])
        assert asked["share_request_version"] == 1 and store.list_for(people.ben) == []
        assert [p["id"] for p in store.share_requests(people.chef)] == [page["id"]]
        with pytest.raises(PageForbidden):
            store.share_requests(people.anna)
        with pytest.raises(PageForbidden):
            store.decide_share(page["id"], people.anna, approve=True, version=1, roles=["member"])
        assert store.view(page["view_id"], people.chef) is not None          # the admin previews what they approve
        with pytest.raises(PageInvalid):
            store.decide_share(page["id"], people.chef, approve=True, version=2, roles=["member"])
        shared = store.decide_share(page["id"], people.chef, approve=True, version=1, roles=["member"])
        assert shared["status"] == "shared" and shared["shared_roles"] == ["member"]
        assert [p["id"] for p in store.list_for(people.ben)] == [page["id"]]
        assert store.list_for(people.cleo) == []                              # another role sees nothing
        # The owner saves version 2: Ben still sees version 1, exactly what was approved.
        _save(store, people.anna, thread, draft(files={**FILES, "app.js": "v2();"}))
        assert store.view(page["view_id"], people.ben).files["app.js"].data.decode() == "knovas.ready();"
        assert store.view(page["view_id"], people.anna).files["app.js"].data.decode() == "v2();"
        assert store.unshare(page["id"], people.anna)["status"] == "saved"
        assert store.list_for(people.ben) == []
        from identity import audit

        actions = [r["action"] for r in audit.recent(platform_db) if r["action"].startswith("page.")]
        assert {"page.saved", "page.share_requested", "page.share_approved", "page.unshared"} <= set(actions)

    def test_an_approval_is_bound_to_the_roles_the_admin_saw(self, store, people):
        page = _save(store, people.anna, str(uuid.uuid4()))
        store.request_share(page["id"], people.anna, ["member"])
        # The admin looks at "version 1 for member"; meanwhile the owner widens the same version's request.
        store.request_share(page["id"], people.anna, ["member", "approver"])
        for seen in (["member"], None, [], "member"):
            with pytest.raises(PageInvalid):
                store.decide_share(page["id"], people.chef, approve=True, version=1, roles=seen)
        assert store.get(page["id"], people.anna)["status"] == "saved"
        assert store.list_for(people.cleo) == []
        shared = store.decide_share(page["id"], people.chef, approve=True, version=1, roles=["approver", "member"])
        assert shared["shared_roles"] == ["approver", "member"]

    def test_a_declined_request_shares_nothing(self, store, people):
        page = _save(store, people.anna, str(uuid.uuid4()))
        store.request_share(page["id"], people.anna, ["member"])
        declined = store.decide_share(page["id"], people.chef, approve=False, version=1)
        assert declined["share_request_version"] is None and declined["status"] == "saved"
        assert store.list_for(people.ben) == []

    def test_retired_is_seen_by_nobody_and_saves_no_more(self, store, people):
        thread = str(uuid.uuid4())
        page = _save(store, people.anna, thread)
        store.request_share(page["id"], people.anna, ["member"])
        store.decide_share(page["id"], people.chef, approve=True, version=1, roles=["member"])
        with pytest.raises(PageForbidden):
            store.retire(page["id"], people.ben)
        assert store.retire(page["id"], people.anna)["status"] == "retired"
        assert store.list_for(people.anna) == [] and store.list_for(people.ben) == []
        assert store.view(page["view_id"], people.anna) is None
        with pytest.raises(PageForbidden):
            _save(store, people.anna, thread, draft(files={**FILES, "app.js": "v2();"}))


# ── the Brain's Page node ─────────────────────────────────────────────────────

def _core():
    from test_approved_writes import FakeCore

    core = FakeCore()
    for name in ("Page", "Person", "Agent"):
        core.types[name] = f"t-{name.lower()}"
        core.schema[f"t-{name.lower()}"] = {}
    core.add_node("Person", "PERS-anna")
    return core


def _writes(core):
    from agents_view.approved_writes import ApprovedWrites, CoreGraph

    return lambda: ApprovedWrites(CoreGraph(core), writer="PERS-anna")


@needs_db
class TestBrain:
    def test_the_page_node_is_written_as_the_person_with_owner_and_agent(self, store, people):
        core = _core()
        core.add_node("Agent", AGENT)
        page = _save(store, people.anna, str(uuid.uuid4()))
        assert record_in_brain(store, page["id"], _writes(core)) == {"status": "applied"}
        nid = core.node_by_key(page["brain_key"])
        facts = core.open_facts(nid)
        assert facts["status"] == "saved" and facts["version"] == "1" and facts["bundle_sha256"] == DIGEST
        assert facts["reads"] == "DataFlow: key, name" and facts["platform_page"] == page["id"]
        relations = {e["relation"] for e in core.edges.values()}
        assert {"owned_by", "coded_by"} <= relations
        assert store.get(page["id"], people.anna)["brain_written"] is True

    def test_a_new_version_updates_the_node(self, store, people):
        core = _core()
        core.add_node("Agent", AGENT)
        thread = str(uuid.uuid4())
        page = _save(store, people.anna, thread)
        record_in_brain(store, page["id"], _writes(core))
        _save(store, people.anna, thread, draft(files={**FILES, "app.js": "v2();"}))
        assert store.get(page["id"], people.anna)["brain_written"] is False
        writes, started = _writes(core), []
        assert record_in_brain(store, page["id"], lambda: started.append(1) or writes())["status"] == "applied"
        assert started == [1]                            # its three change sets share one budget of waits
        facts = core.open_facts(core.node_by_key(page["brain_key"]))
        assert facts["version"] == "2" and facts["bundle_sha256"] != DIGEST

    def test_an_agent_the_person_cannot_see_does_not_stop_the_page(self, store, people):
        core = _core()                                   # no Agent node
        page = _save(store, people.anna, str(uuid.uuid4()))
        out = record_in_brain(store, page["id"], _writes(core))
        assert out == {"status": "applied", "coded_by": "node_missing"}
        assert core.node_by_key(page["brain_key"]) is not None


# ── the save on the card ──────────────────────────────────────────────────────

class _Conn:
    """The fixture's connection for code that closes what it opens."""

    def __init__(self, conn):
        self._conn = conn

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)


@needs_db
class TestSaveRoute:
    Q = str(uuid.uuid4())

    def app(self, platform_db, user, *, card_digest=DIGEST, served=None):
        from flask import Flask

        from test_agents_view import SRC, FakeApi, FakeStarts, tokens
        from test_approved_writes import BrainAndCore
        from web_interface.agents_view_routes import install_agents_view

        thread = str(uuid.uuid4())
        core = BrainAndCore()
        for name in ("Page", "Agent"):
            core.types[name] = f"t-{name.lower()}"
            core.schema[f"t-{name.lower()}"] = {}
        core.types["Person"] = "t-person"
        core.schema["t-person"] = {}
        core.add_node("Person", "PERS-anna")
        core.add_node("Agent", AGENT)
        view = {"open_question": {"kind": "page_review", "question_id": self.Q, "page": card_digest,
                                  "title": "Flüsse"}}
        api = FakeApi({("GET", f"/threads/{thread}"): (200, view),
                       ("GET", f"/threads/{thread}/pages/{DIGEST}"): (200, served or draft()),
                       ("POST", f"/threads/{thread}/answer"): (200, {"state": "queued"})}, core)
        flask_app = Flask(__name__, template_folder=str(SRC / "web_interface" / "templates"))
        flask_app.config["TESTING"] = True
        state = install_agents_view(flask_app, gate=SimpleNamespace(current_user=lambda: user), api_client=api,
                                    tokens=tokens(), page_context=dict, connect=lambda: _Conn(platform_db),
                                    environ={"AGENTS_VIEW_ENABLED": "true"}, starts=FakeStarts())
        state["grant_job"].stop()
        return flask_app.test_client(), api, core, thread

    @staticmethod
    def anna(identity_repo):
        user = _person(identity_repo, "anna@firma.ch", "Anna", "member")
        return user

    def test_save_stores_exactly_the_reviewed_page_and_relays_the_outcome(self, platform_db, identity_repo):
        anna = self.anna(identity_repo)
        client, api, core, thread = self.app(platform_db, anna)
        r = client.post(f"/ki-threads/api/threads/{thread}/answer",
                        json={"question_id": self.Q, "save": True, "digest": DIGEST})
        assert r.status_code == 200, r.get_data(as_text=True)
        body = r.get_json()["page"]
        assert body["status"] == "saved" and body["version"] == 1 and body["brain"] == {"status": "applied"}
        sent = [kw["json"] for m, _, kw in api.sent if m == "POST"][0]
        assert sent["outcome"] == {"status": "saved", "page_id": body["page_id"], "version": 1}
        assert sent["save"] is True and sent["digest"] == DIGEST and not any(k.startswith("_") for k in sent)
        page = PageStore(platform_db).get(body["page_id"], anna)
        assert page["owner_person"] == "PERS-anna" and page["thread_id"] == thread
        assert core.node_by_key(page["brain_key"]) is not None

    def test_another_digest_saves_nothing(self, platform_db, identity_repo):
        anna = self.anna(identity_repo)
        client, api, core, thread = self.app(platform_db, anna, card_digest="1" * 64)
        r = client.post(f"/ki-threads/api/threads/{thread}/answer",
                        json={"question_id": self.Q, "save": True, "digest": DIGEST})
        assert r.status_code == 409 and r.get_json()["reason"] == "digest_mismatch"
        assert PageStore(platform_db).list_for(anna) == [] and not [s for s in api.sent if s[0] == "POST"]

    def test_a_draft_that_does_not_match_its_digest_is_refused_and_the_thread_learns_it(
            self, platform_db, identity_repo):
        anna = self.anna(identity_repo)
        client, api, core, thread = self.app(platform_db, anna, served=draft(files={**FILES, "app.js": "x();"}))
        r = client.post(f"/ki-threads/api/threads/{thread}/answer",
                        json={"question_id": self.Q, "save": True, "digest": DIGEST})
        assert r.status_code == 200
        sent = [kw["json"] for m, _, kw in api.sent if m == "POST"][0]
        assert sent["outcome"] == {"status": "refused", "reason": "page_invalid"}
        assert PageStore(platform_db).list_for(anna) == []

    def test_asking_for_changes_saves_nothing(self, platform_db, identity_repo):
        anna = self.anna(identity_repo)
        client, api, core, thread = self.app(platform_db, anna)
        r = client.post(f"/ki-threads/api/threads/{thread}/answer",
                        json={"question_id": self.Q, "save": False, "answer": "Bitte grösser"})
        assert r.status_code == 200
        sent = [kw["json"] for m, _, kw in api.sent if m == "POST"][0]
        assert sent == {"question_id": self.Q, "save": False, "answer": "Bitte grösser"}
        assert PageStore(platform_db).list_for(anna) == []


# ── the custom views' routes ──────────────────────────────────────────────────

@needs_db
class TestViewRoutes:
    @pytest.fixture
    def make(self, platform_db, tmp_path, monkeypatch):
        from custom_views_app import identity_app, views_folder

        monkeypatch.setattr("custom_views.budget._shared", {})
        folder = views_folder(tmp_path, monkeypatch)

        def make(load_draft=None):
            app = identity_app(platform_db, tmp_path, monkeypatch, folder, pages_enabled="true")
            core = _core()
            core.add_node("Agent", AGENT)
            from agents_view.approved_writes import ApprovedWrites, CoreGraph

            app.extensions["agents_view"] = {
                "load_draft": load_draft or (lambda user, thread_id, digest_: draft()),
                "person_key": lambda user: "PERS-anna",
                "brain_writes": lambda key: ApprovedWrites(CoreGraph(core), writer=key)}
            for endpoint in ("ki_threads", "ki_zugaenge"):              # the sidebar links of the thread view
                app.add_url_rule(f"/{endpoint}", endpoint, lambda: "")
            return app
        return make

    def test_a_page_is_a_view_for_its_owner_only(self, make, platform_db, identity_repo):
        from conftest import _signed_in

        anna = _person(identity_repo, "anna@firma.ch", "Anna", "member")
        ben = _person(identity_repo, "ben@firma.ch", "Ben", "member")
        page = _save(PageStore(platform_db), anna, str(uuid.uuid4()))
        app = make()
        mine = _signed_in(app, anna.email)
        listed = mine.get("/api/custom-views").get_json()["views"]
        assert {"id": page["view_id"], "title": {"de": "Flüsse", "en": "Flüsse"}, "description": None,
                "page": True} in listed
        doc = mine.get(f"/api/custom-views/{page['view_id']}/document", headers={"Sec-Fetch-Dest": "empty"})
        assert doc.status_code == 200 and "knovas.ready();" in doc.get_json()["html"]
        assert doc.get_json()["links"] == []
        assert mine.get("/api/pages").get_json()["pages"][0]["id"] == page["id"]
        assert mine.get("/seiten").status_code == 200
        other = _signed_in(app, ben.email)
        assert other.get(f"/api/custom-views/{page['view_id']}/document",
                         headers={"Sec-Fetch-Dest": "empty"}).status_code == 404
        assert other.get("/api/pages").get_json()["pages"] == []

    def test_a_draft_under_review_is_a_preview_for_the_person(self, make, identity_repo):
        from conftest import _signed_in

        anna = _person(identity_repo, "anna@firma.ch", "Anna", "member")
        thread = str(uuid.uuid4())
        client = _signed_in(make(), anna.email)
        view_id = draft_view_id(thread, DIGEST)
        page = client.get(f"/custom-views/{view_id}")
        assert page.status_code == 200 and "Vorschau: Flüsse" in page.get_data(as_text=True)
        doc = client.get(f"/api/custom-views/{view_id}/document", headers={"Sec-Fetch-Dest": "empty"})
        assert doc.status_code == 200 and "knovas.ready();" in doc.get_json()["html"]
        assert client.get(f"/api/custom-views/{draft_view_id(thread, '2' * 64)}/document",
                          headers={"Sec-Fetch-Dest": "empty"}).status_code == 404

    def test_the_library_shares_and_records(self, make, platform_db, identity_repo):
        from conftest import _signed_in

        anna = _person(identity_repo, "anna@firma.ch", "Anna", "member")
        chef = _person(identity_repo, "chef@firma.ch", "Chef", "admin")
        page = _save(PageStore(platform_db), anna, str(uuid.uuid4()))
        app = make()
        mine = _signed_in(app, anna.email)
        r = mine.post(f"/api/pages/{page['id']}/share", json={"roles": ["member"]})
        assert r.status_code == 200 and r.get_json()["share_request_version"] == 1
        admin = _signed_in(app, chef.email)
        assert [p["id"] for p in admin.get("/api/pages").get_json()["requests"]] == [page["id"]]
        assert mine.post(f"/api/pages/{page['id']}/decide", json={"approve": True, "version": 1, "roles": ["member"]}).status_code == 403
        decided = admin.post(f"/api/pages/{page['id']}/decide", json={"approve": True, "version": 1, "roles": ["member"]})
        assert decided.status_code == 200 and decided.get_json()["status"] == "shared"
        assert decided.get_json()["brain"]["status"] == "applied"
        assert mine.post(f"/api/pages/{page['id']}/rollback", json={"version": 7}).status_code == 404

    def test_pages_off_keeps_every_address_away(self, platform_db, tmp_path, monkeypatch, identity_repo):
        from conftest import _signed_in
        from custom_views_app import identity_app, views_folder

        folder = views_folder(tmp_path, monkeypatch)
        anna = _person(identity_repo, "anna@firma.ch", "Anna", "member")
        app = identity_app(platform_db, tmp_path, monkeypatch, folder)
        client = _signed_in(app, anna.email)
        assert client.get("/api/pages").status_code == 404
        assert client.get(f"/api/custom-views/{draft_view_id(str(uuid.uuid4()), DIGEST)}/document",
                          headers={"Sec-Fetch-Dest": "empty"}).status_code == 404


# ── the page kit's example ────────────────────────────────────────────────────

def test_the_example_page_is_a_valid_page_bundle():
    import json
    from pathlib import Path

    folder = Path(__file__).resolve().parents[3] / "examples" / "pages" / "datenfluesse"
    manifest = json.loads((folder / "view.json").read_text(encoding="utf-8"))
    files = {name: (folder / name).read_text(encoding="utf-8")
             for name in (manifest["entry"], *manifest["scripts"], *manifest["styles"])}
    view = build_view("page-example", manifest, files)
    assert view.manifest.reads["DataFlow"][0] == "key" and manifest["roles"] == []
    for name, text in files.items():
        if name.endswith(".js"):
            assert ".innerHTML" not in text and "fetch(" not in text and "http" not in text
