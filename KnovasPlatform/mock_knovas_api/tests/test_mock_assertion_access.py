"""BET-2026-12-llm-hosting: with MOCK_BROKER_KEY_DIR the mock checks a principal assertion as the Core does, and with
MOCK_ACCESS=groups its query returns a demo document only to an assertion holding one of the document's groups."""
from __future__ import annotations

import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

import testing

TENANT = "a6d0389e-718e-4b5d-b814-f17785393721"
KID = "test-kid"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.fixture
def broker(tmp_path, monkeypatch):
    key = ed25519.Ed25519PrivateKey.generate()
    (tmp_path / "broker_ed25519.kid").write_text(KID + "\n")
    (tmp_path / "broker_ed25519.pub").write_bytes(key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv("MOCK_BROKER_KEY_DIR", str(tmp_path))
    monkeypatch.setenv("MOCK_DEMO_CORPUS", "kanzlei")
    monkeypatch.setenv("MOCK_SEARCH", "words")
    monkeypatch.setenv("MOCK_ACCESS", "groups")

    def mint(groups=(), *, tid=TENANT, kid=KID, typ="knovas-principal+jws", lifetime=300, signer=key, jti=None):
        now = int(time.time())
        head = _b64(json.dumps({"alg": "EdDSA", "typ": typ, "kid": kid}).encode())
        body = _b64(json.dumps({"sub": "u-1", "tid": tid, "grp": sorted(groups), "rol": [], "iat": now,
                                "exp": now + lifetime, "jti": jti or _b64(str(time.time_ns()).encode())}).encode())
        return f"{head}.{body}.{_b64(signer.sign(f'{head}.{body}'.encode()))}"

    return mint


def _query(client, token, words="Seefeldstrasse Kuendigung Honorar Personalreglement Mandat"):
    body = {"Input": words, "limit": 50}
    if token is not None:
        body["principal_assertion"] = token
    return client.post("/secured/query", json=body, headers={"X-Knovas-Tenant": TENANT})


def _pointers(answer):
    return sorted(r["pointer"] for r in answer.get_json()["results"])


def _app():
    return testing.load_mock_app().test_client()


def test_a_person_of_mandate_sees_the_mandates_files_and_not_the_firms_own(broker):
    from app import KANZLEI_ACCESS, stable_id

    mandate = (stable_id("group", "Mandate"),)
    seen = _pointers(_query(_app(), broker(mandate)))
    assert "kanzlei/mandate/2026-0142/Mietvertrag_Seefeldstrasse_48.docx" in seen
    assert all(KANZLEI_ACCESS.get(p) in (None, mandate) for p in seen)


def test_without_a_group_only_unrestricted_documents_come_back(broker):
    from app import KANZLEI_ACCESS

    seen = _pointers(_query(_app(), broker()))
    assert all(p not in KANZLEI_ACCESS for p in seen)


@pytest.mark.parametrize("change", [
    {"tid": "0d6a3c6e-0000-4000-8000-00000000a001"}, {"kid": "other"}, {"typ": "knovas-dual+jws"},
    {"lifetime": 3600}, {"lifetime": -100},
    {"signer": ed25519.Ed25519PrivateKey.generate()},
])
def test_a_wrong_assertion_is_refused(broker, change):
    answer = _query(_app(), broker(**change))
    assert answer.status_code == 401 and answer.get_json()["error_code"] == "assertion_rejected"


def test_an_assertion_counts_once(broker):
    client = _app()
    token = broker()
    assert _query(client, token).status_code == 200
    assert _query(client, token).status_code == 401


def test_a_malformed_assertion_is_refused(broker):
    assert _query(_app(), "a.b.c").status_code == 401
