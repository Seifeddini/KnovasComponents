"""«Demo zurücksetzen» for the demo installs (BET-2026-12-ai-center, AIC-E11, SS-1242; the founder, 21 Dec 2026).

A demo is shown by one person, who then wants to show it again: the screen as in the morning and a fresh morning
brief with the same tasks. The Agents service deletes nothing, so a reset hides instead: it stops the person's open
threads, stores the moment of the reset and, from then on, the chat's lists leave out every thread and artifact
created before it. Only the signed-in person's own view changes; nothing is deleted and the Brain is not touched.

Switched by ``PLATFORM_DEMO_RESET_ENABLED`` (off by default: no route, no control on the page). The moment is one
row in the Platform's ``settings`` table, ``demo_reset:<account id>`` = ``{"at": "<UTC ISO time>"}``.

So that «Arbeit» is not empty after a reset (the founder, 21 Dec 2026: "I want it pre-filled after every reset"),
the reset also starts the processes named in ``PLATFORM_DEMO_RESET_PROCESSES`` (their keys, at most three) for the
person, as a job of their own: ``start_process`` reads the process as the person from the Brain (its name, its
``auftrag`` and its steps; not runnable or not visible: nothing starts) and starts one ``task`` thread in the
person's project «Abläufe», with the process's steps as its checklist. At a step a person does, the job asks the
person, so «Wartet auf Sie» fills too. Nothing about the process is in this code.
"""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

from agents_view import morning
from agents_view.processes import read_process_by_key
# the SQL lives with the identity tables (agents_view writes none: test_the_view_stores_nothing)
from identity.demo_reset_time import mark_reset, parse_time, reset_time  # noqa: F401

logger = logging.getLogger(__name__)

SWITCH_ENV = "PLATFORM_DEMO_RESET_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})      # as agents_view.grants.CHILD_GRANTS_ENV
ENDED = frozenset({"done", "failed", "stopped"})
PROCESSES_ENV = "PLATFORM_DEMO_RESET_PROCESSES"
MAX_PROCESSES = 3
PROJECT_NAME = "Abläufe"
_PROCESS_KEY = re.compile(r"^PROC-[A-Za-z0-9_.-]{1,120}$")


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV, "")).strip().lower() in ON_VALUES


def visible(rows: Iterable[Any], since: Optional[datetime]) -> List[Any]:
    """The rows created at or after ``since``. A row without a readable ``created_at`` stays: hiding what cannot be
    dated would hide too much."""
    rows = list(rows or [])
    if since is None:
        return rows
    out = []
    for row in rows:
        created = parse_time(row.get("created_at")) if isinstance(row, dict) else None
        if created is None or created >= since:
            out.append(row)
    return out


def stamp(since: datetime) -> str:
    """The reset time as a short token for the list validators (whole microseconds since the epoch)."""
    return str(int(since.timestamp() * 1_000_000))


def mark_etag(etag: Optional[str], token: str) -> Optional[str]:
    """The validator the browser gets: the Agents service's ETag with the reset's token inside, so an ETag held
    from before the reset never matches again."""
    if not etag:
        return etag
    if etag.endswith('"'):
        return f'{etag[:-1]}-r{token}"'
    return f"{etag}-r{token}"


def unmark_etag(sent: Optional[str], token: str) -> Optional[str]:
    """The ETag to pass on to the Agents service: the browser's own, without the token, only when it carries the
    current reset's token. Anything else (from before the reset, or from another one) is not passed on."""
    if not sent:
        return None
    for suffix in (f'-r{token}"', f"-r{token}"):
        if sent.endswith(suffix):
            return sent[: -len(suffix)] + ('"' if suffix.endswith('"') else "")
    return None


def stop_unfinished(threads: Iterable[Any], stop: Callable[[str], int]) -> Dict[str, int]:
    """Send the stop for every listed thread that has not ended. ``stop(thread id)`` returns the HTTP status; a
    refusal or an error is counted and the rest go on. Returns ``{"stopped", "failed", "open"}``."""
    stopped = failed = n_open = 0
    seen = set()
    for t in threads or []:
        if not isinstance(t, dict) or not t.get("id") or str(t.get("state") or "") in ENDED or str(t["id"]) in seen:
            continue
        seen.add(str(t["id"]))                 # read per state, a thread that moved on can be listed twice
        n_open += 1
        try:
            status = int(stop(str(t["id"])))
        except Exception as exc:  # noqa: BLE001 - one thread that does not stop does not stop the reset
            logger.warning("Demo reset: a stop failed (%s)", type(exc).__name__)
            status = 599
        if 200 <= status < 300:
            stopped += 1
        else:
            failed += 1
    return {"stopped": stopped, "failed": failed, "open": n_open}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def process_keys(environ=None) -> Tuple[str, ...]:
    """The keys of the processes a reset starts, from ``PLATFORM_DEMO_RESET_PROCESSES`` (separated by commas or
    spaces; what is no process key is left out; at most three). Nothing set: none."""
    env = os.environ if environ is None else environ
    keys: List[str] = []
    for word in re.split(r"[\s,;]+", str(env.get(PROCESSES_ENV, "") or "")):
        if _PROCESS_KEY.match(word) and word not in keys:
            keys.append(word)
    return tuple(keys[:MAX_PROCESSES])


def process_goal(process: Dict[str, Any], *, person_name: str, person_key: str, day: date) -> str:
    """The job's goal: the process's name as its first line (the job's title), for whom and which day, how to go
    through the steps, then the Brain's ``auftrag``."""
    head = (f"{process['name']}\n\n"
            f"Person: {person_name or person_key} ({person_key})\n"
            f"Heute ist {morning.WEEKDAYS_DE[day.weekday()]}, {day.day}. {morning.MONTHS_DE[day.month - 1]} "
            f"{day.year} ({day.isoformat()}).\n"
            f"Ablauf im Brain: «{process['name']}» ({process['key']}, Typ Process). Geh nach seinen Schritten und "
            "seinem Auftrag vor.\n"
            "Deine Checkliste sind seine Schritte in dieser Reihenfolge: markiere jeden mit update_checklist, wenn du "
            "ihn beginnst und wenn er erledigt ist.\n"
            "Kommst du zu einem Schritt, den eine Person macht oder freigibt, frag die Person, für die du arbeitest, "
            "mit ask_person und warte auf ihre Antwort, bevor du weitergehst.\n\n"
            "Auftrag:\n")
    return (head + str(process.get("auftrag") or ""))[:morning.MAX_GOAL]


def today() -> date:
    return morning.utc_now().astimezone(ZoneInfo(morning.DEFAULT_ZONE)).date()


def start_process(user: Any, key: str, *, person: str, api_client: Any, agents: Any, tokens: Any, starts: Any,
                  grant: Callable[[Any, str, str], Any], create_project: Callable[..., Dict[str, str]],
                  day: Optional[date] = None, pause: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """Start the process ``key`` for ``user`` (Person ``person``) as a job: ``{"outcome", "thread"?}`` with the
    morning start's outcomes. Everything is read and written as ``user``; a process they may not see, that is not
    runnable or has no ``auftrag`` starts nothing (``no_process``)."""
    with api_client.asserting_for(user):
        try:
            process = read_process_by_key(api_client, key)
            if process is None or not process["runnable"] or not process["auftrag"]:
                return {"outcome": morning.NO_PROCESS}
            project = morning._project(api_client, person, create_project, name=PROJECT_NAME)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Demo reset: process not readable or project not written (%s)", type(exc).__name__)
            return {"outcome": morning.FAILED}
    steps = [str(s["title"])[:morning.MAX_ITEM] for s in process["steps"] if s.get("title")][:morning.MAX_STEPS]
    body = {"project": project, "kind": "task", "checklist": steps,
            "goal": process_goal(process, person_name=str(getattr(user, "display_name", "") or ""),
                                 person_key=person, day=day or today())}
    return morning.start_task(user, person, body, agents=agents, tokens=tokens, starts=starts, grant=grant,
                              what="Demo reset", pause=pause)


__all__: Tuple[str, ...] = ("enabled", "reset_time", "mark_reset", "visible", "stop_unfinished", "mark_etag",
                            "unmark_etag", "stamp", "parse_time", "now_utc", "process_keys", "process_goal",
                            "start_process", "today")
