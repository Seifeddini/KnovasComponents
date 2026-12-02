"""Agent documents (plan docs/superpowers/plans/2026-12-02-agent-documents.md): the invariants the Platform holds.

I-1 every route asks for a pass; I-3/D11 the check is off, by a constant and no setting; I-4 no rights in the
Platform; I-7 files only under the documents folder, named by id; I-8 safe display; I-9 no lost edits, every save a
version; I-10 every action audited; I-11 the limits. Plus the pages, the download, the chat as a document and the
Brain's copy. The store and the pages run on the test database; no Core is reached (the Knovas client is a fake).
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import re
import uuid
from pathlib import Path

import pytest

pytest.importorskip("flask")

import conftest  # noqa: E402
from agent_documents import brain, passes, store as store_mod  # noqa: E402
from agent_documents.render import render  # noqa: E402
from agent_documents.store import DocumentStore  # noqa: E402

needs_db = pytest.mark.skipif(not conftest.platform_db_reachable(), reason="No PostgreSQL for the Platform's tests")

ROUTES_FILE = Path(__file__).resolve().parents[1] / "src" / "web_interface" / "agent_documents_routes.py"


class _User:
    def __init__(self, active=True):
        self.id = uuid.uuid4()
        self.email = "x@kanzlei.ch"
        self.is_active = active


# -- I-8: safe display ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("source", [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "**<b onclick=x>fett</b>**",
    "| <i>a</i> | b |\n|---|---|\n| <svg onload=x> | c |",
    "```\n<iframe src=x></iframe>\n```",
    "> <a href=javascript:alert(1)>x</a>",
    "- <style>body{}</style>",
])
def test_no_markup_from_the_text_reaches_the_page(source):
    out = render(source)
    allowed = {"p", "strong", "em", "code", "pre", "ul", "ol", "li", "blockquote", "div", "table", "thead", "tbody",
               "tr", "th", "td", "h1", "hr", "br", "del"}
    assert {tag.lower() for tag in re.findall(r"</?([A-Za-z][A-Za-z0-9]*)", out)} <= allowed


def test_links_keep_their_target_only_for_http_https_and_mailto():
    out = render("[a](https://knovas.ch) [b](mailto:x@y.ch) [c](javascript:alert%281%29) [d](data:text/html,x) "
                 "[e](JaVaScRiPt:x)")
    assert '<a href="https://knovas.ch" target="_blank" rel="noopener noreferrer">a</a>' in out
    assert 'href="mailto:x@y.ch"' in out
    assert out.count("<a ") == 2
    assert "javascript" not in out.lower().replace("[c]", "") or 'href="javascript' not in out.lower()


def test_an_image_is_shown_as_its_text_and_loads_nothing():
    out = render("![Plan](https://evil.example/x.png)")
    assert "<img" not in out and "evil.example" not in out and "Plan" in out


def test_markdown_is_formatted():
    out = render("# T\n\nEin **f** und *k* und `c`.\n\n- a\n  - b\n- c\n\n1. x\n\n| H | I |\n|:--|--:|\n| 1 | 2 |\n\n"
                 "> z\n\n---\n\n```\ncode <x>\n```")
    for part in ("<h1>T</h1>", "<strong>f</strong>", "<em>k</em>", "<code>c</code>", "<ul><li>a<ul><li>b</li></ul>"
                 "</li><li>c</li></ul>", "<ol><li>x</li></ol>", '<th style="text-align:left">H</th>',
                 '<td style="text-align:right">2</td>', "<blockquote><p>z</p></blockquote>", "<hr>",
                 "<pre><code>code &lt;x&gt;</code></pre>"):
        assert part in out


# -- I-1, I-3, D11: the pass ----------------------------------------------------------------------------------------

def test_every_route_asks_for_a_pass_before_anything_else():
    tree = ast.parse(ROUTES_FILE.read_text(encoding="utf-8"))
    routes = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
              and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name)
                      and d.func.value.id == "bp" for d in node.decorator_list)]
    assert len(routes) >= 12
    for route in routes:
        calls = [n for n in ast.walk(route) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        names = [c.func.id for c in calls]
        assert "_pass" in names, f"{route.name} asks for no pass"
        before = names[:names.index("_pass")]
        assert set(before) <= {"_form_ok"}, f"{route.name} does {before} before its pass"


def test_the_check_is_off_by_a_constant_and_no_setting_can_change_it():
    assert passes.CHECKED_BY_KNOVAS is False
    source = inspect.getsource(passes)
    for word in ("environ", "getenv", "config", "settings", "import os"):
        assert word not in source.split('"""', 2)[2]


def test_an_active_person_gets_every_action_unchecked():
    user = _User()
    for action in passes.ACTIONS:
        granted = passes.require_pass(passes.Subject(user=user), "d1", action)
        assert granted.checked is False and granted.audit_detail == {"pass": "unchecked"}
        assert (granted.expires_at - granted.expires_at.now(granted.expires_at.tzinfo)).total_seconds() <= 600


def test_an_agent_creates_and_edits_only():
    for action in passes.ACTIONS:
        subject = passes.Subject(user=_User(), agent="knovas-assistent")
        if action in ("create", "edit"):
            assert passes.require_pass(subject, "d1", action).audit_detail["agent"] == "knovas-assistent"
        else:
            with pytest.raises(passes.PassRefused):
                passes.require_pass(subject, "d1", action)


def test_nobody_and_an_inactive_person_are_refused():
    with pytest.raises(passes.PassRefused):
        passes.require_pass(passes.Subject(), "d1", "read")
    with pytest.raises(passes.PassRefused):
        passes.require_pass(passes.Subject(user=_User(active=False)), "d1", "read")


# -- the store: I-4, I-7, I-9, I-11 ---------------------------------------------------------------------------------

@pytest.fixture
def docs(platform_db, tmp_path):
    return DocumentStore(platform_db, tmp_path / "agent-documents")


@pytest.fixture
def person(identity_repo):
    return conftest._person(identity_repo, "autorin@kanzlei.ch", "Autorin", "member")


def test_the_tables_hold_no_rights(platform_db):
    rows = platform_db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
        "AND table_name IN ('agent_documents', 'agent_document_versions')").fetchall()
    columns = {r[0] for r in rows}
    assert columns and not {c for c in columns if "group" in c or "acl" in c or "reader" in c or "right" in c}


@needs_db
def test_a_save_adds_a_version_and_a_stale_one_is_refused(docs, person, tmp_path):
    doc = docs.create(folder="berichte", title="  Bericht \n Q4 ", text="# A\r\n", author_user=person.id)
    assert doc.title == "Bericht Q4" and doc.current_version == 1 and doc.pointer == f"agent-documents/berichte/{doc.id}"
    saved = docs.save(doc.id, text="# B", base_version=1, author_user=person.id)
    assert saved.current_version == 2 and saved.brain_state == "pending"
    with pytest.raises(store_mod.VersionConflict):
        docs.save(doc.id, text="# C", base_version=1, author_user=person.id)
    assert docs.read_text(doc.id) == "# B" and docs.read_text(doc.id, 1) == "# A\n"
    restored = docs.restore(doc.id, version=1, base_version=2, author_user=person.id)
    assert restored.current_version == 3 and docs.read_text(doc.id) == "# A\n"
    assert [v.version for v in docs.versions(doc.id)] == [3, 2, 1]
    assert docs.versions(doc.id)[0].restored_from == 1
    files = sorted(p.relative_to(tmp_path / "agent-documents").as_posix() for p in (tmp_path / "agent-documents").rglob("*"))
    assert files == [str(doc.id), f"{doc.id}/1.md", f"{doc.id}/2.md", f"{doc.id}/3.md"]


@needs_db
def test_titles_and_folders_never_become_paths(docs, person):
    for folder in ("../etc", "a/b", "mit leerzeichen", "x" * 61, "-a", "\u00fc"):
        with pytest.raises(ValueError):
            docs.create(folder=folder, title="t", text="x", author_user=person.id)
    doc = docs.create(folder="ok", title="../../etc/passwd", text="x", author_user=person.id)
    assert docs.read_text(doc.id) == "x"


@needs_db
def test_a_changed_file_is_refused_not_shown(docs, person, tmp_path):
    doc = docs.create(folder="a", title="t", text="echt", author_user=person.id)
    (tmp_path / "agent-documents" / str(doc.id) / "1.md").write_text("gefaelscht", encoding="utf-8")
    with pytest.raises(store_mod.DocumentDamaged):
        docs.read_text(doc.id)


@needs_db
def test_the_limits(docs, person, platform_db, monkeypatch):
    with pytest.raises(ValueError):
        docs.create(folder="a", title="t", text="x" * (store_mod.MAX_BYTES + 1), author_user=person.id)
    docs.create(folder="a", title="t", text="x" * store_mod.MAX_BYTES, author_user=person.id)
    monkeypatch.setattr(store_mod, "AGENT_SAVES_PER_HOUR", 2)
    docs.create(folder="a", title="t", text="1", author_agent="robo")
    doc = docs.create(folder="a", title="t", text="2", author_agent="robo")
    with pytest.raises(store_mod.LimitReached):
        docs.save(doc.id, text="3", base_version=1, author_agent="robo")
    docs.save(doc.id, text="3", base_version=1, author_user=person.id)  # a person is not an agent


@needs_db
def test_delete_removes_files_and_versions_and_hides_the_document(docs, person, tmp_path, platform_db):
    doc = docs.create(folder="a", title="t", text="x", author_user=person.id)
    docs.delete(doc.id)
    assert not (tmp_path / "agent-documents" / str(doc.id)).exists()
    with pytest.raises(store_mod.DocumentNotFound):
        docs.get(doc.id)
    assert docs.list() == []
    assert platform_db.execute("SELECT count(*) FROM agent_document_versions").fetchone()[0] == 0


# -- the Brain's copy -----------------------------------------------------------------------------------------------

@needs_db
def test_the_brain_gets_the_newest_version_without_groups_and_loses_a_deleted_one(docs, person, platform_db,
                                                                                 fake_index_client, tmp_path):
    doc = docs.create(folder="a", title="Bericht", text="# Eins\n\nText", author_user=person.id)
    platform_db.execute("UPDATE agent_documents SET updated_at = now() - interval '2 minutes'")
    assert brain.sync_once(platform_db, fake_index_client, tmp_path / "agent-documents", take_slot=lambda c: 0.0) == 1
    upload = fake_index_client.uploads[0]
    assert upload["identifier"] == doc.pointer and upload["access_groups"] == []
    assert upload["parts"] == [{"snippet": "# Eins\n\nText"}]
    assert docs.get(doc.id).brain_version == 1
    docs.delete(doc.id)
    assert brain.sync_once(platform_db, fake_index_client, tmp_path / "agent-documents", take_slot=lambda c: 0.0) == 1
    assert fake_index_client.deleted == [doc.pointer]
    assert platform_db.execute("SELECT count(*) FROM agent_documents").fetchone()[0] == 0


@needs_db
def test_a_document_saved_within_the_minute_waits(docs, person, platform_db, fake_index_client, tmp_path):
    docs.create(folder="a", title="t", text="x", author_user=person.id)
    assert brain.sync_once(platform_db, fake_index_client, tmp_path / "agent-documents", take_slot=lambda c: 0.0) == 0
    assert fake_index_client.uploads == []


def test_parts_are_cut_at_headings_and_never_exceed_the_limit():
    text = "# A\n\n" + "a" * 50 + "\n\n# B\n\n" + "b" * 250
    parts = brain.split_parts(text, limit=100)
    assert all(len(p) <= 100 for p in parts) and "".join(parts).replace("\n", "") == text.replace("\n", "")


# -- the pages ------------------------------------------------------------------------------------------------------

@pytest.fixture
def docs_app(platform_db, tmp_path, monkeypatch):
    root = (tmp_path / "agent-documents").as_posix()
    return conftest._identity_app(platform_db, tmp_path, monkeypatch,
                                  extra_yaml=f'agent_documents:\n  enabled: true\n  path: "{root}"\n')


@pytest.fixture
def client(docs_app, person):
    return conftest._signed_in(docs_app, person.email)


def _form(client, path, data):
    with client._client.session_transaction() as sess:
        token = sess["csrf_token"]
    return client._client.post(path, data={**data, "csrf_token": token})


def _id_of(response):
    return re.search(r"/dokumente/([0-9a-f-]{36})", response.headers["Location"]).group(1)


@needs_db
def test_off_by_default_nothing_is_registered(identity_app, identity_repo):
    conftest._person(identity_repo, "p@kanzlei.ch", "P", "member")
    signed = conftest._signed_in(identity_app, "p@kanzlei.ch")
    assert signed.get("/dokumente").status_code == 404
    assert "Dokumente" not in signed.get("/").get_data(as_text=True).split("Hauptnavigation")[1][:400]


@needs_db
def test_create_view_edit_versions_restore_download_delete(client, platform_db):
    page = client.get("/dokumente")
    assert page.status_code == 200 and "Zugriffsrechte sind für Dokumente noch nicht eingeschaltet" in page.get_data(as_text=True)
    created = _form(client, "/dokumente/neu", {"title": "Mietvertrag Ü", "folder": "vertraege",
                                               "text": "# Titel\n\n<script>x</script> **fett**"})
    assert created.status_code == 303
    doc_id = _id_of(created)
    shown = client.get(f"/dokumente/{doc_id}").get_data(as_text=True)
    assert "<strong>fett</strong>" in shown and "<script>x" not in shown and "&lt;script&gt;" in shown

    stale = _form(client, f"/dokumente/{doc_id}/bearbeiten", {"title": "T", "text": "neu", "base_version": "0"})
    assert stale.status_code == 409 and "inzwischen gespeichert" in stale.get_data(as_text=True)
    assert _form(client, f"/dokumente/{doc_id}/bearbeiten",
                 {"title": "Mietvertrag Ü", "text": "zwei", "base_version": "1"}).status_code == 303
    versions = client.get(f"/dokumente/{doc_id}/fassungen").get_data(as_text=True)
    assert "Fassung 2 (aktuell)" in versions and "Wiederherstellen" in versions
    assert _form(client, f"/dokumente/{doc_id}/fassungen/1/wiederherstellen", {"base_version": "2"}).status_code == 303

    download = client.get(f"/dokumente/{doc_id}/herunterladen")
    assert download.status_code == 200 and download.mimetype == "text/markdown"
    assert download.headers["Content-Disposition"].startswith('attachment; filename="Mietvertrag-U.md"')
    assert download.get_data(as_text=True) == "# Titel\n\n<script>x</script> **fett**"

    assert _form(client, f"/dokumente/{doc_id}/loeschen", {}).status_code == 303
    assert client.get(f"/dokumente/{doc_id}").status_code == 404
    actions = [r[0] for r in platform_db.execute(
        "SELECT action FROM audit_log WHERE target_type = 'agent_document' AND target_id = %s ORDER BY id",
        (doc_id,)).fetchall()]
    assert actions[0] == "agent_document.create" and "agent_document.read" in actions
    assert {"agent_document.edit", "agent_document.restore", "agent_document.download",
            "agent_document.delete"} <= set(actions)
    detail = platform_db.execute("SELECT detail FROM audit_log WHERE action = 'agent_document.create' "
                                 "AND target_id = %s", (doc_id,)).fetchone()[0]
    assert detail["pass"] == "unchecked"


@needs_db
def test_a_form_without_its_token_does_nothing(client):
    for path in ("/dokumente/neu", f"/dokumente/{uuid.uuid4()}/bearbeiten", f"/dokumente/{uuid.uuid4()}/loeschen",
                 f"/dokumente/{uuid.uuid4()}/fassungen/1/wiederherstellen", f"/dokumente/aus-gespraech/{uuid.uuid4()}"):
        assert client._client.post(path, data={"title": "t", "text": "x"}).status_code == 400


@needs_db
def test_the_preview_is_the_servers_and_needs_the_header(client):
    assert client._client.post("/dokumente/vorschau", json={"text": "**a**"}).status_code == 403
    answer = client.post("/dokumente/vorschau", json={"text": "**a** <b>"})
    assert answer.get_json() == {"success": True, "html": "<p><strong>a</strong> &lt;b&gt;</p>"}


@needs_db
def test_signed_out_nobody_reaches_a_document(docs_app):
    anonymous = docs_app.test_client()
    assert anonymous.get("/dokumente").status_code == 302


@needs_db
def test_the_assistant_writes_a_chat_as_a_document_for_the_person(client, person, platform_db):
    from assistant.service import Passage, Reply, Sentence
    from identity.chats import ChatStore
    from web_interface.assistant_routes import stored_answer

    chats = ChatStore(platform_db)
    chat_id = chats.create_chat(owner=person.id, title="Frist Hardturm")
    chats.add_message(chat_id, owner=person.id, role="user", text="Welche Frist gilt?")
    reply = Reply(status="answered", sentences=[Sentence(text="Drei Monate.", refs=(1,), quote="drei Monate")],
                  passages=[Passage(number=1, pointer="mandate/Mietvertrag.pdf", title="Mietvertrag.pdf", page=7,
                                    text="Die Frist betraegt drei Monate.", sentence=1)], removed=0)
    text, references = stored_answer(reply)
    chats.add_message(chat_id, owner=person.id, role="assistant", text=text, references=references)

    saved = _form(client, f"/dokumente/aus-gespraech/{chat_id}", {})
    assert saved.status_code == 303
    doc_id = _id_of(saved)
    download = client.get(f"/dokumente/{doc_id}/herunterladen").get_data(as_text=True)
    assert download.startswith("# Frist Hardturm\n\n## Welche Frist gilt?\n\nDrei Monate. [1]\n\n> drei Monate")
    assert "## Quellen\n\n1. Mietvertrag.pdf, Seite 7" in download
    row = platform_db.execute("SELECT author_agent, author_user, sources FROM agent_document_versions "
                              "WHERE document_id = %s", (doc_id,)).fetchone()
    assert row[0] == "knovas-assistent" and row[1] == person.id and row[2] == ["mandate/Mietvertrag.pdf"]
    assert _form(client, f"/dokumente/aus-gespraech/{uuid.uuid4()}", {}).status_code == 404
