"""
Web Interface for DocBridge Document Search

Flask-based web application for lawyers to search and access DocBridge documents
through Knovas.
"""

import sys
import io
import os
import json
import hmac
import secrets
import threading
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from flask import Flask, render_template, request, jsonify, send_file, session, redirect, url_for, g
from flask_cors import CORS
import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
import re

import requests

from config_loader import get_config
import german_text
from context_store import (
    enrich_result_with_context,
    indexed_text,
    load_context,
    sentences_by_number_map,
)
from context_store import query_terms as context_query_terms
import doc_fields_view
from knovas_client import KnovasAPIClient, QueryRejected
from file_utils import AutoDocFileHandler
from document_grants import DEFAULT_TTL_SECONDS as GRANT_TTL_DEFAULT
from document_grants import DocumentGrantStore
from ontology_filters import get_filter_engine
from ontology_store import get_ontology
from web_interface import doc_fields_routes
from web_interface.login_throttle import LoginThrottle
from web_interface.preview import (
    PreviewFailed,
    PreviewUnsupported,
    extract_markdown,
    highlight_pdf,
    passage_anchors,
    preview_kind,
    render_first_page_png,
)
from unc_path import (
    filesystem_path_to_client_local,
    map_path_with_roots,
    normalize_client_local_root,
    normalize_local_root,
    normalize_unc_root,
    parse_unc_roots_list,
)

logger = logging.getLogger(__name__)

#: Loggers that print customer text at DEBUG (FU-39): the Anthropic SDK logs every request's options (the
#: assistant's instruction, passages and question; the views assistant's definitions) and a transport error's text,
#: and the HTTP libraries their exceptions. ``urllib3`` (under ``requests``, the Core client's library) logs every
#: request line with its path and query string: a group's id, a document's pointer (FU-43). Held at INFO or above,
#: whatever LOG_LEVEL says.
QUIET_LOGGERS = ('anthropic', 'httpx', 'httpx2', 'httpcore', 'httpcore2', 'urllib3')

#: urllib3's own loggers, one per module. Its WARNINGs still pass the INFO hold above, and two of them name the
#: address: "Failed to parse headers (url=<the whole URL>)", with the unparsed header text as the exception, and
#: "Retrying ... : <path and query>". A filter on a logger sees only the records of that logger, so each gets one.
URLLIB3_LOGGERS = ('urllib3', 'urllib3.connection', 'urllib3.connectionpool', 'urllib3.poolmanager',
                   'urllib3.response', 'urllib3.util.retry', 'urllib3.contrib.pyopenssl')
_URL_OR_PATH = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>()]+|(?<![\w.])/[^\s'\"<>()]*")


class RedactUrls(logging.Filter):
    """Keeps urllib3's warnings and takes the addresses out of them (RB-FIX-2).

    Chosen over raising urllib3 to ERROR: its warnings are what an operator needs to see about the connection to
    Knovas (an answer whose headers do not parse, a pool that is full, a certificate that does not match, a retry),
    and at ERROR they would be gone. What they must not carry is an address: a URL or a path, with its ids and its
    query string, becomes ``<url>``; an exception, as an argument of the message or as the record's own (the
    unparsed header text, a broken connection's details), is named by its class only.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        named = False
        if isinstance(args, tuple):
            named = any(isinstance(a, BaseException) for a in args)
            args = tuple(f"<{type(a).__name__}, not logged>" if isinstance(a, BaseException) else a for a in args)
        try:
            text = str(record.msg) % args if args else str(record.msg)
        except Exception:  # noqa: BLE001 - a record whose arguments do not fit its message
            text = str(record.msg)
        clean = _URL_OR_PATH.sub("<url>", text)
        if record.exc_info and record.exc_info[0] is not None and not named:
            clean += f" (<{record.exc_info[0].__name__}, not logged>)"
        record.msg, record.args = clean, ()
        record.exc_info, record.exc_text, record.stack_info = None, None, None
        return True


def _hold_quiet_loggers(level: int) -> None:
    """Hold QUIET_LOGGERS at ``level``, but never below INFO; urllib3's loggers redact addresses."""
    try:
        # The SDK sets its loggers' level from ANTHROPIC_LOG when it is first imported: import it first, so the
        # levels set here are the last word.
        import anthropic  # noqa: F401
    except ImportError:
        pass
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(max(level, logging.INFO))
    for name in URLLIB3_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, RedactUrls) for f in target.filters):
            target.addFilter(RedactUrls())


def _configure_logging_for_wsgi(config) -> None:
    """
    Gunicorn imports wsgi:app without running main(), so logging.basicConfig never runs.
    Ensure INFO logs (e.g. search similarity debug) reach docker logs (stderr).
    """
    level_name = (os.getenv('LOG_LEVEL') or config.get('logging.level') or 'INFO').upper()
    level = getattr(logging, level_name, logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(
            logging.Formatter('%(asctime)s %(levelname)s [%(name)s] %(message)s')
        )
        root.addHandler(h)
    for name in ('web_interface', 'web_interface.app', 'knovas_client'):
        logging.getLogger(name).setLevel(level)
    _hold_quiet_loggers(level)


_search_enrichment_cache: Dict[str, dict] = {}
_search_enrichment_unique: List[dict] = []
_search_enrichment_by_basename: Dict[str, List[dict]] = {}
_search_enrichment_inferred_prefixes: List[str] = []
_search_enrichment_mtime: float = 0.0


def _build_location_summary(results: List[Dict[str, Any]], *, limit: int = 8) -> List[Dict[str, Any]]:
    """Lightweight per-hit location fields for browser DevTools / support."""
    rows: List[Dict[str, Any]] = []
    for r in results[:limit]:
        rows.append({
            'doc_id': r.get('doc_id'),
            'page_number': r.get('page_number'),
            'sentence_number': r.get('sentence_number'),
            'top_chunks': len(r.get('top_chunks') or []),
        })
    return rows


def _build_similarity_debug(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Structured payload for API / browser DevTools (after enrichment + refinement)."""
    rows = []
    scores: List[float] = []
    for r in results:
        s = float(r.get('score') or 0)
        scores.append(s)
        rows.append({
            'doc_id': r.get('doc_id'),
            'score': s,
            'title': r.get('title'),
            'page_number': r.get('page_number'),
            'sentence_number': r.get('sentence_number'),
            'cosine_similarity': r.get('cosine_similarity'),
            'cosine_distance': r.get('cosine_distance'),
        })
    return {
        'count': len(results),
        'max_score': max(scores) if scores else None,
        'min_score': min(scores) if scores else None,
        'results': rows,
    }


def _autodoc_identifier_prefixes() -> List[str]:
    """RC/Knovas pointer prefixes to strip (comma- or semicolon-separated)."""
    raw = (os.getenv("AUTODOC_IDENTIFIER_PREFIX") or "").strip()
    if not raw:
        return []
    parts = raw.replace(";", ",").split(",")
    return [p.strip().strip("/") for p in parts if p.strip().strip("/")]


def _effective_identifier_prefixes() -> List[str]:
    """Env prefixes plus prefixes inferred from enrichment JSONL (e.g. corpus)."""
    seen: set[str] = set()
    out: List[str] = []
    for raw in _autodoc_identifier_prefixes() + _search_enrichment_inferred_prefixes:
        key = raw.strip().strip("/").lower()
        if key and key not in seen:
            seen.add(key)
            out.append(raw.strip().strip("/"))
    return out


def _rel_path_for_autodoc(pointer: str) -> str:
    """
    Map Knovas pointer to a path under the autodoc mount.

    Knovas Connector sync uses identifier_prefix (e.g. ``corpus/rel/path.txt``).
    Set AUTODOC_IDENTIFIER_PREFIX=corpus when the mount root is the corpus folder itself.
    Multiple prefixes (corpus,winjur) support mixed tenants during RC prefix migrations.
    """
    rel = (pointer or "").strip().replace("\\", "/")
    for prefix in _effective_identifier_prefixes():
        needle = prefix + "/"
        if rel.lower().startswith(needle.lower()):
            rel = rel[len(needle) :]
            break
    return rel


def _log_search_similarity_debug(query: str, results: List[Dict[str, Any]]) -> None:
    """Docker logs: see whether Knovas scores survived into the hits.

    Counts and scores only. The query text and the pointers used to be in
    this line; both carry client names, and a log line is the one place a
    value must never reach (spec D6). ``query`` stays in the signature so
    callers need not change; only its length is logged.
    """
    if not results:
        logger.info("Search similarity debug query_len=%d: 0 results", len(query or ''))
        return
    scores = [float(r.get('score') or 0) for r in results]
    with_cosine = sum(
        1 for r in results
        if r.get('cosine_similarity') is not None or r.get('cosine_distance') is not None
    )
    logger.info(
        "Search similarity debug query_len=%d count=%s max_score=%.6f min_score=%.6f "
        "with_cosine=%d",
        len(query or ''),
        len(results),
        max(scores),
        min(scores),
        with_cosine,
    )


# Bump when search UI / open behaviour changes — visible in footer and GET /api/version
DOCBRIDGE_BUILD_ID = 'onedrive-locations-v4'

# Default OneDrive enrichment JSONL location (OneDrive mirror / RC sync on AutoDoc mount)
_DEFAULT_ENRICHMENT_PATH = "/mnt/autodoc/.search_enrichment.jsonl"
_DEFAULT_CONTEXT_STORE_PATH = "/mnt/autodoc/.search_context"

# Generic client-facing error message. Internal exception detail is logged
# server-side (exc_info=True) and never returned to the browser (avoids leaking
# filesystem paths / stack context to unauthenticated or malicious callers).
_GENERIC_ERROR_MESSAGE = 'Interner Serverfehler'


def _confine_to_autodoc(autodoc_path: str, file_path: str) -> Optional[str]:
    """
    Resolve a Knovas pointer to an absolute path guaranteed to live inside the
    AutoDoc root, or return None.

    Two-stage confinement:
      1. Lexical check on abspath -> rejects ``..`` traversal and absolute paths.
      2. realpath check -> rejects escapes via symlinks (abspath does NOT resolve
         symlinks, so a symlink inside the root pointing outside would otherwise
         pass step 1 and be handed to send_file, which follows symlinks).

    Returns the abspath (NOT the realpath) so downstream UNC / client-local
    mapping behaviour for legitimate files is unchanged.

    When the pointer carries a prefix this deployment was not told about, the
    first candidate lands nowhere and a second is tried with one leading segment
    removed. That prefix is free text an administrator types into the Übernahme
    profile ("Mandanten Sync"), while the Platform only strips what
    AUTODOC_IDENTIFIER_PREFIX names -- and when the two disagree, nothing says
    so: search works, the snippets work (their sidecars are keyed by the pointer
    itself, not by a path), and every preview, thumbnail and Öffnen answers 404.
    A whole deployment can sit in that state looking healthy.

    The fallback is safe because it only ever *shortens* the path, so both
    confinement checks still apply to what is returned, and because the caller
    has already had to hold a grant for this exact pointer. It logs what would
    settle it properly, so the guess does not quietly become the configuration.
    """
    rel = _rel_path_for_autodoc(file_path)
    candidate = _autodoc_candidate(autodoc_path, rel)
    if candidate is None or os.path.exists(candidate):
        return candidate
    for found, note in _autodoc_alternatives(autodoc_path, rel):
        if note:
            logger.warning("%s", note)
        return found
    return candidate


# The subdirectory of the mount that pointers are relative to, once we have
# worked it out. One lookup settles it for the whole corpus, so this is learned
# once and then costs a single stat per request.
_autodoc_offset: Dict[str, str] = {}
_autodoc_offset_lock = threading.Lock()

# How far to look for that subdirectory, and how many directories to visit
# doing it. Bounded because this runs on a request thread against a share.
_AUTODOC_OFFSET_MAX_DEPTH = 4
_AUTODOC_OFFSET_MAX_DIRS = 400


def _autodoc_alternatives(autodoc_path: str, rel: str):
    """Yield (resolved_path, log_note) for a pointer that did not resolve directly.

    A pointer's path is relative to the **source folder of the Übernahme
    profile** (sync_executor sets rel_root to that folder), while this side
    mounts KNOVAS_DOCUMENTS_PATH whole. Point a profile at a subdirectory --
    ``/mnt/documents/kanzlei/Mandanten`` -- and every pointer is missing
    ``kanzlei/Mandanten`` from the front. Nothing says so: the search works, the
    snippets work, and only the routes that need the file itself fail. Download
    and Öffnen have no fallback, so they are where it shows.

    Two shapes are tried. A leading segment too many (a pointer prefix this
    deployment was not told about) and a leading segment too few (the profile
    is rooted below the mount). The second is discovered by looking for the
    document under the mount and is then remembered, so the walk happens once.
    """
    base = os.path.abspath(autodoc_path)

    learned = _autodoc_offset.get(base)
    if learned:
        found = _autodoc_candidate(autodoc_path, f"{learned}/{rel}")
        if found and os.path.exists(found):
            yield found, ""
            return

    head, _, tail = rel.partition("/")
    if head and tail:
        found = _autodoc_candidate(autodoc_path, tail)
        if found and os.path.exists(found):
            # The prefix is configuration; the rest of the pointer is not
            # logged (it names clients and matters).
            yield found, (
                f"A pointer resolved only without its leading {head!r}. "
                f"Set KNOVAS_IDENTIFIER_PREFIX={head} in knovas.env (or match the "
                f"Kennung on the Übernahme profile) to stop guessing."
            )
            return

    offset = _discover_autodoc_offset(base, rel)
    if offset is None:
        return
    with _autodoc_offset_lock:
        _autodoc_offset[base] = offset
    found = _autodoc_candidate(autodoc_path, f"{offset}/{rel}")
    if found and os.path.exists(found):
        yield found, (
            f"Documents live under {offset!r} inside the mount, but pointers do not "
            f"carry it: the Übernahme profile is rooted at a subdirectory of "
            f"KNOVAS_DOCUMENTS_PATH. Resolving there from now on. Point the profile "
            f"at the mount root, or set KNOVAS_DOCUMENTS_PATH to that subdirectory, "
            f"to make it exact."
        )


def _discover_autodoc_offset(base: str, rel: str) -> Optional[str]:
    """Find the subdirectory under the mount that ``rel`` hangs off, if any."""
    visited = 0
    queue: List[Tuple[str, int]] = [(base, 0)]
    while queue and visited < _AUTODOC_OFFSET_MAX_DIRS:
        current, depth = queue.pop(0)
        if depth >= _AUTODOC_OFFSET_MAX_DEPTH:
            continue
        try:
            with os.scandir(current) as entries:
                children = [e for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        for entry in children:
            visited += 1
            if visited > _AUTODOC_OFFSET_MAX_DIRS:
                break
            if os.path.exists(os.path.join(entry.path, rel)):
                return os.path.relpath(entry.path, base).replace("\\", "/")
            queue.append((entry.path, depth + 1))
    return None


def _autodoc_candidate(autodoc_path: str, rel: str) -> Optional[str]:
    """One confined candidate path, or None if it escapes the AutoDoc root."""
    if os.path.isabs(rel):
        return None
    base_abs = os.path.abspath(autodoc_path)
    candidate_abs = os.path.abspath(os.path.join(base_abs, rel))
    try:
        if os.path.commonpath([base_abs, candidate_abs]) != base_abs:
            return None
    except ValueError:
        return None
    base_real = os.path.realpath(base_abs)
    candidate_real = os.path.realpath(candidate_abs)
    try:
        if os.path.commonpath([base_real, candidate_real]) != base_real:
            return None
    except ValueError:
        return None
    return candidate_abs


def _open_autodoc_fileobj(full_path: str):
    """
    Open a confined file for send_file, refusing to follow a symlink on the final
    path segment (closes the check-then-open TOCTOU window). O_NOFOLLOW is a no-op
    where unavailable (e.g. Windows); O_BINARY is a no-op on POSIX.
    """
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(full_path, flags)
    return os.fdopen(fd, 'rb')


def _static_asset_version() -> str:
    """Cache-bust static JS/CSS after deploy (neueste Aenderung aller Assets).

    Frueher zaehlte nur app.js. Aenderungen an ontology.js oder ontology.css
    liessen die Versionsnummer damit unberuehrt, und Browser lieferten
    tagelang die alte Datei aus dem Zwischenspeicher aus.
    """
    neueste = 0
    try:
        static_root = os.path.join(os.path.dirname(__file__), 'static')
        for ordner in ('js', 'css'):
            pfad = os.path.join(static_root, ordner)
            if not os.path.isdir(pfad):
                continue
            for name in os.listdir(pfad):
                if not name.endswith(('.js', '.css')):
                    continue
                datei = os.path.join(pfad, name)
                if os.path.isfile(datei):
                    neueste = max(neueste, int(os.path.getmtime(datei)))
    except OSError:
        pass
    return str(neueste) if neueste else '1'


_ON = ('1', 'true', 'yes', 'on')
_OFF = ('0', 'false', 'no', 'off')


#: What the single shell does not send to /chat. «/ontology» is the star view of the Brain: the shell shows it under
#: «Brain», embedded, so it has to answer as a page of its own (BB-01).
SINGLE_SHELL_KEEP = ('/chat', '/login', '/logout', '/account/', '/static/', '/favicon')

#: Pages the shell opens as they are: the star view, and where AI models, a person's AI access and the agents get
#: their API keys («KI-Modelle», «Meine KI-Zugänge», the agents' page). Nothing in the shell links the last three
#: (Siran, 18 Dec 2026: nobody needs them in the menu); they open by address and lead only back to the chat.
SINGLE_SHELL_PAGES = ('/ontology', '/ki-modelle', '/ki-zugaenge', '/admin/agents')


def single_shell_keeps(path: str) -> bool:
    """Whether a page navigation to ``path`` stays where it is while the single shell is on."""
    return path in SINGLE_SHELL_PAGES or path.startswith(SINGLE_SHELL_KEEP) or '/api/' in path or path.startswith('/api')


def single_shell_enabled(environ) -> bool:
    """The single shell (only the chat) is on unless PLATFORM_SINGLE_SHELL says off, and only where the chat is on."""
    if str(environ.get('PLATFORM_SINGLE_SHELL', '')).strip().lower() in _OFF:
        return False
    return all(str(environ.get(k, '')).strip().lower() in _ON for k in ('PLATFORM_CHAT_ENABLED', 'AGENTS_VIEW_ENABLED'))


def create_app(config_path: Optional[str] = None):
    """
    Create and configure Flask application.
    
    Args:
        config_path: Path to configuration file
        
    Returns:
        Configured Flask app
    """
    app = Flask(__name__)
    
    if config_path:
        from config_loader import set_config
        config = set_config(config_path)
    else:
        config = get_config()

    _configure_logging_for_wsgi(config)
    
    web_secret_key = str(config.get('web.secret_key', '') or '')
    app.config['SECRET_KEY'] = web_secret_key or 'change-me-in-production'
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    # own cookie name per instance, so two Platforms on one host (different ports) do not log each other out
    app.config['SESSION_COOKIE_NAME'] = os.environ.get('SESSION_COOKIE_NAME', 'session')
    # Secure by default (session cookie only over HTTPS). Must be paired with TLS
    # termination in front of the app. Override to False (web.session_cookie_secure)
    # only for plain-HTTP LAN development.
    app.config['SESSION_COOKIE_SECURE'] = config.get_bool('web.session_cookie_secure', True)
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(
        seconds=config.get_int('web.session_lifetime', 3600)
    )
    # Upper bound for any request body (JSON, CSV import). Without it a
    # client could stream an unbounded body into a worker's memory.
    app.config['MAX_CONTENT_LENGTH'] = config.get_int('web.max_request_bytes', 32 * 1024 * 1024)

    # Same-origin UI: no CORS by default. Only enable (scoped) when explicit
    # origins are configured; never emit a wildcard Access-Control-Allow-Origin.
    cors_origins = [
        str(o).strip()
        for o in (config.get_list('web.cors_origins', []) or [])
        if str(o).strip() and str(o).strip() != '*'
    ]
    if cors_origins:
        CORS(app, origins=cors_origins)

    @app.after_request
    def _prevent_stale_ui_assets(response):
        """Avoid browsers serving cached HTML/JS after docker rebuild."""
        path = request.path or ''
        if (
            path in ('/', '/login', '/ontology', '/views')
            or path.startswith('/views/doc/')
            or path == '/experiments'
            or path.startswith('/experiments/')
            or path == '/custom-views'
            or path.startswith('/custom-views/')
            or path.endswith('.js')
            or path.endswith('.css')
            or path.startswith('/static/')
        ):
            response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
            response.headers['Pragma'] = 'no-cache'
        return response

    api_client = KnovasAPIClient(config)
    file_handler = AutoDocFileHandler()
    login_enabled = config.get_bool('web.login.enabled', True)
    web_app_title = str(config.get('web.app_title', 'Knovas Document Search') or 'Knovas Document Search')
    # Kurzform der Marke fuer die Titelzeile. Die Titel liefen auseinander
    # ("Login - Knovas Document Search" gegen "Cortex . Knovas Document
    # Search"); einheitlich ist "Knovas Cortex", "Knovas Suche" und so fort.
    web_brand = (str(config.get('web.brand', '') or '').strip()
                 or (web_app_title.split() or ['Knovas'])[0])
    cortex_enabled = config.get_bool('web.cortex_enabled', True)
    login_company_name = config.get('web.login.company_name', 'Knovas')
    login_username = str(config.get('web.login.username', '') or '')
    login_password = str(config.get('web.login.password', '') or '')
    login_configured = bool(login_username and login_password)

    # Per-user accounts (Pflichtenheft B1). When on, the shared company
    # credential is not merely unused — the app refuses to start with one
    # configured, so an upgrade cannot leave both doors open.
    # Default true, matching config/config.yaml: per-user accounts are the
    # product, and a deployment should not have to opt in to knowing who its
    # users are. A config that omits the key entirely still gets identity, so
    # the default is stated once rather than differing between the shipped
    # configuration and the code that reads it. The legacy shared-login path
    # is now an explicit `identity.enabled: false`.
    identity_enabled = config.get_bool('identity.enabled', True)
    identity_gate = None
    rc_client = None
    from identity import people_dispatch as _people_dispatch

    _people_dispatch.install(None)  # no accounts, no people to report (DEC-0094 WS6); set below when identity is on
    if identity_enabled:
        from identity.webauth import IdentityGate

        if login_configured:
            raise RuntimeError(
                'identity.enabled is true, but COMPANY_LOGIN_NAME/COMPANY_LOGIN_PASSWORD '
                'are still set. The shared company login is superseded by per-user '
                'accounts; remove both values before enabling identity.'
            )
        identity_gate = IdentityGate()
        app.teardown_request(identity_gate.close)

        # Platform users and roles reach the Brain when they change (DEC-0094 WS6): once a change of people or roles
        # commits, one repository_dispatch to PLATFORM_PEOPLE_DISPATCH_REPO; off unless both variables are set.
        _people_dispatch.install(_people_dispatch.from_env(connect=identity_gate.open_connection))

        # Schema and first administrator, before anything serves a request.
        # Gunicorn loads this module in every worker, so prepare_identity takes
        # an advisory lock and is idempotent; a restart is a no-op. Without it
        # a fresh deployment comes up with no tables and nobody who can sign
        # in, which looks like a broken login rather than a missing step.
        from identity import db as identity_db
        from identity.startup import DEFAULT_SECRET_PATH, prepare_identity

        boot_conn = identity_db.connect()
        try:
            prepare_identity(
                boot_conn,
                email=os.environ.get('PLATFORM_ADMIN_EMAIL', ''),
                password=os.environ.get('PLATFORM_ADMIN_PASSWORD') or None,
                secret_path=os.environ.get(
                    'PLATFORM_ADMIN_BOOTSTRAP_PATH', DEFAULT_SECRET_PATH
                ),
            )
        finally:
            boot_conn.close()

        # The broker signs the signed-in person into every Knovas call, through
        # the one client the search path already uses. Both preconditions fail
        # closed at startup: an unsigned call returns MORE than a signed one.
        from pathlib import Path as _Path

        from identity.broker_key import BrokerKeyUnavailableError, load_or_create_signer
        from identity.principal import PrincipalBroker

        broker_key_dir = str(config.get('identity.broker_key_dir', '') or '').strip()
        if not broker_key_dir:
            raise RuntimeError(
                'identity.enabled is true but identity.broker_key_dir is not set. '
                'The Platform signs each user into its Knovas calls with an Ed25519 '
                'key kept in that directory; see docs/certificates.md.'
            )
        if not getattr(api_client, 'customer_id', ''):
            raise RuntimeError(
                'identity.enabled is true but api.customer_id (SEMANTIX_CUSTOMER_ID) '
                'is empty. A principal assertion is bound to the tenant.'
            )
        try:
            broker_signer = load_or_create_signer(_Path(broker_key_dir))
        except BrokerKeyUnavailableError as exc:
            raise RuntimeError(f'Broker signing key unavailable: {exc}') from exc

        class _RequestScopedBroker:
            """PrincipalBroker bound to whoever is signed in on *this* request.

            gate.users() is a repository on the request's own connection and
            the broker reads user_access_groups at mint time, uncached -- so a
            revocation lands on the user's next request, not at session expiry.
            """

            def __init__(self, gate, signer, tenant_id):
                self._gate, self._signer, self._tenant_id = gate, signer, tenant_id

            def current_user(self):
                return self._gate.current_user()

            def assertion_for(self, user):
                return PrincipalBroker(
                    user_repo=self._gate.users(), signer=self._signer,
                    tenant_id=self._tenant_id,
                ).assertion_for(user)

        principal_broker = _RequestScopedBroker(identity_gate, broker_signer, str(api_client.customer_id))
        api_client.attach_principal_broker(principal_broker)

        from knovas_connector_client import KnovasConnectorClient

        rc_client = KnovasConnectorClient(
            str(config.get('knovas_connector.base_url', 'http://knovas-connector:5001')),
            principal_broker=principal_broker,
        )

    # Experimente (docs/superpowers/plans/2026-09-28-experiments-module.md).
    # Off unless EXPERIMENTS_ENABLED, and never without per-user identity: the
    # module is built on roles. The search integration exists either way,
    # because experiment hits are stripped from every search -- switching the
    # module off must not put the documents it wrote to Knovas on everyone's
    # result list.
    from experiments.search import SearchIntegration
    from experiments.settings import load_settings as load_experiments_settings

    experiments_settings = load_experiments_settings(config, identity_enabled=identity_enabled)
    if not identity_enabled and load_experiments_settings(config).enabled:
        logger.warning(
            'EXPERIMENTS_ENABLED is on but identity.enabled is false; Experimente needs '
            'per-user accounts and stays off.'
        )
    experiments_search = SearchIntegration(
        settings=experiments_settings,
        connection=identity_gate.connection if identity_gate is not None else (lambda: None),
        current_user=identity_gate.current_user if identity_gate is not None else (lambda: None),
        enabled=experiments_settings.enabled,
    )
    app.extensions['experiments'] = {
        'settings': experiments_settings,
        'search': experiments_search,
        'index_client': None,
        'runner': None,
        'workers': [],
    }

    # Eigene Ansichten (docs/superpowers/plans/2026-11-13-custom-views.md, Task 9).
    # On only with the switch, per-user accounts and graph mode, and while the
    # views folder is not refused (_custom_views_on); the routes are not even
    # registered without the switch and accounts. The folder must lie outside
    # the AutoDoc documents, so the registry knows where they are. The feature's
    # code is imported only when the registry is built: with the switch off an
    # error in it cannot stop the Platform from starting.
    from custom_views.settings import load_settings as load_custom_views_settings

    custom_views_settings = load_custom_views_settings(config)
    custom_views_registry = None
    custom_views_check_warning = None   # set with the registry; read only while it exists
    custom_views_may_enter = None
    if custom_views_settings.enabled:
        if identity_gate is None:
            logger.warning(
                'CUSTOM_VIEWS_ENABLED is on but identity.enabled is false; Eigene Ansichten '
                'need per-user accounts and stay off.'
            )
        else:
            from custom_views.registry import Registry as CustomViewsRegistry
            from web_interface.custom_views_routes import OncePer, may_enter as custom_views_may_enter

            # A broken check would otherwise warn on every page; once a minute says it.
            custom_views_check_warning = OncePer(60.0)
            custom_views_registry = CustomViewsRegistry(
                custom_views_settings, documents_root=file_handler.autodoc_path)
            # The first scan, now: a refused folder is logged at WARNING at start
            # (by the registry, once per change) and keeps the feature off.
            custom_views_registry.refusal()

    weak_secret_values = {
        '',
        'change-me',
        'change-me-in-production',
        'replace-with-random-hex',
    }
    weak_password_values = {
        '',
        'change-me',
        'change-me-company-password',
        'replace-with-strong-company-password',
    }

    # Wrong sign-ins are counted per account and address, and with a much higher limit per address
    # (web_interface/login_throttle.py; in this process's memory).
    login_throttle = LoginThrottle(
        max_failed=config.get_int('web.login.max_failed_attempts', 5),
        max_failed_per_address=config.get_int('web.login.max_failed_attempts_per_address', 50),
        window_seconds=config.get_int('web.login.failed_window_seconds', 300),
        lockout_seconds=config.get_int('web.login.lockout_seconds', 300),
    )

    if login_enabled and not identity_enabled and not login_configured:
        logger.warning(
            "Company login is enabled but COMPANY_LOGIN_NAME or COMPANY_LOGIN_PASSWORD is missing."
        )
    # Unconditional: SECRET_KEY signs the session cookie, which carries the
    # CSRF token whether or not login is enabled.
    if web_secret_key in weak_secret_values:
        raise RuntimeError('WEB_SECRET_KEY must be set to a strong random value.')
    # Only meaningful for the legacy shared credential. With per-user accounts
    # there is no COMPANY_LOGIN_PASSWORD to be weak — the app refuses to start
    # if one is set at all (see the identity block above).
    if login_enabled and not identity_enabled and login_password in weak_password_values:
        raise RuntimeError('COMPANY_LOGIN_PASSWORD must be changed before login can be enabled.')

    open_section = config.get_dict('open', {}) or {}
    # Documents in OneDrive/SharePoint: nothing on this server to open,
    # download or render. Every hit opens and previews in Microsoft 365.
    m365_mode = str(config.get('documents.source', 'files') or 'files').strip().lower() == 'm365'
    browser_client_open_enabled = config.get_bool('open.browser_client_path', True)
    # A store under the app data dir that every worker shares: gunicorn runs
    # several worker processes, and a grant written while serving the search
    # has to be visible to the worker that serves the thumbnail.
    document_grant_store_path = str(open_section.get('grant_store_path') or '').strip()
    if not document_grant_store_path:
        data_dir = os.path.dirname(
            str(config.get('sync.last_sync_file', '/app/data/last_sync.txt')) or ''
        ) or '/app/data'
        document_grant_store_path = os.path.join(data_dir, 'document_grants.sqlite3')
    document_grants = DocumentGrantStore(
        document_grant_store_path,
        ttl_seconds=config.get_int('open.grant_ttl_seconds', GRANT_TTL_DEFAULT),
    )
    pdf_inline_in_browser = config.get_bool('open.pdf_inline_in_browser', True)
    allow_degraded_download_open = config.get_bool('open.allow_degraded_download_open', False)

    client_local_root = normalize_client_local_root(str(open_section.get('client_local_root') or ''))

    def _open_unc_root_pairs() -> List[Tuple[str, str]]:
        roots = parse_unc_roots_list(open_section.get('unc_roots'))
        if not roots:
            loc = str(open_section.get('local_root') or '').strip()
            unc = normalize_unc_root(str(open_section.get('unc_root') or ''))
            if loc and unc:
                roots = [(loc, unc)]
        if not roots:
            unc_only = normalize_unc_root(str(open_section.get('unc_root') or ''))
            if unc_only:
                roots = [(os.path.abspath(file_handler.autodoc_path), unc_only)]
        return roots

    def _open_server_local_roots() -> List[str]:
        """Server/container paths used as the left side of UNC or client-local mapping."""
        seen: set[str] = set()
        out: List[str] = []
        for loc, _unc in _open_unc_root_pairs():
            norm = normalize_local_root(loc)
            if norm and norm not in seen:
                seen.add(norm)
                out.append(norm)
        explicit = normalize_local_root(str(open_section.get('local_root') or ''))
        if explicit and explicit not in seen:
            out.append(explicit)
        autodoc = normalize_local_root(str(file_handler.autodoc_path))
        if autodoc and autodoc not in seen:
            out.append(autodoc)
        return out

    def _open_mapping_configured() -> bool:
        if _open_unc_root_pairs():
            return True
        return bool(client_local_root and _open_server_local_roots())

    def _download_open_enabled() -> bool:
        """Whether the browser may be offered the file itself.

        ``Öffnen`` starts the document on the *user's* PC, so it needs a path
        that PC can reach. A deployment whose documents live only on this
        server has none, and then the download is not a degraded extra -- it is
        the only route to the document, and without it every Öffnen ends in an
        error message.

        So: on when the operator asked for it, and on when there is no client
        path to offer instead -- unless they set the variable to false
        themselves, which is a decision and is respected. A bare default false
        is not, because nobody chose it for this deployment. Reading the
        environment rather than the config value is what tells those apart:
        config.yaml always carries the key with a default interpolated in.
        """
        if m365_mode:
            # The file is in OneDrive/SharePoint, not here: a download button
            # would only ever answer 404. OneDrive's own viewer downloads.
            return False
        if allow_degraded_download_open:
            return True
        chosen = os.getenv('OPEN_ALLOW_DEGRADED_DOWNLOAD_OPEN')
        return chosen is None and not _open_mapping_configured()

    def _unc_for_resolved_path(full_path: str) -> Optional[str]:
        roots = _open_unc_root_pairs()
        if not roots:
            return None
        return map_path_with_roots(full_path, roots)

    def _client_path_for_resolved_path(full_path: str) -> Optional[str]:
        if not client_local_root:
            return None
        for loc in _open_server_local_roots():
            p = filesystem_path_to_client_local(full_path, loc, client_local_root)
            if p:
                return p
        return None

    def _client_open_targets(full_path: str) -> Dict[str, str]:
        """Client-visible paths the user's OS can open (UNC on Windows, mount path on Linux)."""
        out: Dict[str, str] = {}
        unc = _unc_for_resolved_path(full_path)
        if unc:
            out['unc'] = unc
        client_path = _client_path_for_resolved_path(full_path)
        if client_path:
            out['path'] = client_path
        return out

    def _is_safe_next(target: Optional[str]) -> bool:
        """Allow only local redirects after login."""
        return bool(
            target
            and target.startswith('/')
            and not target.startswith('//')
            and not target.startswith('/\\')
            and '\\' not in target
        )

    def _ensure_csrf_token() -> str:
        token = session.get('csrf_token')
        if not token:
            token = secrets.token_urlsafe(32)
            session['csrf_token'] = token
        return token

    def _csrf_token_is_valid(submitted_token: str) -> bool:
        token = session.get('csrf_token')
        if not token or not submitted_token:
            return False
        return hmac.compare_digest(str(token).encode('utf-8'), submitted_token.encode('utf-8'))

    def _login_redirect():
        next_url = request.full_path if request.query_string else request.path
        return redirect(url_for('login', next=next_url))

    def _client_ip() -> str:
        # The visitor's address, as the session list records it: the connection's own is the proxy in front of the app.
        from identity.webauth import client_ip

        return client_ip() or 'unknown'

    def _credentials_match(submitted_name: str, submitted_password: str) -> bool:
        expected_name = login_username.encode('utf-8')
        expected_password = login_password.encode('utf-8')
        actual_name = submitted_name.encode('utf-8')
        actual_password = submitted_password.encode('utf-8')
        name_ok = hmac.compare_digest(actual_name, expected_name)
        password_ok = hmac.compare_digest(actual_password, expected_password)
        return name_ok and password_ok

    def _resolve_autodoc_path(file_path: str) -> Optional[str]:
        return _confine_to_autodoc(file_handler.autodoc_path, file_path)

    @app.before_request
    def reject_client_asserted_groups():
        """The group list has exactly one source: user_access_groups, read
        server-side for the signed-in user. A body that supplies its own is
        refused with 400, not quietly overruled -- silently dropping it would
        let a caller believe a scope applied, and would hide a merging bug."""
        if not request.is_json:
            return None
        from identity.principal import ClientAssertedGroupsError, PrincipalBroker

        try:
            body = request.get_json(silent=True)
        except RecursionError:
            # silent=True swallows ValueError only. A body nested deeper than
            # the parser's recursion limit is just as unreadable, and it is
            # the caller's fault, not a 500 with a traceback in the log.
            logger.info("Refused a JSON body nested too deeply: %s %s",
                        request.method, request.path)
            return jsonify({'success': False,
                            'error': 'Die Anfrage ist kein g\u00fcltiges JSON.'}), 400
        try:
            PrincipalBroker.reject_client_assertion(body)
        except ClientAssertedGroupsError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 400
        return None

    @app.before_request
    def refuse_experiments_when_switched_off():
        """One gate over every Experimente path while the module is off.

        Registered before the login gate, so the answer is the same for
        everyone: the pages go back to the search, the API (the machine API
        for CI included) says the module is off rather than asking a CI job
        to sign in. The blueprints are not even registered then; this gate
        makes a kept bookmark land somewhere sensible instead of on a 404.
        """
        if experiments_settings.enabled:
            return None
        path = request.path or ''
        if path == '/api/experiments' or path.startswith('/api/experiments/'):
            return jsonify({'success': False,
                            'error': 'Experimente sind nicht eingeschaltet.'}), 404
        if path == '/experiments' or path.startswith('/experiments/'):
            return redirect(url_for('index'))
        return None

    @app.before_request
    def require_company_login():
        """Require a login before serving the search UI and APIs.

        With ``identity.enabled`` the gate is per-user and lives in
        ``identity.webauth``; otherwise the legacy shared-credential check
        below still applies, so an existing deployment keeps working until it
        migrates.
        """
        if identity_gate is not None:
            return identity_gate.guard()
        if not login_enabled:
            return None
        if request.endpoint in {
            'static',
            'favicon',
            'login',
            'logout',
            'stats',
            'api_version',
            'health',
        }:
            return None
        if session.get('company_login_ok') is True:
            return None
        if request.path.startswith('/api/'):
            return jsonify({'success': False, 'error': 'Login erforderlich'}), 401
        return _login_redirect()

    # Endpoints exempt from the uniform X-CSRF-Token gate below:
    #   login / logout   -> form-based csrf_token, validated in the handler
    #   static           -> asset serving
    _CSRF_EXEMPT_ENDPOINTS = frozenset({
        'static',
        'login',
        'logout',
        # Browser form post, not XHR: it carries a hidden csrf_token field and
        # validates it in the handler, exactly as login/logout do. Leaving it
        # in the header gate would reject the form before it was read.
        'account_password',
        # The ask page's form (PMVP-22a, assistant_routes.py): the same, a hidden csrf_token checked in the handler.
        'assistant.ask',
        # A chat's two forms (PMVP-23): the follow-up and the delete, each checked in its handler the same way.
        'assistant.follow_up',
        'assistant.delete_chat',
    })

    @app.before_request
    def require_csrf_for_state_changing_requests():
        """
        Uniform CSRF gate: every state-changing (non-safe method) request must carry a
        valid X-CSRF-Token header matching the session token. Registered after the login
        gate so unauthenticated callers still get 401 first. Safe methods (GET/HEAD/
        OPTIONS), unknown routes, and the exempt endpoints above are not gated — the
        exempt endpoints perform their own token validation (login/logout and the
        form posts that carry a hidden csrf_token).
        """
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return None
        if request.endpoint is None or request.endpoint in _CSRF_EXEMPT_ENDPOINTS:
            return None
        # The admin console is server-rendered HTML forms, not XHR: each POST
        # carries a hidden csrf_token field and every handler checks it before
        # doing anything. This gate expects a header and would reject them all.
        if request.endpoint.startswith('admin.'):
            return None
        # The Experimente machine API (CI) authenticates every request with a
        # bearer token and never reads the session cookie, so there is no
        # ambient credential for a forged request to ride on.
        if request.endpoint.startswith('experiments_api.'):
            return None
        # Connector protocol v1 (Brain Builder B13): components send their own token, never a browser cookie.
        if request.endpoint.startswith('connector_protocol.'):
            return None
        csrf_header = str(request.headers.get('X-CSRF-Token', '') or '')
        if not _csrf_token_is_valid(csrf_header):
            return jsonify({'success': False, 'error': 'CSRF token invalid or missing'}), 403
        return None

    # Cache of (subject, pointer) -> readable, so a results page of thumbnails
    # does not become one Knovas round trip per tile. The TTL is deliberately
    # shorter than the 120 s principal-assertion lifetime, so it cannot widen
    # the staleness bound the assertion already sets: a person whose access is
    # revoked loses these documents within one assertion lifetime, as before.
    @app.before_request
    def require_readable_document():
        """The wall, on the routes that hand over a file rather than search it.

        Retrieval is filtered by Knovas, so search never lists a document the
        signed-in person is walled out of. These routes are the other way in:
        they take a pointer and a path and read the file off the Platform's own
        disk, which is why they have to ask.

        They ask ``document_grants`` — "did this person's own retrieval return
        this pointer?" — and not the Secure API. The API route this used to
        call, ``GET /secured/document_readable``, does not exist in any
        deployed version, so every call 404'd, this guard failed closed exactly
        as written, and every document answered "Not found" for every user
        while search went on working. See ``document_grants`` for what the
        capability does and does not promise; the short version is that it
        never grants more than retrieval did, so it tracks the backend instead
        of second-guessing it.

        Written as one gate over ``doc_id`` rather than a check inside each
        handler, so a content route added later is covered by default instead
        of by remembering. Denial is **404**, never 403: a 403 would confirm
        that the matter exists, which is the trace an ethical wall forbids.

        With ``identity.enabled`` off there is no authenticated subject to hold
        a grant, so the gate stands aside and the legacy shared-login
        deployment behaves exactly as before.
        """
        if identity_gate is None:
            return None
        doc_id = (request.view_args or {}).get('doc_id')
        if not doc_id:
            return None
        # Experiment documents are Knovas copies of database rows, not files:
        # they are never served from disk, whatever a grant says.
        if str(doc_id).strip().lstrip('/').startswith(experiments_settings.pointer_prefix + '/'):
            return jsonify({'success': False, 'error': 'Not found'}), 404
        user = identity_gate.current_user()
        if user is None:
            return None  # the login gate above already refused this request

        # The path is supplied separately from the pointer, so a caller could
        # otherwise name a document they may read and ask for the bytes of one
        # they may not. Serve a path only when it is the one this pointer names.
        supplied = request.args.get('path')
        if supplied is None and request.method == 'POST':
            supplied = (request.get_json(silent=True) or {}).get('path')
        if supplied:
            # Compare the *resolved* files, not the strings. Callers legitimately
            # spell a path either way -- the raw Knovas pointer or the mapped
            # relative path -- and both reach the same file through
            # _resolve_autodoc_path. Resolving both sides accepts every spelling
            # of the authorised document and no spelling of a different one.
            given = _resolve_autodoc_path(str(supplied))
            wanted = _resolve_autodoc_path(_rel_path_for_autodoc(str(doc_id)))
            if given is None or wanted is None or given != wanted:
                # The route's endpoint name, never request.path: the path is
                # the pointer, and pointers name clients and matters.
                logger.warning(
                    "Refusing %s: the supplied path does not belong to the pointer",
                    request.endpoint,
                )
                return jsonify({'success': False, 'error': 'Not found'}), 404

        if not _readable_for_current_user(str(doc_id)):
            logger.info(
                "Refusing %s: no live grant for this document. It was not in "
                "this person's search or listing results, or the grant has aged out.",
                request.endpoint,
            )
            return jsonify({'success': False, 'error': 'Not found'}), 404
        return None

    def _readable_for_current_user(doc_id: str) -> bool:
        """Whether the signed-in person's own search or listing returned this
        document, within the grant TTL (``document_grants``).

        The check the file routes run before handing over bytes, and the one
        the document-fields routes run before asking Knovas about a pointer.
        Both spellings count: search and listing grant the raw Knovas pointer
        and the path under the mount, and a caller may name either.

        With ``identity.enabled`` off there is no subject to hold a grant, so
        this stands aside (True), exactly as the file-route gate always has.
        Nobody signed in is False. Logs nothing: the callers decide what a
        refusal is worth saying, and a pointer never goes into a new log line.
        """
        if identity_gate is None:
            return True
        user = identity_gate.current_user()
        if user is None:
            return False
        return document_grants.granted(
            str(user.id), str(doc_id), _rel_path_for_autodoc(str(doc_id))
        )

    def _grant_for_current_user(rows: List[Dict[str, Any]]) -> None:
        """Record what retrieval -- a search or a listing -- handed this
        person, so the file routes serve those documents and only those.

        Every spelling a row carries is granted: the raw Knovas pointer and
        its path under the mount. Without identity there is nobody to hold a
        grant, and nothing is recorded.
        """
        if identity_gate is None:
            return
        searcher = identity_gate.current_user()
        if searcher is None:
            return
        spellings: List[str] = []
        for result in rows or ():
            for field in ('doc_id', 'path', 'pointer'):
                raw = result.get(field)
                if raw:
                    spellings.append(str(raw))
                    spellings.append(_rel_path_for_autodoc(str(raw)))
        document_grants.grant(str(searcher.id), spellings)

    @app.route('/favicon.ico')
    def favicon():
        """Browser fragen /favicon.ico an der Wurzel an, unabhaengig vom <link>-Tag.

        Ohne diese Route laeuft jeder Seitenaufruf in ein 404 im Log.
        """
        return redirect(url_for('static', filename='img/favicon.svg'), code=301)

    @app.route('/login', methods=['GET', 'POST'])
    def login():
        """Company login page."""
        if not login_enabled:
            return redirect(url_for('index'))

        next_url = request.args.get('next') or url_for('index')
        if not _is_safe_next(next_url):
            next_url = url_for('index')

        if identity_gate is not None:
            return _identity_login(next_url)

        if session.get('company_login_ok') is True:
            return redirect(next_url)

        error = None
        status_code = 200
        csrf_token = _ensure_csrf_token()
        if request.method == 'POST':
            submitted_name = str(request.form.get('login_name', '') or '')
            submitted_password = str(request.form.get('password', '') or '')
            submitted_csrf = str(request.form.get('csrf_token', '') or '')
            next_url = request.form.get('next') or next_url
            if not _is_safe_next(next_url):
                next_url = url_for('index')

            visitor = (_client_ip(), submitted_name)
            if login_throttle.is_locked(*visitor):
                # Reject (do not even check credentials) while the form is closed to this visitor.
                logger.warning('Login refused: too many failed attempts from one address')
                error = 'Zu viele fehlgeschlagene Anmeldeversuche. Bitte später erneut versuchen.'
                status_code = 429
            elif not _csrf_token_is_valid(submitted_csrf):
                error = 'Login-Formular ist abgelaufen. Bitte erneut versuchen.'
                csrf_token = _ensure_csrf_token()
            elif not login_configured:
                error = 'Login ist noch nicht konfiguriert. Bitte .env prüfen.'
            elif _credentials_match(submitted_name, submitted_password):
                login_throttle.succeeded(*visitor)
                session.clear()
                session.permanent = True
                session['company_login_ok'] = True
                session['company_login_name'] = submitted_name
                session['csrf_token'] = secrets.token_urlsafe(32)
                return redirect(next_url)
            else:
                login_throttle.failed(*visitor)
                error = 'Login-Name oder Passwort ist falsch.'

        return render_template(
            'login.html',
            app_title=web_app_title,
            brand=web_brand,
            company_name=login_company_name,
            error=error,
            next_url=next_url,
            csrf_token=csrf_token,
        ), status_code

    def _identity_login(next_url: str):
        """Per-user email + password sign-in.

        One message for every refusal — unknown address, wrong password,
        disabled, locked. Distinguishing them would turn the form into a way to
        discover who works at the firm.
        """
        if identity_gate.current_user() is not None:
            return redirect(next_url)

        error = None
        status_code = 200
        csrf_token = _ensure_csrf_token()
        if request.method == 'POST':
            email = str(request.form.get('login_name', '') or '').strip()
            password = str(request.form.get('password', '') or '')
            submitted_csrf = str(request.form.get('csrf_token', '') or '')
            next_url = request.form.get('next') or next_url
            if not _is_safe_next(next_url):
                next_url = url_for('index')

            visitor = (_client_ip(), email)
            if login_throttle.is_locked(*visitor):
                logger.warning('Login refused: too many failed attempts from one address')
                error = 'Zu viele fehlgeschlagene Anmeldeversuche. Bitte später erneut versuchen.'
                status_code = 429
            elif not _csrf_token_is_valid(submitted_csrf):
                error = 'Login-Formular ist abgelaufen. Bitte erneut versuchen.'
                csrf_token = _ensure_csrf_token()
            else:
                user = identity_gate.authenticate(email, password)
                if user is not None:
                    login_throttle.succeeded(*visitor)
                    identity_gate.sign_in(user)
                    session['csrf_token'] = secrets.token_urlsafe(32)
                    return redirect(next_url)
                login_throttle.failed(*visitor)
                error = 'E-Mail-Adresse oder Passwort ist falsch.'

        return render_template(
            'login.html',
            app_title=web_app_title,
            brand=web_brand,
            company_name=login_company_name,
            error=error,
            next_url=next_url,
            csrf_token=csrf_token,
            identity_enabled=True,
        ), status_code

    @app.route('/logout', methods=['POST'])
    def logout():
        """End the session."""
        submitted_csrf = str(request.form.get('csrf_token', '') or '')
        if not _csrf_token_is_valid(submitted_csrf):
            return jsonify({'success': False, 'error': 'CSRF token ungültig'}), 400
        if identity_gate is not None:
            leaving = identity_gate.current_user()
            if leaving is not None and 'views' in app.extensions:
                # The views keep this person's topology and facts in memory;
                # they leave with the session, not at the end of the TTL.
                app.extensions['views'].forget_subject(str(leaving.id))
            identity_gate.sign_out()
        else:
            session.clear()
        return redirect(url_for('login'))

    @app.route('/account/password', methods=['GET', 'POST'])
    def account_password():
        """Change your own password. Also the gate a forced rotation lands on."""
        if identity_gate is None:
            return redirect(url_for('settings_page'))
        user = identity_gate.current_user()
        if user is None:
            return redirect(url_for('login'))

        error = None
        status_code = 400
        done = False
        if request.method == 'POST':
            # A wrong current password counts like a wrong sign-in, in the same count.
            visitor = (_client_ip(), user.email)
            if login_throttle.is_locked(*visitor):
                error = 'Zu viele falsche Passwörter. Bitte später erneut versuchen.'
                status_code = 429
            elif not _csrf_token_is_valid(str(request.form.get('csrf_token', '') or '')):
                error = 'Formular ist abgelaufen. Bitte erneut versuchen.'
            else:
                current = str(request.form.get('current_password', '') or '')
                new_password = str(request.form.get('new_password', '') or '')
                if identity_gate.authenticate(user.email, current) is None:
                    login_throttle.failed(*visitor)
                    error = 'Das aktuelle Passwort ist falsch.'
                else:
                    login_throttle.succeeded(*visitor)
                    from identity.passwords import WeakPasswordError
                    try:
                        identity_gate.users().set_password(user.id, new_password)
                    except WeakPasswordError as exc:
                        error = '; '.join(exc.reasons)
                    else:
                        done = True
                        g.identity_session = None

        return render_template(
            'account_password.html',
            app_title=web_app_title,
            brand=web_brand,
            user=user,
            must_change=user.must_change_password and not done,
            error=error,
            done=done,
            csrf_token=_ensure_csrf_token(),
        ), (200 if not error else status_code)

    # Feedback-Ziel: bisher im Fuss der Suchseite, jetzt eigener
    # Navigationspunkt. Ueber die Umgebung abschaltbar (leer = kein Punkt).
    feedback_url = os.getenv('FEEDBACK_URL', 'https://knovas.atlassian.net/jira/software/form/b05bdd7b-936a-4d3a-b92b-15b89773e6cf?atlOrigin=eyJpIjoiNGJlM2Y4YTMzNTE5NDFmZjg5M2RhMDQ5ZGRhNzM3NTQiLCJwIjoiaiJ9')

    #: The Admin pages in the order the menu shows them: the key the page's
    #: template sets as ``admin_tab``, the name the page has, its route, and
    #: whether the entry is drawn only while Knovas offers document fields.
    #: Who may open a page is not listed here: it is read from the route's gate.
    admin_menu = (
        ('people', 'Personen', 'admin.people', False),
        ('roles', 'Rollen', 'admin.roles', False),
        ('agents', 'Agenten', 'admin.agents', False),
        ('access', 'Zugriff', 'admin.access', False),
        ('documents', 'Dokumente', 'admin.documents', False),
        ('access_groups', 'Zugriffsgruppen', 'admin.access_groups', False),
        ('doc_fields', 'Dokumentfelder', 'admin.doc_fields', True),
        ('ingestion', 'Ingestion', 'admin.ingestion', False),
        ('system', 'System', 'admin.system', False),
        ('approvals', 'Freigaben', 'admin.approvals', False),
    )

    def _gate_roles(endpoint: str) -> Optional[frozenset]:
        """The roles the route's own gate lets in, or None.

        The console's gate (``admin._require_roles``) puts the set it checks
        on the view it returns, as ``allowed_roles``. Reading it from the
        registered view keeps one list of roles, the route's. A route that is
        not registered (Ingestion without Knovas Connector) or a view without
        that attribute gives None, and then no link is drawn.
        """
        allowed = getattr(app.view_functions.get(endpoint), 'allowed_roles', None)
        return allowed if isinstance(allowed, frozenset) else None

    def _admin_pages() -> List[Dict[str, Any]]:
        """The Admin pages the signed-in person may open, in the menu's order.

        The one function that decides "may open" for the area Verwaltung: a
        page is offered when the person holds a role its route's gate lets in
        (``_gate_roles``), so the menu and the refusal cannot drift apart and
        no role is named here. Presentation only -- ``require_admin``,
        ``require_approver`` and ``require_ingestion`` on the routes stay the
        control (REQ-A1/REQ-A2) -- so a failure empties the menu instead of
        breaking the page.
        """
        if identity_gate is None:
            return []
        try:
            user = identity_gate.current_user()
        except Exception as exc:  # noqa: BLE001 - die Leiste darf nie 500en
            # The kind of failure, not its text: a log line carries nothing a
            # database error might quote about a person.
            logger.warning('Verwaltungslink nicht ermittelbar: %s', type(exc).__name__)
            return []
        if user is None:
            logger.info('Verwaltungslink: keine angemeldete Person in dieser Anfrage')
            return []
        held = set(getattr(user, 'roles', None) or ())
        pages = []
        for key, label, endpoint, if_doc_fields in admin_menu:
            allowed = _gate_roles(endpoint)
            if allowed and held & allowed:
                pages.append({'key': key, 'label': label, 'url': url_for(endpoint),
                              'if_doc_fields': if_doc_fields})
        if not pages:
            # Not drawing the link is indistinguishable from a broken menu from
            # the outside, so say whose roles were read and what they were --
            # by id: a log line carries no address and no name.
            logger.info('Verwaltungslink ausgeblendet: Person %s hat die Rollen %s',
                        getattr(user, 'id', '?'), sorted(held) or ['-'])
        return pages

    def _console_url(pages: List[Dict[str, Any]]) -> Optional[str]:
        """Link zur Verwaltung: the first Admin page the person may open, sonst None.

        An administrator lands on Personen, a pure approver on Freigaben. An
        entry that depends on what Knovas offers (Dokumentfelder) is never the
        landing page.
        """
        return next((page['url'] for page in pages if not page['if_doc_fields']), None)

    def _experiments_nav() -> bool:
        """Whether the sidebar offers Experimente: module on and the signed-in
        person holds a viewing role. Presentation only -- the routes refuse on
        their own -- so a failure hides the item instead of breaking the page."""
        if not experiments_settings.enabled or identity_gate is None:
            return False
        try:
            from experiments.permissions import can_view

            return can_view(identity_gate.current_user())
        except Exception as exc:  # noqa: BLE001 - die Leiste darf nie 500en
            logger.warning('Experimente-Eintrag nicht ermittelbar: %s', exc)
            return False

    def _pages_on() -> bool:
        """«Seiten» (SS-1612 E16): the switch, and the AI center's thread view (pages come from its threads)."""
        return bool(custom_views_settings.pages_enabled and app.extensions.get('agents_view'))

    def _custom_views_on() -> bool:
        """Eigene Ansichten are on for this request: switch, accounts, graph
        mode, and the views folder not refused (re-read at most every
        rescan_seconds, so a fixed folder switches the feature on without a
        restart). A failure counts as off, with a warning at most once a minute."""
        if custom_views_registry is None or identity_gate is None:
            return False
        try:
            # _ontology_source_is_graph is bound further down create_app; it is
            # only called here, at request time.
            # «Seiten» (SS-1612) need no views folder: with pages on, a refused folder only hides its views.
            folder_ok = custom_views_registry.refusal() is None
            return _ontology_source_is_graph() and (folder_ok or _pages_on())
        except Exception as exc:  # noqa: BLE001 - off rather than a 500
            if custom_views_check_warning.ready():
                logger.warning('Eigene Ansichten nicht ermittelbar: %s', exc)
            return False

    def _custom_views_nav() -> bool:
        """Whether the sidebar offers Eigene Ansichten: the feature is on and the
        signed-in person may enter (custom_views_routes.may_enter: a valid view
        they may open; an administrator, any view folder, so they can read why
        a view is invalid). Presentation only -- the routes refuse on their
        own -- so a failure hides the item."""
        if not _custom_views_on():
            return False
        try:
            return custom_views_may_enter(custom_views_registry, identity_gate.current_user(),
                                          pages_on=_pages_on())
        except Exception as exc:  # noqa: BLE001 - die Leiste darf nie 500en
            if custom_views_check_warning.ready():
                logger.warning('Eintrag Eigene Ansichten nicht ermittelbar: %s', exc)
            return False

    def _builder_nav() -> bool:
        """Whether the sidebar offers the Brain Builder: the signed-in person
        holds a builder role. Presentation only -- the builder blueprint
        refuses on its own -- so a failure hides the item."""
        if identity_gate is None:
            return False
        try:
            from builder.store import WorkspaceStore
            from web_interface.builder_routes import user_may_build

            user = identity_gate.current_user()
            if user is None:
                return False
            # A consultant holds no builder role, only a grant on one workspace.
            return user_may_build(user, WorkspaceStore(identity_gate.connection()).grants_of(user.id))
        except Exception as exc:  # noqa: BLE001 - die Leiste darf nie 500en
            logger.warning('Builder-Eintrag nicht ermittelbar: %s', exc)
            return False

    def _sidebar_context() -> Dict[str, Any]:
        """Gemeinsame Werte der Plattform-Leiste.

        The navigation shows one area (PMVP-11): a page under /admin is in
        'admin' and gets the Admin pages the person may open; every other page
        is in 'work' and gets the links to Verwaltung and to the Builder, each
        only for a person who may open a page there.
        """
        admin_pages = _admin_pages()
        return {
            'company_name': login_company_name,
            'feedback_url': feedback_url,
            'nav_area': 'admin' if request.blueprint == 'admin' else 'work',
            'admin_pages': admin_pages,
            'console_url': _console_url(admin_pages),
            'cortex_enabled': cortex_enabled,
            'experiments_nav': _experiments_nav(),
            'custom_views_nav': _custom_views_nav(),
            'pages_nav': _custom_views_nav() and _pages_on(),
            'builder_nav': _builder_nav(),
            # The single shell is the Platform: a page it still opens (KI-Modelle, …) leads only back to the chat.
            'single_shell': _single_shell,
            # «KI-Threads» (SS-1243): only while the pages are registered and somebody is signed in.
            'agents_view_nav': bool(app.extensions.get('agents_view')) and identity_gate is not None
            and identity_gate.current_user() is not None,
            # «KI-Chat» (SS-1242 E11): only while /chat is registered; «KI-Modelle» for administrators only.
            'chat_nav': bool((app.extensions.get('agents_view') or {}).get('chat')) and identity_gate is not None
            and identity_gate.current_user() is not None,
            'chat_admin_nav': bool((app.extensions.get('agents_view') or {}).get('chat')) and identity_gate is not None
            and identity_gate.current_user() is not None
            and 'admin' in (getattr(identity_gate.current_user(), 'roles', None) or ()),
        }

    def _greeting() -> str:
        """The start page's greeting (the founder, 2026-11-30, as in the investor pitch): "Guten Morgen, Anna" by
        the time of day in Switzerland and the signed-in person's first name (academic titles such as "lic. iur."
        or "MLaw" passed over); "Hallo" when no name is known. Plain text: the template escapes it."""
        from datetime import datetime as _dt
        from zoneinfo import ZoneInfo

        hour = _dt.now(ZoneInfo('Europe/Zurich')).hour
        salute = 'Guten Morgen' if 5 <= hour < 11 else ('Guten Tag' if hour < 18 else 'Guten Abend')
        name = ''
        if identity_gate is not None:
            try:
                name = str(getattr(identity_gate.current_user(), 'display_name', '') or '')
            except Exception:  # noqa: BLE001 - no person, no name: the greeting stays general
                name = ''
        titles = {'mlaw', 'blaw', 'msc', 'bsc', 'ma', 'ba', 'llm', 'mba'}
        first = next((word for word in name.split() if not word.endswith('.') and word.lower() not in titles), '')
        return f'{salute}, {first}' if first else 'Hallo'

    @app.route('/')
    def index():
        """Main search page."""
        _load_search_enrichment(config)
        return render_template(
            'index.html',
            greeting=_greeting(),
            active_nav='suche',
            **_sidebar_context(),
            app_title=web_app_title,
            brand=web_brand,
            csrf_token=_ensure_csrf_token(),
            browser_client_open_enabled=browser_client_open_enabled,
            allow_degraded_download_open=_download_open_enabled(),
            open_mapping_configured=_open_mapping_configured(),
            pdf_inline_in_browser=pdf_inline_in_browser,
            onedrive_enrichment_loaded=bool(_unique_enrichment_records()),
            m365_mode=m365_mode,
            results_per_page=config.get_int('web.search.results_per_page', 20),
            asset_version=_static_asset_version(),
            build_id=DOCBRIDGE_BUILD_ID,
        )

    # The single shell is the standard view (Siran, 14 Dec 2026: "I want this to be the standard view"; first
    # local, 12 Dec 2026: "one clean dashboard manageable from the chat view"): every page a browser opens is the
    # chat view, the old pages are not reachable, except the star view the shell itself shows under «Brain». Only page navigations are sent there (GET asking for HTML); the
    # APIs, assets and the login stay as they are. It needs the chat itself (PLATFORM_CHAT_ENABLED and
    # AGENTS_VIEW_ENABLED): without it there is nothing to send a browser to, and the old pages stay.
    # PLATFORM_SINGLE_SHELL=false keeps the old pages (opt-out).
    _single_shell = single_shell_enabled(os.environ)

    @app.before_request
    def single_shell():
        if not _single_shell or request.method != 'GET':
            return None
        path = request.path or '/'
        if single_shell_keeps(path):
            return None
        if 'text/html' not in (request.headers.get('Accept') or ''):
            return None
        return redirect('/chat#builder' if path.startswith('/builder') else '/chat')

    @app.before_request
    def refuse_cortex_when_switched_off():
        """One gate over every Cortex route, page and API alike.

        Hiding the navigation link is not switching a feature off: the page is
        still there for anyone who kept the URL, and its API still answers. So
        the switch is enforced here, once, rather than remembered at each of
        the eleven /api/ontology routes.
        """
        if cortex_enabled:
            return None
        path = request.path or ''
        if (path in ('/ontology', '/views') or path.startswith('/api/ontology')
                or path.startswith('/api/views') or path.startswith('/views/')):
            if path.startswith('/api/'):
                return jsonify({'success': False, 'error': 'Cortex ist deaktiviert.'}), 404
            return redirect(url_for('index'))
        return None

    @app.route('/ontology')
    def ontology_page():
        """Cortex: Ontologie-Explorer (Typ-Graph -> Entitaeten -> Belege -> PDF)."""
        return render_template(
            'ontology.html',
            active_nav='cortex',
            **_sidebar_context(),
            app_title=web_app_title,
            brand=web_brand,
            csrf_token=_ensure_csrf_token(),
            asset_version=_static_asset_version(),
        )

    @app.route('/settings')
    def settings_page():
        """Konto und System. Zeigt nur echte Werte, keine Attrappen.

        Administrators also get "Ansichten und Wissensbasis" (KC-0.1): the registered platform
        settings, filled by the page's script from /api/settings/platform.
        """
        if identity_gate is not None:
            signed_in_as = identity_gate.current_user()
            display_name = f'{signed_in_as.display_name} ({signed_in_as.email})'
            settings_admin = 'admin' in (getattr(signed_in_as, 'roles', ()) or ())
        else:
            display_name = config.get('web.login.username', '') or ''
            settings_admin = True
        return render_template(
            'settings.html',
            active_nav='einstellungen',
            **_sidebar_context(),
            app_title=web_app_title,
            brand=web_brand,
            identity_enabled=identity_gate is not None,
            login_name=display_name,
            csrf_token=_ensure_csrf_token(),
            asset_version=_static_asset_version(),
            build_id=DOCBRIDGE_BUILD_ID,
            settings_admin=settings_admin,
        )

    if identity_gate is not None:
        from web_interface.admin import create_admin_blueprint

        app.register_blueprint(create_admin_blueprint(
            identity_gate,
            csrf_valid=_csrf_token_is_valid,
            csrf_token=_ensure_csrf_token,
            # The console talks to Knovas through the same client the search
            # path uses, so mTLS material, retries and rate limiting are
            # configured in exactly one place.
            client_factory=lambda: api_client,
            rc_client_factory=(lambda: rc_client) if rc_client is not None else None,
            page_context=lambda: {
                **_sidebar_context(),
                'app_title': web_app_title,
                'brand': web_brand,
                'asset_version': _static_asset_version(),
                'ingestion_enabled': rc_client is not None,
            },
        ))

        # «Indexierung» in the Builder (SS-1718): the admin Ingestion tab's write path as JSON for the one shell,
        # without a second-person confirmation (Siran, 20 Dec 2026); admin or ingestion_manager.
        from web_interface.builder_indexing import create_indexing_blueprint

        app.register_blueprint(create_indexing_blueprint(
            identity_gate, rc_client_factory=(lambda: rc_client) if rc_client is not None else None,
            # The components into the Brain (SS-1718): the Builder's Brain client and the signed components.
            brain_client_factory=lambda: _builder_access_backend().client,
            signed_store=lambda: _signed_store(),
            tenant_provider=lambda: api_client.customer_id))

        # The shell's own page: /styleguide, administrators only (PMVP-10).
        from web_interface.shell_routes import create_shell_blueprint

        app.register_blueprint(create_shell_blueprint(identity_gate, page_context=lambda: {
            **_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
            'asset_version': _static_asset_version()}))

        # The ask page of the Knovas Assistent: POST /fragen, off unless switched on (PMVP-22a).
        from web_interface.assistant_routes import install_assistant

        install_assistant(app, client=api_client, identity_gate=identity_gate, split=experiments_search.split,
                          csrf_valid=_csrf_token_is_valid, grant=_grant_for_current_user,
                          pdf_preview=lambda: pdf_inline_in_browser, page_context=lambda: {
                              **_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
                              'csrf_token': _ensure_csrf_token(), 'asset_version': _static_asset_version()})

        from builder.publisher import BrainRunnerEngine
        from builder.store import WorkspaceStore
        from web_interface.builder_routes import create_builder_blueprint

        def _builder_brain_api():
            """brain-runner's API client on this Platform's certificate: its tenant only."""
            from brain_runner.api import BrainApi

            return BrainApi(api_client.base_url, api_client.cert_path or None, api_client.key_path or None,
                            api_client.ca_cert_path or None)

        def _builder_source_secrets():
            """The sources' credentials in the settings registry, for this Platform's tenant (write-only)."""
            import platform_settings as _ps

            return _ps.SourceSecrets(_ps.SettingStore(identity_gate.connection()),
                                     app.extensions['platform_settings'].box, str(api_client.customer_id or ''))

        def _builder_platform_roles():
            return [r[0] for r in identity_gate.connection().execute('SELECT key FROM roles ORDER BY key').fetchall()]

        def _builder_roles_sink(mapping, user):
            """Write the published role mapping through the settings registry (audited like a page edit)."""
            app.extensions['platform_settings'].save(user, {'views.profile_roles': mapping or None},
                                                     roles=_builder_platform_roles())

        def _builder_component_secrets():
            """The sync components' token hashes in the settings registry, for this Platform's tenant."""
            import platform_settings as _ps

            return _ps.SourceSecrets(_ps.SettingStore(identity_gate.connection()),
                                     app.extensions['platform_settings'].box, str(api_client.customer_id or ''),
                                     prefix=_ps.COMPONENT_SECRET_PREFIX)

        from builder import adapters as _builder_adapters

        # A Knovas Connector is asked for its state at most once per interval (builder.components.observe_seconds).
        _builder_observations = _builder_adapters.ObservationCache(
            float(config.get('builder.components.observe_seconds', _builder_adapters.OBSERVE_SECONDS_DEFAULT) or 0))

        def _builder_component_adapter(component):
            """What a component that does not speak protocol v1 yet reports today (builder.adapters)."""
            _adapters = _builder_adapters

            if component['kind'] == 'knovas_connector':
                base = (component.get('settings') or {}).get('base_url')
                client = KnovasConnectorClient(base, principal_broker=principal_broker) if base else rc_client
                return (_adapters.KnovasConnectorAdapter(client, _builder_observations, base or 'local')
                        if client is not None else None)
            if component['kind'] == 'github_runner':
                sync = app.extensions.get('brain_sync')
                return _adapters.GitHubRunnerAdapter(sync) if sync is not None else None
            return None

        def _builder_access_backend():
            from builder.access_backend import BrainAccess

            return BrainAccess(api_client)

        # connection layer (MVP-27, MVP-28): begin
        def _builder_tenant_client():
            from builder.connection_api import BrainConnection

            return BrainConnection(api_client)
        # connection layer (MVP-27, MVP-28): end

        def _builder_assistant():
            """The views assistant: a Claude client on the settings registry's API key and the chosen model; None
            without a key."""
            resolver = app.extensions['platform_settings']
            key = resolver.secret('builder.assistant.api_key')
            if not key:
                return None
            import anthropic

            return anthropic.Anthropic(api_key=key), resolver.value('builder.assistant.model') or 'claude-opus-5-5'

        _builder_issue_certificates = str(config.get('builder.components.issue_certificates', 'true')
                                          ).strip().lower() not in ('false', '0', 'no')
        if not _builder_issue_certificates:
            logger.warning("Sync components enrol without a certificate of their own: they use the tenant's. Only for a test.")

        def _builder_component_limits():
            resolver = app.extensions['platform_settings']
            return {'offline_after_minutes': resolver.value('builder.components.offline_after_minutes'),
                    'lag_hours': resolver.value('builder.components.lag_hours')}

        def _builder_sync_status():
            sync = app.extensions.get('brain_sync')
            if sync is None:
                return None
            return {'state': sync.state(), 'runs': sync.history(50), 'evaluation': sync.evaluation()}

        def _builder_reader(component, source, secret, workspace_id):
            """A source's reader through the component that serves it (builder.sources)."""
            import hashlib as _hashlib
            import tempfile as _tempfile
            from pathlib import Path as _Path

            from builder import sources as _sources

            settings = source.get('settings') or {}
            if source['kind'] == 'github':
                from brain_runner.sources.github import GitHubSource

                # brain-runner's own cache: the listing is brought forward from the last read's commit.
                name = _hashlib.sha256(f"{workspace_id}/{source['key']}/{settings.get('repository')}".encode()).hexdigest()
                cache = _Path(_tempfile.gettempdir()) / 'builder-github' / f'{name}.json'
                cache.parent.mkdir(parents=True, exist_ok=True)
                return _sources.GitHubReader(GitHubSource(settings['repository'], settings.get('ref') or 'HEAD',
                                                          cache_path=cache, token=secret))
            if source['kind'] == 'knovas_connector':
                base = (component.get('settings') or {}).get('base_url')
                client = KnovasConnectorClient(base, principal_broker=principal_broker) if base else rc_client
                if client is None:
                    raise _sources.ReaderError('Diese Plattform hat keinen KnovasConnector.')
                return _sources.KnovasConnectorReader(client, settings.get('folder') or '')
            if source['kind'] == 'http_json':
                return _sources.HttpJsonReader(settings['url'], secret)
            raise _sources.ReaderError('Diese Art von Quelle liest die Plattform nicht.')

        # Only with per-user identity: the builder is gated on a role, and the
        # legacy shared login has no roles to check. The store is built per
        # request, on the request's connection, as the grant store below is.
        def _builder_client_ca():
            """Knovas's client CA (PEM, public; builder.components.client_ca): a site's Knovas Link learns it at enrolment
            and installs only a certificate it signed; a site certificate recorded in the Builder must be signed by it
            (BB-07 B3, S-4 M2)."""
            path = str(config.get('builder.components.client_ca', '') or '').strip()
            try:
                text = open(path, encoding='utf-8').read() if path else ''
            except OSError:
                logger.warning("builder.components.client_ca is set but not readable")
                return None
            return text if 'BEGIN CERTIFICATE' in text else None

        def _signed_store():
            """The signed components of «Datenflüsse» (BB-01; BUILDER_SIGNED_COMPONENTS, off by default)."""
            from builder.signed_store import SignedComponentStore

            return SignedComponentStore(identity_gate.connection())

        def _may_manage_components(user_id):
            """Whether the owner of an MCP key may manage components now: a disabled, locked or demoted account's key
            stops working with it."""
            from builder import team as _team

            user = identity_gate.users().get(user_id)
            return (user is not None and user.is_active and not user.is_locked and not user.must_change_password
                    and 'manage' in _team.permissions_of(user.roles))

        app.register_blueprint(create_builder_blueprint(
            identity_gate,
            signed_store=_signed_store,
            page_context=lambda: {
                'app_title': web_app_title,
                'brand': web_brand,
                'asset_version': _static_asset_version(),
                'platform_url': url_for('index'),
                'csrf_token': _ensure_csrf_token(),
            },
            store_factory=lambda: WorkspaceStore(identity_gate.connection()),
            # The tenant of this Platform's own certificate: the only one a
            # workspace can be linked to from here.
            tenant_provider=lambda: api_client.customer_id,
            engine_factory=lambda: BrainRunnerEngine(_builder_brain_api),
            # The tenant's own node types and their schemas, for a workspace
            # that starts from what the tenant has.
            tenant_ontology=lambda: (api_client.graph_node_types(), api_client.graph_schema),
            # The definitions the tenant's views read (its bundle, views.config_source): such a workspace
            # takes the tenant's processes, spines, pages and profiles from it.
            tenant_bundle=lambda: app.extensions['views'].bundle(),
            # The views read the sync's bundle: a published version becomes it.
            publish_sink=lambda text, **info: app.extensions['brain_sync'].adopt(text, **info),
            views_source=lambda: app.extensions['platform_settings'].value('views.config_source'),
            # Sources (B7): credentials only through the settings registry, reads only through a component.
            source_secrets=_builder_source_secrets,
            reader_factory=_builder_reader,
            # The team (B11): inviting a consultant without an account makes one.
            user_directory=lambda: identity_gate.users(),
            # Views (B9): the role table, and the published role mapping as the setting views.profile_roles.
            platform_roles=_builder_platform_roles,
            roles_sink=_builder_roles_sink,
            # What views.profile_roles holds now: the dry run shows what publish replaces (BB-07, B1).
            roles_source=lambda: app.extensions['platform_settings'].value('views.profile_roles'),
            # A site certificate recorded on the site page must be signed by Knovas's client CA (BB-07 B3).
            client_ca=_builder_client_ca,
            # Betrieb (B10): the sync's mapping state, runs and evaluation.
            sync_status=_builder_sync_status,
            # Sync components (B13): token hashes in the settings registry, adapters over what they report today.
            component_secrets=_builder_component_secrets,
            component_adapter=_builder_component_adapter,
            component_limits=_builder_component_limits,
            # SS-1220, DEC-0094: the overview's local rows. Booleans only; neither client is called.
            local_services=lambda: {'knovas_connector': rc_client is not None,
                                    'brain_sync': app.extensions.get('brain_sync') is not None},
            issue_certificates=_builder_issue_certificates,
            # The access window (B14): the Brain's groups and folder rules on this Platform's certificate.
            access_backend=_builder_access_backend,
            # Views by description: Claude on the settings registry's API key (builder.assistant.*).
            assistant_client=_builder_assistant,
            # Relations and hierarchies from what the tenant's links show (builder.brain_shape).
            tenant_graph=lambda: (api_client.graph_node_types(), api_client.graph_nodes(), api_client.graph_edges()),
            # connection layer (MVP-27, MVP-28): begin
            # «Freigaben» and the «Verbindung» card read the tenant's write proposals and job counts on this
            # Platform's certificate (builder.connection_api), as the access window reads its groups.
            tenant_client=_builder_tenant_client,
            # connection layer (MVP-27, MVP-28): end
        ))

        # Connector protocol v1 (B13): components call out to these; each checks the component's own credential,
        # so the session gate and the CSRF gate stand aside for them.
        from web_interface.connector_protocol import ENDPOINTS as _PROTOCOL_ENDPOINTS
        from web_interface.connector_protocol import create_connector_protocol_blueprint

        def _builder_brain_ca():
            """The CA this Platform checks the Brain's TLS certificate against: public, for an enrolling component."""
            path = getattr(api_client, 'ca_cert_path', '') or ''
            try:
                text = open(path, encoding='utf-8').read() if path else ''
            except OSError:
                return None
            return text if 'BEGIN CERTIFICATE' in text else None

        app.register_blueprint(create_connector_protocol_blueprint(
            store_factory=lambda: WorkspaceStore(identity_gate.connection()),
            secrets=_builder_component_secrets,
            tenant_provider=lambda: api_client.customer_id,
            # The Brain signs a component's certificate for this Platform's tenant.
            signer=lambda csr, name: api_client.sign_certificate(csr, validity_days=365, organisation=name, as_person=False),
            # The TLS terminator sets X-Client-Cert-Fingerprint from the certificate it verified; only a deployment
            # without one says so explicitly (BUILDER_CONNECTOR_REQUIRE_CLIENT_CERT=false).
            require_client_certificate=str(config.get('builder.components.require_client_certificate', 'true')
                                           ).strip().lower() not in ('false', '0', 'no'),
            brain_url=lambda: api_client.base_url,
            brain_ca=_builder_brain_ca,
            issue_certificates=_builder_issue_certificates,
            client_ca=_builder_client_ca,
            signed_store=_signed_store,
            may_manage=_may_manage_components,
        ))
        identity_gate.allow_bearer_endpoints(_PROTOCOL_ENDPOINTS)

        # SS-1718: the signed components for the customer's Prometheus (PLATFORM_METRICS_TOKEN, else 404).
        from web_interface.component_metrics_routes import install_component_metrics

        install_component_metrics(app, identity_gate, _signed_store, lambda: api_client.customer_id)

        from identity.node_grants import NodeGrantStore
        from web_interface.graph_routes import create_graph_blueprint

        # The grant store is built per request: identity_gate.connection() is
        # request-scoped and teardown_request closes it, so a store made once
        # here would hold a connection the first request already closed.
        app.register_blueprint(create_graph_blueprint(
            identity_gate,
            lambda: NodeGrantStore(identity_gate.connection()),
            lambda: api_client,
            # _ontology_source_is_graph is defined further down create_app;
            # naming it here rather than calling it through a lambda would read
            # it before it is bound.
            graph_mode=lambda: _ontology_source_is_graph(),
        ))

        if experiments_settings.enabled:
            from web_interface.experiments_routes import install_experiments

            app.extensions['experiments'].update(install_experiments(
                app,
                config=config,
                settings=experiments_settings,
                gate=identity_gate,
                # The experiments search asks Knovas as the signed-in person,
                # through the same principal-signed client the search uses.
                api_client=api_client,
                csrf_token=_ensure_csrf_token,
                page_context=lambda: {
                    **_sidebar_context(),
                    'app_title': web_app_title,
                    'brand': web_brand,
                    'asset_version': _static_asset_version(),
                },
            ))

    def _apply_open_hints(rows: List[Dict[str, Any]]) -> None:
        """How the browser may open each row's file: client path or UNC.

        Not "and not enrichment_loaded": a mirrored OneDrive corpus has an
        enrichment file and still holds documents with no webUrl, which are
        opened locally like any other. Rows that do resolve a URL have these
        hints removed again by _apply_onedrive_links.
        """
        for result in rows:
            fp = (result.get('path') or '').strip()
            if fp and result.get('can_open') and not result.get('external_url'):
                full = _resolve_autodoc_path(fp)
                if full:
                    targets = _client_open_targets(full)
                    if browser_client_open_enabled and _open_mapping_configured():
                        result['open_via_browser'] = True
                        if targets.get('unc'):
                            result['client_open_unc'] = targets['unc']
                        if targets.get('path'):
                            result['client_open_path'] = targets['path']

    def _apply_onedrive_links(rows: List[Dict[str, Any]]) -> None:
        """Only a document that actually resolved to a webUrl can be opened in
        OneDrive. Marking every hit available because the deployment *has* an
        enrichment file put an "In OneDrive oeffnen" on mirrored-but-unlinked
        documents, where it 404s, and hid the local Oeffnen that would have
        worked."""
        for result in rows:
            if not result.get('external_url'):
                url = _resolve_onedrive_url(
                    str(result.get('doc_id') or ''),
                    str(result.get('path') or result.get('doc_id') or ''),
                    config,
                )
                if url:
                    _apply_external_open_mode(result, url)
            result['onedrive_open_available'] = bool(result.get('external_url'))

    def _enhance_listing_rows(payload: Dict[str, Any]) -> Dict[str, Any]:
        """A listing page's rows, enriched exactly like search rows (disk
        metadata, context sidecar, open hints, OneDrive links), so a listed
        document previews and opens the way a found one does."""
        enhanced = _enhance_search_results(payload, file_handler, config, query='')
        rows = enhanced.get('results') or []
        _apply_open_hints(rows)
        if _unique_enrichment_records():
            _apply_onedrive_links(rows)
        return enhanced

    doc_fields_routes.attach(
        app,
        config=config,
        client_factory=lambda: api_client,
        identity_gate=identity_gate,
        grant=_grant_for_current_user,
        grant_check=_readable_for_current_user,
        enhance=_enhance_listing_rows,
        split=experiments_search.split,
    )

    @app.route('/api/search', methods=['POST'])
    def search():
        """
        Search documents via Knovas API.
        
        Request JSON:
            {
                "query": "search query",
                "limit": 20,
                "filters": {},
                "where": {"doc_type": "invoice"}     (optional; document fields)
            }
        
        Returns:
            JSON with search results, plus ``document_fields`` (capability,
            filter_state, fields_unavailable, resolved) and ``honesty``
            (no_strong_matches, no_results_reason, relevance_gate_applied,
            degraded_to_bm25; null where Knovas does not say) and ``notices``
            (spec F3: kinds, visible names and counts, never node ids).

        Document fields (spec 4.3, H1-H3): ``where`` goes to Knovas only when
        the tenant's capability is ``filters``, and its results are shown only
        when Knovas echoed ``where.applied``; otherwise the answer is a 409
        without results. A filtered search is never retried unfiltered, and
        the client-side score thresholds and the filename supplement are
        skipped for it -- they would add or drop rows the filter did not
        decide. ``return_fields`` (typed values on the cards) goes out under
        ``filters`` and ``listing_only``.
        """
        plan = None
        try:
            data = request.get_json()
            
            if not data or 'query' not in data:
                return jsonify({'error': 'Query parameter required'}), 400
            
            query = data['query']
            # main's tolerant parser (None/bool/inf -> default), capped at 50:
            # /secured/query answers 422 above that (doc-fields).
            limit = min(_SEARCH_LIMIT_MAX, _search_page_limit(
                data.get('limit'), config.get_int('web.search.results_per_page', 20)))
            filters = data.get('filters', {}) or {}
            where = None
            if data.get('where') is not None:
                try:
                    where = doc_fields_view.validate_where(data.get('where'))
                except ValueError:
                    return jsonify({
                        'success': False, 'error_code': 'filter_invalid', 'code': 'where_invalid',
                        'error': doc_fields_routes.FILTER_SHAPE_INVALID,
                    }), 400

            # Lengths and counts only: the question and the filter values
            # carry client names (spec D6).
            logger.info("Search request: query_len=%d, limit=%d, where_keys_count=%d",
                        len(str(query or '')), limit, len(where or {}))

            min_qlen = config.get_int('web.search.min_query_length', 2)
            qstrip = (query or '').strip()
            if min_qlen > 1 and len(qstrip) < min_qlen:
                return jsonify({
                    'success': False,
                    'error': f'Suchbegriff muss mindestens {min_qlen} Zeichen haben.',
                }), 400

            plan = doc_fields_routes.search_plan(
                api_client, where, doc_fields_routes.user_key_for(identity_gate),
            )
            if plan.refusal is not None:
                body, status = plan.refusal
                return jsonify(body), status
            # exact_match is decided here, after Knovas answers. /secured/query
            # reads no filters at all (the client leaves them out, spec F7).
            knovas_filters = {k: v for k, v in (filters or {}).items()
                              if k not in _LOCAL_ONLY_FILTERS}

            def ask(n: int) -> Dict[str, Any]:
                # Document fields: the plan's where/return_fields go out
                # with every question, the wider second one included
                # (a filtered search is never asked unfiltered, H3).
                return doc_fields_routes.run_search(
                    api_client, plan, query=query, limit=n, filters=knovas_filters)

            # Experiment documents (Experimente) are taken out for everyone,
            # with the module on or off, pointers in the semantix block
            # included. They come back further down as experiment rows, and
            # only for people allowed to see them. Knovas is asked for more
            # than the page, so the places they held go to the documents
            # ranked below them rather than being lost; the documents are cut
            # back to the page here, before anything is granted.
            results, experiment_hits, has_more = _fetch_search_page(
                ask, experiments_search.split, limit)

            semantix_meta = results.get('semantix')
            if not isinstance(semantix_meta, dict):
                semantix_meta = {}
            filter_state = doc_fields_view.filter_state(plan.where, semantix_meta)
            if filter_state == 'not_applied':
                # H2: Knovas answered, but did not say the filter applied.
                # Showing these rows as filtered would be the one lie this
                # feature must not tell, so none are shown.
                body, status = doc_fields_routes.filter_not_applied()
                return jsonify(body), status
            filtered = plan.where is not None

            enhanced_results = _enhance_search_results(results, file_handler, config, query)
            enrichment_loaded = bool(_unique_enrichment_records())
            _apply_open_hints(enhanced_results.get('results') or [])
            # H3: under a filter, the client score thresholds and the filename
            # supplement stay out -- the rows are the ones the filter decided.
            # Without one, both run as always, even when Knovas reports its
            # own relevance gate (that flag is independent of document fields).
            refined = _apply_search_refinement(
                enhanced_results, query, filters, config, thresholds=not filtered)

            final_results = refined.get('results', [])
            if not filtered:
                final_results = _supplement_results_from_enrichment_filenames(
                    query, final_results, filters, config, limit=limit
                )
            if config.get_bool('web.search.log_similarity_scores', True):
                _log_search_similarity_debug(query, final_results)

            if enrichment_loaded:
                _apply_onedrive_links(final_results)
            doc_fields_routes.decorate_rows(final_results, plan.registry)

            # Retrieval has decided; record what it handed this person so the
            # file routes can serve those documents and only those. Search and
            # the listing are the only routes that give the browser document
            # pointers, so they are the only places a grant is created.
            _grant_for_current_user(final_results)

            # Experiment rows, rendered from the Platform database. Merged
            # after the grants loop, so an experiment pointer never becomes a
            # file grant, and after the open hints: they link to the
            # experiment page, never to a file.
            experiment_rows = experiments_search.rows(experiment_hits)
            if experiment_rows:
                experiment_rows = _apply_search_refinement(
                    {'results': experiment_rows}, query, filters, config)['results']
                if len(final_results) + len(experiment_rows) > limit:
                    has_more = True
                final_results = _merge_experiment_rows(final_results, experiment_rows, limit)

            # Whether the words the person typed actually occur in anything we
            # are about to show them. A vector search answers "related to", and
            # for a person's name that is often nothing of the sort -- the
            # honest thing is to say so rather than let the list look like a
            # failure of the product.
            literal_hits = sum(
                1 for r in final_results
                if any(loc.get('literal') for loc in (r.get('match_locations') or []))
                or (
                    context_query_terms(query, config.get_int(
                        'web.search.strict_match_min_term_length', 2))
                    and all(
                        term in _search_result_haystack(r)
                        for term in context_query_terms(query, config.get_int(
                            'web.search.strict_match_min_term_length', 2))
                    )
                )
            )

            payload: Dict[str, Any] = {
                'success': True,
                'query': query,
                'results': final_results,
                'literal_query_matches': literal_hits,
                # Womit ein Wort im Dokument beginnen muss, um markiert zu
                # werden. Die Oberflaeche kann nicht stemmen: ohne diese Liste
                # bliebe "Abrechnung" bei der Suche nach "abgerechnet"
                # unmarkiert, obwohl der Satz als Fundstelle gilt.
                'highlight_prefixes': german_text.highlight_prefixes(
                    context_query_terms(query, config.get_int(
                        'web.search.strict_match_min_term_length', 2))
                ),
                'total': len(final_results),
                # Whether a larger limit could show more. Not the same as
                # "the page is full": experiment hits and the refinement take
                # rows out after Knovas answered.
                'has_more': bool(has_more),
                'timestamp': datetime.now().isoformat(),
                'onedrive_enrichment_loaded': enrichment_loaded,
                'location_summary': _build_location_summary(final_results),
                # Additive only: a server or a tenant without document fields
                # gets capability "off", filter_state "none", and null honesty
                # values -- nothing else in this answer changes.
                'document_fields': doc_fields_routes.document_fields_block(
                    plan, filter_state, semantix_meta.get('where'),
                    doc_fields_routes.current_capability(plan.capability)),
                'honesty': doc_fields_routes.honesty_block(semantix_meta),
                # What Knovas said about this answer, shown above the results
                # (spec F3): kinds, names the person may see, counts.
                'notices': doc_fields_routes.search_notices(
                    api_client, plan, semantix_meta,
                    doc_fields_routes.user_key_for(identity_gate)),
            }
            if 'semantix' in refined and isinstance(refined.get('semantix'), dict):
                # Knovas's auto_scope stays on the server: its node ids may
                # name nodes this person may not see (spec F3).
                payload['semantix'] = {k: v for k, v in refined['semantix'].items()
                                       if k != 'auto_scope'}
            if config.get_bool('web.search.expose_similarity_scores_in_json', False):
                payload['similarity_debug'] = _build_similarity_debug(final_results)

            return jsonify(payload)

        except QueryRejected as e:
            # Only a request that carried ``where`` gets here: one with just
            # return_fields was retried without them in run_search. Never
            # retried unfiltered (H3); mapped to what the browser can show.
            logger.info("Knovas refused the filtered search (%s %s)", e.status, e.error_code)
            body, status = doc_fields_routes.filter_refusal(
                e, plan.registry if plan is not None else None)
            return jsonify(body), status
        except requests.exceptions.HTTPError as e:
            # A failure at api.knovas.ch is not a failure of this deployment,
            # and saying "Interner Serverfehler" for it sends an operator to
            # debug their own stack for someone else's outage. 502, because
            # this app is a gateway here and the upstream is what broke.
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            logger.error("Knovas API refused the search (HTTP %s): %s", status, e, exc_info=True)
            return jsonify({
                'success': False,
                'error': (
                    f'Die Knovas-API hat die Suche mit HTTP {status} abgelehnt. '
                    'Das ist ein Fehler der API, nicht dieser Installation. '
                    'Details stehen im Log von docbridge-web.'
                ),
                'upstream_status': status,
            }), 502
        except Exception as e:
            logger.error("Search error: %s", type(e).__name__, exc_info=True)
            return jsonify({
                'success': False,
                'error': _GENERIC_ERROR_MESSAGE
            }), 500
    
    @app.route('/api/document/<path:doc_id>', methods=['GET'])
    def get_document(doc_id: str):
        """
        Get document metadata.
        
        Args:
            doc_id: Document ID
            
        Returns:
            JSON with document metadata
        """
        try:
            logger.info(f"Document request: doc_id={doc_id}")
            
            return jsonify({
                'success': True,
                'doc_id': doc_id,
                'message': 'Document metadata endpoint (to be implemented)'
            })
            
        except Exception as e:
            logger.error(f"Error retrieving document: {e}", exc_info=True)
            return jsonify({
                'success': False,
                'error': _GENERIC_ERROR_MESSAGE
            }), 500
    
    @app.route('/api/document/<path:doc_id>/download', methods=['GET'])
    def download_document(doc_id: str):
        """
        Download document file.
        
        Args:
            doc_id: Document ID
            
        Returns:
            File download response
        """
        try:
            file_path = request.args.get('path')
            
            if not file_path:
                return jsonify({'error': 'Document path required'}), 400
            
            full_path = _resolve_autodoc_path(file_path)
            if not full_path:
                return jsonify({'error': 'Document path not allowed'}), 400
            
            if not os.path.exists(full_path):
                return jsonify({'error': 'Document file not found'}), 404

            logger.info(f"Downloading document: {full_path}")

            try:
                file_obj = _open_autodoc_fileobj(full_path)
            except OSError:
                return jsonify({'error': 'Document file not found'}), 404
            return send_file(
                file_obj,
                as_attachment=True,
                download_name=os.path.basename(full_path)
            )

        except Exception as e:
            logger.error(f"Error downloading document: {e}", exc_info=True)
            return jsonify({'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/document/<path:doc_id>/preview-anchors', methods=['GET'])
    def preview_anchors(doc_id: str):
        """Wo die Trefferstellen im PDF stehen: Seite und Hoehe je Satznummer.

        Der browsereigene Viewer springt ueber ``#page=N&view=FitH,<top>``. Ohne
        die Hoehe bleibt nur die Seite, und mehrere Fundstellen auf einer Seite
        -- der Normalfall -- fuehren dann alle auf dieselbe Adresse: ein Klick
        bewirkt sichtbar nichts.
        """
        try:
            file_path = request.args.get('path')
            if not file_path:
                return jsonify({'error': 'Document path required'}), 400
            full_path = _resolve_autodoc_path(file_path)
            if not full_path:
                return jsonify({'anchors': {}}), 200
            numbers: List[int] = []
            for raw in str(request.args.get('s') or '').split(','):
                raw = raw.strip()
                if raw.lstrip('-').isdigit():
                    numbers.append(int(raw))
            if not numbers:
                return jsonify({'anchors': {}}), 200
            passage_map = sentences_by_number_map(
                load_context(
                    _context_store_path_from_config(config), [str(doc_id), file_path]
                ),
                numbers[:8],
            )
            return jsonify({'anchors': passage_anchors(full_path, passage_map)}), 200
        except Exception as exc:  # noqa: BLE001
            # Springen ist Beiwerk. Ein Fehler hier darf die Vorschau nicht
            # kosten -- ohne Anker bleibt es beim Sprung auf die Seite.
            logger.warning("Preview anchors unavailable for %s: %s", doc_id, exc)
            return jsonify({'anchors': {}}), 200

    @app.route('/api/document/<path:doc_id>/preview', methods=['GET'])
    def preview_document(doc_id: str):
        """Inline PDF preview in browser (Option A — no persisted duplicate on disk)."""
        if not pdf_inline_in_browser:
            return jsonify({'error': 'PDF inline preview disabled'}), 404
        try:
            file_path = request.args.get('path')
            if not file_path:
                return jsonify({'error': 'Document path required'}), 400
            full_path = _resolve_autodoc_path(file_path)
            if not full_path:
                return jsonify({'error': 'Document path not allowed'}), 400
            if not os.path.exists(full_path):
                return jsonify({'error': 'Document file not found'}), 404
            if not str(full_path).lower().endswith('.pdf'):
                return jsonify({'error': 'Preview only supported for PDF'}), 415
            # probe=1: der Dialog fragt vorab nur, ob die Datei da und lesbar
            # ist. Bisher war das ein GET mit Range: bytes=0-0, und der lief
            # das ganze Markieren durch, um ein Byte zu liefern -- vor dem
            # iframe, das es gleich noch einmal tat. Ein langes PDF wartete so
            # zweimal, bevor der Viewer das erste Byte sah.
            if request.args.get('probe'):
                try:
                    _open_autodoc_fileobj(full_path).close()
                except OSError:
                    return jsonify({'error': 'Document file not found'}), 404
                return '', 204
            # Die Fundstellen im Dokument selbst markieren. Der browsereigene
            # Viewer hebt nichts hervor, was man ihm sagt -- aber er zeigt
            # Anmerkungen an, die im Dokument stehen. Nur der ausgelieferte
            # Datenstrom traegt sie; /download bleibt das Original.
            terms = context_query_terms(
                request.args.get('q') or '',
                config.get_int('web.search.strict_match_min_term_length', 2),
            )
            # s= sind die Satznummern der Trefferstellen. Ihr Text steht im
            # Sidecar, nicht in der Adresszeile: ein rein semantischer Treffer
            # enthält die gesuchten Wörter gar nicht, und ohne die Stelle selbst
            # wäre an ihm nichts markiert.
            numbers: List[int] = []
            for raw in str(request.args.get('s') or '').split(','):
                raw = raw.strip()
                if raw.lstrip('-').isdigit():
                    numbers.append(int(raw))
            passage_map = sentences_by_number_map(
                load_context(
                    _context_store_path_from_config(config), [str(doc_id), file_path]
                ),
                numbers[:8],
            ) if numbers else {}
            passages = list(passage_map.values())
            # a= ist die SATZNUMMER der angeklickten Stelle, nicht ihre Position
            # in s=: der Sidecar kennt nicht jeden Satz, die Liste hat dann
            # Luecken, und ueber die Position markierte ein Klick auf die dritte
            # Fundstelle die zweite.
            active = ''
            raw_active = str(request.args.get('a') or '').strip()
            if raw_active.lstrip('-').isdigit():
                active = passage_map.get(int(raw_active), '')
            if terms or passages:
                marked = highlight_pdf(
                    full_path, terms, passages=passages, active=active
                )
                if marked:
                    return send_file(
                        io.BytesIO(marked),
                        mimetype='application/pdf',
                        as_attachment=False,
                        download_name=os.path.basename(full_path),
                    )
            try:
                file_obj = _open_autodoc_fileobj(full_path)
            except OSError:
                return jsonify({'error': 'Document file not found'}), 404
            return send_file(
                file_obj,
                mimetype='application/pdf',
                as_attachment=False,
                download_name=os.path.basename(full_path),
            )
        except Exception as e:
            logger.error(f"Error previewing document: {e}", exc_info=True)
            return jsonify({'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/document/<path:doc_id>/thumbnail', methods=['GET'])
    def document_thumbnail(doc_id: str):
        """Seite 1 als PNG fuer die Trefferkarte. Nur PDF -- siehe preview.py."""
        file_path = str(request.args.get('path') or '').strip()
        if not file_path:
            return jsonify({'success': False, 'error': 'Document path required'}), 400

        full_path = _resolve_autodoc_path(file_path)
        if not full_path:
            return jsonify({'success': False, 'error': 'Document path not allowed'}), 400

        if preview_kind(file_path) != 'pdf':
            return jsonify({'success': False, 'error': 'Thumbnail only supported for PDF'}), 415

        if not os.path.exists(full_path):
            return jsonify({'success': False, 'error': 'Document file not found'}), 404

        try:
            png = render_first_page_png(full_path)
        except PreviewUnsupported:
            return jsonify({'success': False, 'error': 'Thumbnail only supported for PDF'}), 415
        except PreviewFailed as exc:
            logger.warning("Thumbnail failed for %s: %s", file_path, exc)
            return jsonify({'success': False, 'error': 'Vorschaubild konnte nicht erzeugt werden'}), 422
        except Exception:
            logger.error("Thumbnail error for %s", file_path, exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

        response = send_file(io.BytesIO(png), mimetype='image/png')
        # Das Bild aendert sich nur, wenn die Datei sich aendert; ohne diesen
        # Header laedt jede Suche jedes Vorschaubild neu.
        try:
            stat = os.stat(full_path)
            response.set_etag(f"{stat.st_mtime_ns}-{stat.st_size}")
        except OSError:
            pass
        response.headers['Cache-Control'] = 'private, max-age=300'
        return response.make_conditional(request)

    @app.route('/api/document/<path:doc_id>/preview-content', methods=['GET'])
    def preview_content(doc_id: str):
        """Sanitisiertes Markdown fuer DOCX, TXT und MSG.

        PDF laeuft bewusst nicht hierueber: der Client bettet /preview ein und
        laesst den Browser rendern. Antwort enthaelt niemals HTML -- der Client
        escaped zuerst und formatiert danach (siehe static/js/markdown.js).
        """
        file_path = str(request.args.get('path') or '').strip()
        if not file_path:
            return jsonify({'success': False, 'error': 'Document path required'}), 400

        full_path = _resolve_autodoc_path(file_path)
        if not full_path:
            return jsonify({'success': False, 'error': 'Document path not allowed'}), 400

        kind = preview_kind(file_path)

        if not os.path.exists(full_path):
            # Die Datei ist weg -- der Text nicht. Der Kontext-Sidecar hält jeden
            # Satz, der beim Indexieren gelesen wurde, und das ist immer noch das
            # Dokument. Ein Treffer, den man nur anschauen und nicht lesen kann,
            # ist für die Anwältin keiner; das passiert bei jedem umbenannten
            # oder neu erzeugten Korpus, dessen alte Einträge noch im Index
            # stehen. Gilt auch für PDF: dort gibt es keine Seiten mehr zu
            # rendern, aber lesen kann man es.
            indexed = indexed_text(
                load_context(_context_store_path_from_config(config), [str(doc_id), file_path])
            )
            if indexed:
                logger.info(
                    "Serving %s from the search index: the file is not on the mount",
                    file_path,
                )
                return jsonify({
                    'success': True,
                    'doc_id': doc_id,
                    'kind': kind or 'txt',
                    'markdown': indexed,
                    'meta': {},
                    'warnings': [],
                    'from_index': True,
                })
            return jsonify({'success': False, 'error': 'Document file not found'}), 404

        if kind is None or kind == 'pdf':
            return jsonify({'success': False, 'error': 'Preview not supported for this format'}), 415

        try:
            extracted = extract_markdown(full_path)
        except PreviewUnsupported:
            return jsonify({'success': False, 'error': 'Preview not supported for this format'}), 415
        except PreviewFailed as exc:
            logger.warning("Preview extraction failed for %s: %s", file_path, exc)
            return jsonify({'success': False, 'error': 'Vorschau konnte nicht erzeugt werden'}), 422
        except Exception:
            logger.error("Preview error for %s", file_path, exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

        return jsonify({
            'success': True,
            'doc_id': doc_id,
            'kind': extracted['kind'],
            'markdown': extracted['markdown'],
            'meta': extracted['meta'],
            'warnings': extracted['warnings'],
        })

    @app.route('/api/document/<path:doc_id>/client-path', methods=['GET'])
    def document_client_path(doc_id: str):
        """
        Return UNC and/or POSIX path for opening on the user's machine (session required).
        The browser uses this to launch the OS default app.
        """
        if not browser_client_open_enabled:
            return jsonify({'success': False, 'error': 'Browser client-path open disabled'}), 503
        if not _open_mapping_configured():
            # No share means there is no path this PC could open -- but the
            # bytes are right here, so refusing outright leaves the person with
            # no way to the document at all. Name the way out; the browser
            # downloads instead. Deployments that want the refusal to stand can
            # set OPEN_ALLOW_DEGRADED_DOWNLOAD_OPEN=false.
            return jsonify({
                'success': False,
                'error': (
                    'Für dieses Dokument ist kein Pfad auf Ihrem PC hinterlegt '
                    '(keine Freigabe konfiguriert).'
                ),
                'fallback': 'download' if _download_open_enabled() else None,
            }), 503
        file_path = str(request.args.get('path') or '').strip()
        if not file_path:
            return jsonify({'success': False, 'error': 'path query parameter required'}), 400
        full_path = _resolve_autodoc_path(file_path)
        if not full_path or not os.path.exists(full_path):
            return jsonify({'success': False, 'error': 'Document path not allowed or missing'}), 404
        targets = _client_open_targets(full_path)
        if not targets:
            return jsonify({'success': False, 'error': 'No client path mapping for this file'}), 503
        body: Dict[str, Any] = {'success': True, 'doc_id': doc_id}
        body.update(targets)
        return jsonify(body)

    @app.route('/api/document/<path:doc_id>/external-open', methods=['GET'])
    def document_external_open(doc_id: str):
        """
        Redirect to OneDrive / SharePoint webUrl for this document (session required).
        Resolves enrichment at click time so links stay fresh and hrefs stay same-origin.
        """
        file_path = str(request.args.get('path') or doc_id).strip()
        url = _resolve_onedrive_url(doc_id, file_path, config)
        if not url:
            logger.info(
                "OneDrive open miss doc_id=%r path=%r enrichment_path=%r",
                doc_id,
                file_path,
                _enrichment_path_from_config(config),
            )
            return jsonify({
                'success': False,
                'error': 'Kein OneDrive-Link für dieses Dokument.',
            }), 404
        return redirect(url, code=302)

    def _rc_m365_preview(doc_id: str, page: Optional[int]) -> Dict[str, Any]:
        """Ask Knovas Connector -- which holds the Microsoft 365 credentials,
        this internet-facing app does not -- for Microsoft's viewer URL.

        Signed as the person looking when per-user identity is on; with the
        shared login there is nobody to sign as, and Knovas Connector accepts
        the call from the stack's own network, as it does the console's.
        """
        if rc_client is not None:
            return rc_client.m365_preview(doc_id, page)
        base = str(config.get('knovas_connector.base_url', 'http://knovas-connector:5001')).rstrip('/')
        body: Dict[str, Any] = {'doc_id': doc_id}
        if page:
            body['page'] = page
        from knovas_connector_client import KnovasConnectorError

        resp = requests.post(f'{base}/m365/preview', json=body, timeout=8)
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            raise KnovasConnectorError(
                str((data or {}).get('error') or f'HTTP {resp.status_code}'), status=resp.status_code,
            )
        return data

    @app.route('/api/document/<path:doc_id>/m365-preview', methods=['GET'])
    def document_m365_preview(doc_id: str):
        """Microsoft 365's own viewer for this document, embeddable in the dialog.

        Guarded like every document route (``require_readable_document`` sees
        ``doc_id``): only what this person's search returned. The URL is
        short-lived and fetched per opening, never cached or shared.
        """
        if not m365_mode:
            return jsonify({'success': False, 'error': 'Not found'}), 404
        try:
            page = int(request.args.get('page') or 0) or None
        except (TypeError, ValueError):
            page = None
        try:
            # Exactly the identifier the gate above granted -- no lookup that
            # could land on another file of the same name. Knovas Connector
            # answers only for identifiers it published itself.
            data = _rc_m365_preview(str(doc_id), page)
        except Exception as exc:  # noqa: BLE001 - every failure means "show the indexed text"
            if getattr(exc, 'status', None) == 404:
                return jsonify({'success': False, 'error': 'Kein Microsoft-365-Dokument.'}), 404
            logger.warning('Microsoft 365 preview for %r failed: %s', doc_id, exc)
            return jsonify({'success': False, 'error': 'Vorschau von Microsoft 365 nicht erreichbar.'}), 502
        body: Dict[str, Any] = {'success': True}
        for src, dst in (('getUrl', 'embed_url'), ('postUrl', 'post_url'), ('postParameters', 'post_params')):
            value = str((data or {}).get(src) or '')
            if value:
                body[dst] = value
        if body.get('embed_url') and not _is_safe_http_url(body['embed_url']):
            body.pop('embed_url')
        if body.get('post_url') and not _is_safe_http_url(body['post_url']):
            body.pop('post_url')
            body.pop('post_params', None)
        if not (body.get('embed_url') or body.get('post_url')):
            return jsonify({'success': False, 'error': 'Keine Vorschau f\u00fcr dieses Dokument.'}), 502
        return jsonify(body)

    @app.route('/api/health', methods=['GET'])
    def health():
        """Health check endpoint."""
        return jsonify({
            'status': 'healthy',
            'timestamp': datetime.now().isoformat(),
            'semantix_api': api_client.health_check()
        })

    @app.route('/api/version', methods=['GET'])
    def api_version():
        """Public build marker — use after deploy to confirm the running image."""
        _load_search_enrichment(config)
        unique = _unique_enrichment_records()
        js_path = os.path.join(os.path.dirname(__file__), 'static', 'js', 'app.js')
        js_flags = {}
        try:
            with open(js_path, encoding='utf-8') as fh:
                js_text = fh.read()
            js_flags = {
                'onedrive_external_open': 'externalOpenHref' in js_text,
                'match_locations': '_buildMatchLocationsHtml' in js_text,
            }
        except OSError:
            js_flags = {'readable': False}
        enrichment: Dict[str, Any] = {
            'loaded': bool(unique),
            'records': len(unique),
        }
        # Only expose the server-side filesystem path to an authenticated session;
        # this endpoint is unauthenticated (public build marker).
        if session.get('company_login_ok') is True:
            enrichment['path'] = _enrichment_path_from_config(config)
        return jsonify({
            'build_id': DOCBRIDGE_BUILD_ID,
            'asset_version': _static_asset_version(),
            'enrichment': enrichment,
            'js': js_flags,
        })

    @app.route('/api/stats', methods=['GET'])
    def stats():
        """Get usage statistics."""
        _load_search_enrichment(config)
        unique = _unique_enrichment_records()
        enrichment: Dict[str, Any] = {
            'loaded': bool(unique),
            'records': len(unique),
            'lookup_keys': len(_search_enrichment_cache),
        }
        # Only expose the server-side filesystem path to an authenticated session.
        if session.get('company_login_ok') is True:
            enrichment['path'] = _enrichment_path_from_config(config)
        return jsonify({
            'status': 'operational',
            'timestamp': datetime.now().isoformat(),
            'enrichment': enrichment,
            'asset_version': _static_asset_version(),
            'build_id': DOCBRIDGE_BUILD_ID,
        })

    # --- Cortex (Ontology Explorer) -----------------------------------
    # Datenvertrag siehe docs/superpowers/specs/2026-08-04-wissensnetz-ontology-mvp-design.md
    # Mock hinter stabilem Vertrag: get_ontology() liest die Fixture; der
    # spaetere echte Knovas-Endpunkt ersetzt nur das Innere des Stores.

    def _ontology_path_exists(rel_path: str) -> bool:
        full = _resolve_autodoc_path(rel_path)
        return bool(full) and os.path.exists(full)

    # Quelle des Cortex: 'fixture' (Standard, lokale JSON) oder 'graph'
    # (Knovas Knowledge Graph API). Der Vertrag ist identisch, deshalb ist
    # der Wechsel ein Schalter und kein Umbau.
    # Laufzeit-Zustand des Cortex: Textaufloeser, Quelle und Filter-Engine
    # werden einmal erzeugt und wiederverwendet (siehe _ontology_source).
    _cortex_text_resolver: Dict[str, Any] = {}

    def _ontology_source_is_graph() -> bool:
        return (os.getenv('ONTOLOGY_SOURCE') or 'fixture').strip().lower() == 'graph'

    def _document_text_resolver():
        """Wortlaut zu einem Pointer - die API liefert keinen Passagentext."""
        if 'resolver' not in _cortex_text_resolver:
            from ontology_text import DocumentTextResolver
            from context_store import indexed_pages

            def _pages_from_index(pointer: str) -> Dict[int, str]:
                return indexed_pages(load_context(
                    _context_store_path_from_config(config),
                    [pointer, _rel_path_for_autodoc(pointer)],
                ))

            _cortex_text_resolver['resolver'] = DocumentTextResolver(
                resolve_path=_resolve_autodoc_path, indexed_pages=_pages_from_index)
        return _cortex_text_resolver['resolver']

    def _ontology_source():
        # Eine Instanz ueber alle Anfragen: sonst waere der Topologie-Cache
        # wirkungslos und jede Route holte den Export erneut - bei einem
        # Limit von rund einer Anfrage pro Sekunde ein echtes Problem.
        if not _ontology_source_is_graph():
            return get_ontology(path_exists=_ontology_path_exists)
        if 'source' not in _cortex_text_resolver:
            from ontology_graph import GraphOntologySource
            _cortex_text_resolver['source'] = GraphOntologySource(
                api_client, text_resolver=_document_text_resolver())
        return _cortex_text_resolver['source']

    def _ontology_filter_engine():
        if not _ontology_source_is_graph():
            return get_filter_engine(resolve_path=_resolve_autodoc_path)
        if 'filters' not in _cortex_text_resolver:
            from ontology_graph_filters import GraphFilterEngine
            _cortex_text_resolver['filters'] = GraphFilterEngine(
                api_client,
                state_path=(os.getenv('ONTOLOGY_FILTER_STATE_PATH') or '').strip() or None,
                text_resolver=_document_text_resolver())
        return _cortex_text_resolver['filters']

    # Ansichten (/views): process and spine views drawn from the ontology's
    # definitions; read-only on the brain. One service per worker, because it
    # holds the per-subject topology caches (plan 2026-10-27, D1).
    from graph_views.service import ViewService
    from web_interface.views_routes import create_views_blueprint

    # Settings an administrator changes on the settings page (KC-0.1): deployment pin, else the
    # page's value, else config.yaml's default, read through a short cache so a change applies
    # without a restart. Page values live in the platform database, so only with identity on.
    import platform_settings as _psettings

    settings_resolver = _psettings.Resolver(
        config, tenant=str(config.get('api.customer_id', '') or '').strip(),
        store=(lambda: _psettings.SettingStore(identity_gate.open_connection(), owned=True))
        if identity_gate is not None else None,
        # Once a sync from GitHub succeeded, the views read its bundle unless a source is configured (KC-0.2).
        defaults={'views.config_source': lambda: _sync_default()})
    app.extensions['platform_settings'] = settings_resolver

    # External agents' signed claims for the Core's MCP gateway (RB-7, CR-R5): app.extensions['agents'] and the
    # job that pushes them every minute in one worker, behind agents.core_gateway (off by default). Nothing is sent
    # at start. Only with accounts on: agents are members of roles.
    if identity_gate is not None:
        from identity.agent_delivery import install_agent_delivery

        install_agent_delivery(app, gate=identity_gate, client=api_client, signer=broker_signer,
                               tenant_id=str(api_client.customer_id), settings=settings_resolver)

        # «KI-Threads» and «Meine KI-Zugänge» (SS-1243, E12): the person's threads at the Agents service, through
        # the secured-gateway with a caller token per request; and the thread grants' renewal job. Nothing is
        # registered unless AGENTS_VIEW_ENABLED is on.
        from agents_view import view_enabled as _agents_view_enabled

        if _agents_view_enabled():       # the tokens need the tenant's id: built only when the view is on
            from identity.agents_caller import AgentsTokens
            from web_interface.agents_view_routes import install_agents_view

            install_agents_view(app, gate=identity_gate, api_client=api_client,
                                tokens=AgentsTokens(broker_signer, tenant=str(api_client.customer_id)),
                                connect=identity_gate.open_connection, page_context=lambda: {
                                    **_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
                                    'csrf_token': _ensure_csrf_token(), 'asset_version': _static_asset_version()})

        # The people and roles as a record stream for the Brain's sync (DEC-0094 WS6): 404 unless
        # PLATFORM_PEOPLE_EXPORT_TOKEN is set; its own bearer token, never the session.
        from web_interface.people_export_routes import install_people_export

        install_people_export(app, identity_gate)

    # Sync from GitHub (KC-0.2): the tenant's Brain from its knowledge base through the installed brain-runner
    # package, read-only token from the settings, written with the tenant's certificate. Per tenant storage under
    # brain_sync.storage_dir; history in the platform database, so only with identity on.
    from brain_sync import PackageRunner as _SyncRunner
    from brain_sync import SyncService as _SyncService
    from brain_sync import SyncStore as _SyncStore
    from pathlib import Path as _SyncPath

    def _tenant_id() -> str:
        return str(config.get('api.customer_id', '') or '').strip()

    def _tenant_ref() -> str:
        """The tenant and its certificate as one hash: a replaced certificate is another reference."""
        import hashlib

        cert = str(config.get('api.cert_path', '') or '').strip()
        try:
            cert_hash = hashlib.sha256(_SyncPath(cert).read_bytes()).hexdigest() if cert else ''
        except OSError:
            cert_hash = ''
        return hashlib.sha256(f'{_tenant_id()}|{cert_hash}'.encode('utf-8')).hexdigest()[:16]

    def _brain_api():
        """The graph API with the tenant's client certificate (the write credential)."""
        from brain_runner.api import BrainApi

        return BrainApi(str(config.get('api.base_url', '') or '').strip(),
                        str(config.get('api.cert_path', '') or '').strip(),
                        str(config.get('api.key_path', '') or '').strip(),
                        str(config.get('api.ca_cert_path', '') or '').strip())

    sync_service = _SyncService(
        settings_resolver, tenant=_tenant_id, tenant_ref=_tenant_ref,
        storage=_SyncPath(str(config.get('brain_sync.storage_dir', '') or '/app/data/brain-sync')),
        store=lambda: _SyncStore(identity_gate.open_connection(), owned=True),
        runner=_SyncRunner(brain_api=_brain_api),
        on_success=lambda tenant: _views_forget(tenant)) if identity_gate is not None else None
    app.extensions['brain_sync'] = sync_service

    def _sync_default():
        return sync_service.default_bundle_source() if sync_service is not None else None

    def _views_forget(tenant: str) -> None:
        view_service.bundles.forget(tenant)
        settings_resolver.invalidate()

    def _kb_token() -> str:
        """The change requests' least-privilege GitHub token (KB_GITHUB_TOKEN, the token file, else
        the settings page); never logged."""
        return settings_resolver.secret('views.change_requests.github_token') or ''

    def _bundle_github(repo: str):
        """GitHub for a github: definitions bundle (views.config_source), with the same token."""
        from graph_views.github_repo import GitHubRepo

        return GitHubRepo(repo, _kb_token())

    view_service = ViewService(lambda: api_client, github=_bundle_github,
                               settings_provider=settings_resolver.view_settings,
                               sync_path=lambda tenant: sync_service.bundle_path() if sync_service is not None else None)
    app.extensions['views'] = view_service
    from identity import view_prefs
    from identity.change_sets import ChangeSetStore
    from identity.node_grants import NodeGrantStore as _ViewsGrantStore
    from identity.saved_views import SavedViewStore

    # Where the tenant's knowledge base keeps decision records and edge lists (V1-G4): the deployment's
    # values, empty when it sets none (the change that needs one is then refused, never guessed).
    from graph_views import repo_layout as _repo_layout

    _repo_layout.configure(_repo_layout.RepoLayout.from_config(config))

    def _change_repo():
        """KnowledgeBase for change requests: GitHub with a least-privilege token
        (contents + pull requests on KnowledgeBase only), else a read-only local
        checkout for previews, else None (the form says it is not configured)."""
        from graph_views.change_requests import LocalRepo
        from graph_views.github_repo import GitHubRepo

        token = _kb_token()
        repo = str(config.get('views.change_requests.github_repo', '') or '').strip()
        if token and repo:
            return GitHubRepo(repo, token)
        local = str(config.get('views.change_requests.local_repo', '') or '').strip()
        return LocalRepo(local) if local and os.path.isdir(local) else None

    def _platform_roles():
        """The Platform's role keys, from the role table (the built-in four when it cannot be read)."""
        from web_interface.settings_routes import BUILTIN_ROLES

        if identity_gate is None:
            return list(BUILTIN_ROLES)
        try:
            return [r[0] for r in identity_gate.connection().execute('SELECT key FROM roles ORDER BY key').fetchall()]
        except Exception as exc:  # noqa: BLE001
            logger.warning('settings: roles not readable (%s)', type(exc).__name__)
            return list(BUILTIN_ROLES)

    def _bundle_profiles():
        """The tenant's profiles, for the role-to-profile picker: [{id, audience}]."""
        from graph_views.profiles import platform_profiles

        found = view_service.bundle()
        return [{'id': pid, 'audience': p.get('audience')} for pid, p in platform_profiles(found).items()]

    def _github_repo(repo: str, token: str):
        from graph_views.github_repo import GitHubRepo

        return GitHubRepo(repo, token)

    from web_interface.settings_routes import create_settings_blueprint

    app.register_blueprint(create_settings_blueprint(
        settings_resolver, gate=identity_gate, roles=_platform_roles, profiles=_bundle_profiles,
        bundle_github=_bundle_github,
        repository=lambda: str(config.get('views.change_requests.github_repo', '') or '').strip(),
        make_repo=_github_repo))

    if sync_service is not None:
        from web_interface.sync_routes import create_sync_blueprint

        app.register_blueprint(create_sync_blueprint(
            sync_service, gate=identity_gate,
            page_context=lambda: {**_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
                                  'csrf_token': _ensure_csrf_token(), 'asset_version': _static_asset_version()}))

    app.register_blueprint(create_views_blueprint(
        identity_gate, view_service,
        graph_mode=_ontology_source_is_graph,
        # Built per request: identity_gate.connection() is request-scoped.
        view_store=(lambda: SavedViewStore(identity_gate.connection())) if identity_gate is not None else None,
        view_prefs=view_prefs if identity_gate is not None else None,
        change_repo=_change_repo,
        change_store=(lambda: ChangeSetStore(identity_gate.connection())) if identity_gate is not None else None,
        node_grants=(lambda: _ViewsGrantStore(identity_gate.connection())) if identity_gate is not None else None,
        change_base=str(config.get('views.change_requests.base_branch', 'master') or 'master'),
        # Documentation pages link explanation documents to their source on GitHub (Step 8).
        doc_repo=str(config.get('views.change_requests.github_repo', '') or '').strip() or None,
        page_context=lambda: {
            **_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
            'csrf_token': _ensure_csrf_token(), 'asset_version': _static_asset_version(),
            'is_admin': bool(identity_gate is not None and identity_gate.current_user() is not None
                             and 'admin' in identity_gate.current_user().roles),
        },
    ))

    # Eigene Ansichten: registered with the switch and accounts on; whether they
    # answer is decided per request (_custom_views_on). They read through the
    # views' per-subject cache with a reader of their own: no views pacer (they
    # refuse with their own budget instead of waiting) and no definitions bundle.
    # A per-node fallback state they load keeps the views' paced reader, so the
    # existing views' later expansions of it stay paced.
    if identity_gate is not None and custom_views_registry is not None:
        from web_interface.custom_views_routes import create_custom_views_blueprint
        from custom_views.page_store import DraftViews, PageStore, record_in_brain
        from identity import audit as _page_audit

        _drafts_holder = {}

        def _page_store():
            if not _pages_on():
                return None
            return PageStore(identity_gate.connection(), audit=_page_audit.record)

        def _draft_views():
            state = app.extensions.get('agents_view')
            if not _pages_on() or not state:
                return None
            if 'drafts' not in _drafts_holder:
                _drafts_holder['drafts'] = DraftViews(state['load_draft'])
            return _drafts_holder['drafts']

        def _page_brain_record(user, page_id):
            state = app.extensions.get('agents_view') or {}
            key = state['person_key'](user) if state else None
            if key is None:
                return {'status': 'failed', 'reason': 'no_person'}
            return record_in_brain(_page_store(), page_id, lambda: state['brain_writes'](key))

        app.register_blueprint(create_custom_views_blueprint(
            gate=identity_gate,
            registry=custom_views_registry,
            settings=custom_views_settings,
            client=lambda: api_client,
            cache=view_service.cache,
            workers=view_service.settings.workers,
            views_reader=view_service.paced_reader,
            enabled=_custom_views_on,
            page_context=lambda: {
                **_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
                'csrf_token': _ensure_csrf_token(), 'asset_version': _static_asset_version(),
            },
            csrf_valid=_csrf_token_is_valid,
            # «Seiten» (SS-1612 E16): pages from the database, proposals under review from the Agents
            # service; both only while _pages_on (decided per request, the thread view registers first).
            pages=_page_store if custom_views_settings.pages_enabled else None,
            drafts=_draft_views if custom_views_settings.pages_enabled else None,
            brain_record=_page_brain_record,
        ))

    # Brain views (PMVP-30a): the dossier of one thing, read as the person signed in; off unless brain_views.enabled.
    from web_interface.brain_views_routes import create_brain_views_blueprint
    app.register_blueprint(create_brain_views_blueprint(
        identity_gate, client=lambda: api_client, settings=lambda: settings_resolver, grant=_grant_for_current_user,
        split=experiments_search.split, enhance=_enhance_listing_rows, pdf_inline=pdf_inline_in_browser,
        download_allowed=_download_open_enabled,
        page_context=lambda: {**_sidebar_context(), 'app_title': web_app_title, 'brand': web_brand,
                              'asset_version': _static_asset_version()}))

    @app.route('/api/ontology/summary', methods=['GET'])
    def ontology_summary():
        try:
            store = _ontology_source()
            payload = store.summary()
            return jsonify({'success': True,
                            'types': payload['types'],
                            'relations': payload['relations']})
        except Exception:
            # The traceback names no URL, query or id of a failed Knovas call: the client raises its errors with the
            # route's template only (RB-FIX-2); the routes below log no path id of their own either.
            logger.error("Ontology summary error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/entities', methods=['GET'])
    def ontology_entities():
        try:
            type_id = str(request.args.get('type') or '').strip()
            store = _ontology_source()
            return jsonify({'success': True, **store.entities_for_type(type_id)})
        except Exception:
            logger.error("Ontology entities error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/entities/<entity_id>', methods=['GET'])
    def ontology_entity_detail(entity_id: str):
        try:
            store = _ontology_source()
            detail = store.entity_detail(entity_id)
            if detail is None:
                return jsonify({'success': False, 'error': 'Entität nicht gefunden'}), 404
            engine = _ontology_filter_engine()
            detail['filters'] = engine.filters_for_entity(store, entity_id)
            if _ontology_source_is_graph():
                # "Dokumente mit <Feld> = <Name>": only where Knovas offers
                # the listing; otherwise the answer is what it always was.
                links = doc_fields_routes.doc_field_links(
                    api_client, doc_fields_routes.user_key_for(identity_gate),
                    (detail.get('entity') or {}).get('type'))
                if links is not None:
                    detail['doc_field_links'] = links
            return jsonify({'success': True, **detail})
        except Exception:
            logger.error("Ontology entity detail error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    # Kuratieren: Der Wissensgraph wird vom Anwender gepflegt, Knovas leitet
    # ihn nicht ab. Beide Quellen koennen schreiben - die Fixture in ihre
    # Datei, die Graph-Quelle ueber POST /secured/graph/nodes bzw. /edges.

    def _ontology_write_refused_message(what: str) -> str:
        """Why a curation write did not stick, in terms of the source in use."""
        if _ontology_source_is_graph():
            return (
                f'Die Knovas-API hat den {what} nicht angelegt. Cortex schreibt in '
                'den Wissensgraphen des Mandanten (ONTOLOGY_SOURCE=graph); das Log '
                'von docbridge-web nennt die Antwort der API.'
            )
        return (
            f'Der {what} konnte nicht gespeichert werden. Die Fixture unter '
            'ONTOLOGY_FIXTURE_PATH ist nicht beschreibbar - siehe Log von docbridge-web.'
        )

    @app.route('/api/ontology/types', methods=['POST'])
    def ontology_type_create():
        try:
            payload = request.get_json(silent=True) or {}
            label = str(payload.get('label') or '').strip()
            if not label:
                return jsonify({'success': False, 'error': 'Name fehlt'}), 400
            created = _ontology_source().create_type(label)
            if created is None:
                # The label was fine, so this is the source refusing the write.
                # In graph mode a 404 from /secured/graph is read as "unknown
                # id" and becomes None here; answering "Name fehlt" blamed the
                # operator's input for an API that declined, and the type then
                # vanished on the next reload with no explanation anywhere.
                return jsonify({
                    'success': False,
                    'error': _ontology_write_refused_message('Typ'),
                }), 502
            return jsonify({'success': True, 'type': created}), 201
        except Exception:
            logger.error("Ontology type create error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/entities', methods=['POST'])
    def ontology_entity_create():
        try:
            payload = request.get_json(silent=True) or {}
            label = str(payload.get('label') or '').strip()
            type_id = str(payload.get('type') or '').strip()
            if not label or not type_id:
                return jsonify({'success': False,
                                'error': 'Name oder Typ fehlt'}), 400
            store = _ontology_source()
            created = store.create_entity(label, type_id)
            if created is None:
                # Same distinction as the type route: the input was complete, so
                # this is the source declining, not the operator's mistake.
                return jsonify({
                    'success': False,
                    'error': _ontology_write_refused_message('Eintrag'),
                }), 502
            return jsonify({'success': True, 'entity': created}), 201
        except Exception:
            logger.error("Ontology entity create error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/relations', methods=['POST'])
    def ontology_relation_create():
        try:
            payload = request.get_json(silent=True) or {}
            src = str(payload.get('src') or '').strip()
            dst = str(payload.get('dst') or '').strip()
            predicate = str(payload.get('predicate') or '').strip()
            store = _ontology_source()
            created = store.create_relation(src, predicate, dst)
            if created is None:
                return jsonify({'success': False,
                                'error': 'Verbindung nicht anlegbar'}), 400
            return jsonify({'success': True, 'relation': created}), 201
        except Exception:
            logger.error("Ontology relation create error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/type-relations', methods=['POST'])
    def ontology_type_relation_create():
        """Vorgabe auf Typebene. Die API kennt keine Kante zwischen Typen,
        deshalb wird daraus ein Schema-Attribut (siehe Design 2026-08-08)."""
        try:
            payload = request.get_json(silent=True) or {}
            created = _ontology_source().create_type_relation(
                str(payload.get('src') or '').strip(),
                str(payload.get('predicate') or '').strip(),
                str(payload.get('dst') or '').strip())
            if created is None:
                return jsonify({'success': False,
                                'error': 'Vorgabe nicht anlegbar'}), 400
            return jsonify({'success': True, 'relation': created}), 201
        except Exception:
            logger.error("Ontology type relation create error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/type-relations', methods=['DELETE'])
    def ontology_type_relation_delete():
        try:
            payload = request.get_json(silent=True) or {}
            entfernt = _ontology_source().delete_type_relation(
                str(payload.get('src') or '').strip(),
                str(payload.get('predicate') or '').strip(),
                str(payload.get('dst') or '').strip())
            if not entfernt:
                return jsonify({'success': False, 'error': 'Vorgabe nicht gefunden'}), 404
            return jsonify({'success': True})
        except Exception:
            logger.error("Ontology type relation delete error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/relations', methods=['DELETE'])
    def ontology_relation_delete():
        try:
            payload = request.get_json(silent=True) or {}
            entfernt = _ontology_source().delete_relation(
                str(payload.get('src') or '').strip(),
                str(payload.get('predicate') or '').strip(),
                str(payload.get('dst') or '').strip())
            if not entfernt:
                return jsonify({'success': False,
                                'error': 'Verbindung nicht gefunden'}), 404
            return jsonify({'success': True})
        except Exception:
            logger.error("Ontology relation delete error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/types/<type_id>', methods=['PATCH'])
    def ontology_type_update(type_id: str):
        try:
            payload = request.get_json(silent=True) or {}
            label = str(payload.get('label') or '').strip()
            if not label:
                return jsonify({'success': False, 'error': 'Name fehlt'}), 400
            updated = _ontology_source().update_type(type_id, label)
            if updated is None:
                return jsonify({'success': False, 'error': 'Typ nicht gespeichert'}), 404
            return jsonify({'success': True, 'type': updated})
        except Exception:
            logger.error("Ontology type update error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/types/<type_id>', methods=['DELETE'])
    def ontology_type_delete(type_id: str):
        try:
            if not _ontology_source().delete_type(type_id):
                return jsonify({'success': False, 'error': 'Typ nicht gefunden'}), 404
            return jsonify({'success': True})
        except Exception:
            logger.error("Ontology type delete error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/entities/<entity_id>', methods=['PATCH'])
    def ontology_entity_update(entity_id: str):
        try:
            payload = request.get_json(silent=True) or {}
            if 'label' not in payload and 'description' not in payload:
                return jsonify({'success': False, 'error': 'Nichts zu speichern'}), 400
            label = payload.get('label') if 'label' in payload else None
            description = payload.get('description') if 'description' in payload else None
            updated = _ontology_source().update_entity(
                entity_id, label=label, description=description)
            if updated is None:
                return jsonify({'success': False, 'error': 'Entität nicht gespeichert'}), 404
            return jsonify({'success': True, 'entity': updated})
        except Exception:
            logger.error("Ontology entity update error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/entities/<entity_id>', methods=['DELETE'])
    def ontology_entity_delete(entity_id: str):
        try:
            if not _ontology_source().delete_entity(entity_id):
                return jsonify({'success': False, 'error': 'Entität nicht gefunden'}), 404
            return jsonify({'success': True})
        except Exception:
            logger.error("Ontology entity delete error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    # Filter (Req 2.2): echtes Passagen-Matching + permanente Rejection-
    # Memory, Logik in ontology_filters.py. POSTs laufen durch das
    # bestehende CSRF-Header-Gate; Routen stehen in KEINEM Exempt-Set.

    @app.route('/api/ontology/filters', methods=['POST'])
    def ontology_filter_create():
        try:
            payload = request.get_json(silent=True) or {}
            entity_id = str(payload.get('entity_id') or '').strip()
            label = str(payload.get('label') or '').strip()
            store = _ontology_source()
            if store.entity_detail(entity_id) is None:
                return jsonify({'success': False, 'error': 'Entität nicht gefunden'}), 404
            engine = _ontology_filter_engine()
            created = engine.create_filter(entity_id, label)
            if created is None:
                return jsonify({'success': False,
                                'error': 'Filterbeschreibung fehlt'}), 400
            detail = engine.filter_detail(store, created['id'])
            return jsonify({'success': True, **detail}), 201
        except Exception:
            logger.error("Ontology filter create error", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/filters/<filter_id>', methods=['GET'])
    def ontology_filter_detail(filter_id: str):
        try:
            store = _ontology_source()
            engine = _ontology_filter_engine()
            detail = engine.filter_detail(store, filter_id)
            if detail is None:
                return jsonify({'success': False, 'error': 'Filter nicht gefunden'}), 404
            return jsonify({'success': True, **detail})
        except Exception:
            logger.error("Ontology filter detail error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    @app.route('/api/ontology/filters/<filter_id>/decision', methods=['POST'])
    def ontology_filter_decision(filter_id: str):
        try:
            payload = request.get_json(silent=True) or {}
            proposal_id = str(payload.get('proposal_id') or '').strip()
            action = str(payload.get('action') or '').strip()
            store = _ontology_source()
            engine = _ontology_filter_engine()
            proposal, error = engine.decide(store, filter_id, proposal_id, action)
            if error == 'bad_action':
                return jsonify({'success': False, 'error': 'Ungültige Aktion'}), 400
            if error == 'not_found':
                return jsonify({'success': False, 'error': 'Vorschlag nicht gefunden'}), 404
            return jsonify({'success': True, 'proposal': proposal})
        except Exception:
            logger.error("Ontology filter decision error (route id not logged)", exc_info=True)
            return jsonify({'success': False, 'error': _GENERIC_ERROR_MESSAGE}), 500

    return app


def _effective_cosine_distance(result: Dict[str, Any]) -> Optional[float]:
    """
    Knovas-style distance: 0 = best, higher = worse.
    Prefer API cosine_distance; else derive from cosine_similarity (1 - sim).
    """
    cd = result.get("cosine_distance")
    if cd is not None and str(cd).strip() != "":
        try:
            return float(cd)
        except (TypeError, ValueError):
            pass
    cs = result.get("cosine_similarity")
    if cs is not None and str(cs).strip() != "":
        try:
            return max(0.0, min(1.0, 1.0 - float(cs)))
        except (TypeError, ValueError):
            pass
    return None


# Filters the Platform applies to what came back, rather than asking the API
# for. /secured/query reads Input, query_prompt, scope and limit and nothing
# else, so anything here would only be noise in the request body.
_LOCAL_ONLY_FILTERS = frozenset({'exact_match'})

# /secured/query answers 422 above 50 (query_pipeline.py); "Mehr laden"
# doubled past it and every second page failed.
_SEARCH_LIMIT_MAX = 50


def _search_result_haystack(result: Dict[str, Any]) -> str:
    """Lowercased text used for strict / exact-style matching.

    Includes the text from the context sidecar -- the matched sentences and the
    first page -- and not only the title and the path. Without it "exact match"
    asked whether both words appear in a *filename*, which for a corpus of
    Aktenzeichen is almost never, so the option looked broken rather than
    strict. The sidecar is already loaded for the snippet at this point, so this
    costs nothing.
    """
    parts = [
        result.get('title'),
        result.get('snippet'),
        result.get('content'),
        result.get('ingested_summary'),
        result.get('description'),
        result.get('path'),
        result.get('doc_id'),
        result.get('page_number'),
        result.get('sentence_number'),
        result.get('first_page_preview'),
    ]
    snippet = result.get('context_snippet')
    if isinstance(snippet, dict):
        parts.extend([snippet.get('before'), snippet.get('match'), snippet.get('after')])
    for location in (result.get('match_locations') or []):
        if isinstance(location, dict):
            parts.extend([location.get('before'), location.get('match'), location.get('after')])
    return ' '.join(str(p) for p in parts if p is not None and str(p).strip()).lower()


def _keep_server_order_enabled() -> bool:
    """``PLATFORM_KEEP_SERVER_ORDER`` (default true): keep the ranking the
    server returned.

    The server reranks with ColBERT and boosts name-prefilter hits; what it
    returns is its final order. ``score`` on a row is the stage-1 cosine of
    the best chunk, and re-sorting by it throws the rerank away (diagnosis
    P1). ``false`` restores the old re-sort by score.
    """
    raw = (os.environ.get("PLATFORM_KEEP_SERVER_ORDER") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    return True


def _server_rank(r: Dict[str, Any]) -> float:
    """The row's position in the server's response, or +inf for a row the
    server did not return (a filename supplement, a demo row)."""
    try:
        rank = int(r.get("server_rank"))
    except (TypeError, ValueError):
        return float("inf")
    return float(rank) if rank >= 1 else float("inf")


def _result_sort_key(r: Dict[str, Any]) -> Tuple[Any, ...]:
    """Server order first when it is kept; score and doc_id break ties and
    order rows without a rank."""
    score = -float(r.get('score') or 0)
    doc_id = str(r.get('doc_id') or '')
    if _keep_server_order_enabled():
        return (_server_rank(r), score, doc_id)
    return (score, doc_id)


def _apply_search_refinement(
    enhanced: Dict[str, Any],
    query: str,
    filters: Dict[str, Any],
    config,
    *,
    thresholds: bool = True,
) -> Dict[str, Any]:
    """
    Tighten results after Knovas returns (semantic search is loose by default).

    - exact_match (UI checkbox): every significant token must appear as a substring
      in title/snippet/content/description/path (after enrichment).
    - min_similarity_score: minimum internal *similarity* (higher = better; same scale as
      cosine_similarity, or 1 - cosine_distance). NOT the same as max distance.
    - max_cosine_distance: drop hits whose cosine *distance* exceeds this (0 = best).
      If the API sends no scores, see enforce_similarity_threshold_when_set.

    ``thresholds=False`` skips the two score thresholds: a search filtered by
    document fields is relevance-gated at Knovas, and dropping its rows here
    would turn "these documents match" into an empty list that reads as "no
    document matches the filter" (spec H3). The person's own exact-match
    option and the ordering still apply.
    """
    out: List[Dict[str, Any]] = list(enhanced.get('results', []))

    min_score = config.get_float('web.search.min_similarity_score', 0.0) if thresholds else 0.0
    if min_score > 0.0 and out:
        scores = [float(r.get('score') or 0) for r in out]
        max_s = max(scores) if scores else 0.0
        if max_s > 1e-9:
            out = [r for r in out if float(r.get('score') or 0) >= min_score]
        else:
            enforce = config.get_bool(
                'web.search.enforce_similarity_threshold_when_set', True
            )
            if enforce:
                logger.warning(
                    "min_similarity_score=%s is set but search results have no similarity "
                    "values (Knovas may use a different JSON field). Returning no results. "
                    "Set web.search.enforce_similarity_threshold_when_set: false to show "
                    "unfiltered API results until the API exposes scores.",
                    min_score,
                )
                out = []
            else:
                logger.warning(
                    "min_similarity_score=%s ignored: all result scores are zero/missing.",
                    min_score,
                )

    max_dist = config.get_float("web.search.max_cosine_distance", -1.0) if thresholds else -1.0
    if max_dist >= 0.0 and out:
        kept: List[Dict[str, Any]] = []
        for r in out:
            d = _effective_cosine_distance(r)
            if d is None:
                kept.append(r)
            elif d <= max_dist + 1e-9:
                kept.append(r)
        out = kept

    if filters.get('exact_match'):
        min_term = config.get_int('web.search.strict_match_min_term_length', 2)
        qlow = (query or '').strip().lower()
        terms = [t for t in re.split(r'\s+', qlow) if len(t) >= min_term]

        def matches(r: Dict[str, Any]) -> bool:
            hay = _search_result_haystack(r)
            if terms:
                return all(t in hay for t in terms)
            return qlow in hay if qlow else True

        out = [r for r in out if matches(r)]

    # The server's ranking first (PLATFORM_KEEP_SERVER_ORDER); otherwise the
    # highest similarity first. Tie-break by doc_id for stable ordering.
    out.sort(key=_result_sort_key)

    refined = enhanced.copy()
    refined['results'] = out
    refined['total'] = len(out)
    return refined


#: /api/search asks Knovas for this many hits more than the page shows (at
#: most as many again as the page itself). Experiment hits are taken out of
#: every answer and come back only for people allowed to see them; without
#: the margin every experiment Knovas ranked into the page would leave the
#: page one document short, and "Mehr laden" (offered for a full page only)
#: would disappear with it.
SEARCH_FETCH_MARGIN = 20
#: The most /api/search asks Knovas for to make room: /secured/query answers
#: 422 above 50 (_SEARCH_LIMIT_MAX; knovas_client clamps to the same), so a
#: larger question would only be cut down there and make has_more read
#: "no more" when Knovas could not say. A page larger than this is asked
#: for as it is.
SEARCH_FETCH_CEILING = _SEARCH_LIMIT_MAX


def _search_page_limit(raw: Any, default: Any) -> int:
    """The page size a search asked for: a whole number of at least 1, the
    configured default when it is missing or not a number."""
    try:
        fallback = max(1, int(default))
    except (TypeError, ValueError, OverflowError):
        fallback = 20
    if raw is None or isinstance(raw, bool):
        return fallback
    try:
        return max(1, int(raw))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _search_fetch_size(page_limit: int) -> int:
    """How many hits to ask Knovas for, for a page of ``page_limit``."""
    margin = min(page_limit, SEARCH_FETCH_MARGIN)
    return max(page_limit, min(SEARCH_FETCH_CEILING, page_limit + margin))


def _search_hit_count(answer: Any) -> int:
    if not isinstance(answer, dict):
        return 0
    rows = answer.get('results')
    return len(rows) if isinstance(rows, list) else 0


def _search_pointer_name(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    name = value.strip().lstrip('/')
    return name or None


def _search_row_pointer_names(row: Any) -> set:
    if not isinstance(row, dict):
        return set()
    names = (_search_pointer_name(row.get(f)) for f in ('doc_id', 'path', 'pointer', 'identifier'))
    return {name for name in names if name}


def _search_semantix_entry_names(entry: Any) -> set:
    if isinstance(entry, dict):
        names = (_search_pointer_name(entry.get(f)) for f in ('pointer', 'identifier', 'doc_id'))
        return {name for name in names if name}
    name = _search_pointer_name(entry)
    return {name} if name else set()


def _cut_search_page(answer: Any, page_limit: int) -> Tuple[Any, bool]:
    """``answer`` with at most ``page_limit`` result rows, and whether any
    were cut. The semantix block loses the pointers of the rows cut, and its
    result_count as many, the way SearchIntegration.split treats the
    experiment hits it takes out. The input is not changed."""
    if not isinstance(answer, dict):
        return answer, False
    rows = answer.get('results')
    if not isinstance(rows, list) or len(rows) <= page_limit:
        return answer, False
    kept, cut = rows[:page_limit], rows[page_limit:]
    out = dict(answer)
    out['results'] = kept
    if 'total' in answer:
        out['total'] = len(kept)
    semantix = answer.get('semantix')
    if isinstance(semantix, dict):
        meta = dict(semantix)
        removed = len(cut)
        pointers = semantix.get('pointers')
        if isinstance(pointers, list):
            kept_names: set = set()
            for row in kept:
                kept_names |= _search_row_pointer_names(row)
            cut_names: set = set()
            for row in cut:
                cut_names |= _search_row_pointer_names(row)
            cut_names -= kept_names
            remaining = [p for p in pointers if not (_search_semantix_entry_names(p) & cut_names)]
            removed = len(pointers) - len(remaining)
            meta['pointers'] = remaining
        count = semantix.get('result_count')
        if isinstance(count, int) and not isinstance(count, bool):
            meta['result_count'] = max(0, count - removed)
        out['semantix'] = meta
    return out, True


def _fetch_search_page(
    ask: Callable[[int], Any],
    split: Callable[[Any], Tuple[Any, List[Dict[str, Any]]]],
    page_limit: int,
    *,
    over_fetch: bool = True,
) -> Tuple[Any, List[Dict[str, Any]], bool]:
    """One page of document hits for /api/search, experiment hits taken out.

    ``ask(n)`` is the search answer for ``n`` hits; ``split`` is
    SearchIntegration.split. Asking for exactly the page would leave it short
    by every experiment hit ``split`` takes out, for everyone who does not
    see experiments. So Knovas is asked for a margin more, and once more for
    twice as many when that was not enough and Knovas had that many; the
    document hits are then cut back to the page. A failed second question
    keeps the first answer.

    Returns ``(answer, experiment_hits, has_more)``: the answer holds at most
    ``page_limit`` document hits, the experiment hits are all that came back,
    and ``has_more`` says whether Knovas may hold more than the page shows
    (it filled the question, or documents were cut).
    """
    fetch = _search_fetch_size(page_limit) if over_fetch else page_limit
    answer, hits = split(ask(fetch))
    returned = _search_hit_count(answer) + len(hits)
    if (over_fetch and hits and _search_hit_count(answer) < page_limit
            and returned >= fetch and fetch < SEARCH_FETCH_CEILING):
        wider = min(SEARCH_FETCH_CEILING, fetch * 2)
        try:
            wider_answer, wider_hits = split(ask(wider))
        except Exception as exc:  # noqa: BLE001 - the first answer still stands
            logger.warning("Second search question (%d hits) failed, keeping the first: %s",
                           wider, exc)
        else:
            answer, hits, fetch = wider_answer, wider_hits, wider
            returned = _search_hit_count(answer) + len(hits)
    answer, cut = _cut_search_page(answer, page_limit)
    return answer, hits, bool(cut or returned >= fetch)


def _merge_experiment_rows(
    results: List[Dict[str, Any]],
    rows: List[Dict[str, Any]],
    limit: Any,
) -> List[Dict[str, Any]]:
    """Document hits and experiment rows in one list: best score first, cut to
    the requested page size so experiments take places rather than add them.

    The sort is stable, so documents with equal scores keep the order the
    refinement gave them.
    """

    def score(row: Dict[str, Any]) -> float:
        try:
            return float(row.get('score') or 0)
        except (TypeError, ValueError):
            return 0.0

    merged = sorted(list(results) + list(rows), key=lambda r: -score(r))
    try:
        cap = max(1, int(limit))
    except (TypeError, ValueError):
        return merged
    return merged[:cap]


def _enrichment_title_matches_query(
    title: str,
    query: str,
    exact_match: bool,
    min_term: int,
) -> bool:
    """Whether filename/title should count as a hit for this query (case-insensitive)."""
    t = (title or "").lower()
    qlow = (query or "").strip().lower()
    if not t or not qlow:
        return False
    if exact_match:
        terms = [x for x in re.split(r"\s+", qlow) if len(x) >= min_term]
        if terms:
            return all(term in t for term in terms)
        return qlow in t
    if qlow in t:
        return True
    for tok in re.split(r"\W+", qlow):
        if len(tok) >= 3 and tok in t:
            return True
    return False


def _supplement_results_from_enrichment_filenames(
    query: str,
    results: List[Dict[str, Any]],
    filters: Dict[str, Any],
    config,
    *,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """
    Add OneDrive (JSONL) rows whose *title* matches the query even when Knovas
    vector search does not return them (e.g. match in filename only).
    """
    if not config.get_bool("web.search.supplement_filename_matches", False):
        return results
    min_sq = config.get_int("web.search.supplement_min_query_length", 3)
    qstrip = (query or "").strip()
    if len(qstrip) < min_sq:
        return results

    enrichment = _load_search_enrichment(config)
    unique_records = _unique_enrichment_records()
    if not enrichment or not unique_records:
        return results

    existing = {str(r.get("doc_id")) for r in results if r.get("doc_id") is not None}
    min_term = config.get_int("web.search.strict_match_min_term_length", 2)
    exact = bool(filters.get("exact_match"))
    max_scan = config.get_int("web.search.supplement_max_enrichment_scan", 5000)
    max_extra = max(0, limit)

    extra: List[Dict[str, Any]] = []
    scanned = 0
    for meta in unique_records:
        did = meta.get("doc_id")
        if did is None:
            continue
        did = str(did)
        scanned += 1
        if scanned > max_scan:
            break
        if did in existing:
            continue
        title = meta.get("title") or ""
        if not _enrichment_title_matches_query(title, query, exact, min_term):
            continue
        row: Dict[str, Any] = {
            "doc_id": did,
            "path": did,
            "score": 0.01,
            "title": title,
            "source": "semantix",
            "match_supplement": "filename",
        }
        if meta.get("doc_type"):
            row["type"] = meta["doc_type"]
            row["doc_type"] = meta["doc_type"]
        if meta.get("description"):
            row["description"] = meta["description"]
        if meta.get("akten_id"):
            row["akten_id"] = meta["akten_id"]
        wu = meta.get("web_url") or meta.get("webUrl")
        if wu and _is_safe_http_url(wu):
            _apply_external_open_mode(row, str(wu).strip())
        else:
            row.setdefault("file_exists", False)
            row.setdefault("can_open", False)
        extra.append(row)
        if len(extra) >= max_extra:
            break

    if not extra:
        return results

    merged = list(results) + extra
    merged.sort(
        key=lambda r: (0 if r.get("match_supplement") == "filename" else 1, *_result_sort_key(r)),
    )
    return merged


def _is_safe_http_url(url: Optional[str]) -> bool:
    if not url or not isinstance(url, str):
        return False
    u = url.strip().lower()
    return u.startswith("https://") or u.startswith("http://")


def _normalize_doc_key(raw: Optional[str]) -> str:
    return str(raw or "").strip().replace("\\", "/")


def _canonical_lookup_key(raw: Optional[str]) -> str:
    return _normalize_doc_key(raw).strip("/").lower()


def _infer_identifier_prefixes_from_enrichment(unique: List[dict]) -> List[str]:
    """Detect shared first path segment (e.g. corpus) from OneDrive JSONL doc_ids."""
    if not unique:
        return []
    counts: Dict[str, int] = {}
    sample = unique[: min(1000, len(unique))]
    for rec in sample:
        did = _normalize_doc_key(rec.get("doc_id")).strip("/")
        if "/" not in did:
            continue
        first = did.split("/", 1)[0].lower()
        if first:
            counts[first] = counts.get(first, 0) + 1
    if not counts:
        return []
    top_seg, top_n = max(counts.items(), key=lambda kv: kv[1])
    if top_n >= max(5, int(len(sample) * 0.6)):
        return [top_seg]
    return []


def _enrichment_lookup_keys(result: Dict[str, Any]) -> List[str]:
    """Candidate doc_id keys for OneDrive enrichment JSONL (pointer prefix variants)."""
    seen: set[str] = set()
    keys: List[str] = []

    def add(key: str) -> None:
        normalized = _canonical_lookup_key(key)
        if not normalized or normalized in seen:
            return
        seen.add(normalized)
        keys.append(normalized)

    for raw in (result.get("doc_id"), result.get("path"), result.get("pointer")):
        if not raw:
            continue
        s = _normalize_doc_key(raw)
        add(s)
        rel = _rel_path_for_autodoc(s)
        add(rel)
        for prefix in _effective_identifier_prefixes():
            if rel:
                add(f"{prefix}/{rel}")
    return keys


def _web_url_from_enrichment(meta: dict) -> Optional[str]:
    for key in ("web_url", "webUrl", "onedrive_url", "sharepoint_url", "external_url"):
        val = meta.get(key)
        if val and _is_safe_http_url(str(val)):
            return str(val).strip()
    return None


def _m365_documents(config=None) -> bool:
    """documents.source == m365: every document is identified exactly."""
    if config is None:
        return False
    try:
        return str(config.get('documents.source', 'files') or 'files').strip().lower() == 'm365'
    except Exception:  # noqa: BLE001 - a config stub without the key is "files"
        return False


def _lookup_enrichment_meta(
    enrichment: Dict[str, dict], result: Dict[str, Any], *, exact_only: bool = False,
) -> Optional[dict]:
    """Enrichment row for a result.

    ``exact_only`` drops the file-name and path-suffix fallbacks. They exist to
    bridge a mirror whose identifiers were spelt differently from the index;
    with Microsoft 365 as the source Knovas Connector publishes the index's own
    identifiers, and a fallback can only ever find a DIFFERENT document -- one
    with the same file name elsewhere, possibly behind a wall this person may
    not pass, opened with an app-only viewer that ignores SharePoint's rights.
    """
    for key in _enrichment_lookup_keys(result):
        meta = enrichment.get(key)
        if meta:
            return meta
    if exact_only:
        return None
    for field in ("path", "doc_id", "pointer"):
        raw = result.get(field)
        if not raw:
            continue
        base = _canonical_lookup_key(str(raw)).rsplit("/", 1)[-1]
        if not base:
            continue
        candidates = _search_enrichment_by_basename.get(base, [])
        if len(candidates) == 1:
            return candidates[0]
    for field in ("path", "doc_id", "pointer"):
        raw = result.get(field)
        if not raw:
            continue
        candidate = _canonical_lookup_key(str(raw))
        suffix_hits = [
            meta
            for key, meta in enrichment.items()
            if key == candidate or key.endswith("/" + candidate)
        ]
        if len(suffix_hits) == 1:
            return suffix_hits[0]
    return None


def _enrichment_index_keys(doc_id: str) -> List[str]:
    """All lookup keys to register for one enrichment JSONL row."""
    return _enrichment_lookup_keys({
        "doc_id": doc_id,
        "path": doc_id,
        "pointer": doc_id,
    })


def _resolve_onedrive_url(doc_id: str, path: str, config=None) -> Optional[str]:
    enrichment = _load_search_enrichment(config)
    if not enrichment:
        return None
    meta = _lookup_enrichment_meta(enrichment, {
        "doc_id": doc_id,
        "path": path,
        "pointer": path or doc_id,
    }, exact_only=_m365_documents(config))
    return _web_url_from_enrichment(meta) if meta else None


def _unique_enrichment_records() -> List[dict]:
    """One dict per JSONL line (not per alias key)."""
    return list(_search_enrichment_unique)


def _apply_external_open_mode(result: Dict[str, Any], url: str) -> None:
    """OneDrive / SharePoint link — preferred over local UNC open."""
    result["external_url"] = url.strip()
    result["file_exists"] = True
    result["can_open"] = True
    result["open_mode"] = "external"
    result.pop("open_via_browser", None)
    result.pop("client_open_unc", None)
    result.pop("client_open_path", None)


def _enrichment_path_from_config(config=None) -> str:
    path = os.getenv("SEARCH_ENRICHMENT_PATH", "").strip()
    if not path and config is not None:
        path = str(config.get("web.search.enrichment_path", "") or "").strip()
    if path and not os.path.isfile(path) and os.path.isfile(_DEFAULT_ENRICHMENT_PATH):
        logger.warning(
            "Search enrichment not found at %s; using %s",
            path,
            _DEFAULT_ENRICHMENT_PATH,
        )
        return _DEFAULT_ENRICHMENT_PATH
    if not path and os.path.isfile(_DEFAULT_ENRICHMENT_PATH):
        path = _DEFAULT_ENRICHMENT_PATH
    return path


def _context_store_path_from_config(config=None) -> str:
    path = os.getenv("SEARCH_CONTEXT_STORE_PATH", "").strip()
    if not path and config is not None:
        path = str(config.get("web.search.context_store_path", "") or "").strip()
    if path and not os.path.isdir(path) and os.path.isdir(_DEFAULT_CONTEXT_STORE_PATH):
        logger.warning(
            "Context store not found at %s; using %s",
            path,
            _DEFAULT_CONTEXT_STORE_PATH,
        )
        return _DEFAULT_CONTEXT_STORE_PATH
    if not path and os.path.isdir(_DEFAULT_CONTEXT_STORE_PATH):
        path = _DEFAULT_CONTEXT_STORE_PATH
    return path


def _load_search_enrichment(config=None) -> Dict[str, dict]:
    """
    Load JSONL written by docbridge-sync (OneDrive webUrl, title, etc.).
    Last line per doc_id wins. Cached by file mtime.
    Indexed by doc_id and pointer-prefix aliases for reliable lookup.
    """
    global _search_enrichment_cache, _search_enrichment_mtime, _search_enrichment_unique
    global _search_enrichment_by_basename, _search_enrichment_inferred_prefixes
    path = _enrichment_path_from_config(config)
    if not path:
        _search_enrichment_unique = []
        _search_enrichment_by_basename = {}
        _search_enrichment_inferred_prefixes = []
        return {}
    max_bytes = 0
    if config is not None and not _m365_documents(config):
        # In Microsoft 365 mode this file is how every hit opens and previews;
        # skipping it past a size cap would silently take both from all of them.
        max_bytes = config.get_int("web.search.enrichment_max_bytes", 52_428_800)
    try:
        if not os.path.isfile(path):
            _search_enrichment_unique = []
            _search_enrichment_by_basename = {}
            _search_enrichment_inferred_prefixes = []
            return {}
        if max_bytes > 0:
            file_size = os.path.getsize(path)
            if file_size > max_bytes:
                logger.warning(
                    "Search enrichment skipped: %s is %d bytes (max %d)",
                    path,
                    file_size,
                    max_bytes,
                )
                _search_enrichment_unique = []
                _search_enrichment_by_basename = {}
                _search_enrichment_inferred_prefixes = []
                return {}
        mtime = os.path.getmtime(path)
        if mtime == _search_enrichment_mtime and _search_enrichment_cache:
            return _search_enrichment_cache
    except OSError:
        _search_enrichment_unique = []
        _search_enrichment_by_basename = {}
        _search_enrichment_inferred_prefixes = []
        return {}

    by_id: Dict[str, dict] = {}
    unique: List[dict] = []
    basename_index: Dict[str, List[dict]] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                did = rec.get("doc_id")
                if did is None:
                    continue
                did_s = str(did)
                unique.append(rec)
                base = _canonical_lookup_key(did_s).rsplit("/", 1)[-1]
                if base:
                    basename_index.setdefault(base, []).append(rec)
        _search_enrichment_inferred_prefixes = _infer_identifier_prefixes_from_enrichment(unique)
        for rec in unique:
            did_s = str(rec.get("doc_id"))
            for key in _enrichment_index_keys(did_s):
                by_id[_canonical_lookup_key(key)] = rec
        _search_enrichment_cache = by_id
        _search_enrichment_unique = unique
        _search_enrichment_by_basename = basename_index
        _search_enrichment_mtime = mtime
        logger.info(
            "Loaded search enrichment: %d records, %d lookup keys, prefixes=%s from %s",
            len(unique),
            len(by_id),
            _search_enrichment_inferred_prefixes or _autodoc_identifier_prefixes(),
            path,
        )
    except Exception as e:
        logger.warning("Could not load search enrichment from %s: %s", path, e)
        _search_enrichment_unique = []
        _search_enrichment_by_basename = {}
        _search_enrichment_inferred_prefixes = []

    return _search_enrichment_cache


def _apply_autodoc_disk_metadata(result: Dict[str, Any], full_path: str) -> None:
    """Populate file_exists / size / mtime from disk (open path or explicit verify)."""
    result["file_exists"] = os.path.exists(full_path)
    result["can_open"] = result["file_exists"]
    if result["file_exists"]:
        try:
            stat = os.stat(full_path)
            result["file_size"] = stat.st_size
            result["modified_at"] = datetime.fromtimestamp(stat.st_mtime).isoformat()
        except OSError:
            pass


def _enhance_search_results(
    results: Dict[str, Any],
    file_handler: AutoDocFileHandler,
    config=None,
    query: str = '',
) -> Dict[str, Any]:
    """
    Enhance search results with additional metadata.
    
    Args:
        results: Raw search results from API
        file_handler: AutoDocFileHandler instance
        config: App config (optional); controls verify_files_on_disk
        
    Returns:
        Enhanced results
    """
    verify_disk = True
    if config is not None:
        verify_disk = config.get_bool("web.search.verify_files_on_disk", True)
    enrichment = _load_search_enrichment(config)
    context_store_path = _context_store_path_from_config(config)
    min_term = 2
    if config is not None:
        min_term = config.get_int('web.search.strict_match_min_term_length', 2)
    terms = context_query_terms(query, min_term)
    context_radius = 10
    if config is not None:
        context_radius = config.get_int("web.search.context_sentences", 10)
    enhanced_results = results.copy()
    
    if 'results' not in enhanced_results:
        return enhanced_results

    for result in enhanced_results['results']:
        meta = (
            _lookup_enrichment_meta(enrichment, result, exact_only=_m365_documents(config))
            if enrichment else None
        )
        if meta:
            # A title from the document's own values (a real title, not a
            # file name: doc_fields_view.title_from_values) is what the firm
            # wrote down; the enrichment file does not overrule it.
            if meta.get("title") and not result.get("title_from_values"):
                result["title"] = meta["title"]
            if meta.get("doc_type"):
                result["type"] = meta["doc_type"]
                result["doc_type"] = meta["doc_type"]
            if meta.get("description"):
                result["description"] = meta["description"]
            if meta.get("akten_id"):
                result["akten_id"] = meta["akten_id"]
            meta_date = (
                meta.get("date")
                or meta.get("document_date")
                or meta.get("timestamp")
                or meta.get("modified_at")
            )
            if meta_date and not result.get("document_date") and not result.get("date"):
                result["document_date"] = meta_date
                result["date"] = meta_date
            wu = _web_url_from_enrichment(meta)
            if wu:
                _apply_external_open_mode(result, wu)

        for key in ("web_url", "webUrl", "external_url"):
            direct = result.get(key)
            if direct and _is_safe_http_url(str(direct)):
                _apply_external_open_mode(result, str(direct))
                break

        fp = (result.get("path") or "").strip()
        if _is_safe_http_url(fp):
            _apply_external_open_mode(result, (result.get("external_url") or fp).strip())

        external = bool(result.get("external_url") and _is_safe_http_url(result["external_url"]))

        file_path = result.get("path")
        if external:
            # Opened in OneDrive/SharePoint, so there is no file here to stat --
            # but the snippets and the "Fundstellen" come from the indexed text,
            # which Knovas Connector wrote for this document like any other.
            pass
        elif file_path:
            rel = _rel_path_for_autodoc(str(file_path))
            result["autodoc_rel_path"] = rel
            # Confine to the AutoDoc root before touching disk. Without this,
            # a ``../`` pointer leaked file existence/size/mtime of host files
            # (path-metadata oracle) even though the download endpoint blocks it.
            full_path = _confine_to_autodoc(file_handler.autodoc_path, str(file_path))
            if not full_path:
                result["file_exists"] = False
                result["can_open"] = False
            elif verify_disk:
                _apply_autodoc_disk_metadata(result, full_path)
            else:
                result["can_open"] = bool(rel)
                result["file_exists"] = None
        else:
            result.setdefault("file_exists", False)
            result.setdefault("can_open", False)

        pointer_keys: List[str] = []
        seen_ptr: set[str] = set()
        for field in ("doc_id", "path", "pointer"):
            raw = result.get(field)
            if not raw:
                continue
            s = str(raw).strip()
            if s and s not in seen_ptr:
                seen_ptr.add(s)
                pointer_keys.append(s)
        if context_store_path and pointer_keys:
            enrich_result_with_context(
                result,
                context_store_path,
                pointer_keys,
                context_radius=context_radius,
                terms=terms,
            )

    return enhanced_results


def main():
    """Main entry point for web interface."""
    import argparse
    
    parser = argparse.ArgumentParser(
        description='DocBridge Document Search Web Interface'
    )
    parser.add_argument(
        '--config',
        type=str,
        help='Path to configuration file'
    )
    parser.add_argument(
        '--host',
        type=str,
        help='Host to bind to'
    )
    parser.add_argument(
        '--port',
        type=int,
        help='Port to bind to'
    )
    parser.add_argument(
        '--debug',
        action='store_true',
        help='Enable debug mode'
    )
    parser.add_argument(
        '--log-level',
        type=str,
        default='INFO',
        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
        help='Logging level'
    )
    
    args = parser.parse_args()
    
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler('docbridge_web.log')
        ]
    )
    
    app = create_app(config_path=args.config)
    
    config = get_config()
    
    host = args.host or config.get('web.host', '0.0.0.0')
    port = args.port or config.get_int('web.port', 8080)
    debug = args.debug or config.get_bool('web.debug', False)
    
    logger.info(f"Starting DocBridge Web Interface on {host}:{port}")
    logger.info(f"Debug mode: {debug}")
    
    app.run(
        host=host,
        port=port,
        debug=debug,
        threaded=True
    )


if __name__ == '__main__':
    main()
