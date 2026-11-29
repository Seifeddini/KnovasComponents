"""A person's pseudonym towards the language model Knovas hosts, and the way back for an administrator (PMVP-26).

The provider ``knovas_llm`` of the Knovas Assistent sends every request with a ``user`` field. Behind that address
stands third-party software, which must learn nothing about the person. So the field holds a pseudonym::

    HMAC-SHA256(the installation's secret, the person's id), as lower-case hex (64 characters)

The same person always has the same pseudonym; two people have different ones; without the secret nobody can turn a
pseudonym into a person or a person into a pseudonym. The person's id goes in as its canonical text (lower case,
with hyphens). Never the id itself, an e-mail address or a name.

**The secret** is 32 random bytes, made once per installation the first time a pseudonym is needed
(``PseudonymSecret.ensure``). It lies in the settings' table (``platform_settings``, tenant ``''``, key
``SECRET_KEY``), sealed by the installation's ``SecretBox`` like every other secret, and it is not an entry of the
settings registry: the settings page neither shows nor changes it, and nothing here returns it to a page. It is
never replaced: the row is written with ``ON CONFLICT DO NOTHING``, so of two workers that start at once one writes
and both read the same secret, and a secret that no longer opens (the installation's settings key changed) is an
error (``PseudonymUnavailable``), never a reason to make a new one, which would silently change every pseudonym.
Its creation is one audit row (``settings.changed``, the value as ``platform_settings.SECRET_SET``), written in the
same transaction as the secret.

**The way back** (``resolve``), for administrators only: a pseudonym in, the person out or "not found". No table
keeps pseudonyms beside people: every call computes the pseudonym of every person again and compares in constant
time (``hmac.compare_digest``, every person compared whether or not one matched already). Every call writes exactly
one row to the audit log (``RESOLVE_ACTION``): who asked, when, which pseudonym, with which result. The row holds
the pseudonym and the result, not the person found, so the audit log does not become the table this module avoids.
The five results:

    ``found``      a person has this pseudonym                                audit outcome ``ok``
    ``not_found``  nobody has it (also: no pseudonym was ever made here)       audit outcome ``ok``
    ``refused``    the caller is not an administrator; nothing was compared    audit outcome ``denied``
    ``aborted``    the call ended before a comparison: the text is not a       audit outcome ``error``
                   pseudonym, or the form had expired (``record_aborted``)
    ``error``      the secret or the people could not be read                  audit outcome ``error``

The audit row is written before the result is returned (``audit.record_or_raise``). If it cannot be written, the
result is withheld: ``AuditNotWritten``, logged at ERROR by the error's code. A text that is not a pseudonym is not
stored in the audit row; its length is.

Log lines carry the result and counts only: never a pseudonym, an id, a name or the secret.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

from identity import audit

logger = logging.getLogger(__name__)

#: The key of the sealed secret in ``platform_settings`` (tenant ``''``). Not in ``platform_settings.REGISTRY``.
SECRET_KEY = "assistant.pseudonym_secret"
SECRET_BYTES = 32
#: What the audit row of the secret's creation says of its value (``platform_settings.SECRET_SET``).
SECRET_SET = "ge\u00e4ndert"

RESOLVE_ACTION = "assistant.pseudonym.resolve"
RESOLVE_TARGET_TYPE = "assistant_pseudonym"

FOUND = "found"
NOT_FOUND = "not_found"
REFUSED = "refused"
ABORTED = "aborted"
ERROR = "error"
RESULTS = (FOUND, NOT_FOUND, REFUSED, ABORTED, ERROR)
#: The audit log's ``outcome`` column for each result (it takes ``ok``, ``denied`` and ``error`` only).
AUDIT_OUTCOME = {FOUND: "ok", NOT_FOUND: "ok", REFUSED: "denied", ABORTED: "error", ERROR: "error"}

_PSEUDONYM = re.compile(r"[0-9a-f]{64}")
#: The longest text ``resolve`` looks at; anything longer is not a pseudonym.
_MAX_INPUT = 200


class PseudonymUnavailable(Exception):
    """No pseudonym can be made or compared now. ``reason`` is a short code, never a value."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class AuditNotWritten(RuntimeError):
    """The audit row of a ``resolve`` could not be written, so its result is withheld."""

    def __init__(self) -> None:
        super().__init__("audit row not written")


@dataclass(frozen=True)
class Person:
    """The person a pseudonym belongs to, as the administrator is shown it."""

    id: UUID
    display_name: str
    email: str


@dataclass(frozen=True)
class Resolution:
    """What one ``resolve`` gave: its result (one of ``RESULTS``) and, for ``found`` only, the person."""

    result: str
    person: Optional[Person] = None
    reason: str = ""


def pseudonym_of(secret: bytes, user_id: Any) -> str:
    """``HMAC-SHA256(secret, the person's id)`` as lower-case hex. ``user_id`` is a UUID or its text."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) != SECRET_BYTES:
        raise ValueError("the secret is 32 bytes")
    person = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    return hmac.new(bytes(secret), str(person).encode("ascii"), hashlib.sha256).hexdigest()


def is_pseudonym(value: Any) -> bool:
    """Whether ``value`` has a pseudonym's form: 64 lower-case hex characters."""
    return isinstance(value, str) and _PSEUDONYM.fullmatch(value) is not None


def _as_typed(value: Any) -> str:
    """What an administrator typed, as ``resolve`` reads it: trimmed and in lower case (a pasted value may be in
    capitals). Anything that is not text, or too long, is the empty text."""
    if not isinstance(value, str) or len(value) > _MAX_INPUT:
        return ""
    return value.strip().lower()


class PseudonymSecret:
    """The installation's secret for pseudonyms, sealed in ``platform_settings``. ``box`` is the settings'
    ``SecretBox`` (``Resolver.box``)."""

    def __init__(self, conn: Any, box: Any) -> None:
        self._conn = conn
        self._box = box

    def read(self) -> Optional[bytes]:
        """The secret, or None when none was made yet. ``PseudonymUnavailable`` without the installation's settings
        key (``no_settings_key``) or when the stored secret does not open with it (``not_readable``)."""
        if self._box is None or not getattr(self._box, "available", False):
            raise PseudonymUnavailable("no_settings_key")
        row = self._conn.execute(
            "SELECT secret FROM platform_settings WHERE tenant = '' AND key = %s", (SECRET_KEY,)).fetchone()
        if row is None:
            return None
        opened = self._box.open(row[0])
        try:
            secret = bytes.fromhex(opened) if isinstance(opened, str) else b""
        except ValueError:
            secret = b""
        if len(secret) != SECRET_BYTES:
            logger.warning("Pseudonym: the stored secret does not open with this installation's settings key")
            raise PseudonymUnavailable("not_readable")
        return secret

    def ensure(self) -> bytes:
        """The secret, made now if there is none. Never replaces one that exists, readable or not."""
        found = self.read()
        if found is not None:
            return found
        sealed = self._box.seal(secrets.token_bytes(SECRET_BYTES).hex())
        with self._conn.transaction():
            written = self._conn.execute(
                "INSERT INTO platform_settings (tenant, key, value, secret, updated_by, updated_at) "
                "VALUES ('', %s, NULL, %s, NULL, now()) ON CONFLICT (tenant, key) DO NOTHING RETURNING key",
                (SECRET_KEY, sealed)).fetchone()
            if written is not None:
                # In the same transaction: the secret does not stand without its audit row.
                audit.record_or_raise(self._conn, action="settings.changed", target_type="platform_setting",
                                      target_id=SECRET_KEY,
                                      detail={"key": SECRET_KEY, "tenant": "", "old": None, "new": SECRET_SET})
        if written is not None:
            logger.info("Pseudonym: the installation's secret was created")
        found = self.read()  # ours, or the one another worker wrote first
        if found is None:
            raise PseudonymUnavailable("not_readable")
        return found


def pseudonym_for(conn: Any, box: Any, user_id: Any) -> str:
    """The pseudonym of this person, the installation's secret made first if there is none."""
    return pseudonym_of(PseudonymSecret(conn, box).ensure(), user_id)


def _is_administrator(actor: Any) -> bool:
    return actor is not None and "admin" in (getattr(actor, "roles", ()) or ())


def _close(conn: Any, actor: Any, typed: str, resolution: Resolution) -> Resolution:
    """Write the call's audit row, then give its result. Without the row, no result (``AuditNotWritten``)."""
    detail = {"result": resolution.result,
              "pseudonym": typed if is_pseudonym(typed) else None}
    if detail["pseudonym"] is None:
        detail["input_length"] = len(typed)
    if resolution.reason:
        detail["reason"] = resolution.reason
    failure: Optional[BaseException] = None
    try:
        audit.record_or_raise(conn, action=RESOLVE_ACTION, actor=actor, target_type=RESOLVE_TARGET_TYPE,
                              outcome=AUDIT_OUTCOME[resolution.result], detail=detail)
    except Exception as exc:  # noqa: BLE001 - reported below, by its code only, and raised as AuditNotWritten
        failure = exc
    if failure is not None:
        logger.error("AUDIT WRITE FAILED action=%s result=%s %s; the result is withheld", RESOLVE_ACTION,
                     resolution.result, audit._error_code(failure))
        # Raised here, outside the handler: a database error's text quotes the row, the pseudonym with it.
        raise AuditNotWritten()
    logger.info("Pseudonym resolve: result=%s", resolution.result)
    return resolution


def resolve(conn: Any, box: Any, *, actor: Any, pseudonym: Any) -> Resolution:
    """The person ``pseudonym`` belongs to, for an administrator; every call leaves one audit row (module docstring).

    ``actor`` is the signed-in person (``identity.users.User``): without the role ``admin`` the answer is
    ``refused`` and nothing is read. ``box`` is the settings' ``SecretBox``. Raises ``AuditNotWritten`` when the
    audit row cannot be written; nothing else.
    """
    typed = _as_typed(pseudonym)
    if not _is_administrator(actor):
        return _close(conn, actor, typed, Resolution(REFUSED))
    if not is_pseudonym(typed):
        return _close(conn, actor, typed, Resolution(ABORTED, reason="not_a_pseudonym"))
    resolution: Resolution
    try:
        secret = PseudonymSecret(conn, box).read()
        found: Optional[Person] = None
        compared = 0
        if secret is not None:  # no secret yet: no pseudonym was ever made here, so nobody has this one
            rows = conn.execute("SELECT id, display_name, email FROM users ORDER BY id").fetchall()
            for user_id, display_name, email in rows:
                compared += 1
                # Every person is compared, whether or not one matched already: the time does not tell who.
                if hmac.compare_digest(pseudonym_of(secret, user_id), typed) and found is None:
                    found = Person(id=user_id if isinstance(user_id, UUID) else UUID(str(user_id)),
                                   display_name=str(display_name or ""), email=str(email or ""))
        resolution = Resolution(FOUND, person=found) if found is not None else Resolution(NOT_FOUND)
        logger.info("Pseudonym resolve: compared=%d", compared)
    except PseudonymUnavailable as exc:
        resolution = Resolution(ERROR, reason=exc.reason)
    except Exception as exc:  # noqa: BLE001 - the people or the secret could not be read: the result is "error"
        logger.warning("Pseudonym resolve: not readable (%s)", audit._error_code(exc))
        resolution = Resolution(ERROR, reason=type(exc).__name__)
    return _close(conn, actor, typed, resolution)


def record_aborted(conn: Any, *, actor: Any, pseudonym: Any, reason: str) -> Resolution:
    """The audit row of a call that ended before ``resolve`` ran (the page's form had expired): result ``aborted``
    with ``reason``, a short code. Raises ``AuditNotWritten`` like ``resolve``."""
    return _close(conn, actor, _as_typed(pseudonym), Resolution(ABORTED, reason=str(reason)[:40]))


__all__ = (
    "ABORTED", "AUDIT_OUTCOME", "ERROR", "FOUND", "NOT_FOUND", "REFUSED", "RESOLVE_ACTION", "RESOLVE_TARGET_TYPE",
    "RESULTS", "SECRET_BYTES", "SECRET_KEY", "AuditNotWritten", "Person", "PseudonymSecret", "PseudonymUnavailable",
    "Resolution", "is_pseudonym", "pseudonym_for", "pseudonym_of", "record_aborted", "resolve",
)
