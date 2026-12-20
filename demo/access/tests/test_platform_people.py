"""platform_people.py against a fake Platform (FEAT-2026-11-19-demo-law-firm).

The fake is a small HTTP server that behaves like the Platform's login and people console as far as the tool uses
them: a session cookie, a CSRF token per session, the people page's markup (templates/admin_people.html), and the
two form posts. Invented people only.
"""
from __future__ import annotations

import html
import io
import json
import os
import stat
import sys
import threading
import uuid
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import platform_people as tool  # noqa: E402

ADMIN_EMAIL = "mb@quarzfels.example"
ADMIN_PASSWORD = "correct horse battery"
OWNER = "siran@demo.local"
GROUPS = {"Partner": "g-partner", "Associates": "g-assoc", "Sekretariat": "g-sek", "admin": "g-admin",
          "everyone": "g-everyone"}


class FakePlatform:
    def __init__(self) -> None:
        self.users: dict = {}        # id -> {email, name, groups, password, role}
        self.sessions: dict = {}     # cookie -> {"csrf": str, "user": email or None}
        self.posts: list = []        # (path, form) of every accepted state change
        self.passwords_seen: list = []
        self.add(ADMIN_EMAIL, "Mara Brunner", password=ADMIN_PASSWORD, role="admin")
        self.add(OWNER, "Siran", role="admin", groups=["g-own"])
        self.add("lz@quarzfels.example", "Lena Zbinden", groups=["g-old"])

    def add(self, email, name, *, password="existing-password-1", role="member", groups=()):
        ident = str(uuid.uuid4())
        self.users[ident] = {"email": email, "name": name, "groups": sorted(groups), "password": password,
                             "role": role}
        return ident

    def by_email(self, email):
        return next((u for u in self.users.values() if u["email"].lower() == email.lower()), None)

    def people_page(self, csrf: str) -> str:
        rows = []
        for ident, user in sorted(self.users.items(), key=lambda kv: kv[1]["email"]):
            groups = html.escape(", ".join(user["groups"]))
            rows.append(f"""
            <section class="person-detail" data-person-detail="{ident}">
                <header class="person-detail-header">
                    <span class="person-avatar" aria-hidden="true">X</span>
                    <div>
                        <h2>{html.escape(user['name'])}</h2>
                        <p>{html.escape(user['email'])}</p>
                    </div>
                </header>
                <p>Ein Hinweis mit einer Adresse: nobody@else.example</p>
                <form class="person-detail-form" method="post" action="/admin/people/roles">
                    <input type="hidden" name="csrf_token" value="{csrf}">
                    <input type="hidden" name="user_id" value="{ident}">
                </form>
                <form class="person-detail-form" method="post" action="/admin/people/groups">
                    <input type="hidden" name="csrf_token" value="{csrf}">
                    <input type="hidden" name="user_id" value="{ident}">
                    <label for="groups-{ident}">Zugriffsgruppen</label>
                    <input type="text" id="groups-{ident}" name="access_groups" value="{groups}"
                           placeholder="z. B. litigation, ip">
                </form>
            </section>""")
        return ("<html><body><div class='person-row' data-person-id='x'><p>list</p></div><aside>" + "".join(rows)
                + f"""</aside><form method="post" action="/admin/people/create">
                <input type="hidden" name="csrf_token" value="{csrf}">
                <input type="email" name="email"><input type="text" name="display_name">
                <input type="password" name="password"></form></body></html>""")


def _handler(fake: FakePlatform):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # quiet
            pass

        def _session(self):
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
            key = cookie["session"].value if "session" in cookie else None
            if key not in fake.sessions:
                key = uuid.uuid4().hex
                fake.sessions[key] = {"csrf": uuid.uuid4().hex, "user": None}
            return key, fake.sessions[key]

        def _send(self, status, body="", *, key=None, location=None):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            if key:
                self.send_header("Set-Cookie", f"session={key}; Path=/")
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(data)

        def _admin(self, sess):
            user = fake.by_email(sess["user"]) if sess["user"] else None
            return user if user and user["role"] == "admin" else None

        def do_GET(self):
            key, sess = self._session()
            path = urlsplit(self.path).path
            if path == "/login":
                return self._send(200, f'<form method="post"><input type="hidden" name="next" value="/">'
                                       f'<input type="hidden" name="csrf_token" value="{sess["csrf"]}"></form>',
                                  key=key)
            if path == "/admin/people":
                if sess["user"] is None:
                    return self._send(302, key=key, location="/login")
                if self._admin(sess) is None:
                    return self._send(403, "forbidden", key=key)
                return self._send(200, fake.people_page(sess["csrf"]), key=key)
            return self._send(404, key=key)

        def do_POST(self):
            key, sess = self._session()
            path = urlsplit(self.path).path
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8")
            form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
            csrf_ok = form.get("csrf_token") == sess["csrf"]
            if path == "/login":
                user = fake.by_email(form.get("login_name", ""))
                if not csrf_ok or user is None or user["password"] != form.get("password"):
                    return self._send(200, "E-Mail-Adresse oder Passwort ist falsch.", key=key)
                sess["user"], sess["csrf"] = user["email"], uuid.uuid4().hex   # a new token after sign-in
                return self._send(302, key=key, location=form.get("next") or "/")
            if self._admin(sess) is None:
                return self._send(403, key=key)
            if not csrf_ok:
                return self._send(400, fake.people_page(sess["csrf"]), key=key)
            if path == "/admin/people/create":
                fake.passwords_seen.append(form.get("password", ""))
                if fake.by_email(form["email"]) is not None or len(form.get("password", "")) < 12:
                    return self._send(400, fake.people_page(sess["csrf"]), key=key)
                fake.add(form["email"], form.get("display_name") or form["email"], password=form["password"])
                fake.posts.append((path, {k: v for k, v in form.items() if k != "password"}))
                return self._send(200, fake.people_page(sess["csrf"]), key=key)
            if path == "/admin/people/groups":
                user = fake.users.get(form.get("user_id", ""))
                if user is not None:   # the real route answers 200 either way
                    user["groups"] = sorted({g.strip() for g in form.get("access_groups", "").split(",")
                                             if g.strip()})
                fake.posts.append((path, form))
                return self._send(200, fake.people_page(sess["csrf"]), key=key)
            return self._send(404, key=key)

    return Handler


@pytest.fixture()
def fake():
    platform = FakePlatform()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(platform))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    platform.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield platform
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def files(tmp_path, monkeypatch):
    monkeypatch.setenv(tool.PASSWORD_ENV, ADMIN_PASSWORD)
    plan = tmp_path / "plan.yaml"
    plan.write_text(
        "tenant: quarzfels\n"
        "people:\n"
        "  - {email: lz@quarzfels.example, name: Lena Zbinden, kuerzel: LZ, groups: [Partner, everyone]}\n"
        "  - {email: nm@quarzfels.example, name: Nora Meier, kuerzel: NM, groups: [Associates, Sekretariat]}\n"
        "  - {email: ms@quarzfels.example, name: Milan Suter, kuerzel: MS, groups: [everyone]}\n",
        encoding="utf-8")
    groups = tmp_path / "groups.json"
    groups.write_text(json.dumps({"groups": GROUPS}), encoding="utf-8")
    return {"plan": str(plan), "groups": str(groups), "logins": str(tmp_path / "logins.txt"), "dir": tmp_path}


def run(fake, files, command, *extra):
    out = io.StringIO()
    code = tool.main([command, "--plan", files["plan"], "--groups", files["groups"], "--base-url", fake.url,
                      "--admin-email", ADMIN_EMAIL, *extra], out=out)
    return code, out.getvalue()


def groups_of(fake, email):
    return fake.by_email(email)["groups"]


def test_plan_shows_changes_and_writes_nothing(fake, files):
    code, text = run(fake, files, "plan")
    assert code == 0
    assert "CREATE  nm@quarzfels.example" in text and "CREATE  ms@quarzfels.example" in text
    assert "CHANGE  lz@quarzfels.example" in text
    assert "add:    Partner (g-partner)" in text and "remove: ? (g-old)" in text
    assert "CHANGE  siran@demo.local [owner]" in text and "add:    admin (g-admin)" in text
    assert "g-everyone" not in text                      # everyone is the Core's business
    assert "Not in the plan, left alone: mb@quarzfels.example" in text
    assert fake.posts == [] and fake.by_email("nm@quarzfels.example") is None


def test_apply_creates_sets_groups_and_is_idempotent(fake, files, capsys):
    code, text = run(fake, files, "apply", "--logins-out", files["logins"])
    assert code == 0, text
    assert groups_of(fake, "lz@quarzfels.example") == ["g-partner"]
    assert groups_of(fake, "nm@quarzfels.example") == ["g-assoc", "g-sek"]
    assert groups_of(fake, "ms@quarzfels.example") == []
    assert fake.by_email("nm@quarzfels.example")["name"] == "Nora Meier"
    # Existing accounts keep their password; the administrator is not in the plan and is not touched.
    assert fake.by_email("lz@quarzfels.example")["password"] == "existing-password-1"
    assert groups_of(fake, ADMIN_EMAIL) == []

    # Generated passwords: only in the logins file, mode 0600, never printed.
    lines = Path(files["logins"]).read_text(encoding="utf-8").splitlines()
    logins = dict(line.split("=", 1) for line in lines)
    assert set(logins) == {"nm@quarzfels.example", "ms@quarzfels.example"}
    assert stat.S_IMODE(os.stat(files["logins"]).st_mode) == 0o600
    captured = capsys.readouterr()
    for email, password in logins.items():
        assert len(password) >= 12
        assert fake.by_email(email)["password"] == password
        assert password not in text and password not in captured.out and password not in captured.err

    first_posts = list(fake.posts)
    code, text = run(fake, files, "apply", "--logins-out", files["logins"])
    assert code == 0 and "CREATED" not in text and "GROUPS" not in text
    assert fake.posts == first_posts                                      # nothing written the second time
    assert Path(files["logins"]).read_text(encoding="utf-8").splitlines() == lines


def test_owner_only_gains_the_admin_group(fake, files):
    Path(files["plan"]).write_text(
        "people:\n"
        "  - {email: lz@quarzfels.example, name: Lena Zbinden, groups: [Partner]}\n"
        "  - {email: SIRAN@demo.local, name: Somebody Else, groups: [Partner]}\n", encoding="utf-8")
    before = dict(fake.by_email(OWNER))
    code, text = run(fake, files, "apply")
    assert code == 0, text
    after = fake.by_email(OWNER)
    assert after["groups"] == ["g-admin", "g-own"]        # kept its own, gained admin, no Partner from the plan
    assert (after["password"], after["name"], after["role"]) == (before["password"], before["name"], before["role"])
    assert not any(path == "/admin/people/create" for path, _ in fake.posts)


def test_missing_owner_is_never_created(fake, files):
    code, text = run(fake, files, "apply", "--owner-email", "owner@nowhere.example", "--logins-out", files["logins"])
    assert code == 0, text
    assert fake.by_email("owner@nowhere.example") is None
    assert "never created" in text
    assert groups_of(fake, OWNER) == ["g-own"]            # no longer the owner and not in the plan: left alone
    code, text = run(fake, files, "check", "--owner-email", "owner@nowhere.example")
    assert code == 1 and "FAIL  owner@nowhere.example [owner]: no account" in text


def test_password_file_is_used_and_nothing_is_generated(fake, files, capsys):
    supplied = files["dir"] / "passwords.txt"
    supplied.write_text("# demo\nNM@quarzfels.example=Nora-demo-passwort-1\nms@quarzfels.example=Milan=demo=pw=12\n",
                        encoding="utf-8")
    code, text = run(fake, files, "apply", "--password-file", str(supplied))
    assert code == 0, text
    assert fake.by_email("nm@quarzfels.example")["password"] == "Nora-demo-passwort-1"
    assert fake.by_email("ms@quarzfels.example")["password"] == "Milan=demo=pw=12"
    assert not Path(files["logins"]).exists()
    captured = capsys.readouterr()
    assert "Nora-demo-passwort-1" not in text + captured.out + captured.err


def test_apply_without_a_place_for_generated_passwords_changes_nothing(fake, files, capsys):
    code, _ = run(fake, files, "apply")
    assert code == 2
    assert "--logins-out" in capsys.readouterr().err
    assert fake.posts == [] and groups_of(fake, "lz@quarzfels.example") == ["g-old"]


def test_weak_password_in_the_file_is_refused_without_echo(fake, files, capsys):
    supplied = files["dir"] / "passwords.txt"
    supplied.write_text("nm@quarzfels.example=short\n", encoding="utf-8")
    code, text = run(fake, files, "apply", "--password-file", str(supplied), "--logins-out", files["logins"])
    assert code == 2 and fake.posts == []
    assert "short" not in text + capsys.readouterr().err.replace("shorter", "")


def test_check_fails_then_passes(fake, files):
    code, text = run(fake, files, "check")
    assert code == 1
    assert "FAIL  nm@quarzfels.example: no account" in text
    assert "FAIL  lz@quarzfels.example: missing Partner (g-partner); extra ? (g-old)" in text
    assert "FAIL  siran@demo.local [owner]" in text
    assert fake.posts == []

    assert run(fake, files, "apply", "--logins-out", files["logins"])[0] == 0
    code, text = run(fake, files, "check")
    assert code == 0, text
    assert text.count("PASS  ") == 4 and "4 PASS, 0 FAIL" in text
    assert "PASS  ms@quarzfels.example: none" in text

    fake.by_email("nm@quarzfels.example")["groups"].append("g-partner")   # somebody widened it by hand
    code, text = run(fake, files, "check")
    assert code == 1 and "FAIL  nm@quarzfels.example: missing none; extra Partner (g-partner)" in text


def test_unknown_group_name_stops_before_any_write(fake, files, capsys):
    Path(files["plan"]).write_text(
        "people:\n  - {email: nm@quarzfels.example, name: Nora Meier, groups: [Steuern]}\n", encoding="utf-8")
    code, _ = run(fake, files, "apply", "--logins-out", files["logins"])
    assert code == 2 and "Steuern" in capsys.readouterr().err
    assert fake.posts == [] and not Path(files["logins"]).exists()


def test_wrong_admin_password_and_non_admin_are_refused(fake, files, monkeypatch, capsys):
    monkeypatch.setenv(tool.PASSWORD_ENV, "not the password")
    assert run(fake, files, "plan")[0] == 2
    assert "refused the login" in capsys.readouterr().err
    monkeypatch.setenv(tool.PASSWORD_ENV, "existing-password-1")
    out = io.StringIO()
    code = tool.main(["plan", "--plan", files["plan"], "--groups", files["groups"], "--base-url", fake.url,
                      "--admin-email", "lz@quarzfels.example"], out=out)
    assert code == 2 and "not an administrator" in capsys.readouterr().err


def test_remote_base_url_needs_a_flag(files, capsys):
    out = io.StringIO()
    code = tool.main(["apply", "--plan", files["plan"], "--groups", files["groups"],
                      "--base-url", "https://demo.knovas.example", "--admin-email", ADMIN_EMAIL], out=out)
    assert code == 2 and "not a local address" in capsys.readouterr().err


def test_groups_file_contract(files):
    assert tool.load_group_ids(files["groups"])["admin"] == "g-admin"
    bad = files["dir"] / "bad.json"
    bad.write_text(json.dumps({"Partner": "g-partner"}), encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool.load_group_ids(str(bad))
    bad.write_text(json.dumps({"groups": {"Partner": "a,b"}}), encoding="utf-8")
    with pytest.raises(tool.ToolError):
        tool.load_group_ids(str(bad))
