"""The reference of Knovas Link's checks: the Alloy model's order (LinkVerifyMechanism), the first result for a
repeat also after expiry, and the write log (WB-21, WB-06, WB-25; SPEC-write-back -10, -21, -22, -23, -26)."""
from __future__ import annotations

from knovas_connector_kit.conformance.suite import EXPIRED_IAT, NOW, SERIAL, Brain
from knovas_connector_kit.example import make_harness
from knovas_connector_kit.permits import Signer, permit_id_unverified


def _setup():
    h = make_harness()
    brain = Brain(h.source)
    step = h.sample_steps()[0]
    prev = h.connector.handle(brain.preview([step]))
    return h, brain, step, prev["preview"]["read_versions"][0]["version"]


def test_refusals_follow_the_models_order():
    h, brain, step, v = _setup()
    gate = brain.gate(h.connector)
    # bad signature beats wrong site; wrong site beats mismatch; mismatch beats expiry
    job = brain.act([step], [v], signer=Signer(), site="1")
    assert gate.deliver(job)["code"] == "permit_bad_signature"
    job = brain.act([step], [v], site="1", iat=EXPIRED_IAT)
    job["args"]["steps"][0]["params"] = {"owner": "x"}
    assert gate.deliver(job)["code"] == "permit_wrong_site"
    job = brain.act([step], [v], iat=EXPIRED_IAT)
    job["args"]["steps"][0]["params"] = {"owner": "x"}
    assert gate.deliver(job)["code"] == "permit_mismatch"
    assert gate.deliver(brain.act([step], [v], iat=EXPIRED_IAT))["code"] == "permit_expired"
    assert h.writes(step["target"]) == 0


def test_a_repeat_after_expiry_gets_the_first_result():
    h, brain, step, v = _setup()
    job = brain.act([step], [v])
    gate = brain.gate(h.connector)
    first = gate.deliver(job)
    gate.clock = lambda: NOW + 10 * 3600                         # long after the permit's expiry (3 h)
    repeat = gate.deliver(job)
    assert first["status"] == "ok"
    assert repeat["repeat"] is True and repeat["code"] == "permit_used"
    assert repeat["receipts"] == first["receipts"]
    assert h.writes(step["target"]) == 1


def test_every_delivery_with_a_permit_is_in_the_write_log():
    h, brain, step, v = _setup()
    gate = brain.gate(h.connector)
    job = brain.act([step], [v])
    gate.deliver(job)
    gate.deliver(job)
    gate.deliver(brain.act([step], [v], site="7"))
    outcomes = [e["outcome"] for e in gate.log]
    assert outcomes == ["accepted", "executed", "repeated", "refused"]
    assert all(set(e) == {"permit_id", "job_id", "outcome", "code", "at"} for e in gate.log)
    assert SERIAL == "424242"


def test_every_refusal_is_in_the_write_log_also_before_the_permit_verified():
    """As Link logs them (verifier, Phase A, L2): a permit that did not verify under the id it names, unverified; a
    delivery that carried no readable permit as one line without an id."""
    h, brain, step, v = _setup()
    gate = brain.gate(h.connector)
    forged = brain.act([step], [v], signer=Signer())
    gate.deliver(forged)
    gate.deliver(dict(brain.act([step], [v]), permits=[]))
    gate.deliver(dict(brain.act([step], [v]), permits=["not-a-token"]))
    assert [(e["permit_id"], e["outcome"], e["code"]) for e in gate.log] == [
        (permit_id_unverified(forged["permits"][0]), "refused", "permit_bad_signature"),
        (None, "refused", "permit_missing"), (None, "refused", "permit_bad_signature")]
    assert permit_id_unverified(forged["permits"][0]) is not None and h.writes(step["target"]) == 0



def test_an_act_reaches_only_a_connector_enrolled_for_writing():
    """SS-1194, as Link's step 7: the reference gate refuses conformance_missing, writes nothing and logs the refusal
    when the connector did not pass every write property; the conformance suite's own gate does not check it (it runs
    a connector before the connector has passed)."""
    from knovas_connector_kit.conformance import WRITE_PROPERTIES
    from knovas_connector_kit.gate import LinkGate, write_enrolled

    h, brain, step, v = _setup()
    assert not write_enrolled(h.connector.declaration())
    strict = LinkGate(h.connector, brain.ring, tenant=brain.gate(h.connector).tenant, serial=SERIAL,
                      clock=lambda: NOW)
    job = brain.act([step], [v])
    refused = strict.deliver(job)
    assert (refused["status"], refused["code"]) == ("refused", "conformance_missing")
    assert h.writes(step["target"]) == 0
    assert [(e["outcome"], e["code"]) for e in strict.log] == [("refused", "conformance_missing")]
    assert brain.gate(h.connector).check_enrolment is False

    h.connector.passed = list(WRITE_PROPERTIES)
    assert write_enrolled(h.connector.declaration())
    assert strict.deliver(brain.act([step], [v]))["status"] == "ok"
    assert h.writes(step["target"]) == 1
