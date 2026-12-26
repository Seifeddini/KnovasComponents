"""The login form's limit on wrong sign-ins, kept in the memory of one web process.

A wrong sign-in counts twice: for the account typed, from the visitor's address, and for the address alone. The first
limit is low and closes the form only to that account from that address, so a wrong password never stops anybody else.
The second is much higher, because a whole office signs in from one address; it stops one address that tries many
accounts. Neither says whether an account exists: a name nobody has counts like any other.

The address is ``identity.webauth.client_ip()``, the one the trusted proxy added. The lock of an account in the
database (``identity.users``) is separate: it bounds an account across all addresses but those its owner has signed in
from before. There this limit is the only one.
"""

from __future__ import annotations

import threading
import time
import unicodedata
from typing import Callable, Dict, NamedTuple, Optional, Tuple

#: What is kept of a typed name: longer than any e-mail address, so a long text in the field costs no memory.
_ACCOUNT_CHARS = 320
#: Ended records leave the memory at most this often, when a wrong sign-in is counted.
_SWEEP_SECONDS = 60.0

_Key = Tuple[str, Optional[str]]


class _Record(NamedTuple):
    fails: int
    since: float
    locked_until: float


class LoginThrottle:
    """Counts wrong sign-ins within ``window_seconds`` and refuses further ones for ``lockout_seconds``."""

    def __init__(self, *, max_failed: int, max_failed_per_address: int, window_seconds: int, lockout_seconds: int,
                 clock: Callable[[], float] = time.time) -> None:
        self._max_failed = max(1, max_failed)
        # Never below the limit of one account: an address may always do what one of its people may.
        self._max_failed_per_address = max(self._max_failed, max_failed_per_address)
        self._window = max(1, window_seconds)
        self._lockout = max(1, lockout_seconds)
        self._clock = clock
        self._records: Dict[_Key, _Record] = {}
        self._next_sweep = 0.0
        self._lock = threading.Lock()

    def is_locked(self, address: str, account: str) -> bool:
        """Whether the form is closed to this account from this address, or to the address as a whole."""
        now = self._clock()
        with self._lock:
            return any(record is not None and now < record.locked_until
                       for record in map(self._records.get, self._keys(address, account)))

    def failed(self, address: str, account: str) -> None:
        """Count one wrong sign-in."""
        now = self._clock()
        pair, whole_address = self._keys(address, account)
        with self._lock:
            if now >= self._next_sweep:
                self._records = {key: record for key, record in self._records.items()
                                 if now < record.locked_until or now - record.since <= self._window}
                self._next_sweep = now + _SWEEP_SECONDS
            self._count(pair, self._max_failed, now)
            self._count(whole_address, self._max_failed_per_address, now)

    def succeeded(self, address: str, account: str) -> None:
        """Forget the wrong sign-ins of this account from this address. The address keeps its count: one person's right
        password says nothing about the other names tried from there."""
        with self._lock:
            self._records.pop(self._keys(address, account)[0], None)

    def _count(self, key: _Key, limit: int, now: float) -> None:
        record = self._records.get(key)
        if record is None or now - record.since > self._window:
            record = _Record(0, now, 0.0)
        fails = record.fails + 1
        locked_until = now + self._lockout if fails >= limit else record.locked_until
        self._records[key] = _Record(fails, record.since, locked_until)

    @staticmethod
    def _keys(address: str, account: str) -> Tuple[_Key, _Key]:
        return (address, _plain(account)), (address, None)


def _plain(account: str) -> str:
    """The typed name without case, accents and outer spaces. Names that the database takes for one (``citext``) become
    one text. So may a few that it keeps apart; those share a count."""
    text = unicodedata.normalize("NFKD", account.strip()[:_ACCOUNT_CHARS].casefold())
    return "".join(char for char in text if not unicodedata.combining(char))[:_ACCOUNT_CHARS]
