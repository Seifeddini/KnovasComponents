"""What the Knovas Assistent used of a language model: requests and tokens, in the Platform's own database (PMVP-26).

One row per person, day, provider and model (table ``assistant_usage``, migration 0029): how many answers the
provider gave and how many tokens went in and came out, read from the ``usage`` of each answer. Numbers only. The
table holds no question, no answer, no passage, no chat id and no pseudonym, and it does not hang on the chats:
deleting a chat leaves the usage as it is; removing the person removes their rows (``ON DELETE CASCADE``).

Who reads what (the planner's assumption of PMVP-26, kept in the two read methods so that it is one place to change):

    ``of_person``        a person's own usage of a span of days. The pages call it with the signed-in person only.
    ``of_installation``  the sum of everybody's usage of a span of days: one line of numbers, never a person. There
                         is no method that lists the usage of each person.

Checked before the database: a provider or a model that is not a short name, a count that is not a whole number of
zero or more, and a person's id that is not a UUID raise ``ValueError`` before any statement runs.

The columns ``input_count`` and ``output_count`` hold the tokens in and out (the migration says why they are not
named "tokens"); this module's own names are ``input_tokens`` and ``output_tokens``.

The day is the day in the installation's zone (Europe/Zurich, as the chats' dates) on which the answer arrived; a
month is a calendar month of that zone.

Log lines carry counts only (POST-04). Rows are tuples, mapped by position, like the rest of identity/.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Optional, Tuple
from uuid import UUID

try:  # Dates the way people in the firm read them (as web_interface/assistant_routes.py); UTC without tzdata.
    from zoneinfo import ZoneInfo

    LOCAL_TZ: Any = ZoneInfo("Europe/Zurich")
except Exception:  # noqa: BLE001
    LOCAL_TZ = timezone.utc

PROVIDER_MAX = 40
MODEL_MAX = 100
#: A provider's or a model's name as the table takes it: letters, digits and . _ : / - only.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")


@dataclass(frozen=True)
class Usage:
    """Requests and tokens of a span of days."""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


def local_today() -> date:
    """Today in the installation's zone."""
    return datetime.now(LOCAL_TZ).date()


def month_of(day: date) -> Tuple[date, date]:
    """``(first, after)``: the first day of ``day``'s calendar month and the first day of the next one."""
    first = day.replace(day=1)
    after = first.replace(year=first.year + 1, month=1) if first.month == 12 else first.replace(month=first.month + 1)
    return first, after


def month_before(day: date) -> Tuple[date, date]:
    """``(first, after)`` of the calendar month before ``day``'s."""
    first, _ = month_of(day)
    earlier = first.replace(year=first.year - 1, month=12) if first.month == 1 else first.replace(
        month=first.month - 1)
    return earlier, first


def _person(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    # The person comes from the session, never from a request: a bad one is a programming error.
    raise ValueError("user_id ist die Id einer Person.")


def _name(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not _NAME.fullmatch(value):
        raise ValueError(f"{what} ist ein kurzer Name aus Buchstaben, Ziffern und . _ : / -.")
    return value


def _count(value: Any, what: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{what} ist eine ganze Zahl ab 0.")
    return value


def _day(value: Any) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError("day ist ein Datum.")
    return value


class UsageStore:
    """The usage counts, on one connection."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def add(self, user_id: Any, *, provider: str, model: str, input_tokens: int, output_tokens: int,
            requests: int = 1, day: Optional[date] = None) -> None:
        """Count ``requests`` answers (one by default) and their tokens for this person on ``day`` (today in the
        installation's zone by default). One statement: the row is created or added to, so two answers at once
        both count."""
        person = _person(user_id)
        provider = _name(provider, "provider", PROVIDER_MAX)
        model = _name(model, "model", MODEL_MAX)
        requests = _count(requests, "requests")
        tokens_in = _count(input_tokens, "input_tokens")
        tokens_out = _count(output_tokens, "output_tokens")
        on = local_today() if day is None else _day(day)
        self._conn.execute(
            "INSERT INTO assistant_usage (user_id, day, provider, model, requests, input_count, output_count) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (user_id, day, provider, model) DO UPDATE SET "
            "requests = assistant_usage.requests + EXCLUDED.requests, "
            "input_count = assistant_usage.input_count + EXCLUDED.input_count, "
            "output_count = assistant_usage.output_count + EXCLUDED.output_count",
            (person, on, provider, model, requests, tokens_in, tokens_out))

    def of_person(self, user_id: Any, *, start: date, end: date) -> Usage:
        """This person's usage from ``start`` up to, not including, ``end``, over every provider and model."""
        row = self._conn.execute(
            "SELECT COALESCE(sum(requests), 0), COALESCE(sum(input_count), 0), COALESCE(sum(output_count), 0) "
            "FROM assistant_usage WHERE user_id = %s AND day >= %s AND day < %s",
            (_person(user_id), _day(start), _day(end))).fetchone()
        return Usage(int(row[0]), int(row[1]), int(row[2]))

    def of_installation(self, *, start: date, end: date) -> Usage:
        """The sum of everybody's usage from ``start`` up to, not including, ``end``: numbers, never a person."""
        row = self._conn.execute(
            "SELECT COALESCE(sum(requests), 0), COALESCE(sum(input_count), 0), COALESCE(sum(output_count), 0) "
            "FROM assistant_usage WHERE day >= %s AND day < %s",
            (_day(start), _day(end))).fetchone()
        return Usage(int(row[0]), int(row[1]), int(row[2]))


__all__ = ("LOCAL_TZ", "Usage", "UsageStore", "local_today", "month_before", "month_of")
