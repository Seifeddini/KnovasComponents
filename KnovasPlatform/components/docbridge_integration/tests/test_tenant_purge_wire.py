"""The purge's outcome on real sockets (SS-1099, SS-1166; review of 9645d495).

test_tenant_purge_client.py hands the client ready-made exceptions; these
tests let a tiny local server misbehave and check what requests and urllib3
actually raise. Each case is one of the review's (purge_wire.py) or one that
only TLS shows: a server that closes after the request arrived surfaces as an
SSL error there, not as a dropped connection, and must not read as "nothing
was sent".

Nothing here leaves 127.0.0.1.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import socket
import ssl
import struct
import threading
import time

import pytest
import requests

from knovas_client import (
    KnovasAPIClient,
    TenantPurgeFailed,
    TenantPurgeIncomplete,
    TenantPurgeOutcomeOpen,
)

TENANT = "3136bc47-db86-4d8c-aa16-6cef3a244c15"
READ_TIMEOUT = 1


class _Config:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)

    def get_bool(self, key, default=False):
        value = self._v.get(key, default)
        return value if isinstance(value, bool) else str(value).lower() in ("true", "1")

    def get_int(self, key, default=0):
        try:
            return int(self._v.get(key, default))
        except (TypeError, ValueError):
            return default


def _client(base_url, verify=None):
    client = KnovasAPIClient(config_loader=_Config({
        "api.base_url": "https://knovas.test",
        "api.use_secured_api": True,
        "api.allow_legacy_api_fallback": False,
        "api.cert_path": "/certs/client.crt",
        "api.key_path": "/certs/client.key",
        "api.ca_cert_path": "/certs/ca.crt",
        "api.customer_id": TENANT,
        "api.cert_auto_renew_enabled": False,
        "api.rate_limit.requests_per_second": 0,
    }))
    client.base_url = base_url
    client._session = requests.Session()
    client._session.trust_env = False  # no proxy from the environment
    if verify is not None:
        client._session.verify = verify
    client.purge_read_timeout = READ_TIMEOUT
    return client


def _read_request(conn):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            return
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n"):
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1])
    while len(rest) < length:
        chunk = conn.recv(65536)
        if not chunk:
            return
        rest += chunk


class _Server:
    """Accepts connections on 127.0.0.1 and lets ``behaviour`` answer each.

    ``requests_seen`` counts the requests that arrived in full, so a test
    can tell "sent" from "never sent".
    """

    def __init__(self, behaviour, tls_context=None):
        self.behaviour = behaviour
        self.tls_context = tls_context
        self.requests_seen = 0
        self._sock = socket.socket()
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            try:
                if self.tls_context is not None:
                    conn = self.tls_context.wrap_socket(conn, server_side=True)
                _read_request(conn)
                self.requests_seen += 1
                self.behaviour(conn)
            except (OSError, ssl.SSLError):
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def close(self):
        self._sock.close()


@pytest.fixture
def serve():
    servers = []

    def start(behaviour, tls_context=None):
        server = _Server(behaviour, tls_context)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


def _http_answer(status_line: bytes, body: bytes, length: int | None = None,
                 content_type: bytes = b"application/json") -> bytes:
    size = len(body) if length is None else length
    return (b"HTTP/1.1 " + status_line + b"\r\nContent-Type: " + content_type
            + b"\r\nContent-Length: " + str(size).encode() + b"\r\n\r\n" + body)


# ── plain HTTP: the review's cases ───────────────────────────────────────


def _close(conn):
    conn.close()


def _reset(conn):
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    conn.close()


def _stall(conn):
    time.sleep(READ_TIMEOUT + 2)


def _ok_body_cut(conn):
    conn.sendall(_http_answer(b"200 OK", b'{"status": "succ', length=200))


def _ok_body_stalls(conn):
    conn.sendall(_http_answer(b"200 OK", b'{"status": ', length=200))
    time.sleep(READ_TIMEOUT + 2)


def _ok_html(conn):
    conn.sendall(_http_answer(b"200 OK", b"<html>ok</html>", content_type=b"text/html"))


def _internal_error_old_knovas(conn):
    conn.sendall(_http_answer(
        b"500 INTERNAL SERVER ERROR",
        b'{"status":"error","error_code":"INTERNAL_ERROR","error":"Weaviate tenant was '
        b'deleted but could not be recreated: boom."}'))


def _incomplete_steps(steps: bytes):
    def answer(conn):
        conn.sendall(_http_answer(
            b"500 INTERNAL SERVER ERROR",
            b'{"status":"error","error_code":"TENANT_PURGE_INCOMPLETE","error":"x",'
            b'"documents_removed":true,"failed_steps":' + steps + b"}"))
    return answer


@pytest.mark.parametrize("behaviour", [_close, _reset], ids=["close", "reset"])
def test_a_connection_dropped_after_the_request_leaves_the_outcome_open(serve, behaviour):
    server = serve(behaviour)
    with pytest.raises(TenantPurgeOutcomeOpen) as caught:
        _client(f"http://127.0.0.1:{server.port}").delete_all_documents(TENANT)
    assert caught.value.reason == "no_answer"
    assert server.requests_seen == 1


def test_no_answer_within_the_read_timeout_leaves_the_outcome_open(serve):
    server = serve(_stall)
    with pytest.raises(TenantPurgeOutcomeOpen) as caught:
        _client(f"http://127.0.0.1:{server.port}").delete_all_documents(TENANT)
    assert caught.value.timeout_seconds == READ_TIMEOUT
    assert server.requests_seen == 1


@pytest.mark.parametrize("behaviour", [_ok_body_cut, _ok_body_stalls, _ok_html],
                         ids=["body-cut", "body-stalls", "html"])
def test_a_200_whose_body_cannot_be_read_is_complete(serve, behaviour):
    """The status line is Knovas's verdict; only the summary is lost."""
    server = serve(behaviour)
    assert _client(f"http://127.0.0.1:{server.port}").delete_all_documents(TENANT) == {}
    assert server.requests_seen == 1


def test_an_older_knovas_internal_error_leaves_the_outcome_open(serve):
    server = serve(_internal_error_old_knovas)
    with pytest.raises(TenantPurgeOutcomeOpen) as caught:
        _client(f"http://127.0.0.1:{server.port}").delete_all_documents(TENANT)
    assert caught.value.error_code == "INTERNAL_ERROR"


@pytest.mark.parametrize("steps", [b'"document_records"', b'[{"step":"document_records"}]'],
                         ids=["string", "objects"])
def test_malformed_failed_steps_become_unbekannt(serve, steps):
    server = serve(_incomplete_steps(steps))
    with pytest.raises(TenantPurgeIncomplete) as caught:
        _client(f"http://127.0.0.1:{server.port}").delete_all_documents(TENANT)
    assert caught.value.failed_steps == ["unbekannt"]


def test_a_refused_connection_deleted_nothing():
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    with pytest.raises(TenantPurgeFailed) as caught:
        _client(f"http://127.0.0.1:{port}").delete_all_documents(TENANT)
    assert caught.value.documents_removed is False


# ── TLS: what production looks like ──────────────────────────────────────


def _self_signed(tmp_path, name):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / f"{name}.crt"
    key_path = tmp_path / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return str(cert_path), str(key_path)


@pytest.fixture
def tls(tmp_path):
    cert, key = _self_signed(tmp_path, "knovas-test")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    other_ca, _ = _self_signed(tmp_path, "some-other-ca")
    return context, cert, other_ca


def _tls_close_without_notify(conn):
    # SSLSocket.close() sends no close_notify: the client reads an EOF that
    # violates the protocol, the way a proxy or a crashed worker ends it.
    conn.close()


def _tls_close_cleanly(conn):
    conn.unwrap().close()


@pytest.mark.parametrize("behaviour", [_tls_close_without_notify, _tls_close_cleanly],
                         ids=["no-close-notify", "close-notify"])
def test_over_tls_a_connection_closed_after_the_request_leaves_the_outcome_open(
    serve, tls, behaviour
):
    context, cert, _ = tls
    server = serve(behaviour, tls_context=context)
    with pytest.raises(TenantPurgeOutcomeOpen):
        _client(f"https://127.0.0.1:{server.port}", verify=cert).delete_all_documents(TENANT)
    assert server.requests_seen == 1


def test_over_tls_a_200_is_complete(serve, tls):
    context, cert, _ = tls
    server = serve(lambda conn: conn.sendall(_http_answer(b"200 OK", b'{"status":"success"}')),
                   tls_context=context)
    assert _client(f"https://127.0.0.1:{server.port}",
                   verify=cert).delete_all_documents(TENANT) == {"status": "success"}


def test_over_tls_a_server_certificate_that_fails_verification_never_sent(serve, tls):
    context, _, other_ca = tls
    server = serve(lambda conn: None, tls_context=context)
    with pytest.raises(TenantPurgeFailed):
        _client(f"https://127.0.0.1:{server.port}", verify=other_ca).delete_all_documents(TENANT)
    assert server.requests_seen == 0
