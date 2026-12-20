#!/usr/bin/env python3
"""Seed DEMO accounts and their access-group memberships into a local Knovas Platform.

Work item: FEAT-2026-11-19-demo-law-firm (BET-2026-11-brain-builder). Invented people, demo only.

Inputs
------
1. A YAML plan with a ``people:`` list (other top-level keys are ignored)::

       people:
         - email: lz@quarzfels.example
           name: Lena Zbinden
           kuerzel: LZ            # read, not stored: the Platform has no such field
           groups: [Partner, everyone]

   ``groups`` holds group NAMES. The reserved names ``admin`` and ``everyone`` may appear. ``everyone`` is ignored
   here, because the Core adds it itself.

2. A JSON result file of the group tool (demo_access.py) that maps every group name to its Core group id.
   EXACT CONTRACT, top-level key ``groups``::

       {"groups": {"Partner": "<uuid>", "Associates": "<uuid>", "admin": "<uuid>", "everyone": "<uuid>"}}

   Names are matched exactly first, then case-insensitively. A planned name that is missing ends the run before
   anything is written.

What the Platform stores
------------------------
``user_access_groups.group_id`` is the Core group id as text (identity/migrations/0001_identity.sql), so this tool
writes ids, never names. It talks to the Platform's own admin console with an administrator session, so the
Platform writes its own rows and audit entries:

- ``GET  /login``, ``POST /login``            form fields ``login_name``, ``password``, ``csrf_token``, ``next``
- ``GET  /admin/people``                      the people page: ids, e-mails, direct groups, the session's CSRF token
- ``POST /admin/people/create``               form fields ``csrf_token``, ``email``, ``display_name``, ``password``
- ``POST /admin/people/groups``               form fields ``csrf_token``, ``user_id``, ``access_groups`` (comma list)

``/admin/people/groups`` replaces a person's whole set of direct grants. This tool sends a person's set only when it
differs from the plan. There is no database mode: every route above exists in the Platform build the demos run.

Rules
-----
- Existing accounts keep their password, roles and display name.
- A new account gets the role Mitglied from the Platform and must change its password at the first sign-in (the
  Platform's rule for accounts an administrator creates).
- The owner account (``--owner-email``, default siran@demo.local) is never created and never loses a group. The
  only change it can get is the ``admin`` group added to the groups it already has.
- Generated passwords are written only to ``--logins-out`` (mode 0600, ``email=password`` lines), never to stdout
  or a log.
- By default only a loopback ``--base-url`` is accepted (``--allow-remote`` lifts that).

Usage
-----
    export PLATFORM_ADMIN_PASSWORD=...        # or be prompted without echo
    python3 platform_people.py plan  --plan quarzfels.yaml --groups quarzfels.groups.json \
        --base-url http://127.0.0.1:5890 --admin-email mb@quarzfels.example
    python3 platform_people.py apply ... --logins-out ~/quarzfels-logins.txt
    python3 platform_people.py check ...

Exit codes: 0 fine, 1 a check failed or a change was refused, 2 bad input or the Platform could not be used.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import secrets
import sys
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Dict, List, Optional, Sequence, TextIO, Tuple
from urllib.parse import urlsplit

import requests
import yaml

ADMIN = "admin"
EVERYONE = "everyone"
DEFAULT_OWNER = "siran@demo.local"
PASSWORD_ENV = "PLATFORM_ADMIN_PASSWORD"
MIN_PASSWORD_LENGTH = 12  # identity/passwords.py MIN_LENGTH
MAX_GROUPS = 32  # identity/roles.py MAX_CLAIM_GROUPS
TIMEOUT = 30


class ToolError(Exception):
    """Bad input or a Platform that cannot be used: exit code 2, nothing more is written."""


# -- inputs ----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Person:
    email: str
    name: str
    groups: Tuple[str, ...]  # group names as planned, without "everyone"


def _key(email: str) -> str:
    return email.strip().lower()


def load_people(path: str) -> List[Person]:
    with open(path, encoding="utf-8") as handle:
        doc = yaml.safe_load(handle) or {}
    rows = doc.get("people") if isinstance(doc, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ToolError(f"{path}: a non-empty 'people:' list is required.")
    people: List[Person] = []
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ToolError(f"{path}: people[{index}] is not a mapping.")
        email = str(row.get("email") or "").strip()
        if "@" not in email or any(c.isspace() for c in email):
            raise ToolError(f"{path}: people[{index}] has no usable email.")
        if _key(email) in seen:
            raise ToolError(f"{path}: {email} is listed twice.")
        seen.add(_key(email))
        groups = row.get("groups") or []
        if not isinstance(groups, list):
            raise ToolError(f"{path}: groups of {email} must be a list of names.")
        names: List[str] = []
        for group in groups:
            name = str(group).strip()
            if name and name.lower() != EVERYONE and name not in names:
                names.append(name)
        people.append(Person(email=email, name=str(row.get("name") or "").strip() or email, groups=tuple(names)))
    return people


def load_group_ids(path: str) -> Dict[str, str]:
    with open(path, encoding="utf-8") as handle:
        doc = json.load(handle)
    groups = doc.get("groups") if isinstance(doc, dict) else None
    if not isinstance(groups, dict) or not groups:
        raise ToolError(f"{path}: expected {{\"groups\": {{\"<name>\": \"<core group id>\"}}}}.")
    out: Dict[str, str] = {}
    for name, ident in groups.items():
        ident = str(ident or "").strip()
        # The Platform's form splits the list on commas, so an id with one would become two groups.
        if not ident or "," in ident or any(c.isspace() for c in ident):
            raise ToolError(f"{path}: group {name!r} has no usable id.")
        out[str(name)] = ident
    return out


def resolve(name: str, group_ids: Dict[str, str]) -> Optional[str]:
    if name in group_ids:
        return group_ids[name]
    hits = [ident for known, ident in group_ids.items() if known.lower() == name.lower()]
    return hits[0] if len(set(hits)) == 1 else None


def load_passwords(path: Optional[str]) -> Dict[str, str]:
    """``email=password`` lines. Empty lines and lines starting with # are skipped."""
    if not path:
        return {}
    out: Dict[str, str] = {}
    with open(path, encoding="utf-8") as handle:
        for number, raw in enumerate(handle, 1):
            line = raw.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            email, sep, password = line.partition("=")
            if not sep or "@" not in email:
                raise ToolError(f"{path}: line {number} is not email=password.")
            if len(password) < MIN_PASSWORD_LENGTH or password != password.strip():
                # Never echo the value: only where it is and what is wrong.
                raise ToolError(f"{path}: line {number}: the password needs at least {MIN_PASSWORD_LENGTH} "
                                "characters and no space at either end.")
            out[_key(email)] = password
    return out


# -- the Platform ----------------------------------------------------------------------------------------------------


@dataclass
class Account:
    user_id: str
    email: str = ""
    name: str = ""
    groups: Tuple[str, ...] = ()


class _PeoplePage(HTMLParser):
    """Reads templates/admin_people.html: one ``<section data-person-detail="<id>">`` per account, with the e-mail
    in the header's ``<p>``, the name in its ``<h2>`` and the direct groups in ``<input name="access_groups">``."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.accounts: List[Account] = []
        self.csrf = ""
        self._current: Optional[Account] = None
        self._in_header = False
        self._text_of: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr = {k: (v or "") for k, v in attrs}
        if tag == "section" and "data-person-detail" in attr:
            self._current = Account(user_id=attr["data-person-detail"].strip())
            self.accounts.append(self._current)
        elif tag == "input":
            if attr.get("name") == "csrf_token" and attr.get("value") and not self.csrf:
                self.csrf = attr["value"]
            elif attr.get("name") == "access_groups" and self._current is not None:
                self._current.groups = tuple(sorted({g.strip() for g in attr.get("value", "").split(",") if g.strip()}))
        elif self._current is not None and tag == "header":
            self._in_header = True
        elif self._in_header and tag in ("h2", "p"):
            self._text_of = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == "header":
            self._in_header = False
        elif tag == "section":
            self._current = None
        if tag == self._text_of:
            self._text_of = None

    def handle_data(self, data: str) -> None:
        if self._current is None or self._text_of is None:
            return
        if self._text_of == "p" and not self._current.email:
            self._current.email = data.strip()
        elif self._text_of == "h2" and not self._current.name:
            self._current.name = data.strip()


class _LoginPage(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.csrf = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr = {k: (v or "") for k, v in attrs}
        if tag == "input" and attr.get("name") == "csrf_token" and not self.csrf:
            self.csrf = attr.get("value", "")


class Platform:
    """An administrator session on the Platform's admin console."""

    def __init__(self, base_url: str, session: Optional[requests.Session] = None) -> None:
        self.base = base_url.rstrip("/")
        self.http = session or requests.Session()
        self.csrf = ""

    def _url(self, path: str) -> str:
        return self.base + path

    def login(self, email: str, password: str) -> None:
        try:
            page = self.http.get(self._url("/login"), params={"next": "/admin/people"}, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise ToolError(f"The Platform at {self.base} does not answer ({type(exc).__name__}).") from None
        form = _LoginPage()
        form.feed(page.text)
        if page.status_code != 200 or not form.csrf:
            raise ToolError(f"No login form at {self.base}/login (HTTP {page.status_code}).")
        try:
            answer = self.http.post(
                self._url("/login"),
                data={"login_name": email, "password": password, "csrf_token": form.csrf, "next": "/admin/people"},
                allow_redirects=False, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise ToolError(f"Login failed ({type(exc).__name__}).") from None
        if answer.status_code == 429:
            raise ToolError("The Platform locked the login after too many failed attempts. Try again later.")
        if answer.status_code not in (301, 302, 303):
            raise ToolError(f"The Platform refused the login of {email} (HTTP {answer.status_code}).")

    def people(self) -> List[Account]:
        try:
            page = self.http.get(self._url("/admin/people"), allow_redirects=False, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise ToolError(f"The people page does not answer ({type(exc).__name__}).") from None
        if page.status_code == 403:
            raise ToolError("This account is not an administrator of the Platform.")
        if page.status_code in (301, 302, 303):
            raise ToolError("The Platform sent the administrator elsewhere instead of the people page "
                            f"({page.headers.get('Location', '?')}): sign in once in the browser, an open password "
                            "change blocks every other page.")
        if page.status_code != 200:
            raise ToolError(f"The people page answered HTTP {page.status_code}.")
        return self._read(page.text)

    def _read(self, html: str) -> List[Account]:
        parsed = _PeoplePage()
        parsed.feed(html)
        if not parsed.csrf or not parsed.accounts:
            raise ToolError("The people page has no accounts or no form token: this is not the page this tool knows.")
        if any(not a.email or not a.user_id for a in parsed.accounts):
            raise ToolError("An account on the people page could not be read. Nothing was changed after this point.")
        self.csrf = parsed.csrf
        return parsed.accounts

    def create(self, email: str, name: str, password: str) -> Optional[int]:
        """Create one account. None when it worked, else the HTTP status of the refusal."""
        answer = self.http.post(
            self._url("/admin/people/create"),
            data={"csrf_token": self.csrf, "email": email, "display_name": name, "password": password},
            allow_redirects=False, timeout=TIMEOUT)
        return None if answer.status_code == 200 else answer.status_code

    def set_groups(self, user_id: str, group_ids: Sequence[str]) -> Optional[int]:
        answer = self.http.post(
            self._url("/admin/people/groups"),
            data={"csrf_token": self.csrf, "user_id": user_id, "access_groups": ", ".join(sorted(group_ids))},
            allow_redirects=False, timeout=TIMEOUT)
        return None if answer.status_code == 200 else answer.status_code


# -- plan ------------------------------------------------------------------------------------------------------------


@dataclass
class Step:
    email: str
    name: str
    owner: bool = False
    exists: bool = False
    user_id: str = ""
    wanted: Tuple[str, ...] = ()   # the direct groups the account shall hold afterwards (ids)
    actual: Tuple[str, ...] = ()
    notes: List[str] = field(default_factory=list)

    @property
    def add(self) -> List[str]:
        return sorted(set(self.wanted) - set(self.actual))

    @property
    def remove(self) -> List[str]:
        return sorted(set(self.actual) - set(self.wanted))

    @property
    def create(self) -> bool:
        return not self.exists and not self.owner

    @property
    def done(self) -> bool:
        return self.exists and not self.add and not self.remove


def build_steps(people: Sequence[Person], group_ids: Dict[str, str], accounts: Sequence[Account],
                owner_email: str) -> List[Step]:
    by_email = {_key(a.email): a for a in accounts}
    owner = _key(owner_email) if owner_email else ""
    missing = sorted({name for p in people if _key(p.email) != owner for name in p.groups
                      if resolve(name, group_ids) is None})
    if missing:
        raise ToolError("No Core group id for: " + ", ".join(missing) + ". Nothing was changed.")
    steps: List[Step] = []
    for person in people:
        if _key(person.email) == owner:
            continue  # handled below: the plan never decides the owner's groups
        account = by_email.get(_key(person.email))
        wanted = tuple(sorted({resolve(name, group_ids) for name in person.groups}))
        if len(wanted) > MAX_GROUPS:
            raise ToolError(f"{person.email}: more than {MAX_GROUPS} groups. Nothing was changed.")
        step = Step(email=person.email, name=person.name, wanted=wanted)
        if account is not None:
            step.exists, step.user_id, step.actual = True, account.user_id, account.groups
            if account.name and account.name != person.name:
                step.notes.append(f"display name stays «{account.name}» (plan: «{person.name}»)")
        steps.append(step)
    if owner:
        account = by_email.get(owner)
        admin_id = resolve(ADMIN, group_ids)
        step = Step(email=owner_email, name="", owner=True)
        if account is None:
            step.notes.append("owner account not found: it is never created here")
        else:
            step.exists, step.user_id, step.actual = True, account.user_id, account.groups
            step.wanted = account.groups
            if admin_id is None:
                step.notes.append("the groups file has no 'admin' group: owner left as it is")
            else:
                step.wanted = tuple(sorted(set(account.groups) | {admin_id}))
        steps.append(step)
    return steps


def _names(ids: Sequence[str], group_ids: Dict[str, str]) -> str:
    label = {}
    for name, ident in group_ids.items():
        label.setdefault(ident, name)
    return ", ".join(f"{label.get(i, '?')} ({i})" for i in ids) or "none"


def print_plan(steps: Sequence[Step], group_ids: Dict[str, str], accounts: Sequence[Account], out: TextIO) -> None:
    for step in steps:
        who = step.email + (" [owner]" if step.owner else "")
        if step.create:
            out.write(f"CREATE  {who}  «{step.name}»  groups: {_names(step.wanted, group_ids)}\n")
        elif not step.exists:
            out.write(f"SKIP    {who}\n")
        elif step.done:
            out.write(f"OK      {who}  groups: {_names(step.actual, group_ids)}\n")
        else:
            out.write(f"CHANGE  {who}\n")
            if step.add:
                out.write(f"          add:    {_names(step.add, group_ids)}\n")
            if step.remove:
                out.write(f"          remove: {_names(step.remove, group_ids)}\n")
        for note in step.notes:
            out.write(f"          note: {note}\n")
    planned = {_key(s.email) for s in steps}
    others = sorted(a.email for a in accounts if _key(a.email) not in planned)
    if others:
        out.write("Not in the plan, left alone: " + ", ".join(others) + "\n")


# -- commands --------------------------------------------------------------------------------------------------------


def _generate_password() -> str:
    return secrets.token_urlsafe(18)  # 24 characters, no spaces


def _append_login(path: str, email: str, password: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, f"{email}={password}\n".encode("utf-8"))
    finally:
        os.close(fd)


def cmd_plan(platform: Platform, people, group_ids, args, out: TextIO) -> int:
    accounts = platform.people()
    print_plan(build_steps(people, group_ids, accounts, args.owner_email), group_ids, accounts, out)
    out.write("Read only: nothing was changed.\n")
    return 0


def cmd_apply(platform: Platform, people, group_ids, args, out: TextIO) -> int:
    supplied = load_passwords(args.password_file)
    accounts = platform.people()
    steps = build_steps(people, group_ids, accounts, args.owner_email)
    to_create = [s for s in steps if s.create]
    if any(_key(s.email) not in supplied for s in to_create) and not args.logins_out:
        raise ToolError("Accounts would get a generated password: give --logins-out FILE (or --password-file). "
                        "Nothing was changed.")
    failed = 0
    for step in to_create:
        password = supplied.get(_key(step.email))
        generated = password is None
        if generated:
            password = _generate_password()
            # Written before the account exists: a password is never lost, and a refused account's line is
            # harmless (a later run appends the one that counts; the last line for an address wins).
            _append_login(args.logins_out, step.email, password)
        status = platform.create(step.email, step.name, password)
        if status is not None:
            failed += 1
            out.write(f"FAILED  create {step.email} (HTTP {status})\n")
            continue
        out.write(f"CREATED {step.email}" + ("  password in the logins file\n" if generated else "\n"))
    if to_create:
        by_email = {_key(a.email): a for a in platform.people()}
        for step in to_create:
            account = by_email.get(_key(step.email))
            if account is not None:
                step.exists, step.user_id, step.actual = True, account.user_id, account.groups
    for step in steps:
        if not step.exists:
            if step.owner:
                out.write(f"SKIP    {step.email} [owner]: account not found, never created here\n")
            continue
        if step.done:
            out.write(f"OK      {step.email}\n")
            continue
        status = platform.set_groups(step.user_id, step.wanted)
        if status is not None:
            failed += 1
            out.write(f"FAILED  groups of {step.email} (HTTP {status})\n")
            continue
        out.write(f"GROUPS  {step.email}  +{len(step.add)} -{len(step.remove)}\n")
    # The Platform answers 200 to a groups form even for an id it does not know, so the result is read back.
    after = {_key(a.email): a for a in platform.people()}
    for step in steps:
        account = after.get(_key(step.email))
        if step.exists and (account is None or tuple(sorted(account.groups)) != tuple(sorted(step.wanted))):
            failed += 1
            out.write(f"FAILED  {step.email}: the Platform does not show the planned groups\n")
    out.write("Done.\n" if not failed else f"{failed} step(s) failed.\n")
    return 1 if failed else 0


def cmd_check(platform: Platform, people, group_ids, args, out: TextIO) -> int:
    accounts = platform.people()
    steps = build_steps(people, group_ids, accounts, args.owner_email)
    failed = 0
    for step in steps:
        who = step.email + (" [owner]" if step.owner else "")
        if not step.exists:
            failed += 1
            out.write(f"FAIL  {who}: no account\n")
        elif step.done:
            out.write(f"PASS  {who}: {_names(step.actual, group_ids)}\n")
        else:
            failed += 1
            out.write(f"FAIL  {who}: missing {_names(step.add, group_ids)}; extra {_names(step.remove, group_ids)}\n")
    out.write(f"{len(steps) - failed} PASS, {failed} FAIL\n")
    return 1 if failed else 0


COMMANDS: Dict[str, Callable[..., int]] = {"plan": cmd_plan, "apply": cmd_apply, "check": cmd_check}


def _is_loopback(base_url: str) -> bool:
    host = (urlsplit(base_url).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(description="Seed demo accounts and group memberships into a local Knovas Platform.")
    sub = top.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "show what apply would do (read only)"),
                       ("apply", "create missing accounts and set the planned groups"),
                       ("check", "PASS or FAIL per account (read only)")):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--plan", required=True, dest="plan_file", help="YAML plan with a people: list")
        cmd.add_argument("--groups", required=True, dest="groups_file",
                         help='JSON {"groups": {"<name>": "<core group id>"}}')
        cmd.add_argument("--base-url", required=True, help="e.g. http://127.0.0.1:5890")
        cmd.add_argument("--admin-email", required=True, help="an administrator account of that Platform")
        cmd.add_argument("--owner-email", default=DEFAULT_OWNER,
                         help=f"account that only ever gets the admin group added (default {DEFAULT_OWNER}); "
                              "empty for none")
        cmd.add_argument("--allow-remote", action="store_true", help="accept a base URL that is not loopback")
        if name == "apply":
            cmd.add_argument("--password-file", help="email=password lines for accounts to create")
            cmd.add_argument("--logins-out", help="file that receives generated passwords (mode 0600, appended)")
    return top


def main(argv: Optional[Sequence[str]] = None, *, out: TextIO = sys.stdout,
         session: Optional[requests.Session] = None) -> int:
    args = parser().parse_args(argv)
    try:
        if not _is_loopback(args.base_url) and not args.allow_remote:
            raise ToolError(f"{args.base_url} is not a local address. This tool seeds demo data; "
                            "pass --allow-remote if that is really meant.")
        people = load_people(args.plan_file)
        group_ids = load_group_ids(args.groups_file)
        password = os.environ.get(PASSWORD_ENV) or getpass.getpass(f"Password of {args.admin_email}: ")
        platform = Platform(args.base_url, session=session)
        platform.login(args.admin_email, password)
        return COMMANDS[args.command](platform, people, group_ids, args, out)
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except requests.RequestException as exc:
        print(f"error: the Platform did not answer ({type(exc).__name__})", file=sys.stderr)
        return 2
    except (OSError, ValueError, yaml.YAMLError) as exc:  # an unreadable plan, groups or password file
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
