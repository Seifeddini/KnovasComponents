#!/usr/bin/env python3
"""Give each demo tenant's local Agents broker its own certificate (a service certificate, DEC-0088).

    python3 broker_cert.py issue [quarzfels] [arvenhof]     # asks for your Knovas employee e-mail and password
    python3 broker_cert.py show                             # what is on disk; no login, no request

Why: under `brokered` the Core refuses a tenant-certificate request without a signed note, and it counts a thread
grant only over a certificate that nothing but the broker holds (DEC-0099; KnowledgeBase release page of 12 Dec,
step 12.7). Today the local Agents broker shares the Platform's certificate. `issue` does step 12.7.2 for the two
demo tenants: a new key and CSR on this machine, `POST /sign_certificate` and
`PUT /admin/clients/<tenant>/certificates/<serial>/service-access-groups` with the tenant's everyone group, through
a port-forward to internal-api on AKS (an admin JWT is refused on the public address). The key never leaves this
machine. A tenant that already has ~/agents-broker/<name>/broker.crt is not issued again.

It prints the line for PRINCIPAL_DELEGATION_HOLDERS (also written to run/delegation_holders.txt). Nothing is
installed into the Agents run folders and nothing is restarted.
"""
from __future__ import annotations

import getpass
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
AKS = os.environ.get("AKS", "knovas-prod-aks")
NS = os.environ.get("NS", "knovas-prod")
PORT = int(os.environ.get("BROKER_CERT_PORT", "15000"))
OUT = Path(os.environ.get("BROKER_CERT_DIR", str(Path.home() / "agents-broker")))
VALID_DAYS = 90


def call(method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def plan(name: str) -> dict:
    return yaml.safe_load((HERE / f"{name}.yaml").read_text(encoding="utf-8"))


def serial_of(crt: Path) -> int:
    from cryptography import x509
    return x509.load_pem_x509_certificate(crt.read_bytes()).serial_number


def holders(names: list[str]) -> str:
    return ",".join(f"{plan(n)['tenant']}:{serial_of(OUT / n / 'broker.crt')}" for n in names
                    if (OUT / n / "broker.crt").is_file())


def show() -> int:
    names = [n for n in ("quarzfels", "arvenhof") if (OUT / n / "broker.crt").is_file()]
    for n in names:
        print(f"{n}: {OUT / n / 'broker.crt'}  serial {serial_of(OUT / n / 'broker.crt')}")
    print(f'PRINCIPAL_DELEGATION_HOLDERS: "{holders(names)}"' if names else "no broker certificate on disk yet")
    return 0


def issue(names: list[str]) -> int:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    forward = subprocess.Popen(["kubectl", "--context", AKS, "-n", NS, "port-forward", "deploy/internal-api",
                                f"{PORT}:5000"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            try:
                socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.5)
        else:
            print("STOP: no port-forward to internal-api (kubectl context, VPN?)", file=sys.stderr)
            return 1
        email = input("Knovas employee e-mail: ").strip()
        status, body = call("POST", "/generate_emp_jwt", {"email": email, "password": getpass.getpass("Password: ")})
        token = (body.get("data") or {}).get("jwt")
        if status != 200 or not token:
            print(f"STOP: login refused (HTTP {status}); nothing was issued", file=sys.stderr)
            return 1
        for n in names:
            p = plan(n)
            tenant, everyone = p["tenant"], p["special_groups"]["everyone"]
            folder = OUT / n
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            crt, key = folder / "broker.crt", folder / "broker.key"
            if not crt.is_file():
                private = ec.generate_private_key(ec.SECP256R1())
                csr = (x509.CertificateSigningRequestBuilder()
                       .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "agents-broker")]))
                       .sign(private, hashes.SHA256()))
                fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
                status, body = call("POST", "/sign_certificate", token=token, body={
                    "csr": csr.public_bytes(serialization.Encoding.PEM).decode(), "customer_id": tenant,
                    "validity_days": VALID_DAYS})
                data = body.get("data") or body
                if status not in (200, 201) or not data.get("certificate"):
                    key.unlink()
                    print(f"STOP: {n}: sign_certificate HTTP {status} {body.get('error_code') or ''}", file=sys.stderr)
                    return 1
                crt.write_text(data["certificate"], encoding="utf-8")
                if data.get("certificate_chain"):
                    chain = data["certificate_chain"]
                    (folder / "chain.pem").write_text(chain if isinstance(chain, str) else "".join(chain), encoding="utf-8")
                print(f"{n}: certificate issued, valid {VALID_DAYS} days")
            serial = serial_of(crt)
            status, body = call("PUT", f"/admin/clients/{tenant}/certificates/{serial}/service-access-groups",
                                token=token, body={"access_groups": [everyone]})
            if status != 200:
                print(f"STOP: {n}: service groups HTTP {status} {body.get('error_code') or ''}", file=sys.stderr)
                return 1
            print(f"{n}: serial {serial} acts with the everyone group when it sends no note")
        line = holders(["quarzfels", "arvenhof"])
        (HERE / "run").mkdir(exist_ok=True)
        (HERE / "run" / "delegation_holders.txt").write_text(line + "\n", encoding="utf-8")
        print(f'\nPRINCIPAL_DELEGATION_HOLDERS: "{line}"')
        print("Next: tell Claude in the thread; the line goes into KnowledgeBase PR 705.")
        return 0
    finally:
        forward.terminate()


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["show"]:
        sys.exit(show())
    if args[:1] == ["issue"] and all(a in ("quarzfels", "arvenhof") for a in args[1:]):
        sys.exit(issue(args[1:] or ["quarzfels", "arvenhof"]))
    print(__doc__)
    sys.exit(2)
