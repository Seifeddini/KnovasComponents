"""«Eigene Ansichten»: the page, the list, a view's document and its read (spec P-2 to P-4).

Blueprint-factory shape of views_routes: the app passes its collaborators in, so
this module imports nothing from app.py. The blueprint's name is not one of the
CSRF-exempt prefixes, so the app's header gate covers the read like every other
POST. While the feature is off for a request (``enabled``), or the signed-in
person may open no valid view (an administrator: while no view folder exists at
all, ``may_enter``), every route answers the same 404; a view the person may
not open answers the 404 of a view that does not exist.

Plan: docs/superpowers/plans/2026-11-13-custom-views.md (Task 9)
"""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from flask import Blueprint, abort, jsonify, make_response, render_template, request

from custom_views.budget import OneAtATime, shared_budget
from custom_views.document import build_document, new_nonce
from custom_views.query import Forbidden, QueryError, authorize, parse_query
from custom_views.read import BudgetExceeded, TooBroad, run_read
from custom_views.page_store import DRAFT_PREFIX, PAGE_PREFIX, PageError
from custom_views.registry import Registry, View
from custom_views.settings import CustomViewsSettings
from graph_views.reader import GraphReader, ReadFailed
from graph_views.topology import subject_key
from identity import audit as audit_log

logger = logging.getLogger(__name__)

PAGE_HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": "frame-ancestors 'self'; frame-src 'none'; object-src 'none'; base-uri 'self'",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cache-Control": "no-store",
}
DOCUMENT_HEADERS = {
    "Content-Security-Policy": "sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}

NOT_FOUND = "Diese Ansicht gibt es nicht."
SIGNED_OUT = "Nicht angemeldet."
REFUSED = "Diese Anfrage ist nicht erlaubt."
BUSY = "Es läuft schon eine Abfrage. Bitte warten, bis sie fertig ist."
BRAIN_DOWN = "Der Wissensgraph antwortet gerade nicht. Bitte erneut versuchen."

AUDIT_ACTION = "custom_view.read"


def _changed_at(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")


def _error(status: int, message: str, **headers: str):
    response = jsonify({"success": False, "error": message})
    response.status_code = status
    response.headers.update(headers)
    return response


def _retry_after(seconds: float) -> str:
    return str(max(1, math.ceil(seconds)))


def may_enter(registry: Registry, user: Any, *, pages_on: bool = False) -> bool:
    """Whether this person gets the entry and the page: a valid view they may open; for an
    administrator any view folder at all, valid or invalid, so they can read why a view is
    invalid (spec P-1). With «Seiten» on (AI center E16), everyone signed in: their pages and the
    pages shared with them are views too. A view's own routes still need it valid and allowed."""
    if user is None:
        return False
    if pages_on:
        return True
    if registry.for_roles(user.roles):
        return True
    return "admin" in user.roles and bool(registry.views() or registry.invalid())


class OncePer:
    """Lets a call through at most once per ``seconds``: a warning that would otherwise repeat on
    every request."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self._seconds = float(seconds)
        self._clock = clock
        self._last: Optional[float] = None
        self._lock = threading.Lock()

    def ready(self) -> bool:
        with self._lock:
            now = self._clock()
            if self._last is not None and now - self._last < self._seconds:
                return False
            self._last = now
            return True


def create_custom_views_blueprint(*, gate: Any, registry: Registry, settings: CustomViewsSettings,
                                  client: Callable[[], Any], cache: Any, workers: int,
                                  views_reader: Callable[[Any], Any],
                                  enabled: Callable[[], bool], page_context: Callable[[], dict],
                                  csrf_valid: Callable[[str], bool],
                                  pages: Optional[Callable[[], Any]] = None,
                                  drafts: Optional[Callable[[], Any]] = None,
                                  brain_record: Optional[Callable[[Any, str], dict]] = None) -> Blueprint:
    """Build the blueprint.

    Args:
        gate: the IdentityGate (the feature exists only with user accounts on).
        registry: the views folder.
        settings: the feature's settings (limits, budget).
        client: zero-arg callable -> the Knovas client the search uses (signed as the user).
        cache: the views' TopologyCache (per-subject topology and facts).
        workers: parallel requests per batch for the reader.
        views_reader: Knovas client -> the reader the existing views build for it (their pacer). A
            per-node fallback state a read loads keeps it, so the existing views' later expansions of
            that state stay paced; the read itself never uses it.
        enabled: True while the feature is on (switch, accounts, graph mode, no folder refusal).
        page_context: template variables of the platform layout (sidebar, brand, csrf, asset version).
        csrf_valid: the app's check of a submitted CSRF token.
        pages: «Seiten» (AI center E16): zero-arg callable -> this request's ``PageStore``, or None while
            pages are off. Pages are views ``page-<hex>``; the library is ``/seiten``.
        drafts: zero-arg callable -> the ``DraftViews`` (proposals under review, ``draft-<thread>-<digest>``,
            loaded from the Agents service as the person), or None.
        brain_record: (user, page id) -> outcome; writes the page's Page node as the person (best effort).
    """
    bp = Blueprint("custom_views", __name__)
    # Its own refusing budget: custom views never wait on the views' pacer (spec P-4).
    budget = shared_budget(settings.facts_per_minute, capacity=settings.max_nodes)
    running = OneAtATime()

    def is_api() -> bool:
        return request.path.startswith("/api/")

    def not_found():
        if is_api():
            return _error(404, NOT_FOUND)
        abort(404)

    def store():
        return pages() if pages is not None else None

    def user_views(user) -> list:
        """The picker's entries: the folder's views, then the person's pages (id, title, description)."""
        items = [{"id": v.manifest.id, "title": dict(v.manifest.title),
                  "description": dict(v.manifest.description) if v.manifest.description is not None else None}
                 for v in registry.for_roles(user.roles)]
        pages_now = store()
        if pages_now is not None:
            items += [{"id": vid, "title": {"de": title, "en": title}, "description": None, "page": True}
                      for vid, title in pages_now.views_for(user)]
        return items

    def view_for(user, view_id: str) -> Optional[View]:
        if view_id.startswith(PAGE_PREFIX):
            pages_now = store()
            return pages_now.view(view_id, user) if pages_now is not None else None
        if view_id.startswith(DRAFT_PREFIX):
            return drafts().view(view_id, user) if drafts is not None and drafts() is not None else None
        view = registry.get(view_id)
        if view is None or not view.manifest.allows(user.roles):
            return None
        return view

    @bp.before_request
    def require_the_feature():
        """Off, signed out or without a view to enter by (``may_enter``): nothing is here."""
        if not enabled():
            return not_found()
        user = gate.current_user()
        if user is None:            # the identity gate refused first; this is the second line
            return _error(401, SIGNED_OUT) if is_api() else abort(404)
        if not may_enter(registry, user, pages_on=pages is not None):
            return not_found()
        return None

    @bp.after_request
    def no_store(response):
        if is_api():
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    # -- the page -------------------------------------------------------------------

    @bp.route("/custom-views", defaults={"view_id": None})
    @bp.route("/custom-views/<view_id>")
    def page(view_id: Optional[str]):
        user = gate.current_user()
        views = user_views(user)
        if view_id is not None:
            shown = view_for(user, view_id)
            if shown is None:
                abort(404)
            if not any(v["id"] == view_id for v in views):    # a draft under review, or a page shown to an admin
                prefix = "Vorschau: " if view_id.startswith(DRAFT_PREFIX) else ""
                views = views + [{"id": view_id, "title": {"de": prefix + shown.manifest.title.get("de", ""),
                                                           "en": shown.manifest.title.get("en", "")}}]
        is_admin = "admin" in user.roles
        response = make_response(render_template(
            "custom_views.html",
            active_nav="custom_views",
            **page_context(),
            custom_views=[{"id": v["id"], "title": v["title"].get("de") or v["id"]} for v in views],
            current_view=view_id,
            is_admin=is_admin,
            invalid_views=[{"id": i.id, "reason": i.reason} for i in registry.invalid()] if is_admin else [],
        ))
        response.headers.update(PAGE_HEADERS)
        return response

    # -- the list ---------------------------------------------------------------------

    @bp.route("/api/custom-views")
    def list_views():
        """The person's views (the picker). An administrator also gets every valid view's files,
        whatever its roles (spec P-1, per view), and the invalid views."""
        user = gate.current_user()
        is_admin = "admin" in user.roles
        items = user_views(user)
        body = {"views": items,
                "invalid": [{"id": i.id, "reason": i.reason} for i in registry.invalid()] if is_admin else []}
        if is_admin:
            body["files_by_view"] = [
                {"id": view.manifest.id, "title": dict(view.manifest.title),
                 "files": [{"name": f.name, "sha256": f.sha256, "changed_at": _changed_at(f.mtime)}
                           for f in view.files.values()]}
                for view in registry.views()]
        return jsonify(body)

    # -- the document -----------------------------------------------------------------

    @bp.route("/api/custom-views/<view_id>/document")
    def document(view_id: str):
        """For the Platform's page only: JSON behind the CSRF header, never a navigation (P-3)."""
        view = view_for(gate.current_user(), view_id)
        if view is None:
            return _error(404, NOT_FOUND)
        if not csrf_valid(str(request.headers.get("X-CSRF-Token", "") or "")):
            return _error(403, REFUSED)
        if (request.headers.get("Sec-Fetch-Dest") or "empty") != "empty":
            return _error(403, REFUSED)
        manifest = view.manifest
        response = jsonify({"title": dict(manifest.title), "html": build_document(view, new_nonce()),
                            "links": list(manifest.link_hosts)})
        response.headers.update(DOCUMENT_HEADERS)
        return response

    # -- the read ---------------------------------------------------------------------

    def audit(user, view_id: str, kind: str, *, nodes: int, complete: bool, outcome: str) -> None:
        """Who read which view, which type, how many nodes, complete or not; never content (P-4)."""
        audit_log.record(gate.connection(), action=AUDIT_ACTION, actor=user, target_type="custom_view",
                         target_id=view_id, outcome="ok" if outcome == "ok" else "denied",
                         detail={"type": kind, "nodes": nodes, "complete": complete, "outcome": outcome})

    @bp.route("/api/custom-views/<view_id>/read", methods=["POST"])
    def read(view_id: str):
        user = gate.current_user()
        view = view_for(user, view_id)
        if view is None:
            return _error(404, NOT_FOUND)
        try:
            query = parse_query(request.get_json(silent=True), max_nodes=settings.max_nodes)
        except QueryError as exc:
            return _error(400, str(exc))
        try:
            authorize(query, view.manifest)     # before anything is read; run_read checks again
        except Forbidden as exc:
            audit(user, view_id, query.type, nodes=0, complete=False, outcome="forbidden")
            return _error(403, str(exc))

        key = str(user.id)
        if not running.try_enter(key):
            return _error(429, BUSY, **{"Retry-After": "1"})
        try:
            knovas = client()
            reader = GraphReader(knovas, acquire=None, workers=workers)
            # A missing state is loaded with this read's reader; a per-node fallback index keeps the
            # views' paced one. run_read expands through ``reader`` whoever loaded the state.
            state = cache.get(subject_key(knovas), reader, index_reader=views_reader(knovas))
            answer = run_read(query, view.manifest, state, reader, budget, max_nodes=settings.max_nodes)
        except Forbidden as exc:
            audit(user, view_id, query.type, nodes=0, complete=False, outcome="forbidden")
            return _error(403, str(exc))
        except TooBroad as exc:
            return _error(422, str(exc))
        except BudgetExceeded as exc:
            return _error(429, str(exc), **{"Retry-After": _retry_after(exc.retry_after)})
        except PermissionError:
            return _error(401, SIGNED_OUT)
        except ReadFailed as exc:
            logger.warning("custom_views: brain read failed for %s: %s", view_id, exc)
            return _error(502, BRAIN_DOWN)
        finally:
            running.leave(key)
        audit(user, view_id, query.type, nodes=len(answer["nodes"]), complete=bool(answer["complete"]),
              outcome="ok")
        return jsonify(answer)

    # -- «Seiten»: the library of pages (AI center E16 S4) -----------------------------------------------------------

    def pages_or_404():
        pages_now = store()
        if pages_now is None:
            return None
        return pages_now

    def page_json(page: dict) -> dict:
        keep = ("id", "view_id", "title", "status", "current_version", "shared_version", "shared_roles",
                "share_request_version", "share_request_roles", "share_requested_at", "brain_written", "brain_key",
                "created_at", "updated_at", "mine", "sees_version")
        return {k: page.get(k) for k in keep if k in page}

    def page_error(exc: PageError):
        return _error(exc.status, str(exc))

    def recorded(user, page: dict) -> dict:
        """The page row's answer, after writing its Page node as this person (best effort)."""
        out = page_json(page)
        if brain_record is not None:
            try:
                out["brain"] = brain_record(user, page["id"])
            except Exception as exc:  # noqa: BLE001 - the page is saved; the Brain entry can be retried
                logger.warning("pages: brain record failed for %s (%s)", page["id"], type(exc).__name__)
                out["brain"] = {"status": "failed", "reason": "platform_error"}
        return out

    @bp.route("/seiten")
    def library():
        if pages_or_404() is None:
            abort(404)
        user = gate.current_user()
        response = make_response(render_template(
            "seiten.html", active_nav="seiten", **page_context(), is_admin="admin" in user.roles,
            my_roles=sorted(r for r in user.roles)))
        response.headers.update(PAGE_HEADERS)
        return response

    @bp.route("/api/pages")
    def list_pages():
        pages_now = pages_or_404()
        if pages_now is None:
            return not_found()
        user = gate.current_user()
        body = {"pages": [page_json(p) for p in pages_now.list_for(user)], "requests": []}
        if "admin" in user.roles:
            body["requests"] = [page_json(p) for p in pages_now.share_requests(user)]
        return jsonify(body)

    @bp.route("/api/pages/<page_id>/versions")
    def page_versions(page_id: str):
        pages_now = pages_or_404()
        if pages_now is None:
            return not_found()
        try:
            return jsonify({"versions": pages_now.versions(page_id, gate.current_user())})
        except PageError as exc:
            return page_error(exc)

    def change(page_id: str, action: str):
        pages_now = pages_or_404()
        if pages_now is None:
            return not_found()
        user = gate.current_user()
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        try:
            if action == "rollback":
                page = pages_now.roll_back(page_id, user, body.get("version"))
            elif action == "share":
                page = pages_now.request_share(page_id, user, body.get("roles"))
                return jsonify(page_json(page))               # nothing changes in the Brain until approved
            elif action == "decide":
                page = pages_now.decide_share(page_id, user, approve=body.get("approve") is True,
                                              version=body.get("version"), roles=body.get("roles"))
            elif action == "unshare":
                page = pages_now.unshare(page_id, user)
            elif action == "retire":
                page = pages_now.retire(page_id, user)
            elif action == "record":
                page = pages_now.get(page_id, user)
                if not page["mine"] and "admin" not in user.roles:
                    return _error(404, NOT_FOUND)
            else:
                return not_found()
        except PageError as exc:
            return page_error(exc)
        return jsonify(recorded(user, page))

    for action in ("rollback", "share", "decide", "unshare", "retire", "record"):
        bp.add_url_rule(f"/api/pages/<page_id>/{action}", f"page_{action}",
                        (lambda a: lambda page_id: change(page_id, a))(action), methods=["POST"])

    return bp
