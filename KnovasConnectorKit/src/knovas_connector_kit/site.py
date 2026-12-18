"""A connector at a company's site, behind Knovas Link (``KnovasLink/contracts/local-api.md``), for any connector that
reads: its own component, as the sync component is in link mode. Everything comes from the environment.

    SYNC_LINK_URL           Knovas Link's local API on the site's network, e.g. http://knovas-link:8460 (required)
    SYNC_LINK_TOKEN_FILE    the token Link wrote for this component (default /link/token, Link's folder, read only)
    SYNC_NAME               the component's name as Link knows it (default: the connector's name)
    SYNC_INTERVAL_SECONDS   between local heartbeats (default 30)
    SYNC_CREDENTIAL_<KEY>, SYNC_CREDENTIAL_<KEY>_HOST   a source's credential and the one host it may go to

- **Registration** as its own component of the declaration's source kind, with its connector protocol 2.0 declaration
  and the job kind ``probe``; again every five minutes, so a restarted Link knows it again.
- **Heartbeat** every ``SYNC_INTERVAL_SECONDS``. It reports, per source Link assigned to it, whether it can read it
  (``connector.check(source)``: ``source.ok`` or a code), on the command ``check`` and on a heartbeat when the sources or
  their settings changed. ``reload_config``, ``pause``, ``resume`` and ``reject_plan`` are acknowledged; ``run`` and
  every other command are refused: this component runs no mappings (a source's stream reaches the Brain through
  ``dump-stream`` and the mapping runner).
- **Jobs**: a ``probe`` is answered at once; the write path goes to ``connector.handle`` when the connector declares
  actions; anything else is ``unsupported``. Every job gets exactly one result.

Logs carry kinds, statuses, codes, counts and durations only (GI-DATA-02, GI-DATA-04); the credential never leaves the
process (GI-CONN-07).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Mapping, Optional

from knovas_connector_kit.rest.transport import Session

log = logging.getLogger("knovas_connector_kit.site")

PREFIX = "/local/v1"
DEFAULT_TOKEN_FILE = "/link/token"
WAIT_MAX = 25
WRITE_JOB_KINDS = ("preview", "act", "reread", "review_outcome", "unstage")
CAPABILITIES = ["source_checks"]
SOURCES_SECONDS = 60.0
REGISTER_SECONDS = 300.0
BACKOFF_MAX_SECONDS = 60.0
ACKNOWLEDGED = ("reload_config", "pause", "resume", "reject_plan")


class LinkError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


class SetupError(Exception):
    """The settings cannot reach Link: a sentence for the log, never a value."""


def read_token(path: Any) -> str:
    with open(path, encoding="ascii") as handle:
        token = handle.read().strip()
    if not token or any(c.isspace() for c in token):
        raise ValueError("not a token")
    return token


class LinkClient:
    """Knovas Link's local API, this component's side: plain HTTP on the site's own network, no proxy."""

    def __init__(self, url: str, name: str, token: str, *, kind: str, version: str, session: Any = None,
                 timeout: float = 60):
        self.url, self.name, self.kind, self.version = url.rstrip("/") + PREFIX, name, kind, version
        self.session = session if session is not None else Session(proxies={})
        self.timeout = timeout
        self.headers = {"Authorization": f"Bearer {token}", "X-Component": name}

    def _call(self, method: str, path: str, body: Optional[dict] = None, *, params: Optional[dict] = None,
              timeout: Optional[float] = None) -> Optional[dict]:
        answer = self.session.request(method, self.url + path, json=body, params=params, headers=dict(self.headers),
                                      timeout=timeout or self.timeout, allow_redirects=False)
        if answer.status_code == 204:
            return None
        try:
            parsed = answer.json()
        except ValueError:
            parsed = None
        if answer.status_code >= 300 or not isinstance(parsed, dict):
            code = parsed.get("error") if isinstance(parsed, dict) else None
            raise LinkError(answer.status_code, str(code or "no_answer"))
        return parsed

    def register(self, declaration: dict, job_kinds: list) -> list[dict]:
        body = {"component": self.name, "kind": self.kind, "version": self.version,
                "capabilities": list(CAPABILITIES), "job_kinds": list(job_kinds), "declaration": declaration}
        return list((self._call("POST", "/register", body) or {}).get("sources") or [])

    def heartbeat(self, *, state: str, open_errors: int) -> dict:
        return self._call("POST", "/heartbeat", {"state": state, "version": self.version, "lag_seconds": None,
                                                 "open_errors": open_errors, "capabilities": list(CAPABILITIES)}) or {}

    def config(self) -> dict:
        return self._call("GET", "/config") or {}

    def command_done(self, command_id: str, result: str) -> None:
        self._call("POST", f"/commands/{command_id}/done", {"result": result})

    def report_checks(self, checks: list[dict]) -> None:
        self._call("POST", "/report/checks", {"checks": checks})

    def next_job(self, wait: int = WAIT_MAX) -> Optional[dict]:
        wait = max(0, min(int(wait), WAIT_MAX))
        job = (self._call("GET", "/jobs", params={"wait": str(wait)}, timeout=wait + 30) or {}).get("job")
        return job if isinstance(job, dict) else None

    def post_result(self, job_id: str, result: dict) -> None:
        self._call("POST", f"/jobs/{job_id}/result", result)


class Site:
    """The component's two loops: the control plane (registration, heartbeat, commands, checks) and the jobs.
    ``make_connector(source, credential)`` builds the connector over Link's sources and the site's credentials;
    the connector answers ``declaration()``, ``check(source)`` and ``handle(job)``."""

    def __init__(self, client: Any, make_connector: Callable[..., Any], *, credential: Callable[[Mapping], Any],
                 clock: Callable[[], float] = time.monotonic):
        self.client, self.clock = client, clock
        self._sources: dict[str, dict] = {}
        self._sources_at: Optional[float] = None
        self._registered_at: Optional[float] = None
        self._checked: Optional[str] = None
        self.open_errors = 0
        self.connector = make_connector(source=self.source, credential=credential)
        self.job_kinds = ["probe"] + (list(WRITE_JOB_KINDS[:3]) if self.connector.declaration()["actions"] else [])

    def source(self, key: Any) -> Optional[dict]:
        now = self.clock()
        if key not in self._sources or self._sources_at is None or now - self._sources_at > SOURCES_SECONDS:
            self._load()
        return self._sources.get(key)

    def _load(self) -> list[dict]:
        found = [s for s in self.client.config().get("sources") or [] if isinstance(s, dict) and s.get("key")]
        self._sources = {s["key"]: s for s in found}
        self._sources_at = self.clock()
        return found

    def register(self) -> list[dict]:
        sources = self.client.register(self.connector.declaration(), self.job_kinds)
        self._registered_at = self.clock()
        log.info("site.registered, sources %d", len(sources))
        return sources

    @staticmethod
    def _seen(sources: list[dict]) -> str:
        return json.dumps([[s.get("workspace"), s.get("key"), s.get("kind"), s.get("access"), s.get("settings")]
                           for s in sources], sort_keys=True, default=str)

    def check_sources(self, *, force: bool = True) -> int:
        sources = self._load()
        seen = self._seen(sources)
        if not force and seen == self._checked:
            return 0
        items = [{"workspace": s.get("workspace"), "source": s.get("key"), "code": self.connector.check(s),
                  "counts": {}} for s in sources]
        self.client.report_checks(items)
        self._checked = seen
        self.open_errors = sum(1 for i in items if i["code"] != "source.ok")
        log.info("site.checked, sources %d, failing %d", len(items), self.open_errors)
        return len(items)

    def command(self, command: Mapping[str, Any]) -> str:
        name, cid = command.get("command"), str(command.get("id") or "")
        if name == "check":
            self.check_sources()
            result = "ok"
        elif name in ACKNOWLEDGED:
            if name == "reload_config":
                self._sources_at = None
            result = "ok"
        else:
            result = "refused"
        self.client.command_done(cid, result)
        log.info("site.command %s %s", name if isinstance(name, str) and name.isidentifier() else "unknown", result)
        return result

    def tick(self) -> dict:
        if self._registered_at is None or self.clock() - self._registered_at > REGISTER_SECONDS:
            self.register()
        answer = self.client.heartbeat(state="degraded" if self.open_errors else "online", open_errors=self.open_errors)
        commands = [c for c in answer.get("commands") or [] if isinstance(c, Mapping)]
        for command in commands:
            self.command(command)
        if not any(c.get("command") == "check" for c in commands):
            self.check_sources(force=False)
        return answer

    def answer(self, job: Mapping[str, Any]) -> dict:
        kind = job.get("kind")
        if kind == "probe":
            return {"status": "ok"}
        if kind in self.job_kinds:
            return self.connector.handle(dict(job))
        return {"status": "unsupported", "code": "unsupported"}

    def handle(self, job: Mapping[str, Any]) -> dict:
        started = self.clock()
        kind = job.get("kind") if job.get("kind") in self.job_kinds else "unknown"
        try:
            out = dict(self.answer(job))
        except Exception as exc:  # noqa: BLE001 - one job's failure; the type is logged
            log.error("job.failed %s (%s)", kind, type(exc).__name__)
            out = {"status": "failed", "code": "internal"}
        out["duration_ms"] = max(0, int((self.clock() - started) * 1000))
        if out.get("code") is None:
            out.pop("code", None)
        try:
            self.client.post_result(str(job.get("id") or ""), out)
        except LinkError as exc:
            log.warning("job.result_refused %s %d %s", kind, exc.status, exc.code)
            return out
        except OSError as exc:
            log.warning("job.result_not_sent %s (%s)", kind, type(exc).__name__)
            return out
        log.info("job.done %s %s %s %dms", kind, out["status"], out.get("code") or "-", out["duration_ms"])
        return out

    def poll_once(self, wait: int = WAIT_MAX) -> bool:
        job = self.client.next_job(wait)
        if job is None:
            return False
        self.handle(job)
        return True

    def _loop(self, step: Callable[[], Any], stop: threading.Event, pause: Callable[[], float], what: str) -> None:
        backoff = 1.0
        while not stop.is_set():
            try:
                step()
                backoff, wait = 1.0, pause()
            except LinkError as exc:
                log.warning("%s.refused %d %s, retry in %.0fs", what, exc.status, exc.code, backoff)
                wait, backoff = backoff, min(backoff * 2, BACKOFF_MAX_SECONDS)
            except OSError as exc:
                log.warning("%s.link_unreachable (%s), retry in %.0fs", what, type(exc).__name__, backoff)
                wait, backoff = backoff, min(backoff * 2, BACKOFF_MAX_SECONDS)
            except Exception as exc:  # noqa: BLE001 - the loop goes on; the type is logged
                log.error("%s.failed (%s), retry in %.0fs", what, type(exc).__name__, backoff)
                wait, backoff = backoff, min(backoff * 2, BACKOFF_MAX_SECONDS)
            if wait:
                stop.wait(wait)

    def forever(self, interval: float, stop: Optional[threading.Event] = None) -> None:
        stop = stop or threading.Event()
        threading.Thread(target=self._loop, args=(self.tick, stop, lambda: interval, "heartbeat"), name="heartbeat",
                         daemon=True).start()
        self._loop(self.poll_once, stop, lambda: 0.0, "jobs")


def link_client(environ: Mapping[str, str], *, name: str, kind: str, version: str, session: Any = None) -> LinkClient:
    url = str(environ.get("SYNC_LINK_URL") or "").rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise SetupError("SYNC_LINK_URL must be Knovas Link's local address, e.g. http://knovas-link:8460")
    try:
        token = read_token(environ.get("SYNC_LINK_TOKEN_FILE") or DEFAULT_TOKEN_FILE)
    except (OSError, ValueError) as exc:
        raise SetupError(f"no token from Knovas Link ({type(exc).__name__}): mount Link's folder for this component "
                         "at /link, read only, and have Link write it (LINK_COMPONENTS)") from None
    return LinkClient(url, environ.get("SYNC_NAME") or name, token, kind=kind, version=version, session=session)


def serve(make_connector: Callable[..., Any], *, name: str, kind: str, version: str,
          credential: Callable[[Mapping], Any], environ: Mapping[str, str] = os.environ, once: bool = False,
          session: Any = None) -> int:
    """Run behind Knovas Link until stopped (``once``: register, one heartbeat with its commands, one job poll)."""
    try:
        client = link_client(environ, name=name, kind=kind, version=version, session=session)
    except SetupError as exc:
        log.error("%s", exc)
        return 2
    try:
        interval = float(environ.get("SYNC_INTERVAL_SECONDS") or 30)
    except ValueError:
        interval = 0.0
    if not 1 <= interval <= 3600:
        log.error("SYNC_INTERVAL_SECONDS: 1 to 3600 seconds.")
        return 2
    site = Site(client, make_connector, credential=credential)
    while True:
        try:
            site.register()
            break
        except LinkError as exc:
            if exc.status == 401:
                log.error("Knovas Link refused this component's token (%s): check SYNC_NAME, LINK_COMPONENTS and the "
                          "mounted token folder.", exc.code)
                return 2
            log.warning("Knovas Link cannot register this component yet (%s)", exc.code)
        except OSError as exc:
            log.warning("Knovas Link is not reachable at SYNC_LINK_URL (%s)", type(exc).__name__)
        if once:
            return 2
        time.sleep(15)
    log.info("connector %s %s running behind Knovas Link", kind, version)
    if once:
        site.tick()
        site.poll_once(wait=0)
        return 0
    site.forever(interval)
    return 0
