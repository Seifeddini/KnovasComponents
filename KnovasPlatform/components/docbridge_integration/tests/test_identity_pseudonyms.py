"""PMVP-26: a person's pseudonym towards the hosted language model, and the way back for an administrator
(identity/pseudonyms.py).

The pseudonym (HMAC-SHA256 of the person's id under the installation's secret, lower-case hex: the same for one
person, different for two), the secret (32 bytes, made once, sealed in the settings' table, not an entry of the
registry, never shown, never replaced, not even by two workers at once or when it no longer opens), and ``resolve``:
administrators only, every person compared in constant time, no table of pseudonyms beside people, and one audit row
for every way a call can end: found, not found, refused, aborted and error. When that row cannot be written, no
result is given.

On the test database. This file is ASCII-only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import uuid

import psycopg
import pytest
from cryptography.fernet import Fernet

import platform_settings as ps
from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable
from identity import audit, pseudonyms
from identity.pseudonyms import (ABORTED, ERROR, FOUND, NOT_FOUND, REFUSED, RESOLVE_ACTION, SECRET_KEY,
                                 AuditNotWritten, PseudonymSecret, PseudonymUnavailable, is_pseudonym,
                                 pseudonym_for, pseudonym_of, record_aborted, resolve)

pytestmark = pytest.mark.skipif(not platform_db_reachable(), reason="No PostgreSQL at the identity test DSN")

PASSWORD = "korrektes-pferd-batterie"
SECRET = bytes(range(32))


@pytest.fixture
def box():
    return ps.SecretBox(Fernet.generate_key().decode())


@pytest.fixture
def people(identity_repo):
    def person(email, name, role):
        user = identity_repo.create(email=email, display_name=name, password=PASSWORD)
        identity_repo.grant_role(user.id, role)
        return identity_repo.get(user.id)

    return {"admin": person("chef@kanzlei.ch", "Chef", "admin"),
            "mia": person("mia@kanzlei.ch", "Mia Muster", "member"),
            "tom": person("tom@kanzlei.ch", "Tom Test", "member")}


def _resolve_rows(conn):
    return [dict(row) for row in audit.recent(conn, action=RESOLVE_ACTION, limit=100)][::-1]


def _secret_rows(conn):
    return conn.execute("SELECT tenant, value, secret, updated_by FROM platform_settings WHERE key = %s",
                        (SECRET_KEY,)).fetchall()


# --- the pseudonym ------------------------------------------------------------------------------------


def test_the_pseudonym_is_the_hmac_of_the_persons_id_as_lower_case_hex():
    person = uuid.UUID("44444444-4444-4444-4444-444444444444")
    expected = hmac.new(SECRET, b"44444444-4444-4444-4444-444444444444", hashlib.sha256).hexdigest()
    assert pseudonym_of(SECRET, person) == expected
    assert pseudonym_of(SECRET, str(person)) == expected
    assert pseudonym_of(SECRET, str(person).upper()) == expected          # the id's canonical text goes in
    assert len(expected) == 64 and expected == expected.lower() and is_pseudonym(expected)


def test_one_person_always_has_the_same_pseudonym_and_two_people_different_ones():
    one, other = uuid.uuid4(), uuid.uuid4()
    assert pseudonym_of(SECRET, one) == pseudonym_of(SECRET, one)
    assert pseudonym_of(SECRET, one) != pseudonym_of(SECRET, other)
    assert pseudonym_of(SECRET, one) != pseudonym_of(bytes(32), one)      # another installation, another pseudonym


@pytest.mark.parametrize("secret", [b"", b"kurz", bytes(31), bytes(33), "x" * 32, None])
def test_a_secret_that_is_not_32_bytes_makes_no_pseudonym(secret):
    with pytest.raises(ValueError):
        pseudonym_of(secret, uuid.uuid4())


def test_a_person_without_an_id_has_no_pseudonym():
    for bad in ("mia@kanzlei.ch", "", None, 4711):
        with pytest.raises((ValueError, TypeError, AttributeError)):
            pseudonym_of(SECRET, bad)


@pytest.mark.parametrize("text, good", [("ab" * 32, True), ("AB" * 32, False), ("ab" * 31, False),
                                        ("ab" * 33, False), ("zz" * 32, False), ("", False), (None, False)])
def test_the_form_of_a_pseudonym(text, good):
    assert is_pseudonym(text) is good


# --- the secret ---------------------------------------------------------------------------------------


def test_the_secret_is_made_once_sealed_and_audited(platform_db, box):
    store = PseudonymSecret(platform_db, box)
    assert store.read() is None and _secret_rows(platform_db) == []
    secret = store.ensure()
    assert isinstance(secret, bytes) and len(secret) == 32 and secret != bytes(32)
    ((tenant, value, sealed, updated_by),) = _secret_rows(platform_db)
    assert (tenant, value, updated_by) == ("", None, None)
    stored = bytes(sealed)
    assert secret not in stored and secret.hex().encode() not in stored      # sealed, not as it is
    assert box.open(stored) == secret.hex()
    assert store.ensure() == secret and store.read() == secret              # the same, every time
    assert len(_secret_rows(platform_db)) == 1
    rows = [r for r in audit.recent(platform_db, action="settings.changed") if r["target_id"] == SECRET_KEY]
    assert len(rows) == 1 and rows[0]["detail"] == {"key": SECRET_KEY, "tenant": "", "old": None,
                                                    "new": ps.SECRET_SET}
    assert secret.hex() not in json.dumps(rows[0]["detail"])


def test_two_secrets_of_two_installations_differ(platform_db, box):
    first = PseudonymSecret(platform_db, box).ensure()
    platform_db.execute("DELETE FROM platform_settings WHERE key = %s", (SECRET_KEY,))
    assert PseudonymSecret(platform_db, box).ensure() != first


def test_the_secret_is_not_an_entry_of_the_registry_and_no_page_shows_or_changes_it(platform_db, box, people,
                                                                                    tmp_path):
    assert SECRET_KEY not in ps.REGISTRY
    secret = PseudonymSecret(platform_db, box).ensure()

    class _Config:
        config_path = None

        def get(self, key, default=None):
            return default

    resolver = ps.Resolver(_Config(), tenant="tenant-a", store=lambda: ps.SettingStore(platform_db), environ={},
                           box=box)
    shown = json.dumps(resolver.entries())
    assert SECRET_KEY not in shown and secret.hex() not in shown
    for value in ("ein-anderes-geheimnis", None):
        with pytest.raises(ps.SettingError):
            resolver.save(people["admin"], {SECRET_KEY: value}, roles=("admin",))
    assert PseudonymSecret(platform_db, box).read() == secret


def test_two_workers_at_once_end_with_one_secret(platform_db, box):
    schema = platform_db.execute("SELECT current_schema()").fetchone()[0]
    found, errors = [], []
    start = threading.Barrier(6)

    def worker():
        try:
            with psycopg.connect(PLATFORM_DB_TEST_DSN, autocommit=True) as conn:
                conn.execute(f'SET search_path TO "{schema}"')
                start.wait(timeout=10)
                found.append(PseudonymSecret(conn, box).ensure())
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == [] and len(found) == 6 and len(set(found)) == 1
    assert len(_secret_rows(platform_db)) == 1
    created = [r for r in audit.recent(platform_db, action="settings.changed") if r["target_id"] == SECRET_KEY]
    assert len(created) == 1


def test_a_secret_that_no_longer_opens_is_an_error_and_is_never_replaced(platform_db, box):
    PseudonymSecret(platform_db, box).ensure()
    before = _secret_rows(platform_db)
    other = ps.SecretBox(Fernet.generate_key().decode())                    # the installation's key changed
    for call in (PseudonymSecret(platform_db, other).read, PseudonymSecret(platform_db, other).ensure,
                 lambda: pseudonym_for(platform_db, other, uuid.uuid4())):
        with pytest.raises(PseudonymUnavailable) as caught:
            call()
        assert caught.value.reason == "not_readable"
    assert [(t, v, bytes(s), u) for t, v, s, u in _secret_rows(platform_db)] == \
           [(t, v, bytes(s), u) for t, v, s, u in before]


def test_without_the_installations_settings_key_no_secret_is_made(platform_db):
    for no_box in (ps.SecretBox(None), None):
        with pytest.raises(PseudonymUnavailable) as caught:
            PseudonymSecret(platform_db, no_box).ensure()
        assert caught.value.reason == "no_settings_key"
    assert _secret_rows(platform_db) == []


def test_a_stored_value_that_is_not_32_bytes_is_not_used(platform_db, box):
    platform_db.execute("INSERT INTO platform_settings (tenant, key, secret) VALUES ('', %s, %s)",
                        (SECRET_KEY, box.seal("kein-hex")))
    with pytest.raises(PseudonymUnavailable):
        PseudonymSecret(platform_db, box).ensure()
    assert box.open(bytes(_secret_rows(platform_db)[0][2])) == "kein-hex"    # left as it was


def test_the_pseudonym_of_a_person_is_stable_across_calls_and_connections(platform_db, box, people):
    first = pseudonym_for(platform_db, box, people["mia"].id)
    schema = platform_db.execute("SELECT current_schema()").fetchone()[0]
    with psycopg.connect(PLATFORM_DB_TEST_DSN, autocommit=True) as other:
        other.execute(f'SET search_path TO "{schema}"')
        assert pseudonym_for(other, box, people["mia"].id) == first
    assert pseudonym_for(platform_db, box, people["tom"].id) != first
    assert first == pseudonym_of(PseudonymSecret(platform_db, box).read(), people["mia"].id)


def test_making_a_pseudonym_logs_neither_it_nor_the_person_nor_the_secret(platform_db, box, people, caplog):
    caplog.set_level(logging.DEBUG)
    made = pseudonym_for(platform_db, box, people["mia"].id)
    secret = PseudonymSecret(platform_db, box).read()
    for hidden in (made, str(people["mia"].id), "mia@kanzlei.ch", "Mia Muster", secret.hex()):
        assert hidden not in caplog.text


def test_no_table_keeps_a_pseudonym_beside_a_person(platform_db, box, people):
    """Making pseudonyms stores nothing but the sealed secret: no row of any table holds one."""
    made = [pseudonym_for(platform_db, box, person.id) for person in people.values()]
    schema = platform_db.execute("SELECT current_schema()").fetchone()[0]
    tables = [r[0] for r in platform_db.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'",
        (schema,))]
    assert "assistant_usage" in tables
    for table in tables:
        rows = platform_db.execute(f'SELECT row_to_json(t)::text FROM "{table}" t').fetchall()
        for (text,) in rows:
            for pseudonym in made:
                assert pseudonym not in text, table


# --- resolve: found and not found ---------------------------------------------------------------------


def test_an_administrator_finds_the_person_and_the_call_is_in_the_audit_log(platform_db, box, people, caplog):
    caplog.set_level(logging.DEBUG)
    mia = people["mia"]
    wanted = pseudonym_for(platform_db, box, mia.id)
    resolution = resolve(platform_db, box, actor=people["admin"], pseudonym=wanted)
    assert resolution.result == FOUND
    assert (resolution.person.id, resolution.person.display_name, resolution.person.email) == (
        mia.id, "Mia Muster", "mia@kanzlei.ch")
    (row,) = _resolve_rows(platform_db)
    assert (row["action"], row["outcome"], row["actor_user_id"], row["actor_email"]) == (
        RESOLVE_ACTION, "ok", people["admin"].id, "chef@kanzlei.ch")                    # who
    assert row["occurred_at"] is not None                                               # when
    assert row["detail"] == {"result": "found", "pseudonym": wanted}                    # which, with which result
    # The row does not name the person found: the audit log is no table of pseudonyms beside people.
    assert str(mia.id) not in json.dumps(row, default=str) and "mia@kanzlei.ch" not in json.dumps(row, default=str)
    for hidden in (wanted, str(mia.id), "mia@kanzlei.ch", "Mia Muster"):
        assert hidden not in caplog.text


def test_every_person_is_found_by_their_own_pseudonym(platform_db, box, people):
    for person in people.values():
        found = resolve(platform_db, box, actor=people["admin"], pseudonym=pseudonym_for(platform_db, box, person.id))
        assert found.result == FOUND and found.person.id == person.id


def test_a_pasted_pseudonym_in_capitals_with_spaces_is_read(platform_db, box, people):
    wanted = pseudonym_for(platform_db, box, people["tom"].id)
    found = resolve(platform_db, box, actor=people["admin"], pseudonym=f"  {wanted.upper()}\n")
    assert found.result == FOUND and found.person.id == people["tom"].id
    assert _resolve_rows(platform_db)[0]["detail"]["pseudonym"] == wanted


def test_a_pseudonym_nobody_has_is_not_found_and_the_call_is_in_the_audit_log(platform_db, box, people):
    pseudonym_for(platform_db, box, people["mia"].id)                     # the secret exists
    unknown = pseudonym_of(bytes(32), people["mia"].id)                   # another installation's
    resolution = resolve(platform_db, box, actor=people["admin"], pseudonym=unknown)
    assert (resolution.result, resolution.person) == (NOT_FOUND, None)
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"]) == ("ok", people["admin"].id)
    assert row["detail"] == {"result": "not_found", "pseudonym": unknown}


def test_before_any_pseudonym_was_made_nothing_is_found_and_no_secret_is_made(platform_db, box, people):
    resolution = resolve(platform_db, box, actor=people["admin"], pseudonym="ab" * 32)
    assert resolution.result == NOT_FOUND and _secret_rows(platform_db) == []
    assert _resolve_rows(platform_db)[0]["detail"] == {"result": "not_found", "pseudonym": "ab" * 32}


def test_a_removed_person_is_no_longer_found(platform_db, box, people):
    wanted = pseudonym_for(platform_db, box, people["tom"].id)
    platform_db.execute("DELETE FROM users WHERE id = %s", (people["tom"].id,))
    assert resolve(platform_db, box, actor=people["admin"], pseudonym=wanted).result == NOT_FOUND


def test_every_person_is_compared_whoever_matches(platform_db, box, people, monkeypatch):
    """Constant time: one ``hmac.compare_digest`` per person, the first match does not end the loop."""
    compared = []
    real = hmac.compare_digest

    def counting(a, b):
        compared.append(1)
        return real(a, b)

    monkeypatch.setattr(pseudonyms.hmac, "compare_digest", counting)
    everyone = platform_db.execute("SELECT count(*) FROM users").fetchone()[0]
    first = platform_db.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
    for wanted in (pseudonym_for(platform_db, box, first), pseudonym_of(bytes(32), first)):
        compared.clear()
        resolve(platform_db, box, actor=people["admin"], pseudonym=wanted)
        assert len(compared) == everyone >= 3


# --- resolve: refused, aborted, error -----------------------------------------------------------------


class _Spy:
    """A connection that passes everything on and remembers the statements."""

    def __init__(self, conn, fail=None):
        self._conn, self.fail, self.statements = conn, fail, []

    def execute(self, sql, *args, **kwargs):
        self.statements.append(" ".join(str(sql).split()))
        if self.fail is not None and self.fail in str(sql):
            raise RuntimeError(f"the database said no: {sql}")
        return self._conn.execute(sql, *args, **kwargs)

    def transaction(self, *args, **kwargs):
        return self._conn.transaction(*args, **kwargs)


def test_someone_who_is_not_an_administrator_is_refused_and_the_call_is_in_the_audit_log(platform_db, box, people):
    mia, tom = people["mia"], people["tom"]
    wanted = pseudonym_for(platform_db, box, tom.id)
    spy = _Spy(platform_db)
    resolution = resolve(spy, box, actor=mia, pseudonym=wanted)
    assert (resolution.result, resolution.person) == (REFUSED, None)
    assert [s.split(" ", 2)[:2] for s in spy.statements] == [["INSERT", "INTO"]]        # the audit row, nothing read
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"], row["actor_email"]) == ("denied", mia.id, "mia@kanzlei.ch")
    assert row["detail"] == {"result": "refused", "pseudonym": wanted}


def test_nobody_signed_in_is_refused_too(platform_db, box, people):
    resolution = resolve(platform_db, box, actor=None, pseudonym="ab" * 32)
    assert resolution.result == REFUSED
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"]) == ("denied", None)


@pytest.mark.parametrize("typed", ["", "mia@kanzlei.ch", "ab" * 31, "ab" * 33, "zz" * 32, "x" * 500, None, 4711,
                                   "44444444-4444-4444-4444-444444444444"])
def test_a_text_that_is_not_a_pseudonym_aborts_and_the_call_is_in_the_audit_log(platform_db, box, people, typed):
    pseudonym_for(platform_db, box, people["mia"].id)
    spy = _Spy(platform_db)
    resolution = resolve(spy, box, actor=people["admin"], pseudonym=typed)
    assert (resolution.result, resolution.reason, resolution.person) == (ABORTED, "not_a_pseudonym", None)
    assert len(spy.statements) == 1 and spy.statements[0].startswith("INSERT INTO audit_log")   # nothing compared
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"]) == ("error", people["admin"].id)
    detail = row["detail"]
    assert detail["result"] == "aborted" and detail["reason"] == "not_a_pseudonym" and detail["pseudonym"] is None
    # What was typed is not kept (it could be anything, a name included); its length is.
    assert isinstance(detail["input_length"], int)
    if isinstance(typed, str) and typed:
        assert typed not in json.dumps(detail)


def test_an_expired_form_aborts_and_the_call_is_in_the_audit_log(platform_db, box, people):
    wanted = pseudonym_for(platform_db, box, people["mia"].id)
    resolution = record_aborted(platform_db, actor=people["admin"], pseudonym=wanted, reason="form_expired")
    assert (resolution.result, resolution.reason, resolution.person) == (ABORTED, "form_expired", None)
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"]) == ("error", people["admin"].id)
    assert row["detail"] == {"result": "aborted", "pseudonym": wanted, "reason": "form_expired"}


def test_a_secret_that_does_not_open_is_an_error_and_the_call_is_in_the_audit_log(platform_db, box, people):
    wanted = pseudonym_for(platform_db, box, people["mia"].id)
    other = ps.SecretBox(Fernet.generate_key().decode())
    resolution = resolve(platform_db, other, actor=people["admin"], pseudonym=wanted)
    assert (resolution.result, resolution.reason, resolution.person) == (ERROR, "not_readable", None)
    (row,) = _resolve_rows(platform_db)
    assert (row["outcome"], row["actor_user_id"]) == ("error", people["admin"].id)
    assert row["detail"] == {"result": "error", "pseudonym": wanted, "reason": "not_readable"}


def test_without_the_settings_key_the_call_is_an_error_in_the_audit_log(platform_db, people):
    resolution = resolve(platform_db, ps.SecretBox(None), actor=people["admin"], pseudonym="ab" * 32)
    assert (resolution.result, resolution.reason) == (ERROR, "no_settings_key")
    assert _resolve_rows(platform_db)[0]["detail"] == {"result": "error", "pseudonym": "ab" * 32,
                                                       "reason": "no_settings_key"}


def test_people_that_cannot_be_read_are_an_error_in_the_audit_log_and_nothing_of_it_is_logged(platform_db, box,
                                                                                            people, caplog):
    caplog.set_level(logging.DEBUG)
    wanted = pseudonym_for(platform_db, box, people["mia"].id)
    spy = _Spy(platform_db, fail="FROM users")
    resolution = resolve(spy, box, actor=people["admin"], pseudonym=wanted)
    assert (resolution.result, resolution.reason, resolution.person) == (ERROR, "RuntimeError", None)
    (row,) = _resolve_rows(platform_db)
    assert row["outcome"] == "error"
    assert row["detail"] == {"result": "error", "pseudonym": wanted, "reason": "RuntimeError"}
    assert "the database said no" not in caplog.text and wanted not in caplog.text


# --- no audit row, no result --------------------------------------------------------------------------


@pytest.mark.parametrize("who, typed", [("admin", "found"), ("admin", "unknown"), ("mia", "found"),
                                        ("admin", "kein pseudonym")])
def test_when_the_audit_row_cannot_be_written_no_result_is_given(platform_db, box, people, caplog, who, typed):
    """A swallowed audit failure would be a bug: the call raises, and says so at ERROR without the row's values."""
    caplog.set_level(logging.DEBUG)
    found = pseudonym_for(platform_db, box, people["tom"].id)
    wanted = {"found": found, "unknown": "ab" * 32}.get(typed, typed)
    spy = _Spy(platform_db, fail="INSERT INTO audit_log")
    with pytest.raises(AuditNotWritten) as caught:
        resolve(spy, box, actor=people[who], pseudonym=wanted)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert "tom@kanzlei.ch" not in repr(caught.value) and found not in repr(caught.value)
    assert _resolve_rows(platform_db) == []
    failed = [r for r in caplog.records if "AUDIT WRITE FAILED" in r.getMessage()]
    assert len(failed) == 1 and failed[0].levelno == logging.ERROR and RESOLVE_ACTION in failed[0].getMessage()
    for hidden in (found, "tom@kanzlei.ch", "Tom Test", "the database said no"):
        assert hidden not in caplog.text


def test_an_aborted_call_without_its_audit_row_raises_too(platform_db, people):
    spy = _Spy(platform_db, fail="INSERT INTO audit_log")
    with pytest.raises(AuditNotWritten):
        record_aborted(spy, actor=people["admin"], pseudonym="ab" * 32, reason="form_expired")


def test_every_result_has_an_audit_outcome_the_table_takes():
    assert set(pseudonyms.AUDIT_OUTCOME) == set(pseudonyms.RESULTS) == {FOUND, NOT_FOUND, REFUSED, ABORTED, ERROR}
    assert set(pseudonyms.AUDIT_OUTCOME.values()) <= {"ok", "denied", "error"}


def test_each_call_writes_exactly_one_row(platform_db, box, people):
    wanted = pseudonym_for(platform_db, box, people["mia"].id)
    calls = [(people["admin"], wanted), (people["admin"], "ab" * 32), (people["mia"], wanted),
             (people["admin"], "kein pseudonym")]
    for actor, typed in calls:
        resolve(platform_db, box, actor=actor, pseudonym=typed)
    record_aborted(platform_db, actor=people["admin"], pseudonym=wanted, reason="form_expired")
    assert [r["detail"]["result"] for r in _resolve_rows(platform_db)] == [
        "found", "not_found", "refused", "aborted", "aborted"]
