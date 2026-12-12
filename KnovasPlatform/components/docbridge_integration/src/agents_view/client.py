"""The Agents service over the secured-gateway: ``<api.base_url>/agents/v1/*`` with the tenant's certificate.

The gateway passes on only the caller token (``X-Knovas-Caller``), its own tenant assertion, ``Content-Type``,
``If-None-Match`` and a request id; everything else the Platform's client would add is dropped there. Answers come
back as ``(status, payload, etag)``; no answer is ``(599, None, None)``. Never logged: a body, a goal, an answer, a
token. Logged: the route template and the status.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

logger = logging.getLogger(__name__)

PREFIX_ENV = "AGENTS_URL"
DEFAULT_PREFIX = "/agents/v1"
TIMEOUT_SECONDS = 10.0

Answer = Tuple[int, Any, Optional[str]]


class AgentsClient:
    def __init__(self, api_client: Any, *, prefix: Optional[str] = None) -> None:
        import os

        self._api = api_client
        self._prefix = (prefix or os.environ.get(PREFIX_ENV) or DEFAULT_PREFIX).rstrip("/")

    def call(self, method: str, path: str, *, token: str, body: Optional[Dict[str, Any]] = None,
             params: Optional[Dict[str, Any]] = None, etag: Optional[str] = None, template: str = "") -> Answer:
        endpoint = f"{self._prefix}{path}"
        # Local development: AGENTS_URL may name a whole address (http://127.0.0.1:5882/agents/v1), a local
        # Agents service behind a local stand-in for the secured-gateway, instead of a path on api.base_url.
        base = "" if self._prefix.startswith(("http://", "https://")) else self._api.base_url
        headers = {"Content-Type": "application/json", "X-Knovas-Caller": token}
        if etag:
            headers["If-None-Match"] = etag
        try:
            ensure = getattr(self._api, "_ensure_certificate_freshness", None)
            if callable(ensure):
                ensure()
            response = self._api._send(method, self._prefix + (template or path),
                                       url=f"{base}{endpoint}", json=body, params=params,
                                       headers=headers, timeout=TIMEOUT_SECONDS, allow_redirects=False)
        except Exception as exc:  # noqa: BLE001 - no answer: one fixed status, the class logged
            logger.warning("Agents %s %s: no answer (%s)", method, template or "-", type(exc).__name__)
            return 599, None, None
        status = int(getattr(response, "status_code", 599) or 599)
        if status >= 500 or status in (401, 403):
            logger.warning("Agents %s %s -> %s", method, template or "-", status)
        if status == 304:
            return 304, None, etag
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return status, payload, response.headers.get("ETag") if getattr(response, "headers", None) else None


def thread_path(thread_id: str, tail: str = "") -> str:
    return f"/threads/{quote(str(thread_id), safe='')}{tail}"
