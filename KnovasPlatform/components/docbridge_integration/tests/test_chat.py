"""SS-1242 (E11 M1, C7-C10) and SS-1239 O13: the AI center chat on the Platform (web_interface/chat_routes.py),
the admin claim on the caller token, the model offers for administrators, and the grants for an orchestrator's
children (agents_view/grants.py, DEC-0102 D10). The Agents service and the Core are fakes: nothing leaves the
process. Test plan ids: T-UI-*, T-PROJ-*, T-PW-1, T-PW-4, T-UI-CARD-*, T-GR-*.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_agents_view import ANNA, BRAIN, THREAD, FakeAgents, FakeApi, FakeBrain, FakeStarts, FakeUsers, decode, \
    make_app, tokens

SRC = Path(__file__).resolve().parents[1] / "src"
ADMIN = SimpleNamespace(id="acc-9", email="anna@firma.ch", is_active=True, roles=frozenset({"admin"}))
ON = {"PLATFORM_CHAT_ENABLED": "true"}


def chat_app(api, user, env=None, starts=None):
    return make_app(api, user, env={**ON, **(env or {})}, starts=starts)


# ── switch and page (T-UI-*) ───────────────────────────────────────────────────

class TestPage:
    def test_off_means_404(self):
        app = make_app(FakeApi({}, BRAIN), ANNA)
        assert app.test_client().get("/chat").status_code == 404
        assert app.test_client().get("/chat/api/projects").status_code == 404

    def test_page_has_csp_and_no_admin_picker_for_a_person(self):
        r = chat_app(FakeApi({}, BRAIN), ANNA).test_client().get("/chat")
        assert r.status_code == 200
        csp = r.headers["Content-Security-Policy"]
        assert "img-src 'self' data:" in csp and "connect-src 'self'" in csp and "form-action 'self'" in csp
        html = r.get_data(as_text=True)
        assert 'data-admin="false"' in html and "js/chat.js" in html and "js/ki_cards.js" in html

    def test_admin_sees_the_picker_flag(self):
        html = chat_app(FakeApi({}, BRAIN), ADMIN).test_client().get("/chat").get_data(as_text=True)
        assert 'data-admin="true"' in html

    def test_nobody_signed_in_is_404(self):
        assert chat_app(FakeApi({}, BRAIN), None).test_client().get("/chat").status_code == 404

    def test_account_without_person_is_told_so(self):
        html = chat_app(FakeApi({}, FakeBrain([])), ANNA).test_client().get("/chat").get_data(as_text=True)
        assert "keiner Person im Brain" in html and "js/chat.js" not in html


# ── projects (C8, T-PROJ-*) ────────────────────────────────────────────────────

class WritableBrain(FakeBrain):
    def __init__(self, *a, fail_fact=None, **kw):
        super().__init__(*a, **kw)
        self.created, self.facts_written, self.deleted, self.fail_fact = [], [], [], fail_fact

    def graph_schema(self, type_id, include_deprecated=False):
        return [{"id": f"a-{n}", "name": n} for n in ("key", "status", "created_by", "created_on")]

    def graph_create_node(self, name, node_type_id=None):
        self.created.append((name, node_type_id))
        return {"id": "new-node"}

    def graph_add_fact(self, node_id, *, attribute_id, value):
        if attribute_id == self.fail_fact:
            return None
        self.facts_written.append((node_id, attribute_id, value))
        return {"id": "f"}

    def graph_delete_node(self, node_id):
        self.deleted.append(node_id)
        return {}


class TestProjects:
    def test_list_is_the_persons_own(self):
        brain = FakeBrain([("anna@firma.ch", "PERS-anna")], [("PROJ-a", "PERS-anna", "active"),
                                                             ("PROJ-b", "PERS-bob", "active")])
        r = chat_app(FakeApi({}, brain), ANNA).test_client().get("/chat/api/projects")
        assert r.status_code == 200 and [p["key"] for p in r.get_json()["projects"]] == ["PROJ-a"]

    def test_new_project_is_written_as_the_person(self):
        brain = WritableBrain([("anna@firma.ch", "PERS-anna")])
        r = chat_app(FakeApi({}, brain), ANNA).test_client().post("/chat/api/projects",
                                                                  json={"name": "Mandat Müller AG"})
        assert r.status_code == 201
        body = r.get_json()
        assert body["key"].startswith("PROJ-mandat-muller-ag-") and body["status"] == "active"
        assert brain.created == [("Mandat Müller AG", "t-project")]
        written = {a: v for _, a, v in brain.facts_written}
        assert written["a-created_by"] == "PERS-anna" and written["a-status"] == "active"
        assert written["a-key"] == body["key"] and len(written["a-created_on"]) == 10

    def test_a_refused_fact_removes_the_node_again(self):
        brain = WritableBrain([("anna@firma.ch", "PERS-anna")], fail_fact="a-created_by")
        r = chat_app(FakeApi({}, brain), ANNA).test_client().post("/chat/api/projects", json={"name": "X"})
        assert r.status_code == 502 and brain.deleted == ["new-node"]

    @pytest.mark.parametrize("name", ["", "   ", "x" * 121, 5])
    def test_name_is_checked(self, name):
        brain = WritableBrain([("anna@firma.ch", "PERS-anna")])
        r = chat_app(FakeApi({}, brain), ANNA).test_client().post("/chat/api/projects", json={"name": name})
        assert r.status_code == 422 and brain.created == []

    def test_key_pattern(self):
        from web_interface.chat_routes import project_key
        import re

        for name in ("Ärger & Co", "!!!", "a" * 200):
            assert re.match(r"^PROJ-[a-z0-9-]+$", project_key(name))
        assert project_key("!!!", token="abc123") == "PROJ-projekt-abc123"


# ── threads, messages, models (C9, T-PW-1, T-PW-4) ────────────────────────────

class TestWiring:
    def test_start_a_chat_relays_kind_and_records_the_start(self):
        tid = str(uuid.uuid4())
        api = FakeApi({("POST", "/threads"): (201, {"id": tid, "state": "queued", "kind": "orch"})}, BRAIN)
        starts = FakeStarts()
        r = chat_app(api, ANNA, starts=starts).test_client().post(
            "/chat/api/threads", json={"project": "PROJ-a", "kind": "orch", "goal": "Hallo", "model": "MODEL-x",
                                       "effort": "high", "access_groups": ["g"]})
        assert r.status_code == 201
        sent = api.sent[0][2]["json"]
        assert sent == {"project": "PROJ-a", "kind": "orch", "goal": "Hallo"}      # a person picks no model
        assert starts.pair(tid) == ("acc-1", "PERS-anna")

    def test_admin_may_pick_model_and_effort(self):
        api = FakeApi({("POST", "/threads"): (201, {"id": THREAD, "state": "queued", "kind": "chat"})}, BRAIN)
        chat_app(api, ADMIN).test_client().post("/chat/api/threads", json={"project": "PROJ-a", "kind": "chat",
                                                                            "goal": "x", "model": "MODEL-x",
                                                                            "effort": "high"})
        assert api.sent[0][2]["json"]["model"] == "MODEL-x" and api.sent[0][2]["json"]["effort"] == "high"
        _, p = decode(api.sent[0][2]["headers"]["X-Knovas-Caller"])
        assert "adm" not in p                                  # a start needs no admin claim

    def test_unknown_kind_is_refused(self):
        api = FakeApi({}, BRAIN)
        r = chat_app(api, ANNA).test_client().post("/chat/api/threads", json={"project": "PROJ-a", "kind": "root"})
        assert r.status_code == 422 and api.sent == []

    def test_message_relays_seen_question_and_signs_the_grant(self):
        api = FakeApi({("POST", f"/threads/{THREAD}/messages"): (202, {"message_id": "m1", "state": "queued"}),
                       ("PUT", f"/threads/{THREAD}/grant"): (204, {})}, BRAIN)
        starts = FakeStarts()
        starts.record(THREAD, "acc-1", "PERS-anna")
        app = chat_app(api, ANNA, starts=starts)
        q = str(uuid.uuid4())
        r = app.test_client().post(f"/chat/api/threads/{THREAD}/messages",
                                   json={"text": "Und weiter?", "seen_question_id": q, "person": "PERS-boss"})
        assert r.status_code == 202
        method, endpoint, kw = api.sent[0]
        assert (method, endpoint) == ("POST", "/agents/v1/threads/{id}/messages")
        assert kw["json"] == {"text": "Und weiter?", "seen_question_id": q}     # never a person from the body

    def test_a_chats_grant_names_the_orchestrator(self, monkeypatch):  # AIC-E11, SS-1242: 11 of 19 PUTs refused
        import identity.users
        from identity.agents_caller import ORCHESTRATOR_AGENT

        monkeypatch.setattr(identity.users, "UserRepository", lambda conn: FakeUsers({}, {"acc-1": ("g1",)}))

        api = FakeApi({("POST", f"/threads/{THREAD}/messages"): (202, {"message_id": "m1", "state": "queued"}),
                       ("GET", f"/threads/{THREAD}"): (200, {"id": THREAD, "kind": "orch"}),
                       ("PUT", f"/threads/{THREAD}/grant"): (204, {})}, BRAIN)
        starts = FakeStarts()
        starts.record(THREAD, "acc-1", "PERS-anna")
        chat_app(api, ANNA, starts=starts).test_client().post(f"/chat/api/threads/{THREAD}/messages",
                                                               json={"text": "Weiter", "kind": "task"})
        (put,) = [kw for m, _, kw in api.sent if m == "PUT"]
        assert decode(put["json"]["grant"])[1]["act"] == {"agent": ORCHESTRATOR_AGENT}

    @pytest.mark.parametrize("text", ["", "  ", "x" * 8001, None])
    def test_message_text_is_checked(self, text):
        api = FakeApi({}, BRAIN)
        r = chat_app(api, ANNA).test_client().post(f"/chat/api/threads/{THREAD}/messages", json={"text": text})
        assert r.status_code == 422 and api.sent == []

    def test_refusals_in_german(self):
        api = FakeApi({("POST", f"/threads/{THREAD}/messages"): (409, {"reason": "card_needs_answer"})}, BRAIN)
        r = chat_app(api, ANNA).test_client().post(f"/chat/api/threads/{THREAD}/messages", json={"text": "x"})
        assert r.status_code == 409 and "Karte" in r.get_json()["text"]

    def test_model_change_is_for_admins_only_and_carries_the_claim(self):
        api = FakeApi({("PATCH", f"/threads/{THREAD}/model"): (200, {"model": "MODEL-x"})}, BRAIN)
        assert chat_app(api, ANNA).test_client().patch(f"/chat/api/threads/{THREAD}/model",
                                                       json={"model": "MODEL-x"}).status_code == 404
        assert api.sent == []
        r = chat_app(api, ADMIN).test_client().patch(f"/chat/api/threads/{THREAD}/model",
                                                     json={"model": "MODEL-x", "effort": "low"})
        assert r.status_code == 200
        _, p = decode(api.sent[0][2]["headers"]["X-Knovas-Caller"])
        assert p["adm"] is True and api.sent[0][2]["json"] == {"model": "MODEL-x", "effort": "low"}

    def test_models_list_is_relayed(self):
        api = FakeApi({("GET", "/models"): (200, {"models": [{"key": "MODEL-x", "efforts": ["low"]}]})}, BRAIN)
        r = chat_app(api, ANNA).test_client().get("/chat/api/models")
        assert r.status_code == 200 and r.get_json()["models"][0]["efforts"] == ["low"]


# ── offers for administrators (Siran, 10 Dec 2026) ────────────────────────────

class TestOffers:
    def test_a_person_gets_404_and_nothing_is_sent(self):
        api = FakeApi({}, BRAIN)
        client = chat_app(api, ANNA).test_client()
        assert client.get("/chat/api/admin/offers").status_code == 404
        assert client.post("/chat/api/admin/offers", json={"model": "m"}).status_code == 404
        assert client.get("/ki-modelle").status_code == 404
        assert api.sent == []

    def test_admin_adds_an_offer_with_the_claim_and_only_its_fields(self):
        api = FakeApi({("POST", "/admin/offers"): (201, {"id": "o1", "key": "MODEL-x"})}, BRAIN)
        r = chat_app(api, ADMIN).test_client().post("/chat/api/admin/offers", json={
            "provider": "anthropic", "url": "https://api.anthropic.com", "model": "claude-opus-5-5", "key": "sk-xxxx",
            "efforts": ["low", "high"], "default_effort": "high", "notes": "stark im Planen", "price_in": 5,
            "price_out": 25, "max_tokens": 8192, "is_default": True, "tenant": "other"})
        assert r.status_code == 201
        sent = api.sent[0][2]
        assert "tenant" not in sent["json"] and sent["json"]["efforts"] == ["low", "high"]
        assert decode(sent["headers"]["X-Knovas-Caller"])[1]["adm"] is True

    def test_admin_page_renders(self):
        r = chat_app(FakeApi({}, BRAIN), ADMIN).test_client().get("/ki-modelle")
        assert r.status_code == 200 and "js/ki_modelle.js" in r.get_data(as_text=True)

    def test_delete_needs_a_uuid(self):
        api = FakeApi({}, BRAIN)
        assert chat_app(api, ADMIN).test_client().delete("/chat/api/admin/offers/abc").status_code == 404


# ── grants for the orchestrator's children (O13, DEC-0102 D10, T-GR-*) ─────────

class LinkAgents(FakeAgents):
    """Due list, and the thread rows the job reads back as the person."""

    def __init__(self, due, rows):
        super().__init__(due)
        self.rows = rows

    def call(self, method, path, *, token, body=None, params=None, etag=None, template=""):
        if method == "GET" and template == "/threads/{id}":
            self.calls.append((method, path, token, body))
            row = self.rows.get(path.rsplit("/", 1)[1])
            return (200, row, None) if row else (404, {"reason": "not_found"}, None)
        return super().call(method, path, token=token, body=body, params=params, etag=etag, template=template)


USERS = FakeUsers({"acc-1": SimpleNamespace(id="acc-1", is_active=True, roles=frozenset())}, {"acc-1": ("g1",)})


class TestChildGrants:
    def setup_method(self):
        self.orch, self.child, self.grandchild, self.other = (str(uuid.uuid4()) for _ in range(4))
        self.pairs = {self.orch: ("acc-1", "PERS-anna")}

    def run(self, due, rows, children=True):
        from agents_view.grants import renew_once

        agents = LinkAgents(due, rows)
        counts = renew_once(agents=agents, tokens=tokens(), users=lambda: USERS, started=self.pairs.get,
                            children=children)
        return counts, agents

    def test_a_child_of_a_thread_started_here_gets_a_grant(self):
        counts, agents = self.run([{"id": self.child, "person": "PERS-anna", "account": "acc-1"}],
                                  {self.child: {"id": self.child, "started_by": self.orch}})
        assert counts["sent"] == 1
        get = [c for c in agents.calls if c[0] == "GET" and c[1].endswith(self.child)][0]
        assert decode(get[2])[1]["prs"] == "PERS-anna"        # the link is read as the person
        (put,) = [c for c in agents.calls if c[0] == "PUT"]
        assert decode(put[3]["grant"])[1]["thr"] == self.child

    def test_handed_over_orchestrator_counts_like_a_child(self):
        counts, _ = self.run([{"id": self.child, "person": "PERS-anna", "account": "acc-1"}],
                             {self.child: {"id": self.child, "started_by": None, "handed_from": self.orch}})
        assert counts["sent"] == 1

    def test_off_signs_nothing_for_children(self):
        counts, agents = self.run([{"id": self.child, "person": "PERS-anna", "account": "acc-1"}],
                                  {self.child: {"id": self.child, "started_by": self.orch}}, children=False)
        assert counts["sent"] == 0 and not [c for c in agents.calls if c[1].endswith(self.child) and c[0] == "GET"]

    def test_a_childs_child_gets_nothing(self):
        counts, _ = self.run([{"id": self.grandchild, "person": "PERS-anna", "account": "acc-1"}],
                             {self.grandchild: {"id": self.grandchild, "started_by": self.child},
                              self.child: {"id": self.child, "started_by": self.orch}})
        assert counts == {"due": 1, "sent": 0, "skipped": 1, "failed": 0}

    def test_another_person_or_account_gets_nothing(self):
        counts, _ = self.run([{"id": self.child, "person": "PERS-bob", "account": "acc-1"},
                              {"id": self.other, "person": "PERS-anna", "account": "acc-2"}],
                             {self.child: {"id": self.child, "started_by": self.orch},
                              self.other: {"id": self.other, "started_by": self.orch}})
        assert counts["sent"] == 0

    def test_a_row_the_person_cannot_read_or_that_names_itself_gets_nothing(self):
        counts, _ = self.run([{"id": self.child, "person": "PERS-anna", "account": "acc-1"},
                              {"id": self.other, "person": "PERS-anna", "account": "acc-1"}],
                             {self.other: {"id": self.other, "started_by": self.other}})
        assert counts["sent"] == 0

    def test_a_row_answering_for_another_id_gets_nothing(self):
        counts, _ = self.run([{"id": self.child, "person": "PERS-anna", "account": "acc-1"}],
                             {self.child: {"id": self.other, "started_by": self.orch}})
        assert counts["sent"] == 0


# ── tokens and cards ──────────────────────────────────────────────────────────

class TestAdminClaim:
    def test_caller_token_without_admin_has_no_claim(self):
        assert "adm" not in decode(tokens().caller(subject="a", person="PERS-a"))[1]

    def test_caller_token_with_admin(self):
        assert decode(tokens().caller(subject="a", person="PERS-a", admin=True))[1]["adm"] is True


class TestScripts:
    def test_cards_live_in_one_file_and_both_pages_use_it(self):
        js = SRC / "web_interface" / "static" / "js"
        cards = (js / "ki_cards.js").read_text(encoding="utf-8")
        assert "confirm_write" in cards and "'message'" in cards and "innerHTML" not in cards
        assert "KnovasCards.render" in (js / "ki_threads.js").read_text(encoding="utf-8")
        assert "KnovasCards.render" in (js / "chat.js").read_text(encoding="utf-8")
        assert "confirm_write" not in (js / "ki_threads.js").read_text(encoding="utf-8")

    def test_chat_sets_html_only_through_the_markdown_renderer(self):
        chat = (SRC / "web_interface" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        lines = [ln for ln in chat.splitlines() if "innerHTML" in ln]
        assert lines and all("KnovasMarkdown.render" in ln for ln in lines)


# ── artifacts and thread status (Siran, 12 Dec 2026) ───────────────────────────

ART = str(uuid.uuid4())
DOC = "# Bericht\n\n| Frist | Quelle |\n|---|---|\n| 3 Monate | DOC-17 |"


class TestArtifacts:
    def test_list_relays_project_and_thread(self):
        api = FakeApi({("GET", "/artifacts"): (200, {"artifacts": [{"id": ART, "title": "Bericht"}]})}, BRAIN)
        r = chat_app(api, ANNA).test_client().get(f"/chat/api/artifacts?project=PROJ-a&thread={THREAD}&person=x")
        assert r.status_code == 200 and r.get_json()["artifacts"][0]["id"] == ART
        assert api.sent[0][2]["params"] == {"project": "PROJ-a", "thread": THREAD}

    def test_show_needs_a_uuid(self):
        api = FakeApi({}, BRAIN)
        assert chat_app(api, ANNA).test_client().get("/chat/api/artifacts/nope").status_code == 404
        assert api.sent == []

    def test_edit_relays_title_content_and_version_only(self):
        api = FakeApi({("PUT", f"/artifacts/{ART}"): (200, {"id": ART, "version": 3})}, BRAIN)
        r = chat_app(api, ANNA).test_client().put(f"/chat/api/artifacts/{ART}",
                                                  json={"title": " Bericht ", "content": DOC, "version": 2,
                                                        "person": "PERS-boss"})
        assert r.status_code == 200 and r.get_json()["version"] == 3
        assert api.sent[0][1] == "/agents/v1/artifacts/{id}"
        assert api.sent[0][2]["json"] == {"title": "Bericht", "content": DOC, "version": 2}

    @pytest.mark.parametrize("body", [{"title": "", "content": DOC, "version": 1},
                                      {"title": "x" * 201, "content": DOC, "version": 1},
                                      {"title": "a", "content": " ", "version": 1},
                                      {"title": "a", "content": "x" * 200_001, "version": 1},
                                      {"title": "a", "content": DOC, "version": "1"},
                                      {"title": "a", "content": DOC, "version": True}])
    def test_edit_is_checked(self, body):
        api = FakeApi({}, BRAIN)
        assert chat_app(api, ANNA).test_client().put(f"/chat/api/artifacts/{ART}", json=body).status_code == 422
        assert api.sent == []

    def test_a_conflict_is_told_in_german(self):
        api = FakeApi({("PUT", f"/artifacts/{ART}"): (409, {"reason": "version_conflict"})}, BRAIN)
        r = chat_app(api, ANNA).test_client().put(f"/chat/api/artifacts/{ART}",
                                                  json={"title": "a", "content": DOC, "version": 1})
        assert r.status_code == 409 and "inzwischen" in r.get_json()["text"]

    def test_download_is_markdown_with_a_safe_name(self):
        api = FakeApi({("GET", f"/artifacts/{ART}"): (200, {"id": ART, "title": 'Frist "Müller" / AG', "content": DOC})},
                      BRAIN)
        r = chat_app(api, ANNA).test_client().get(f"/chat/api/artifacts/{ART}/download")
        assert r.status_code == 200 and r.mimetype == "text/markdown" and r.get_data(as_text=True) == DOC
        assert r.headers["Content-Disposition"] == 'attachment; filename="Frist-Muller-AG.md"'

    def test_thread_list_passes_the_status_filter(self):
        api = FakeApi({("GET", "/threads"): (200, {"threads": []})}, BRAIN)
        chat_app(api, ANNA).test_client().get("/chat/api/threads?status=waiting")
        assert api.sent[0][2]["params"] == {"status": "waiting"}

    def test_page_names_the_artifacts_api_and_the_editor(self):
        html = chat_app(FakeApi({}, BRAIN), ANNA).test_client().get("/chat").get_data(as_text=True)
        assert 'data-artifacts-api="/chat/api/artifacts"' in html
        assert "data-art-text" in html and "data-art-preview" in html and "data-chat-status" in html


class TestMarkdown:
    def _render(self, text):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        js = SRC / "web_interface" / "static" / "js" / "markdown.js"
        script = (f"global.window={{}};require({json.dumps(str(js))});"
                  f"process.stdout.write(window.KnovasMarkdown.render({json.dumps(text)}));")
        return subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout

    def test_tables_with_alignment_and_no_inline_style(self):
        out = self._render("| a | b |\n|:--|--:|\n| **x** | 2 |")
        assert "<table>" in out and "<th class=\"md-left\">a</th>" in out and "<td class=\"md-right\">2</td>" in out
        assert "<strong>x</strong>" in out and "style=" not in out

    def test_escapes_first_everywhere(self):
        out = self._render("<img src=x onerror=alert(1)>\n\n| <b> | c |\n|---|---|\n| <script> | d |\n\n```\n<i>\n```\n"
                           "> <u>q\n\n[x](javascript:alert(1))")
        assert "<img" not in out and "<b>" not in out and "<script>" not in out and "<i>" not in out
        assert "<u>" not in out and "javascript:" not in out and "&lt;script&gt;" in out

    def test_lists_code_quotes(self):
        out = self._render("1. eins\n2. zwei\n\n- [x] fertig\n\n```py\n**kein fett**\n```\n> Zitat\n\n---")
        assert "<ol><li>eins</li><li>zwei</li></ol>" in out and "md-task" in out
        assert "<pre><code data-lang=\"py\">**kein fett**</code></pre>" in out
        assert "<blockquote>Zitat</blockquote>" in out and "<hr>" in out


class TestSentQuestionStaysVisible:
    """16 Dec 2026 (Siran: "the question I post still disappears after posting before I get an answer"). The agents
    service delivers a message as a ``user_message`` step without raising ``steps`` (only model steps count), so the
    thread view drops it from ``messages`` while the transcript the screen holds does not show it yet."""

    def _call(self, fn, *args):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        js = SRC / "web_interface" / "static" / "js" / "chat_echo.js"
        call = ",".join(json.dumps(a) for a in args)
        script = (f"global.window={{}};require({json.dumps(str(js))});"
                  f"process.stdout.write(JSON.stringify(window.KnovasChatEcho.{fn}({call})));")
        return json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)

    def test_a_message_that_left_the_queue_reloads_the_transcript(self):
        assert self._call("queueLeft", ["m1"], [{"id": "m1"}]) is False
        assert self._call("queueLeft", ["m1"], []) is True
        assert self._call("queueLeft", ["m1", "m2"], [{"id": "m2"}, {"id": "m3"}]) is True
        assert self._call("queueLeft", [], [{"id": "m3"}]) is False

    def test_queued_message_keeps_the_echo_but_is_drawn_by_the_queue(self):
        thread = {"kind": "orch", "messages": [{"id": "m1", "text": "Wie gross ist Arvenhof?"}]}
        assert self._call("echoState", "Wie gross ist Arvenhof?", [], thread) == "queued"

    def test_delivered_but_not_yet_in_the_transcript_shows_the_echo(self):
        # the bug: the queue no longer has it and the screen's transcript does not yet
        thread = {"kind": "orch", "goal": "Hallo", "messages": []}
        steps = [{"kind": "model_turn", "text": "Hallo zurueck"}]
        assert self._call("echoState", "Wie gross ist Arvenhof?", steps, thread) == "show"

    def test_echo_ends_once_the_transcript_or_the_goal_shows_it(self):
        steps = [{"kind": "user_message", "from": "person", "text": "Vorspann\n\nWie gross ist Arvenhof?"}]
        assert self._call("echoState", "Wie gross ist Arvenhof?", steps, {"kind": "orch", "messages": []}) == "done"
        thread = {"kind": "orch", "goal": "Wie gross ist Arvenhof?", "messages": []}
        assert self._call("echoState", "Wie gross ist Arvenhof?", [], thread) == "done"

    def test_the_chats_first_question_is_its_goal(self):
        assert self._call("personGoal", {"kind": "orch", "goal": "Erste Frage"}) == "Erste Frage"
        assert self._call("personGoal", {"kind": "chat", "goal": "Erste Frage"}) == "Erste Frage"
        assert self._call("personGoal", {"kind": "task", "goal": "Ziel"}) is None
        assert self._call("personGoal", {"kind": "orch", "goal": "Uebergabe", "handed_from": "x"}) is None
        assert self._call("personGoal", {"kind": "orch", "goal": "Kind", "started_by": "x"}) is None
        assert self._call("personGoal", {"kind": "orch", "goal": ""}) is None

    def test_page_loads_the_helper_before_the_chat(self):
        html = (SRC / "web_interface" / "templates" / "chat.html").read_text(encoding="utf-8")
        assert html.index("filename='js/chat_echo.js'") < html.index("filename='js/chat.js'")


class TestWaitingIsShown:
    """17 Dec 2026: a chat sat on «startet …» while the Brain failed one read and the agents loop retried it. The
    agents service now says what a queued thread waits for (``waiting_for``) and ends it with that code (KB #678)."""

    def test_every_wait_code_of_the_agents_service_has_words(self):
        js = (SRC / "web_interface" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        for code in ("brain_unavailable", "brain_busy", "broker_unavailable", "tools_unavailable"):
            assert code + ":" in js
        assert js.count("waitingText(t) || 'startet …'") == 2 and "t.waiting_for" in js


class TestTheTurnMovedOnWhileTyping:
    """T-WAKE-7 (SS-1561, SS-1239 R9): a child's result wakes the orchestrator and closes its turn card while the person
    types. The agents service refuses the message with 409 ``question_changed``; the chat reads the thread again and
    sends the message once more, to the turn that is open now. Runs the page's own ``send`` in node."""

    OLD, NEW = str(uuid.uuid4()), str(uuid.uuid4())
    CHANGED = {"status": 409, "data": {"reason": "question_changed", "text": "Die Frage hat sich geändert."}}
    TAKEN = {"status": 202, "data": {"message_id": "m1"}}

    def _send(self, posts, thread):
        import json
        import re
        import shutil
        import subprocess

        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        js = (SRC / "web_interface" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        real = "".join(re.search(rf"^    function {name}\(.*\n", js, re.M).group(0) for name in ("cardOf", "cUrl", "tUrl"))
        real += re.search(r"^    function send\(.*?^    }\n", js, re.M | re.S).group(0)
        world = {"posts": posts, "thread": thread, "id": THREAD,
                 "card": {"kind": "message", "question_id": self.OLD}}
        script = f"""
            var w = {json.dumps(world)}, calls = [], shown = '', echo = {{}}, listTag = 'x';
            var chatApi = '/chat/api/threads', threadsApi = '/ki-threads/api/threads';
            var cur = {{ id: w.id, kind: 'orch', card: w.card, preamble: '' }};
            function call(method, url, body) {{
                calls.push([method, url, body || null]);
                return Promise.resolve(method === 'GET' ? {{ status: 200, data: w.thread }} : w.posts.shift());
            }}
            function say(where, text) {{ shown = text; }}
            function briefTold() {{}}
            function refreshOpen() {{}}
            {real}
            send('Und die Frist?').then(function (ok) {{
                process.stdout.write(JSON.stringify({{ ok: ok, calls: calls, shown: shown }}));
            }});"""
        return json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)

    def _message(self, seen):
        return ["POST", f"/chat/api/threads/{THREAD}/messages", {"text": "Und die Frist?", "seen_question_id": seen}]

    READ = ["GET", f"/ki-threads/api/threads/{THREAD}", None]

    def test_the_message_goes_to_the_new_turn(self):
        thread = {"id": THREAD, "state": "waiting", "open_question": {"kind": "message", "question_id": self.NEW}}
        out = self._send([self.CHANGED, self.TAKEN], thread)
        assert out["calls"] == [self._message(self.OLD), self.READ, self._message(self.NEW)]
        assert out["ok"] is True and out["shown"] == ""

    def test_while_the_orchestrator_works_it_goes_without_a_turn(self):
        out = self._send([self.CHANGED, self.TAKEN], {"id": THREAD, "state": "running", "open_question": None})
        assert out["calls"] == [self._message(self.OLD), self.READ, self._message(None)] and out["ok"] is True

    def test_refused_again_it_stops_and_says_so(self):
        thread = {"id": THREAD, "state": "waiting", "open_question": {"kind": "message", "question_id": self.NEW}}
        out = self._send([self.CHANGED, self.CHANGED, self.TAKEN], thread)
        assert [c[0] for c in out["calls"]] == ["POST", "GET", "POST"]
        assert out["ok"] is False and out["shown"] == "Die Frage hat sich geändert."

    def test_another_refusal_is_not_sent_again(self):
        refused = {"status": 409, "data": {"reason": "card_needs_answer", "text": "Bitte zuerst die Karte."}}
        out = self._send([refused, self.TAKEN], {"id": THREAD, "state": "waiting", "open_question": None})
        assert out["calls"] == [self._message(self.OLD)] and out["ok"] is False

    def test_the_platform_passes_the_reason_on(self):
        api = FakeApi({("POST", f"/threads/{THREAD}/messages"): (409, {"reason": "question_changed"})}, BRAIN)
        r = chat_app(api, ANNA).test_client().post(f"/chat/api/threads/{THREAD}/messages",
                                                   json={"text": "x", "seen_question_id": self.OLD})
        assert r.status_code == 409 and r.get_json()["reason"] == "question_changed"


class TestThreadsBelowTheChat:
    """23 Dec 2026 (Siran: "the threads in the chat start filling up the screen"; SS-1561): a card only for what is open,
    one line for all others. Runs the page's own functions in node."""

    def _fold(self, *states, order=None):
        """``order``: the ids as the page hands them over (last changed first); a lower id was started later."""
        import json
        import re
        import shutil
        import subprocess

        node = shutil.which("node")
        if node is None:
            pytest.skip("node is not installed")
        js = (SRC / "web_interface" / "static" / "js" / "chat.js").read_text(encoding="utf-8")
        real = "".join(re.search(rf"^    {start}.*\n", js, re.M).group(0)
                       for start in ("var ENDED = ", "var CARDS_MAX = ", r"function cardOf\(", r"function when\("))
        real += "".join(re.search(rf"^    function {name}\(.*?^    }}\n", js, re.M | re.S).group(0)
                        for name in ("foldThreads", "countThreads"))
        subs = [{"id": i, "state": s, "open_question": {"kind": "text"} if s == "waiting" else None,
                 "created_at": f"2026-12-23T10:{59 - i:02d}:00Z"} for i, s in enumerate(states)]
        subs = [subs[i] for i in order or range(len(subs))]
        script = f"""{real}
            var p = foldThreads({json.dumps(subs)}), id = function (t) {{ return t.id; }};
            process.stdout.write(JSON.stringify([p.cards.map(id), p.rest.map(id), countThreads(p.rest)]));"""
        return json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True).stdout)

    def test_finished_threads_are_one_line(self):
        assert self._fold("done", "done", "failed", "stopped") == [
            [], [0, 1, 2, 3], "2 fertig · 1 abgebrochen · 1 angehalten"]

    def test_open_threads_keep_a_card_and_questions_come_first(self):
        assert self._fold("running", "done", "waiting", "queued") == [[2, 0, 3], [1], "1 fertig"]

    def test_running_threads_beyond_three_cards_are_counted(self):
        assert self._fold("running", "running", "running", "running", "done") == [[0, 1, 2], [3, 4], "1 läuft · 1 fertig"]

    def test_a_step_in_one_running_thread_moves_no_card(self):
        for order in ([0, 1, 2, 3], [3, 0, 1, 2], [2, 3, 0, 1]):
            assert self._fold(*["running"] * 4, order=order)[:2] == [[0, 1, 2], [3]]

    def test_a_question_is_never_folded_away(self):
        assert self._fold("running", *["waiting"] * 5) == [[1, 2, 3, 4, 5], [0], "1 läuft"]
