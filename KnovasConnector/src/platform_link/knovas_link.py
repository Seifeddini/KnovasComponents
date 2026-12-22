"""The connector behind Knovas Link (SS-1702): Link is the site's one way out, this connector talks to Link only.

    RC_LINK_URL         Link's local address, http://knovas-link:8460 (switches this on; not together with RC_PLATFORM_URL)
    RC_LINK_TOKEN_FILE  the token Link wrote for this component (default /link/token)
    RC_LINK_NAME        its name at the site (default knovas-connector)

Uploads and removals go to the Brain through Link's relay, under Link's certificate; the connector holds none. Heartbeat,
commands, sources and reports go through Link to the Platform, jobs come from it (Link's contracts/local-api.md).

The sync itself is the one it was: the saved folder list and RC_SYNC_AUTO_START_CONTINUOUS stay as configured. New is
that the Platform's pause stops it, that a cycle which sent, removed or held something is reported as a run, that an
upload says which Platform source its original belongs to, and that Link can fetch that original.
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import logging
import mimetypes
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any, Mapping, MutableMapping, Optional

import requests

from config import get_config
from platform_link.agent import CAPABILITIES, Agent, Outcome
from platform_link.client import VERSION, Refused
from platform_link.operations import SOURCE_KIND, ConnectorOperations, _folder
from sync import knovas_uploader, sync_scheduler
from sync.deletion_guard import HeldRemovals
from sync.sync_executor import SyncRunResult

log = logging.getLogger("platform_link")
PREFIX = "/local/v1"
LINK_CAPABILITIES = [*CAPABILITIES, f"fetch:{SOURCE_KIND}"]
JOB_KINDS = ["fetch", "probe"]
#: The longest wait Link's long-poll takes, in seconds.
WAIT_SECONDS = 25
#: Link keeps registrations in memory: registering again this often brings a restarted Link the job kinds back.
REGISTER_SECONDS = 300.0
#: How long the sources Link assigned are taken as they were before a job reads them again.
SOURCES_SECONDS = 60.0
BACKOFF_MAX_SECONDS = 60.0
PART_BYTES = 4 * 1024 * 1024
MAX_BYTES = 25 * 1024 * 1024
MAX_EXTERNAL_ID_CHARS = 2048


def enabled(environ: Mapping[str, str] = os.environ) -> bool:
    return bool((environ.get("RC_LINK_URL") or "").strip())


class LinkClient:
    """Link's local API; answers to the Agent as ``PlatformClient`` does."""

    def __init__(self, url: str, name: str, token: str, *, session: Any = None, timeout: float = 60):
        self.url = url.rstrip("/") + PREFIX
        self.brain_url = self.url + "/brain"
        self.name = name
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {token}", "X-Component": name}
        self._given = session
        self._local = threading.local()             # heartbeat, jobs and uploads each have their own session
        #: The sources Link last named for this connector.
        self.sources: list[dict] = []
        self.sources_at: Optional[float] = None

    @property
    def session(self) -> Any:
        if self._given is not None:
            return self._given
        found = getattr(self._local, "session", None)
        if found is None:
            found = self._local.session = requests.Session()
            found.trust_env = False                 # Link is on the site's own network: no proxy sees the token
        return found

    def _call(self, method: str, path: str, body: Optional[dict] = None, *, data: Optional[bytes] = None,
              params: Optional[dict] = None, timeout: Optional[float] = None) -> dict:
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/octet-stream"
        answer = self.session.request(method, self.url + path, json=body, data=data, params=params, headers=headers,
                                      timeout=timeout or self.timeout, allow_redirects=False)
        if answer.status_code == 204:
            return {}
        try:
            parsed = answer.json()
        except ValueError:
            parsed = None
        if answer.status_code >= 300 or not isinstance(parsed, dict):
            code = parsed.get("error") if isinstance(parsed, dict) else None
            raise Refused(answer.status_code, str(code or "no_answer"))
        return parsed

    def brain_request(self, method: str, path: str, *, json: Any = None, timeout: float = 120) -> requests.Response:
        """One Brain call through Link's relay (``path`` from /secured on), its answer as it came."""
        return self.session.request(method, self.brain_url + path, json=json, headers=self.headers, timeout=timeout,
                                    allow_redirects=False)

    def register(self) -> None:
        self._call("POST", "/register", {"component": self.name, "kind": SOURCE_KIND, "version": VERSION,
                                         "capabilities": LINK_CAPABILITIES, "job_kinds": JOB_KINDS})

    def heartbeat(self, *, state: str, lag_seconds: Optional[int], open_errors: int, capabilities: list[str]) -> dict:
        return self._call("POST", "/heartbeat", {"state": state, "version": VERSION, "lag_seconds": lag_seconds,
                                                 "open_errors": open_errors, "capabilities": capabilities})

    def config(self) -> dict:
        config = self._call("GET", "/config")
        self.sources = [s for s in config.get("sources") or [] if isinstance(s, dict) and s.get("key")]
        self.sources_at = time.monotonic()
        return config

    def report_run(self, **report: Any) -> str:
        return str(self._call("POST", "/report/runs", report).get("id") or "")

    def command_done(self, command_id: str, result: str) -> None:
        self._call("POST", f"/commands/{command_id}/done", {"result": result})

    def events(self, events: list[dict]) -> None:
        self._call("POST", "/report/events", {"events": events})

    def report_checks(self, checks: list[dict]) -> None:
        self._call("POST", "/report/checks", {"checks": checks})

    def next_job(self, wait: int = WAIT_SECONDS) -> Optional[dict]:
        job = self._call("GET", "/jobs", params={"wait": str(wait)}, timeout=wait + 30).get("job")
        return job if isinstance(job, dict) else None

    def post_part(self, job_id: str, n: int, data: bytes) -> None:
        self._call("POST", f"/jobs/{job_id}/part", data=data, params={"n": str(n)})

    def post_result(self, job_id: str, result: dict) -> None:
        self._call("POST", f"/jobs/{job_id}/result", result)


# ------------------------------------------------------------------ where a document's original lives

def _source_folder(source: Mapping[str, Any]) -> Optional[Path]:
    roots = get_config().rc_watch_roots
    return _folder(source, roots[0]) if roots else None


def source_ref(sources: list[dict], path: Path) -> Optional[dict]:
    """``{source, external_id, version}`` of a file in a Platform source's folder (the nearest one), else None:
    the path in that folder, and the SHA-256 of the bytes."""
    nearest: Optional[tuple[int, dict, Path]] = None
    for s in sources:
        folder = _source_folder(s) if s.get("kind") == SOURCE_KIND else None
        if folder is not None and path.is_relative_to(folder) and (nearest is None or len(folder.parts) > nearest[0]):
            nearest = (len(folder.parts), s, folder)
    if nearest is None:
        return None
    external_id = path.relative_to(nearest[2]).as_posix()
    if len(external_id) > MAX_EXTERNAL_ID_CHARS or not _plain(external_id):
        return None
    with path.open("rb") as handle:
        version = hashlib.file_digest(handle, "sha256").hexdigest()
    return {"source": nearest[1]["key"], "external_id": external_id, "version": version}


def _plain(text: str) -> bool:
    return not any(ord(c) < 32 or ord(c) == 127 for c in text)


def _result(status: str, code: Optional[str] = None, **more: Any) -> dict:
    return {"status": status, **({"code": code} if code else {}), **more}


def read_original(source: Mapping[str, Any], external_id: Any, max_bytes: int) -> tuple[Optional[bytes], str]:
    """(the file's bytes, "") or (None, why): only a regular file that really lies in the source's folder."""
    folder = _source_folder(source)
    if folder is None or not isinstance(external_id, str) or not external_id or not _plain(external_id) \
            or external_id.startswith("/") or any(p in ("", ".", "..") for p in external_id.split("/")):
        return None, "not_found"
    try:
        path = (folder / external_id).resolve(strict=True)
        if not path.is_relative_to(folder.resolve(strict=True)):
            return None, "not_found"
        # Non-blocking: a pipe put in the folder must not hold the job.
        with open(os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None, "not_found"
            data = handle.read(max_bytes + 1)
    except (OSError, ValueError, RuntimeError):      # gone, unreadable, or a loop of links
        return None, "not_found"
    return (None, "too_large") if len(data) > max_bytes else (data, "")


class Jobs:
    """Link's work channel: a probe is answered at once, a fetch with the original's parts and its result."""

    def __init__(self, client: LinkClient, *, workers: int = 4):
        self.client = client
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="link-job")

    def _source(self, key: Any) -> Optional[dict]:
        at = self.client.sources_at
        if at is None or time.monotonic() - at > SOURCES_SECONDS or all(s["key"] != key for s in self.client.sources):
            self.client.config()
        return next((s for s in self.client.sources if s["key"] == key), None)

    def answer(self, job: Mapping[str, Any]) -> Optional[dict]:
        """The job's result, or None when Link took a part no more: the job has ended there."""
        if job.get("kind") == "probe":
            return _result("ok")
        source = self._source(job.get("source")) if job.get("kind") == "fetch" else None
        if source is None or source.get("kind") != SOURCE_KIND:
            return _result("unsupported", "unsupported")
        if source.get("fetch") is not True:              # Link answers this first; the component checks again
            return _result("refused", "fetch_disabled")
        args = job.get("args") or {}
        max_bytes = args.get("max_bytes")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= MAX_BYTES:
            return _result("failed", "bad_field")
        data, why = read_original(source, args.get("external_id"), max_bytes)
        if data is None:
            return _result("refused", why)
        # A folder keeps no earlier version: what is there now goes, with its own version. The Brain compares it with
        # the one it asked for and marks the reference as outdated.
        parts = 0
        for start in range(0, len(data), PART_BYTES):
            try:
                self.client.post_part(str(job.get("id")), parts, data[start:start + PART_BYTES])
            except (Refused, OSError) as exc:
                log.info("job.part_not_taken (%s)", getattr(exc, "code", None) or type(exc).__name__)
                return None
            parts += 1
        digest = hashlib.sha256(data).hexdigest()
        return _result("ok", version=digest, bytes_sha256=digest, bytes=len(data), parts=parts,
                       mime=mimetypes.guess_type(str(args["external_id"]))[0] or "application/octet-stream")

    def handle(self, job: Mapping[str, Any]) -> None:
        started = time.monotonic()
        try:
            out = self.answer(job)
        except Exception as exc:  # noqa: BLE001 - one job's failure; an exception's text may name a file
            log.warning("job.failed (%s)", type(exc).__name__)
            out = _result("failed", "internal")
        if out is None:
            return
        out["duration_ms"] = int((time.monotonic() - started) * 1000)
        try:
            self.client.post_result(str(job.get("id")), out)
        except (Refused, OSError) as exc:
            log.warning("job.result_not_taken (%s)", getattr(exc, "code", None) or type(exc).__name__)
            return
        log.info("job.done %s %s %dms", out["status"], out.get("code") or "-", out["duration_ms"])

    def forever(self) -> None:
        backoff, registered = 1.0, time.monotonic() - REGISTER_SECONDS
        while True:
            try:
                if time.monotonic() - registered >= REGISTER_SECONDS:
                    self.client.register()
                    registered = time.monotonic()
                job = self.client.next_job()
                if job is not None:
                    self.pool.submit(self.handle, job)
                backoff = 1.0
            except Exception as exc:  # noqa: BLE001 - Link restarting or not reachable: the loop goes on
                log.warning("jobs.not_reached (%s), retry in %.0fs", getattr(exc, "code", None) or type(exc).__name__, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)


# ------------------------------------------------------------------ the sync, run and reported through Link

class LinkOperations(ConnectorOperations):
    """The connector's operations beside a continuous sync, which works from the saved folder list."""

    def __init__(self, folder: Path):
        super().__init__(folder)
        #: The held set of a continuous cycle the Platform was told about (its digest): what a person approves.
        self.reported_hold: Optional[str] = None

    def _body(self, config: Mapping[str, Any]) -> tuple[Optional[dict], Optional[str]]:
        # The folder list the continuous sync uses goes first, with its access groups: one list, not two.
        saved = sync_scheduler.load_last_sync_body()
        return super()._body({**config, "sources": []} if saved else config)

    def apply(self, config: Mapping[str, Any]) -> Outcome:
        if not sync_scheduler.worker_alive():
            return super().apply(config)
        self.plan_path.unlink(missing_ok=True)
        sync_scheduler.request_cycle_now()               # the continuous sync sends it now, and reports what it did
        return Outcome()

    def approve(self, config: Mapping[str, Any]) -> Outcome:
        held = HeldRemovals()
        found = held.read()
        if self.reported_hold is None or found is None:
            return super().approve(config)
        if found["digest"] != self.reported_hold or not held.approve(found["count"]):
            return Outcome(status="failed", errors=1, codes=["approve.set_changed"])
        sync_scheduler.request_cycle_now()               # the next cycle removes exactly that set, and reports it
        return Outcome()


class LinkAgent(Agent):
    """The Agent, which also starts and stops the continuous sync as the Platform's pause says."""

    operations: LinkOperations

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._stopped = False
        self._cycle_errors = 0

    def after_heartbeat(self) -> None:
        if self.paused:
            if not self._stopped:
                self._stopped = True
                self.operations.stop()
            return
        self._stopped = False
        # On every heartbeat, not only after a pause: a pause and its end in one answer, or a file that outlasts the
        # stop, would otherwise leave the sync off while the connector shows online.
        if sync_scheduler.worker_alive():
            return
        try:
            self.client.config()                     # the sources first: an upload names the one it belongs to
        except (Refused, OSError) as exc:
            log.warning("the sources were not read (%s)", getattr(exc, "code", None) or type(exc).__name__)
        try:
            sync_scheduler.maybe_auto_start()
        except Exception as exc:  # noqa: BLE001 - a bad sync configuration must not end the heartbeat
            log.warning("the continuous sync did not start (%s)", type(exc).__name__)
            self.open_errors = max(self.open_errors, 1)

    def cycle(self, started: dt.datetime, result: SyncRunResult) -> None:
        """A continuous cycle ended: report it when it did something, held removals, or its errors changed."""
        finished = self.now()
        held = result.removals_held if result.removals_held and not result.removals_held.get("approved") else None
        digest = (HeldRemovals().read() or {}).get("digest") if held else None
        errors = len(result.errors) - (1 if held else 0)     # the hold has an error line of its own
        news = bool(result.files_uploaded or result.files_removed or errors != self._cycle_errors
                    or (digest and digest != self.operations.reported_hold))
        self.last_run, self.open_errors = finished, errors
        if not news:
            return
        report = {"kind": "apply", "status": "held" if held else "failed" if errors else "ok",
                  "started_at": started.isoformat(), "finished_at": finished.isoformat(),
                  "duration_ms": int((finished - started).total_seconds() * 1000), "added": result.files_uploaded,
                  "changed": 0, "retired": result.files_removed, "errors": errors, "command": None}
        if held:
            report["held"] = [{"mapping": "documents", "retire": {"document": int(held["count"])}, "share": held["share"]}]
        try:
            self.client.report_run(**report)
        except (Refused, OSError) as exc:                    # the next cycle with news reports again
            log.warning("the cycle's report did not reach the Platform (%s)", getattr(exc, "code", None) or type(exc).__name__)
            return
        self._cycle_errors, self.operations.reported_hold = errors, digest


# ------------------------------------------------------------------ start

def prepare(environ: MutableMapping[str, str] = os.environ, *, session: Any = None) -> LinkClient:
    """Read Link's token and point the connector at Link's relay, before its configuration is read."""
    if (environ.get("RC_PLATFORM_URL") or "").strip():
        raise RuntimeError("Set RC_LINK_URL or RC_PLATFORM_URL, not both: behind Knovas Link the connector has no enrolment of its own.")
    path = Path(environ.get("RC_LINK_TOKEN_FILE") or "/link/token")
    try:
        token = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Knovas Link's token is not readable at RC_LINK_TOKEN_FILE ({type(exc).__name__}). Is Knovas Link running?") from None
    if not token or any(c.isspace() for c in token):
        raise RuntimeError("RC_LINK_TOKEN_FILE does not hold a token of Knovas Link.")
    client = LinkClient(environ["RC_LINK_URL"].strip(), environ.get("RC_LINK_NAME") or "knovas-connector", token, session=session)
    environ["SEMANTIX_SECURE_BASE_URL"] = client.brain_url
    environ["SEMANTIX_CERT_AUTO_RENEW_ENABLED"] = "false"    # the certificate is Link's
    knovas_uploader.use_link(client.brain_request, lambda file: source_ref(client.sources, file))
    return client


def start(client: LinkClient, folder: Path, interval: float) -> LinkAgent:
    agent = LinkAgent(client, LinkOperations(folder))
    sync_scheduler.set_cycle_listener(agent.cycle)
    threading.Thread(target=Jobs(client).forever, daemon=True, name="knovas-link-jobs").start()
    threading.Thread(target=agent.forever, args=(interval,), daemon=True, name="knovas-link").start()
    log.info("behind Knovas Link as %s", client.name)
    return agent
