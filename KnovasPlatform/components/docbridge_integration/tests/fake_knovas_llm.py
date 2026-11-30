"""A fake of the language model Knovas hosts, for PMVP-26's tests: a real HTTPS server on 127.0.0.1 that requires a
client certificate, as the secured API's host does.

The other side (``POST /llm/v1/chat/completions``, ``GET /llm/v1/models``) is planned, not built, so the tests run
against this server and never against Knovas. It also answers ``POST /secured/query`` with ``hits``, so that one
server stands for the whole host the Platform talks to: the search goes to the Core with the person's assertion,
the generation to the language model without it, both over the same certificate.

``make_pki`` writes a small certificate authority, a server certificate for 127.0.0.1 and a client certificate whose
common name is the tenant's. ``FakeKnovasLlm`` records every request it gets: the method, the path, the headers, the
body and the common name of the client certificate the connection presented. ``real_client`` builds the real
``KnovasAPIClient`` on that certificate, pointed at the server. Nothing here reaches the network beyond 127.0.0.1.

This file is ASCII-only.
"""
from __future__ import annotations

import datetime
import ipaddress
import json
import ssl
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

TENANT = "0d6a3c6e-0000-4000-8000-00000000a001"
MODEL = "knovas-llm-v1"
CHAT_PATH = "/llm/v1/chat/completions"
MODELS_PATH = "/llm/v1/models"
QUERY_PATH = "/secured/query"


@dataclass(frozen=True)
class Pki:
    ca_cert: str
    server_cert: str
    server_key: str
    client_cert: str
    client_key: str


def make_pki(directory: Path, *, tenant: str = TENANT) -> Pki:
    """A certificate authority, a server certificate for 127.0.0.1 and a client certificate (CN = ``tenant``), as
    PEM files under ``directory``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)

    def name(common: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

    def usage(*, sign_certificates: bool) -> x509.KeyUsage:
        return x509.KeyUsage(digital_signature=not sign_certificates, content_commitment=False,
                             key_encipherment=False, data_encipherment=False, key_agreement=False,
                             key_cert_sign=sign_certificates, crl_sign=sign_certificates, encipher_only=False,
                             decipher_only=False)

    def write(stem: str, certificate: x509.Certificate, key: Any) -> tuple:
        cert_path, key_path = directory / f"{stem}.crt", directory / f"{stem}.key"
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                               serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        return str(cert_path), str(key_path)

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (x509.CertificateBuilder().subject_name(name("Fake Knovas CA")).issuer_name(name("Fake Knovas CA"))
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=400))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(usage(sign_certificates=True), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))

    def leaf(common: str, purpose: Any, alt: Optional[List[Any]] = None) -> tuple:
        key = ec.generate_private_key(ec.SECP256R1())
        builder = (x509.CertificateBuilder().subject_name(name(common)).issuer_name(ca.subject)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(minutes=5))
                   .not_valid_after(now + datetime.timedelta(days=400))
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(usage(sign_certificates=False), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                                  critical=False))
        if alt:
            builder = builder.add_extension(x509.SubjectAlternativeName(alt), critical=False)
        return builder.sign(ca_key, hashes.SHA256()), key

    ca_path, _ = write("ca", ca, ca_key)
    server_cert, server_key = write("server", *leaf(
        "127.0.0.1", ExtendedKeyUsageOID.SERVER_AUTH, [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]))
    client_cert, client_key = write("client", *leaf(tenant, ExtendedKeyUsageOID.CLIENT_AUTH))
    return Pki(ca_cert=ca_path, server_cert=server_cert, server_key=server_key, client_cert=client_cert,
               client_key=client_key)


@dataclass
class Answer:
    """What the fake answers on one route: a status and a JSON payload, or ``raw`` bytes instead; ``delay`` seconds
    before it answers."""

    status: int = 200
    payload: Any = None
    raw: Optional[bytes] = None
    delay: float = 0.0


@dataclass
class Received:
    method: str
    path: str
    headers: Dict[str, str]
    body: Any
    raw: bytes
    client_cn: Optional[str]


def chat_payload(content: str, *, prompt_tokens: Any = 1200, completion_tokens: Any = 180,
                 model: str = MODEL) -> Dict[str, Any]:
    """An answer of the chat route in the OpenAI shape."""
    return {"id": "chatcmpl-test", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": 0}}


def models_payload(*names: str) -> Dict[str, Any]:
    return {"object": "list", "data": [{"id": n, "object": "model"} for n in (names or (MODEL,))]}


@dataclass
class FakeKnovasLlm:
    """The server. ``chat``, ``models`` and ``hits`` are what it answers; ``requests`` is what it got."""

    pki: Pki
    chat: Answer = field(default_factory=lambda: Answer(payload=chat_payload("{\"no_answer\": true}")))
    models: Answer = field(default_factory=lambda: Answer(payload=models_payload()))
    hits: List[Dict[str, Any]] = field(default_factory=list)
    requests: List[Received] = field(default_factory=list)

    def __post_init__(self) -> None:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:  # nothing to stderr
                pass

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    body = None
                peer = self.connection.getpeercert() or {}
                common = next((value for group in peer.get("subject", ()) for key, value in group
                               if key == "commonName"), None)
                fake.requests.append(Received(method=self.command, path=self.path,
                                              headers={k.lower(): v for k, v in self.headers.items()},
                                              body=body, raw=raw, client_cn=common))
                if (self.command, self.path) == ("POST", CHAT_PATH):
                    answer = fake.chat
                elif (self.command, self.path) == ("GET", MODELS_PATH):
                    answer = fake.models
                elif (self.command, self.path) == ("POST", QUERY_PATH):
                    answer = Answer(payload={"status": "success", "results": fake.hits,
                                             "result_count": len(fake.hits)})
                else:
                    answer = Answer(status=404, payload={"status": "error", "error_code": "NOT_FOUND"})
                if answer.delay:
                    time.sleep(answer.delay)
                data = answer.raw if answer.raw is not None else json.dumps(answer.payload).encode("utf-8")
                try:
                    self.send_response(answer.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:  # the client gave up (a deadline test)
                    pass

            do_GET = do_POST = _serve  # noqa: N815

        class Server(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: Any, client_address: Any) -> None:  # a refused handshake is no noise
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.pki.server_cert, self.pki.server_key)
        context.load_verify_locations(self.pki.ca_cert)
        context.verify_mode = ssl.CERT_REQUIRED          # no client certificate, no connection
        self._server = Server(("127.0.0.1", 0), Handler)
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        # A short poll: stop() returns at once instead of after the default half second.
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02},
                                        daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"https://127.0.0.1:{self._server.server_address[1]}"

    def sent(self, path: str) -> List[Received]:
        return [r for r in self.requests if r.path == path]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class StubConfig:
    """What ``KnovasAPIClient`` reads of a config loader."""

    def __init__(self, values: Dict[str, Any]) -> None:
        self._values = dict(values)

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    def get_bool(self, key: str, default: bool = False) -> bool:
        return bool(self._values.get(key, default))

    def get_int(self, key: str, default: int = 0) -> int:
        return int(self._values.get(key, default))


def client_config(base_url: str, pki: Pki, **overrides: Any) -> Dict[str, Any]:
    values = {
        "api.base_url": base_url,
        "api.customer_id": TENANT,
        "api.cert_path": pki.client_cert,
        "api.key_path": pki.client_key,
        "api.ca_cert_path": pki.ca_cert,
        "api.cert_auto_renew_enabled": False,
        "api.rate_limit.requests_per_second": 0,
        "web.doc_fields.ui": "off",
    }
    values.update(overrides)
    return values


def real_client(server: FakeKnovasLlm, pki: Optional[Pki] = None, **overrides: Any) -> Any:
    """The real ``KnovasAPIClient`` on the tenant's certificate, pointed at ``server``."""
    from knovas_client import KnovasAPIClient

    return KnovasAPIClient(config_loader=StubConfig(client_config(server.base_url, pki or server.pki, **overrides)))
