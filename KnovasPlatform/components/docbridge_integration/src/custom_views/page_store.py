"""«Seiten»: pages an AI center thread built, stored in the Platform's database (AI center E16, S1 and S4).

A page is a custom view (DEC-0073) whose manifest and files come from the tables ``pages`` and ``page_versions``
(migration 0030) instead of the views folder. It is turned into the same ``View`` the folder's views are, and goes
through the same checks (``parse_manifest``, ``check_view``) before anyone sees it, so the sandbox, the policy and the
read (manifest reads ∩ the viewer's rights) are the custom views' own.

Ids. A saved page is the view ``page-<32 hex>`` (its UUID without dashes). A proposal still under review is the view
``draft-<thread 32 hex>-<digest>``, loaded from the Agents service as the person who reviews it (``DraftViews``).

Who sees what (D2, assumed 11 Dec 2026):

* the owner: every version, the current one on screen; saves, rolls back, asks to share, retires;
* others: only a page an administrator approved for one of their Platform roles, at exactly the approved version;
* an administrator: approves or declines a share request, takes a share back, retires any page.

Nothing here logs page content: log lines and audit rows carry ids, versions and digests.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple
from uuid import UUID

from custom_views.manifest import ManifestError, parse_manifest
from custom_views.registry import MANIFEST_FILE, View, ViewFile

PAGE_PREFIX = "page-"
DRAFT_PREFIX = "draft-"
_PAGE_ID = re.compile(r"page-([0-9a-f]{32})")
_DRAFT_ID = re.compile(r"draft-([0-9a-f]{32})-([0-9a-f]{64})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_FILE = re.compile(r"[A-Za-z0-9_-]{1,60}\.(?:html|js|css)")
_ROLE = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
MAX_FILES = 12
MAX_FILE_BYTES = 256 * 1024
MAX_BUNDLE_BYTES = 768 * 1024
MAX_ROLES = 20

_COLUMNS = ("id, owner_user_id, owner_person, title, status, current_version, thread_id, shared_version, "
            "shared_roles, share_request_version, share_request_roles, share_requested_at, brain_written, "
            "created_at, updated_at")


class PageError(Exception):
    status = 400
    reason = "page_invalid"


class PageInvalid(PageError):
    status = 422
    reason = "page_invalid"


class PageNotFound(PageError):
    status = 404
    reason = "page_missing"


class PageForbidden(PageError):
    status = 403
    reason = "forbidden"


def digest(manifest: Mapping[str, Any], files: Mapping[str, str]) -> str:
    """The Agents service's digest (``knovas_agents.pages.digest``), byte for byte: what the person approved."""
    canonical = json.dumps({"manifest": manifest, "files": dict(sorted(files.items()))}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def page_view_id(page_id: Any) -> str:
    return PAGE_PREFIX + UUID(str(page_id)).hex


def page_id_of(view_id: str) -> Optional[str]:
    match = _PAGE_ID.fullmatch(view_id or "")
    return str(UUID(match.group(1))) if match else None


def draft_view_id(thread_id: str, digest_: str) -> str:
    return f"{DRAFT_PREFIX}{UUID(str(thread_id)).hex}-{digest_}"


def draft_of(view_id: str) -> Optional[Tuple[str, str]]:
    match = _DRAFT_ID.fullmatch(view_id or "")
    return (str(UUID(match.group(1))), match.group(2)) if match else None


def brain_key(page_id: Any) -> str:
    return "PAGE-" + str(UUID(str(page_id)))


def build_view(view_id: str, manifest: Any, files: Any, *, roles: Iterable[str] = ()) -> View:
    """A page bundle as the custom views' ``View``, checked like a folder view; ``PageInvalid`` if it is not one.

    ``roles`` replaces the manifest's (always empty from an agent): who sees a page is decided here, never by the
    bundle. The bundle's own limits are the Agents service's, checked again.
    """
    if not isinstance(manifest, Mapping) or not isinstance(files, Mapping):
        raise PageInvalid("Die Seite ist unvollständig.")
    if "links" in manifest:
        raise PageInvalid("Eine Seite darf keine Adressen ausserhalb nennen.")
    if not 1 <= len(files) <= MAX_FILES:
        raise PageInvalid("Die Seite hat zu viele oder keine Dateien.")
    total = 0
    for name, text in files.items():
        if not isinstance(name, str) or not _FILE.fullmatch(name) or not isinstance(text, str):
            raise PageInvalid("Ein Dateiname der Seite ist ungültig.")
        size = len(text.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise PageInvalid("Eine Datei der Seite ist zu gross.")
        total += size
    if total > MAX_BUNDLE_BYTES:
        raise PageInvalid("Die Seite ist zu gross.")
    data = dict(manifest)
    data["roles"] = sorted(set(roles))
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    try:
        parsed = parse_manifest(view_id, raw)
    except ManifestError as exc:
        raise PageInvalid(str(exc)) from None
    named = {parsed.entry, *parsed.scripts, *parsed.styles}
    if named != set(files):
        raise PageInvalid("Die Dateien der Seite passen nicht zu ihrem Manifest.")
    now = time.time()
    view_files = {MANIFEST_FILE: ViewFile(MANIFEST_FILE, raw, hashlib.sha256(raw).hexdigest(), now)}
    for name, text in sorted(files.items()):
        blob = text.encode("utf-8")
        view_files[name] = ViewFile(name, blob, hashlib.sha256(blob).hexdigest(), now)
    view = View(manifest=parsed, files=MappingProxyType(view_files))
    from custom_views.document import check_view  # the registry's own hook (entry markup, UTF-8)

    try:
        check_view(view)
    except ManifestError as exc:
        raise PageInvalid(str(exc)) from None
    return view


def check_draft(draft: Any, digest_: str) -> Dict[str, Any]:
    """A draft from the Agents service, checked: its digest recomputed and equal, its bundle a valid view."""
    if not isinstance(draft, Mapping) or not _DIGEST.fullmatch(digest_ or ""):
        raise PageInvalid("Der Vorschlag ist unvollständig.")
    manifest, files = draft.get("manifest"), draft.get("files")
    if not isinstance(manifest, Mapping) or not isinstance(files, Mapping):
        raise PageInvalid("Der Vorschlag ist unvollständig.")
    if digest(manifest, files) != digest_:
        raise PageInvalid("Der Vorschlag passt nicht zu dem, was Sie geprüft haben.")
    coded_by = draft.get("coded_by")
    if not isinstance(coded_by, str) or not re.fullmatch(r"AGENT-[A-Za-z0-9._-]{1,120}", coded_by):
        raise PageInvalid("Der Vorschlag nennt keinen Agenten.")
    build_view(DRAFT_PREFIX + "check", manifest, files)
    return {"manifest": dict(manifest), "files": dict(files), "coded_by": coded_by, "digest": digest_}


def _roles(raw: Any) -> List[str]:
    if not isinstance(raw, (list, tuple)) or not 1 <= len(raw) <= MAX_ROLES:
        raise PageInvalid("Nennen Sie die Rollen, mit denen die Seite geteilt wird.")
    out = []
    for role in raw:
        if not isinstance(role, str) or not _ROLE.fullmatch(role):
            raise PageInvalid("Eine Rolle ist ungültig.")
        out.append(role)
    return sorted(set(out))


def _json(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _row(r) -> Dict[str, Any]:
    return {
        "id": str(r[0]), "owner_user_id": str(r[1]), "owner_person": r[2], "title": r[3], "status": r[4],
        "current_version": r[5], "thread_id": str(r[6]), "shared_version": r[7], "shared_roles": list(r[8] or []),
        "share_request_version": r[9], "share_request_roles": list(r[10] or []),
        "share_requested_at": r[11].isoformat() if r[11] else None, "brain_written": bool(r[12]),
        "created_at": r[13].isoformat() if r[13] else None, "updated_at": r[14].isoformat() if r[14] else None,
        "view_id": page_view_id(r[0]), "brain_key": brain_key(r[0]),
    }


def _is_admin(user: Any) -> bool:
    return "admin" in (getattr(user, "roles", None) or ())


class PageStore:
    """The pages of this Platform, over one identity connection (autocommit, like the other identity stores)."""

    def __init__(self, conn: Any, *, audit: Optional[Callable[..., None]] = None) -> None:
        self._conn = conn
        self._audit = audit

    def _record(self, action: str, user: Any, page_id: str, **detail: Any) -> None:
        if self._audit is not None:
            self._audit(self._conn, action=f"page.{action}", actor=user, target_type="page", target_id=page_id,
                        detail=detail)

    # -- reading -----------------------------------------------------------------------------------------------------

    def _get(self, page_id: Any) -> Optional[Dict[str, Any]]:
        try:
            pid = str(UUID(str(page_id)))
        except (ValueError, TypeError, AttributeError):
            return None
        r = self._conn.execute(f"SELECT {_COLUMNS} FROM pages WHERE id = %s", (pid,)).fetchone()
        return _row(r) if r else None

    @staticmethod
    def _sees(page: Dict[str, Any], user: Any) -> Optional[int]:
        """The version this person sees of the page, or None."""
        if page["status"] == "retired":
            return None
        if page["owner_user_id"] == str(user.id):
            return page["current_version"]
        if page["shared_version"] and set(page["shared_roles"]) & set(getattr(user, "roles", ()) or ()):
            return page["shared_version"]
        return None

    def get(self, page_id: Any, user: Any) -> Dict[str, Any]:
        """The page as this person may see it (owner or a role it is shared with; an administrator, every page)."""
        page = self._get(page_id)
        if page is None or (self._sees(page, user) is None and not _is_admin(user)):
            raise PageNotFound("Diese Seite gibt es nicht.")
        page["mine"] = page["owner_user_id"] == str(user.id)
        page["sees_version"] = self._sees(page, user)
        return page

    def list_for(self, user: Any) -> List[Dict[str, Any]]:
        """The person's own pages and the pages shared with one of their roles, newest first."""
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM pages WHERE status <> 'retired' AND "
            "(owner_user_id = %s OR (shared_version IS NOT NULL AND shared_roles && %s::text[])) "
            "ORDER BY updated_at DESC", (str(user.id), sorted(getattr(user, "roles", ()) or ()))).fetchall()
        out = []
        for r in rows:
            page = _row(r)
            page["mine"] = page["owner_user_id"] == str(user.id)
            page["sees_version"] = self._sees(page, user)
            out.append(page)
        return out

    def share_requests(self, user: Any) -> List[Dict[str, Any]]:
        """Open share requests, for an administrator."""
        if not _is_admin(user):
            raise PageForbidden("Freigaben erteilen nur Administratoren.")
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM pages WHERE share_request_version IS NOT NULL AND status <> 'retired' "
            "ORDER BY share_requested_at").fetchall()
        return [_row(r) for r in rows]

    def versions(self, page_id: Any, user: Any) -> List[Dict[str, Any]]:
        """Every version of a page, for its owner or an administrator (ids, digests, reads; no files)."""
        page = self.get(page_id, user)
        if not page["mine"] and not _is_admin(user):
            raise PageNotFound("Diese Seite gibt es nicht.")
        rows = self._conn.execute(
            "SELECT version, digest, manifest, coded_by, saved_at FROM page_versions WHERE page_id = %s "
            "ORDER BY version DESC", (page["id"],)).fetchall()
        return [{"version": r[0], "digest": r[1], "reads": (_json(r[2]) or {}).get("reads", {}),
                 "title": (_json(r[2]) or {}).get("title", {}), "coded_by": r[3],
                 "saved_at": r[4].isoformat() if r[4] else None} for r in rows]

    def view(self, view_id: str, user: Any) -> Optional[View]:
        """The ``View`` of ``page-<hex>`` at the version this person sees, or None. An administrator previews the
        version a share request names, so they approve what they saw."""
        pid = page_id_of(view_id)
        if pid is None:
            return None
        page = self._get(pid)
        if page is None:
            return None
        version = self._sees(page, user)
        if version is None and _is_admin(user) and page["status"] != "retired":
            version = page["share_request_version"] or page["shared_version"] or page["current_version"]
        if version is None:
            return None
        r = self._conn.execute("SELECT manifest, files FROM page_versions WHERE page_id = %s AND version = %s",
                               (pid, version)).fetchone()
        if r is None:
            return None
        try:
            return build_view(view_id, _json(r[0]), _json(r[1]), roles=page["shared_roles"])
        except PageInvalid:
            return None

    def views_for(self, user: Any) -> List[Tuple[str, str]]:
        """(view id, German title) of every page this person sees, for the custom views' picker."""
        return [(p["view_id"], p["title"]) for p in self.list_for(user)]

    # -- writing -----------------------------------------------------------------------------------------------------

    def save(self, user: Any, *, person: str, thread_id: str, draft: Mapping[str, Any]) -> Dict[str, Any]:
        """Save an approved draft (``check_draft``'s output): a new page, or the next version of the page this thread
        already saved for this person. The same digest twice is the same version (a repeated click saves once)."""
        manifest, files = draft["manifest"], draft["files"]
        title = str((manifest.get("title") or {}).get("de") or "Seite").strip()[:120] or "Seite"
        tid = str(UUID(str(thread_id)))
        with self._conn.transaction():
            r = self._conn.execute(f"SELECT {_COLUMNS} FROM pages WHERE thread_id = %s AND owner_user_id = %s "
                                   "FOR UPDATE", (tid, str(user.id))).fetchone()
            if r is None:
                r = self._conn.execute(
                    "INSERT INTO pages (owner_user_id, owner_person, title, current_version, thread_id) "
                    f"VALUES (%s, %s, %s, 1, %s) RETURNING {_COLUMNS}", (str(user.id), person, title, tid)).fetchone()
                page = _row(r)
                version = 1
                created = True
            else:
                page = _row(r)
                if page["status"] == "retired":
                    raise PageForbidden("Diese Seite ist stillgelegt.")
                same = self._conn.execute("SELECT version FROM page_versions WHERE page_id = %s AND digest = %s",
                                          (page["id"], draft["digest"])).fetchone()
                if same is not None:
                    return {**page, "version": same[0], "created": False, "new_version": False}
                version = int(self._conn.execute("SELECT coalesce(max(version), 0) + 1 FROM page_versions "
                                                 "WHERE page_id = %s", (page["id"],)).fetchone()[0])
                created = False
            self._conn.execute(
                "INSERT INTO page_versions (page_id, version, digest, manifest, files, coded_by, saved_by) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (page["id"], version, draft["digest"], json.dumps(manifest, ensure_ascii=False),
                 json.dumps(files, ensure_ascii=False), draft["coded_by"], str(user.id)))
            r = self._conn.execute(
                "UPDATE pages SET current_version = %s, title = %s, brain_written = false, updated_at = now() "
                f"WHERE id = %s RETURNING {_COLUMNS}", (version, title, page["id"])).fetchone()
            page = _row(r)
        self._record("saved", user, page["id"], version=version, digest=draft["digest"], coded_by=draft["coded_by"])
        return {**page, "version": version, "created": created, "new_version": True}

    def _owned(self, page_id: Any, user: Any) -> Dict[str, Any]:
        page = self.get(page_id, user)
        if not page["mine"]:
            raise PageForbidden("Nur wer die Seite gespeichert hat, kann das.")
        if page["status"] == "retired":
            raise PageForbidden("Diese Seite ist stillgelegt.")
        return page

    def roll_back(self, page_id: Any, user: Any, version: Any) -> Dict[str, Any]:
        page = self._owned(page_id, user)
        if isinstance(version, bool) or not isinstance(version, int):
            raise PageInvalid("Welche Version?")
        if self._conn.execute("SELECT 1 FROM page_versions WHERE page_id = %s AND version = %s",
                              (page["id"], version)).fetchone() is None:
            raise PageNotFound("Diese Version gibt es nicht.")
        r = self._conn.execute(f"UPDATE pages SET current_version = %s, brain_written = false, updated_at = now() "
                               f"WHERE id = %s RETURNING {_COLUMNS}", (version, page["id"])).fetchone()
        self._record("rolled_back", user, page["id"], version=version, before=page["current_version"])
        return _row(r)

    def request_share(self, page_id: Any, user: Any, roles: Any) -> Dict[str, Any]:
        """Ask an administrator to share the current version with these Platform roles (D2: approved per version)."""
        page = self._owned(page_id, user)
        wanted = _roles(roles)
        r = self._conn.execute(
            "UPDATE pages SET share_request_version = current_version, share_request_roles = %s, "
            f"share_requested_at = now(), updated_at = now() WHERE id = %s RETURNING {_COLUMNS}",
            (wanted, page["id"])).fetchone()
        self._record("share_requested", user, page["id"], version=page["current_version"], roles=wanted)
        return _row(r)

    def decide_share(self, page_id: Any, user: Any, *, approve: bool, version: Any, roles: Any = None) -> Dict[str, Any]:
        """An administrator approves or declines the open request, naming the version and the roles they saw.

        An approval is bound to both: if the owner asked again in the meantime (another version or other
        roles), the approval is refused rather than applied to a request the administrator never saw."""
        if not _is_admin(user):
            raise PageForbidden("Freigaben erteilen nur Administratoren.")
        with self._conn.transaction():
            r = self._conn.execute(f"SELECT {_COLUMNS} FROM pages WHERE id = %s FOR UPDATE",
                                   (str(self._id(page_id)),)).fetchone()
            if r is None:
                raise PageNotFound("Diese Seite gibt es nicht.")
            page = _row(r)
            if page["share_request_version"] is None or page["status"] == "retired":
                raise PageInvalid("Für diese Seite ist keine Freigabe offen.")
            changed = PageInvalid("Die Anfrage hat sich geändert. Bitte die Seite nochmals ansehen.")
            if version != page["share_request_version"]:
                raise changed
            if approve:
                try:
                    seen_roles = _roles(roles)
                except PageInvalid:
                    raise changed from None
                if seen_roles != sorted(page["share_request_roles"]):
                    raise changed
                r = self._conn.execute(
                    "UPDATE pages SET status = 'shared', shared_version = %s, "
                    "shared_roles = %s, shared_by = %s, shared_at = now(), "
                    "share_request_version = NULL, share_request_roles = '{}', share_requested_at = NULL, "
                    f"brain_written = false, updated_at = now() WHERE id = %s RETURNING {_COLUMNS}",
                    (page["share_request_version"], seen_roles, str(user.id), page["id"])).fetchone()
            else:
                r = self._conn.execute(
                    "UPDATE pages SET share_request_version = NULL, share_request_roles = '{}', "
                    f"share_requested_at = NULL, updated_at = now() WHERE id = %s RETURNING {_COLUMNS}",
                    (page["id"],)).fetchone()
        self._record("share_approved" if approve else "share_declined", user, page["id"],
                     version=page["share_request_version"], roles=page["share_request_roles"])
        return _row(r)

    def unshare(self, page_id: Any, user: Any) -> Dict[str, Any]:
        """The owner or an administrator takes a share back: only the owner sees the page again."""
        page = self.get(page_id, user)
        if not page["mine"] and not _is_admin(user):
            raise PageForbidden("Nur wer die Seite gespeichert hat oder ein Administrator kann das.")
        r = self._conn.execute(
            "UPDATE pages SET status = CASE WHEN status = 'retired' THEN status ELSE 'saved' END, "
            "shared_version = NULL, shared_roles = '{}', shared_by = NULL, shared_at = NULL, brain_written = false, "
            f"updated_at = now() WHERE id = %s RETURNING {_COLUMNS}", (page["id"],)).fetchone()
        self._record("unshared", user, page["id"])
        return _row(r)

    def retire(self, page_id: Any, user: Any) -> Dict[str, Any]:
        """Nobody sees the page any more; its versions stay (history). The owner or an administrator."""
        page = self.get(page_id, user)
        if not page["mine"] and not _is_admin(user):
            raise PageForbidden("Nur wer die Seite gespeichert hat oder ein Administrator kann das.")
        r = self._conn.execute(
            "UPDATE pages SET status = 'retired', shared_version = NULL, shared_roles = '{}', "
            "share_request_version = NULL, share_request_roles = '{}', share_requested_at = NULL, "
            f"brain_written = false, updated_at = now() WHERE id = %s RETURNING {_COLUMNS}", (page["id"],)).fetchone()
        self._record("retired", user, page["id"])
        return _row(r)

    def mark_brain(self, page_id: str, written: bool) -> None:
        self._conn.execute("UPDATE pages SET brain_written = %s WHERE id = %s", (written, str(self._id(page_id))))

    def version_row(self, page_id: str, version: int) -> Optional[Dict[str, Any]]:
        r = self._conn.execute("SELECT digest, manifest, coded_by FROM page_versions WHERE page_id = %s AND "
                               "version = %s", (str(self._id(page_id)), version)).fetchone()
        return {"digest": r[0], "manifest": _json(r[1]), "coded_by": r[2]} if r else None

    @staticmethod
    def _id(page_id: Any) -> UUID:
        try:
            return UUID(str(page_id))
        except (ValueError, TypeError, AttributeError):
            raise PageNotFound("Diese Seite gibt es nicht.") from None


def page_changes(page: Mapping[str, Any], version: Mapping[str, Any], *, exists: bool) -> List[Dict[str, Any]]:
    """The change set that records a page in the Brain (an ``ApprovedWrites`` set, written as the person): the Page
    node with its facts and the edge to its owner. ``coded_by`` (the agent) goes in its own set
    (``coded_by_changes``): an agent node the person cannot see must not stop the page from being recorded."""
    key = page["brain_key"]
    manifest = version.get("manifest") or {}
    title = manifest.get("title") or {}
    reads = "; ".join(f"{t}: {', '.join(f)}" for t, f in sorted((manifest.get("reads") or {}).items()))
    changes: List[Dict[str, Any]] = []
    if not exists:
        changes.append({"op": "create_node", "type": "Page", "key": key, "name": page["title"]})
    else:
        changes.append({"op": "update_node", "type": "Page", "key": key, "name": page["title"]})
    facts = (("status", page["status"]), ("title_en", title.get("en") or ""),
             ("version", str(page["current_version"])), ("bundle_sha256", version["digest"]),
             ("reads", reads[:2000]), ("made_in_thread", page["thread_id"]), ("platform_page", page["id"]))
    for fact, value in facts:
        if value:
            changes.append({"op": "set_fact", "type": "Page", "key": key, "fact": fact, "value": value})
    if not exists:
        changes.append({"op": "link", "type": "Page", "key": key, "relation": "owned_by",
                        "target_type": "Person", "target": page["owner_person"]})
    return changes


def coded_by_changes(page: Mapping[str, Any], version: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [{"op": "link", "type": "Page", "key": page["brain_key"], "relation": "coded_by",
             "target_type": "Agent", "target": version["coded_by"]}]


class DraftViews:
    """Proposals under review as views (``draft-<thread>-<digest>``), loaded from the Agents service as the person.

    ``load(user, thread_id, digest)`` returns the draft dict or None. A loaded draft is kept per person for
    ``ttl`` seconds: it cannot change (its digest names it), and a page's reads call ``view`` once each.
    """

    def __init__(self, load: Callable[[Any, str, str], Optional[Mapping[str, Any]]], *, ttl: float = 600.0,
                 clock: Callable[[], float] = time.monotonic, max_entries: int = 256) -> None:
        self._load = load
        self._ttl = ttl
        self._clock = clock
        self._max = max_entries
        self._lock = threading.Lock()
        self._cache: Dict[Tuple[str, str, str], Tuple[float, View]] = {}

    def view(self, view_id: str, user: Any) -> Optional[View]:
        parts = draft_of(view_id)
        if parts is None or user is None:
            return None
        thread_id, digest_ = parts
        key = (str(user.id), thread_id, digest_)
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and now - hit[0] < self._ttl:
                return hit[1]
        try:
            draft = self._load(user, thread_id, digest_)
            if draft is None:
                return None
            checked = check_draft(draft, digest_)
            view = build_view(view_id, checked["manifest"], checked["files"])
        except PageInvalid:
            return None
        with self._lock:
            if len(self._cache) >= self._max:
                self._cache.clear()
            self._cache[key] = (now, view)
        return view


def record_in_brain(store: PageStore, page_id: str, writes: Callable[[], Any]) -> Dict[str, Any]:
    """Write the page's Page node as the signed-in person (``writes()`` builds a fresh ``ApprovedWrites`` with their
    key and client). Returns {"status": "applied" | "refused" | "failed", "reason"?, "coded_by"?}. The page row is
    marked written only when the node is. ``coded_by`` goes last and alone; its failure is reported, never fatal."""
    page = store._get(page_id)
    if page is None:
        return {"status": "failed", "reason": "page_missing"}
    version = store.version_row(page["id"], page["current_version"])
    if version is None:
        return {"status": "failed", "reason": "version_missing"}
    first = writes()                    # the sets after it share its waits for the Brain's rate limit
    out = first.apply(page_changes(page, version, exists=False))
    if out.get("status") == "refused" and out.get("reason") == "node_exists":
        out = first.again().apply(page_changes(page, version, exists=True))
    if out.get("status") != "applied":
        return {"status": out.get("status") or "failed", "reason": out.get("reason") or "failed"}
    linked = first.again().apply(coded_by_changes(page, version))
    store.mark_brain(page["id"], True)
    result = {"status": "applied"}
    if linked.get("status") != "applied":
        result["coded_by"] = linked.get("reason") or "failed"
    return result
