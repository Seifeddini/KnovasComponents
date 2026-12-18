"""Calls to one API host with a source's credential (``RestClient.call``), and that credential at the site.

- The credential is ``SYNC_CREDENTIAL_<SOURCE KEY>`` (the key in upper case, other characters as ``_``), else
  ``SYNC_CREDENTIAL_<SOURCE KIND>``, and it is bound to the host named on the line beside it,
  ``SYNC_CREDENTIAL_<...>_HOST``, the host name only. Without that line there is no credential (``no_credential``):
  it goes nowhere. The host is never taken from the configuration or the Platform's settings.
- The settings' (or the configuration's) ``base_url`` must name exactly that host, else ``bad_settings`` before any
  request. A redirect is never followed (``http_3xx``), so the credential reaches no other host (GI-CONN-07).
- The credential goes into one header (``Authorization`` or the configured one) and nowhere else: never into a URL,
  a log line, a code or a stream message.
- A 429 waits as ``Retry-After`` says (at most ``max_wait`` seconds, at most ``retries`` times); a 5xx is retried the
  same way (every call here is a read). Every failure is a ``RestError`` carrying a code only, ``<prefix>.<what>``.
"""
from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from knovas_connector_kit.rest.spec import BASE_URL, Spec
from knovas_connector_kit.rest.transport import Session, TransportError

HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
MAX_ANSWER_BYTES = 32 * 1024 * 1024


class RestError(Exception):
    """A call failed; ``code`` names what, never a value."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Credential:
    secret: str = field(repr=False)
    host: str


def credential_line(name: str) -> str:
    return "SYNC_CREDENTIAL_" + "".join(c if c.isalnum() else "_" for c in name).upper()


def credential_from_environment(source: Mapping[str, Any], source_kind: str,
                                environ: Mapping[str, str] = os.environ) -> Optional[Credential]:
    for name in (str(source.get("key") or ""), source_kind):
        if name:
            line = credential_line(name)
            found = environ.get(line)
            if found:
                host = (environ.get(line + "_HOST") or "").strip().lower()
                return Credential(found, host) if HOST.match(host) else None
    return None


def auth_header(spec: Spec, secret: Optional[str], prefix: str) -> tuple[str, str]:
    if not secret or any(c in secret for c in "\r\n"):
        raise RestError(f"{prefix}.no_credential")
    if spec.auth_kind == "basic":
        return "Authorization", "Basic " + base64.b64encode(secret.encode("utf-8")).decode("ascii")
    if spec.auth_kind == "header":
        return str(spec.auth_header), secret
    return "Authorization", "Bearer " + secret


def base_url_of(spec: Spec, settings: Mapping[str, Any], prefix: str) -> str:
    """The settings' ``base_url`` when they name one, else the configuration's; ``bad_settings`` when not of its form."""
    url = str(settings.get("base_url") or spec.base_url).rstrip("/")
    if not BASE_URL.match(url):
        raise RestError(f"{prefix}.bad_settings")
    return url


class RestClient:
    def __init__(self, spec: Spec, base_url: str, credential: Optional[Credential], *, prefix: str,
                 session: Any = None, timeout: float = 60, sleep: Callable[[float], None] = time.sleep,
                 retries: int = 3, max_wait: float = 30):
        self.prefix = prefix
        if not isinstance(credential, Credential) or not HOST.match(credential.host or ""):
            raise RestError(f"{prefix}.no_credential")
        name, value = auth_header(spec, credential.secret, prefix)
        host = base_url[len("https://"):].split("/", 1)[0]
        if host != credential.host:
            raise RestError(f"{prefix}.bad_settings")
        self.base_url = base_url
        self.headers = {"Accept": "application/json", name: value}
        self.session = session if session is not None else Session()
        self.timeout, self.sleep, self.retries, self.max_wait = timeout, sleep, retries, max_wait

    def _wait(self, answer: Any, attempt: int) -> float:
        try:
            wanted = float((getattr(answer, "headers", None) or {}).get("retry-after", ""))
        except (TypeError, ValueError):
            wanted = 2.0 ** attempt
        return max(1.0, min(self.max_wait, wanted))

    def get(self, path: str, params: Optional[dict] = None) -> Any:
        """One GET of ``base_url + path``; the answer's JSON, else ``RestError``."""
        attempt = 0
        while True:
            try:
                answer = self.session.request("GET", self.base_url + path, params=params, headers=dict(self.headers),
                                              timeout=self.timeout, allow_redirects=False)
            except (TransportError, OSError):
                raise RestError(f"{self.prefix}.unreachable") from None
            status = answer.status_code
            if (status == 429 or status >= 500) and attempt < self.retries:
                self.sleep(self._wait(answer, attempt))
                attempt += 1
                continue
            if status == 200:
                content = getattr(answer, "content", b"") or b""
                if len(content) > MAX_ANSWER_BYTES:
                    raise RestError(f"{self.prefix}.answer_too_large")
                try:
                    return answer.json()
                except ValueError:
                    raise RestError(f"{self.prefix}.bad_answer") from None
            if status == 429:
                raise RestError(f"{self.prefix}.rate_limited")
            if status in (401, 403):
                raise RestError(f"{self.prefix}.unauthorized")
            raise RestError(f"{self.prefix}.http_{status}")
