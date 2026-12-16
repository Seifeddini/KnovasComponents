"""Signed components (BB-01; builder.signed): from the name over the key to the traffic in «Datenflüsse».

Every case runs on the store in memory and, where one is reachable, on PostgreSQL (always in CI)."""
import base64
import datetime as dt
import json
import secrets
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from builder import signed
from builder_harness import MemorySecrets, MemoryWorkspaceStore, StandInUser, make_app
from conftest import platform_db_reachable
from signed_memory import MemorySignedStore

TENANT = "t-1"
API = "/api/connectors/v1/signed"
PEOPLE = "/builder/api/signed-components"


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Component:
    """What the SDK does, in Python."""

    def __init__(self, http, made):
        self.http, self.signature, self.token = http, made["signature"], made["token"]
        self.key = Ed25519PrivateKey.generate()
        self.public = b64(self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))

    def post(self, what, body, *, at=None, nonce=None, sign_path=None, sent=None, **headers):
        raw = json.dumps(body).encode()
        stamp, nonce = str(int(at or time.time())), nonce or secrets.token_urlsafe(18)
        signature = self.key.sign(signed.signing_input(self.signature, "POST", sign_path or f"{API}/{what}", stamp,
                                                       nonce, raw))
        return self.http.post(f"{API}/{what}", data=sent if sent is not None else raw, content_type="application/json",
                              headers={"X-Knovas-Component": self.signature, "X-Knovas-Timestamp": stamp,
                                       "X-Knovas-Nonce": nonce, "X-Knovas-Signature": b64(signature), **headers})

    def register(self, **kw):
        return self.post("register", {"token": self.token, "public_key": self.public}, **kw)

    def call(self, source="bexio", target="ingest-worker", size=1200, ok=True, **kw):
        return self.post("calls", {"source": source, "target": target, "bytes": size, "duration_ms": 12, "ok": ok}, **kw)


@pytest.fixture(params=["memory", "postgres"])
def world(request, monkeypatch):
    monkeypatch.setenv("BUILDER_SIGNED_COMPONENTS", "true")
    admin = StandInUser({"admin"}, "Ada Admin")
    if request.param == "postgres":
        if not platform_db_reachable():
            pytest.skip("No PostgreSQL")
        from builder.signed_store import SignedComponentStore

        admin.id = request.getfixturevalue("identity_repo").create(
            email="ada@example.org", display_name="Ada Admin", password="korrektes-pferd-batterie").id
        store = SignedComponentStore(request.getfixturevalue("platform_db"))
    else:
        store = MemorySignedStore()
    allowed = {"manage": True}
    app = make_app(admin, MemoryWorkspaceStore(), tenant=TENANT, component_secrets=MemorySecrets(), signed_store=store,
                   may_manage=lambda user_id: allowed["manage"] and user_id == str(admin.id))
    return {"http": app.test_client(), "store": store, "gate": app.extensions["builder_gate"], "admin": admin,
            "allowed": allowed}


def make(world, name="bexio-invoice-sync"):
    answer = world["http"].post(PEOPLE, json={"name": name, "purpose": "Rechnungen aus Bexio"})
    assert answer.status_code == 201, answer.get_json()
    return answer.get_json()


def shown(world):
    return world["http"].get(PEOPLE).get_json()["components"]


def live(world):
    c = Component(world["http"], make(world))
    assert c.register().status_code == 200
    return c


def test_from_the_name_to_the_traffic(world):
    made = make(world)
    assert signed.SIGNATURE_ID.fullmatch(made["signature"]) and made["token"].startswith("kcs_")
    assert shown(world)[0]["state"] == "pending"
    c = Component(world["http"], made)
    assert c.register().get_json() == {"name": "bexio-invoice-sync", "signature": made["signature"]}
    assert shown(world)[0]["state"] == "registered"
    assert c.call(size=1000).status_code == 201
    assert c.call(size=500, ok=False, source=None).status_code == 201
    row = shown(world)[0]
    assert (row["state"], row["requests"], row["errors"], row["bytes"]) == ("live", 2, 1, 1500)
    assert [(h["direction"], h["peer"], h["requests"], h["bytes"]) for h in row["hops"]] == [
        ("in", "bexio", 1, 1000), ("out", "ingest-worker", 2, 1500)]
    assert [(k["source"], k["ok"]) for k in row["calls"]] == [(None, False), ("bexio", True)]
    assert row["first_seen_at"] <= row["last_seen_at"]


def test_no_secret_and_no_key_is_shown_again(world):
    c = live(world)
    text = world["http"].get(PEOPLE).get_data(as_text=True)
    assert c.token not in text and c.public not in text and "token_hash" not in text


class TestTheKey:
    def test_the_token_works_once(self, world):
        c = live(world)
        thief = Component(world["http"], {"signature": c.signature, "token": c.token})
        assert thief.register().status_code == 401
        assert thief.call().status_code == 401 and c.call().status_code == 201

    def test_a_lost_answer_can_be_asked_again(self, world):
        c = live(world)
        assert c.register().status_code == 200

    def test_a_wrong_or_expired_token(self, world):
        c = Component(world["http"], make(world))
        good, c.token = c.token, "kcs_wrong"
        assert c.register().get_json()["code"] == "bad_token"
        c.token = good
        row = world["store"].by_signature(TENANT, c.signature)
        past = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat()
        world["store"].renew(TENANT, row["id"], token_hash=row["token_hash"], token_expires_at=past)
        assert c.register().get_json()["code"] == "token_expired"

    def test_the_private_half_must_be_held(self, world):
        c = Component(world["http"], make(world))
        c.public = Component(world["http"], {"signature": c.signature, "token": ""}).public    # someone else's key
        assert c.register().get_json()["code"] == "bad_signature"

    def test_a_new_token_ends_the_old_key(self, world):
        c = live(world)
        renewed = world["http"].post(f"{PEOPLE}/{shown(world)[0]['id']}/renew").get_json()
        assert renewed["signature"] == c.signature and c.call().status_code == 401
        again = Component(world["http"], renewed)
        assert again.register().status_code == 200 and again.call().status_code == 201

    def test_revoke_then_delete(self, world):
        c = live(world)
        at = f"{PEOPLE}/{shown(world)[0]['id']}"
        assert world["http"].post(at + "/delete").status_code == 409
        assert world["http"].post(at + "/revoke").status_code == 200
        assert c.call().status_code == 401 and c.register().status_code == 401
        assert world["http"].post(at + "/renew").status_code == 404
        assert world["http"].post(at + "/delete").status_code == 200 and shown(world) == []


class TestAReport:
    def test_a_changed_body_or_path_is_refused(self, world):
        c = live(world)
        forged = json.dumps({"source": "bexio", "target": "x", "bytes": 9, "duration_ms": 1, "ok": True})
        assert c.call(sent=forged).status_code == 401
        assert c.call(sign_path=f"{API}/register").status_code == 401
        assert c.call(**{"X-Knovas-Signature": "AA"}).status_code == 401
        assert shown(world)[0]["requests"] == 0

    def test_a_repeated_report_counts_once(self, world):
        c = live(world)
        nonce, at = secrets.token_urlsafe(18), time.time()
        assert c.call(nonce=nonce, at=at).status_code == 201
        assert c.call(nonce=nonce, at=at).get_json()["code"] == "repeated"
        assert (shown(world)[0]["requests"], shown(world)[0]["hops"][0]["requests"]) == (1, 1)

    @pytest.mark.parametrize("off,status", [(-290, 201), (-320, 401), (320, 401)])
    def test_its_time(self, world, off, status):
        assert live(world).call(at=time.time() + off).status_code == status

    @pytest.mark.parametrize("change", [
        {"source": "Mandat Müller.pdf"}, {"target": "a/b"}, {"source": None, "target": None}, {"size": -1},
        {"size": True}, {"size": 1.5}, {"size": signed.MAX_BYTES + 1}, {"ok": "yes"}, {"target": 7}])
    def test_what_does_not_fit_is_not_kept(self, world, change):
        assert live(world).call(**change).status_code == 400
        assert shown(world)[0]["requests"] == 0

    def test_too_many_peers(self, world, monkeypatch):
        monkeypatch.setattr(signed, "MAX_PEERS", 3)
        c = live(world)
        assert c.call(target="a").status_code == 201 and c.call(target="b").status_code == 201
        assert c.call(target="c").get_json()["code"] == "too_many_peers"
        row = shown(world)[0]
        assert (row["requests"], len(row["hops"]), len(row["calls"])) == (2, 3, 2)

    def test_a_large_body(self, world):
        assert live(world).post("calls", {"x": "y" * signed.MAX_BODY}).status_code == 413


class TestWhoMayCreate:
    def test_names(self, world):
        make(world)
        for name, status in (("bexio-invoice-sync", 409), ("Bexio Sync", 400), ("", 400), ("a" * 62, 400)):
            assert world["http"].post(PEOPLE, json={"name": name}).status_code == status

    def test_what_it_is_and_which_way_it_goes(self, world):
        make(world)
        assert (shown(world)[0]["layer"], shown(world)[0]["flow"]) == ("backend", "in")
        said = {"name": "a-portal", "layer": "frontend", "flow": "out"}
        assert world["http"].post(PEOPLE, json=said).status_code == 201
        assert (shown(world)[0]["layer"], shown(world)[0]["flow"]) == ("frontend", "out")
        for wrong in ({"layer": "middle"}, {"flow": "both"}, {"layer": ["frontend"]}):
            assert world["http"].post(PEOPLE, json={"name": "b", **wrong}).status_code == 400

    def test_only_who_manages(self, world):
        world["gate"].user = StandInUser({"builder_publisher"})
        assert world["http"].get(PEOPLE).status_code == 403
        assert world["http"].post(PEOPLE, json={"name": "x"}).status_code == 403
        assert world["http"].post(PEOPLE + "/mcp-key").status_code == 403

    def test_the_mcp_key(self, world):
        def create(key, name="jira-webhook-intake"):
            return world["http"].post(API + "/components", json={"name": name, "purpose": "Tickets"},
                                      headers={"Authorization": f"Bearer {key}"})

        key = world["http"].post(PEOPLE + "/mcp-key").get_json()["key"]
        made = create(key)
        assert made.status_code == 201 and shown(world)[0]["channel"] == "mcp"
        assert Component(world["http"], made.get_json()).register().status_code == 200
        world["allowed"]["manage"] = False                       # its owner lost the role
        assert create(key, "b").status_code == 401
        world["allowed"]["manage"] = True
        newer = world["http"].post(PEOPLE + "/mcp-key").get_json()["key"]
        assert create(key, "b").status_code == 401 and create(newer, "b").status_code == 201
        assert world["http"].post(PEOPLE + "/mcp-key/revoke").get_json()["revoked"] is True
        assert create(newer, "c").status_code == 401 and create("", "c").status_code == 401


def test_switched_off_there_is_nothing(world, monkeypatch):
    c = live(world)
    monkeypatch.setenv("BUILDER_SIGNED_COMPONENTS", "false")
    assert c.call().status_code == 404 and c.register().status_code == 404
    assert world["http"].get(PEOPLE).status_code == 404 and world["http"].post(PEOPLE, json={"name": "x"}).status_code == 404


def test_another_tenants_component_is_unknown(world):
    c = live(world)
    assert world["store"].by_signature("t-2", c.signature) is None and world["store"].list("t-2") == []
