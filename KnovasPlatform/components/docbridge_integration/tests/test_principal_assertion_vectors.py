"""The Platform's signer and verifier against the shared vectors (SS-697 phase 2, SS-666, SA-03).

``tests/fixtures/principal_assertion_vectors.json`` is copied from KnowledgeBase (see the ``.SOURCE.md``
beside it). KnowledgeBase's verifier accepts a note only when it is signed exactly as the contract says; these
tests hold the Platform's own code to the same file:

- every accepted vector, re-signed by ``AssertionSigner.mint`` from the vector's claims, is byte for byte the
  vector's token, including the escaping of non-ASCII text as ``\\uXXXX``;
- the kid the Platform derives (``broker_key.derive_key_id``) is the vector's;
- ``AssertionVerifier`` accepts every vector within its lifetime with the vector's claims, and refuses it after;
- the refused entries the Platform's verifier is meant to refuse are refused.

``mint`` draws ``jti`` and reads the clock itself and takes neither as an argument; the test pins both
(``secrets.token_urlsafe`` and ``issued_at``) rather than changing how the Platform signs.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from identity import assertion
from identity.broker_key import derive_key_id

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RAW = (FIXTURES / "principal_assertion_vectors.json").read_bytes()
VECTORS = json.loads(RAW)
ACCEPTED = VECTORS["vectors"]
REFUSED = {r["name"]: r for r in VECTORS["refused"]}


def _private_pem(name: str) -> bytes:
    seed = bytes.fromhex(VECTORS[name]["private_key_seed_hex"])
    return ed25519.Ed25519PrivateKey.from_private_bytes(seed).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


@pytest.fixture
def clock(monkeypatch):
    def set_to(seconds: int) -> None:
        monkeypatch.setattr(assertion.time, "time", lambda: float(seconds))
    return set_to


def _verifier(names):
    return assertion.AssertionVerifier(
        {VECTORS[n]["kid"]: VECTORS[n]["public_key_pem"] for n in names})


def test_the_copy_is_the_pinned_source():
    source = (FIXTURES / "principal_assertion_vectors.SOURCE.md").read_text(encoding="utf-8")
    pinned = re.search(r"SHA-256 of the file: `([0-9a-f]{64})`", source).group(1)
    assert hashlib.sha256(RAW.replace(b"\r\n", b"\n")).hexdigest() == pinned
    assert VECTORS["schema"] == "knovas-principal-assertion-vectors/1"


def test_the_platform_constants_are_the_contracts():
    contract = VECTORS["contract"]
    assert contract["lifetime_seconds"] == {"platform": assertion.DEFAULT_LIFETIME_SECONDS,
                                            "maximum": assertion.MAX_LIFETIME_SECONDS}
    assert contract["clock_skew_seconds"] == assertion.CLOCK_SKEW_SECONDS


@pytest.mark.parametrize("name", ["test_key", "other_key"])
def test_the_platform_derives_each_keys_kid(name):
    assert derive_key_id(VECTORS[name]["public_key_pem"].encode("ascii")) == VECTORS[name]["kid"]


@pytest.mark.parametrize("vector", ACCEPTED, ids=lambda v: v["name"])
def test_mint_reproduces_every_vector_byte_for_byte(vector, monkeypatch):
    given = vector["input"]
    key = VECTORS[given["key"]]
    signer = assertion.AssertionSigner(_private_pem(given["key"]), key_id=key["kid"])
    monkeypatch.setattr(assertion.secrets, "token_urlsafe", lambda _n=None: given["jti"])
    token = signer.mint(subject=given["subject"], tenant=given["tenant_id"], groups=given["groups"],
                        roles=given["roles"], lifetime_seconds=given["lifetime"],
                        issued_at=given["iat"])
    assert token == vector["token"]
    header_b64, payload_b64, _ = token.split(".")
    assert assertion._unb64(header_b64).decode("ascii") == vector["header_json"]
    assert assertion._unb64(payload_b64).decode("ascii") == vector["payload_json"]


def test_non_ascii_is_escaped_not_sent_as_utf8(monkeypatch):
    """The question the vectors pin: json.dumps' default ensure_ascii, in both repositories."""
    vector = next(v for v in ACCEPTED if v["name"] == "non-ascii")
    assert "\\u00fc" in vector["payload_json"] and vector["payload_json"].isascii()
    test_mint_reproduces_every_vector_byte_for_byte(vector, monkeypatch)


@pytest.mark.parametrize("vector", ACCEPTED, ids=lambda v: v["name"])
@pytest.mark.parametrize("moment", ["accepted_at", "accepted_until"])
def test_the_platform_verifier_accepts_every_vector_within_its_lifetime(vector, moment, clock):
    check = vector["verify"]
    clock(check[moment])
    claims = _verifier(["test_key"]).verify(vector["token"], tenant=check["tenant_id"])
    expected = check["principal"]
    assert claims.subject == expected["subject"]
    assert claims.tenant == expected["tenant_id"]
    assert list(claims.groups) == expected["group_ids"]
    assert list(claims.roles) == expected["roles"]
    assert claims.jti == expected["jti"]
    assert claims.expires_at == expected["expires_at"]


@pytest.mark.parametrize("vector", ACCEPTED, ids=lambda v: v["name"])
def test_the_platform_verifier_refuses_every_vector_after_its_lifetime(vector, clock):
    check = vector["verify"]
    clock(check["refused_from"])
    with pytest.raises(assertion.ExpiredAssertionError):
        _verifier(["test_key"]).verify(vector["token"], tenant=check["tenant_id"])


@pytest.mark.parametrize("name", ["unregistered-key", "another-tenant", "expired"])
def test_the_platform_verifier_refuses_the_refused_entries(name, clock):
    entry = REFUSED[name]
    keys = entry["registered"][entry["tenant_id"]] if entry["tenant_id"] in entry["registered"] else []
    clock(entry["at"])
    with pytest.raises(assertion.InvalidAssertionError):
        _verifier(keys).verify(entry["token"], tenant=entry["tenant_id"])


def test_the_platform_signer_cannot_make_the_over_long_entry():
    """The cap is enforced where the Platform enforces it: at mint. Its verifier checks no lifetime (it is for
    the Platform's own tests); KnowledgeBase's verifier refuses this entry (T-SERVED-8)."""
    signer = assertion.AssertionSigner(_private_pem("test_key"), key_id=VECTORS["test_key"]["kid"])
    over = json.loads(assertion._unb64(REFUSED["over-long-lifetime"]["token"].split(".")[1]))
    with pytest.raises(ValueError):
        signer.mint(subject="p", tenant="t", groups=["g"], lifetime_seconds=over["exp"] - over["iat"])
