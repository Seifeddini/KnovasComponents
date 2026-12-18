"""The HTTP calls of a connector, with the standard library only: ``Session.request`` takes the arguments the kit's
clients pass (``method, url, params, json, headers, timeout, allow_redirects``) and answers an ``Answer`` with
``status_code``, ``headers``, ``content`` and ``json()``. A redirect is never followed: the 3xx is the answer. A failure
to connect is ``TransportError`` (an ``OSError``) whose text names no URL and no header.

A test passes any object with the same ``request`` method instead (``replay.Replay``, a fake Link).
"""
from __future__ import annotations

import json as jsonlib
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping, Optional


class TransportError(OSError):
    """The call did not reach an answer; the type of what failed, never the URL."""


class Answer:
    def __init__(self, status_code: int, headers: Optional[Mapping[str, str]] = None, content: bytes = b""):
        self.status_code = int(status_code)
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        self.content = content

    def json(self) -> Any:
        return jsonlib.loads(self.content.decode("utf-8"))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib's signature
        return None


def with_query(url: str, params: Optional[Mapping[str, Any]]) -> str:
    if not params:
        return url
    return url + ("&" if "?" in url else "?") + urllib.parse.urlencode([(k, str(v)) for k, v in params.items()])


class Session:
    """``proxies``: None takes the environment's proxy (a site's egress), ``{}`` none (Knovas Link on the site's own
    network: no proxy sees its token)."""

    def __init__(self, proxies: Optional[dict] = None):
        handlers: list = [_NoRedirect()]
        if proxies is not None:
            handlers.append(urllib.request.ProxyHandler(proxies))
        self._opener = urllib.request.build_opener(*handlers)

    def request(self, method: str, url: str, *, params: Optional[Mapping[str, Any]] = None, json: Any = None,
                headers: Optional[Mapping[str, str]] = None, timeout: float = 60,
                allow_redirects: bool = False) -> Answer:
        data = None
        headers = dict(headers or {})
        if json is not None:
            data = jsonlib.dumps(json).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(with_query(url, params), data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as answer:
                return Answer(answer.status, dict(answer.headers.items()), answer.read())
        except urllib.error.HTTPError as err:
            try:
                body = err.read()
            except OSError:
                body = b""
            return Answer(err.code, dict((err.headers or {}).items()), body)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise TransportError(type(exc).__name__) from None
