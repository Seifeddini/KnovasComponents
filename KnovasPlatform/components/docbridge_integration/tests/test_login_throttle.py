"""The login form's limit on wrong sign-ins (web_interface.login_throttle): what one visitor's wrong passwords close,
and for whom."""

import pytest

from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable
from web_interface.login_throttle import LoginThrottle

HERE, THERE = "198.51.100.4", "203.0.113.9"


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def throttle(clock):
    return LoginThrottle(max_failed=5, max_failed_per_address=20, window_seconds=300, lockout_seconds=300, clock=clock)


def _fail(throttle, times, address=HERE, account="anna@kanzlei.ch"):
    for _ in range(times):
        throttle.failed(address, account)


def test_the_limit_closes_the_form_to_that_account_from_that_address_only(throttle):
    _fail(throttle, 4)
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")
    _fail(throttle, 1)
    assert throttle.is_locked(HERE, "anna@kanzlei.ch")
    assert not throttle.is_locked(THERE, "anna@kanzlei.ch")      # the same person elsewhere
    assert not throttle.is_locked(HERE, "ben@kanzlei.ch")        # a colleague in the same office


def test_a_name_typed_differently_is_the_same_account(throttle):
    for typed in ("anna@kanzlei.ch", "Anna@Kanzlei.CH", " anna@kanzlei.ch ", "ANNA@KANZLEI.CH", "anna@kanzle\u0130.ch"):
        throttle.failed(HERE, typed)
    assert throttle.is_locked(HERE, "Anna@kanzlei.ch")


@pytest.mark.skipif(not platform_db_reachable(), reason=f"No PostgreSQL at {PLATFORM_DB_TEST_DSN}")
def test_names_that_the_database_takes_for_one_are_one_account(throttle, platform_db):
    """The names of the accounts are ``citext``. Every character is asked: the rule comes with the database's image."""
    same = platform_db.execute(
        "SELECT array_agg(chr(n)) FROM generate_series(1, x'1FFFF'::int) AS n"
        " WHERE n NOT BETWEEN x'D800'::int AND x'DFFF'::int"
        " GROUP BY lower(chr(n)) HAVING count(*) > 1").fetchall()
    assert same
    apart = [spellings for (spellings,) in same
             if len({throttle._keys(HERE, f"a{one}b@kanzlei.ch") for one in spellings}) > 1]
    assert not apart


def test_one_address_that_tries_many_accounts_is_stopped_as_a_whole(throttle):
    for n in range(19):
        throttle.failed(HERE, f"name{n}@kanzlei.ch")
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")
    throttle.failed(HERE, "name19@kanzlei.ch")
    assert throttle.is_locked(HERE, "anna@kanzlei.ch")           # also a name not tried yet
    assert not throttle.is_locked(THERE, "anna@kanzlei.ch")


def test_the_form_opens_again_after_the_lockout(throttle, clock):
    _fail(throttle, 5)
    clock.now += 299
    assert throttle.is_locked(HERE, "anna@kanzlei.ch")
    clock.now += 2
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")
    _fail(throttle, 1)                                           # a new count, not the sixth
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")


def test_wrong_sign_ins_older_than_the_window_do_not_count(throttle, clock):
    _fail(throttle, 4)
    clock.now += 301
    _fail(throttle, 4)
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")


def test_a_right_password_forgets_the_account_but_not_the_address(throttle):
    _fail(throttle, 4)
    throttle.succeeded(HERE, "Anna@kanzlei.ch")
    _fail(throttle, 4)
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")
    for n in range(12):                                          # 8 + 12 from this address
        throttle.failed(HERE, f"name{n}@kanzlei.ch")
    assert throttle.is_locked(HERE, "ben@kanzlei.ch")


def test_an_address_may_always_do_what_one_account_may():
    throttle = LoginThrottle(max_failed=100, max_failed_per_address=20, window_seconds=300, lockout_seconds=300)
    _fail(throttle, 99)
    assert not throttle.is_locked(HERE, "anna@kanzlei.ch")


def test_ended_records_leave_the_memory(throttle, clock):
    for n in range(200):
        throttle.failed(f"2001:db8::{n:x}", "\ufdfa" * 10_000)   # one character that is written out as eighteen
    assert len(throttle._records) == 400 and all(len(account or "") <= 320 for _, account in throttle._records)
    clock.now += 301
    _fail(throttle, 1)
    assert set(throttle._records) == {(HERE, "anna@kanzlei.ch"), (HERE, None)}


def test_a_running_lock_outlives_the_sweep(clock):
    throttle = LoginThrottle(max_failed=1, max_failed_per_address=20, window_seconds=10, lockout_seconds=300,
                             clock=clock)
    _fail(throttle, 1)
    clock.now += 100                                             # the window is over, the lock is not
    throttle.failed(THERE, "ben@kanzlei.ch")
    assert throttle.is_locked(HERE, "anna@kanzlei.ch")
