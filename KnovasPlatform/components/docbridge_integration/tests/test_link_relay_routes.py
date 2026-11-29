"""Knovas Link relays exactly the Brain calls brain-runner makes (SS-953 D2, N2; protocol v1 limit F6).

brain-runner is the one component that calls the Brain through Link's relay. Link's list (``KnovasLink/src/knovas_link/
relay.py``, ``ROUTES``) names each method and route it passes; everything else is 403 ``not_relayed``. This test reads
the installed brain-runner's code (CI installs it, pinned; the tests that need it skip without it) and holds the two
together: every call the runner makes is relayed, and every route Link relays is one the runner calls. A runner that
starts calling a new route fails here, not at a site.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

LINK_SRC = Path(__file__).resolve().parents[4] / "KnovasLink" / "src"
if str(LINK_SRC) not in sys.path:
    sys.path.insert(0, str(LINK_SRC))

from knovas_link import relay  # noqa: E402

METHODS = {"get": "GET", "post": "POST", "read_post": "POST", "patch": "PATCH", "delete": "DELETE"}
#: Routes Link relays for a newer brain-runner than CI's pinned one: the apply's delete grant (grant.py, SS-953 D2).
#: Once the pin includes grant.py the runner calls them and this set must be empty of what it calls.
NEWER_THAN_THE_PIN = {("POST", "secured/delete-grants"), ("POST", "secured/delete-grants/{id}/close")}


def _runner_dir() -> Path:
    spec = importlib.util.find_spec("brain_runner")
    if spec is None or not spec.submodule_search_locations:
        pytest.skip("brain-runner is not installed (CI installs it, pinned)")
    return Path(next(iter(spec.submodule_search_locations)))


def _render(node, constants: dict) -> str | None:
    """A path literal as it is sent: an f-string's fields read as one segment ("x"), a module constant as its value;
    None when it is no string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            elif isinstance(part, ast.FormattedValue) and isinstance(part.value, ast.Name) and part.value.id in constants:
                out.append(constants[part.value.id])
            else:
                out.append("x")
        return "".join(out)
    return None


def _brain(path: str | None) -> str | None:
    if not path or not path.startswith("secured/"):
        return None
    return path.split("?", 1)[0]


def runner_calls() -> tuple[set, set]:
    """(calls, loose): each (method, path) the runner's code sends, and the Brain paths it builds elsewhere (a path
    put together before the call that sends it, sent by some method)."""
    calls, loose = set(), set()
    for source in sorted(_runner_dir().rglob("*.py")):
        if "tests" in source.parts:
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"))
        constants = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
                     for t in n.targets if isinstance(t, ast.Name)
                     and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)}
        used = set()
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
                continue
            name, args = node.func.attr, node.args
            if name == "request" and len(args) >= 2 and isinstance(args[0], ast.Constant):
                method, target = str(args[0].value).upper(), args[1]
            elif name in METHODS:
                method, target = METHODS[name], args[0]
            else:
                continue
            path = _brain(_render(target, constants))
            if path:
                calls.add((method, path))
                used.add(id(target))
        parts = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in used | parts:
                path = _brain(_render(node, constants))
                if path and not any(path == p for _m, p in calls):
                    loose.add(path)
    return calls, loose


def _route_of(method: str, path: str):
    segments = path.split("/")
    for allowed in relay.ROUTES:
        template = allowed[1].split("/")
        if allowed[0] == method and len(template) == len(segments) and all(
                t == "{id}" or t == s for t, s in zip(template, segments)):
            return allowed
    return None


def test_every_call_brain_runner_makes_is_relayed():
    calls, _loose = runner_calls()
    assert len(calls) >= 20, f"the scan found only {len(calls)} calls: it is broken, not the list"
    missing = sorted((m, p) for m, p in calls if relay.relayed_path(m, p) is None)
    assert missing == [], f"brain-runner calls routes Link does not relay: {missing}"


def test_every_path_brain_runner_builds_is_relayed_by_some_method():
    _calls, loose = runner_calls()
    missing = sorted(p for p in loose if not any(relay.relayed_path(m, p) for m in ("GET", "POST", "PATCH", "PUT",
                                                                                     "DELETE")))
    assert missing == [], f"brain-runner builds Brain paths Link does not relay: {missing}"


def test_link_relays_nothing_brain_runner_does_not_call():
    calls, loose = runner_calls()
    used = {_route_of(m, p) for m, p in calls}
    used |= {r for p in loose for r in relay.ROUTES if r[0] == "GET" and _route_of("GET", p) == r}
    extra = sorted(set(relay.ROUTES) - used - NEWER_THAN_THE_PIN)
    assert extra == [], f"Link relays routes brain-runner never calls: {extra}"
    if (_runner_dir() / "grant.py").is_file():
        assert NEWER_THAN_THE_PIN <= used, "the pinned runner opens delete grants now: empty NEWER_THAN_THE_PIN"


def test_the_only_deletes_relayed_are_the_runners_and_the_server_guards_them():
    calls, _loose = runner_calls()
    deletes = {_route_of(m, p) for m, p in calls if m == "DELETE"}
    assert deletes == {("DELETE", "secured/graph/edges/{id}"), ("DELETE", "secured/delete_information_object")}
    assert "x-delete-grant" in relay.REQUEST_HEADERS
