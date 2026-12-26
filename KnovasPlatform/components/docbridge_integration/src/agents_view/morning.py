"""The morning start: every workday morning one thread per person writes that person's «Morgenbrief»
(BET-2026-12-ai-center, the mini Peter's step 4: "it comes to you").

Nothing about the brief is in this code. The company's Brain holds a process with the key ``PROC-morgenbrief``:
its ``trigger`` fact says when it starts (``{"art": "zeitplan", "tage": ["Mo", …], "zeit": "07:00", "zeitzone":
"Europe/Zurich"}``), its ``auftrag`` fact says what the brief covers, and its steps done by ``agent`` become the
thread's checklist. No such process, not ``runnable``, or no schedule in it: nothing starts. Change the process in
the Brain and the next morning follows it.

One round (``run_round``), for every active account that has signed in (``signed_in``):

1. read as that person (``asserting_for``): their Person key by e-mail and the process. Someone who may not see
   the process gets no brief;
2. find the person's project «Morgenbrief» or create it (a Project node written as the person, as the chat does);
3. skip when a thread of today already carries the title, so a restart or a second worker never doubles a brief;
4. start a ``task`` thread through the Agents service with the person's caller token, record the start
   (``agent_thread_starts``) and sign its grant at once. The thread therefore reads with the person's rights and
   nobody else's: the brief never holds more than the person may see.

The goal's first line is ``Morgenbrief TT.MM.JJJJ``: the Agents service cuts the thread's title from it, and the
«Heute» screen finds the brief by that title.

``MorningJob`` runs the round in the gunicorn worker that holds the advisory lock, once a minute; a round only
does work at or after the process's time on one of its days, once per local day. Switched by
``PLATFORM_MORNING_BRIEF_ENABLED``. Logged: counts and exception classes; never a name, a key or a text.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from agents_view.client import AgentsClient
from agents_view.people import _facts, _id, _type_id, projects_of

logger = logging.getLogger(__name__)

SWITCH_ENV = "PLATFORM_MORNING_BRIEF_ENABLED"
ON_VALUES = frozenset({"an", "on", "true", "1", "ja", "yes"})
PROCESS_KEY = "PROC-morgenbrief"
PROJECT_NAME = "Morgenbrief"
TITLE = "Morgenbrief"
LEADER_LOCK = "knovas.agents.morning_brief.job"
INTERVAL_SECONDS = 60.0
MAX_GOAL = 4000                     # the Agents service's limit for a goal
MAX_ITEM = 300                      # and for one checklist item
START_ATTEMPTS = 3                  # a start refused with 403 is asked again, this often in all
START_PAUSE_SECONDS = 6.0           # the service reads its project map again at most every 5 seconds
MAX_STEPS = 20                      # and for the checklist
DEFAULT_ZONE = "Europe/Zurich"
DAYS = {"Mo": 0, "Di": 1, "Mi": 2, "Do": 3, "Fr": 4, "Sa": 5, "So": 6}
WEEKDAYS_DE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
MONTHS_DE = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
             "November", "Dezember")

#: One account's outcome in a round (fixed words: log and answer).
STARTED, EXISTS, NO_PERSON, NO_PROCESS, REFUSED, FAILED = ("started", "exists", "no_person", "no_process",
                                                           "refused", "failed")


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get(SWITCH_ENV, "")).strip().lower() in ON_VALUES


@dataclass(frozen=True)
class Schedule:
    days: frozenset          # weekday numbers, Monday 0
    hour: int
    minute: int
    zone: str

    def local(self, now: datetime) -> datetime:
        return now.astimezone(ZoneInfo(self.zone))

    def due_on(self, now: datetime) -> Optional[date]:
        """The local day whose brief is due at ``now`` (at or after the time, on one of the days), else None."""
        here = self.local(now)
        if here.weekday() not in self.days or (here.hour, here.minute) < (self.hour, self.minute):
            return None
        return here.date()


@dataclass(frozen=True)
class Definition:
    name: str
    auftrag: str
    schedule: Optional[Schedule]
    steps: Tuple[str, ...]           # the names of the steps the assistant does, in order


def schedule_from(trigger: Any) -> Optional[Schedule]:
    """The schedule a ``trigger`` fact holds, or None (no fact, an event trigger, or anything not understood:
    a process nobody can read a time from never starts by itself)."""
    if isinstance(trigger, str):
        try:
            trigger = json.loads(trigger)
        except ValueError:
            return None
    if not isinstance(trigger, dict) or trigger.get("art") != "zeitplan":
        return None
    days = trigger.get("tage")
    clock = str(trigger.get("zeit") or "")
    if not isinstance(days, list) or not days or not all(d in DAYS for d in days):
        return None
    hour, _, minute = clock.partition(":")
    if not (hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60):
        return None
    zone = str(trigger.get("zeitzone") or DEFAULT_ZONE)
    try:
        ZoneInfo(zone)
    except Exception:  # noqa: BLE001 - an unknown zone is no schedule
        return None
    return Schedule(frozenset(DAYS[d] for d in days), int(hour), int(minute), zone)


def read_definition(client: Any) -> Optional[Definition]:
    """The process ``PROC-morgenbrief`` as the principal in force reads it: None when the Brain has no such
    process, it is not runnable, or it has no ``auftrag``."""
    type_id = _type_id(client, "Process")
    if type_id is None:
        return None
    nodes = [n for n in client.graph_nodes(node_type_id=type_id) or [] if isinstance(n, dict) and _id(n)]
    facts = _facts(client, [_id(n) for n in nodes], type_id)
    found = [n for n in nodes if facts.get(_id(n), {}).get("key") == PROCESS_KEY]
    if len(found) != 1:
        return None
    node, f = found[0], facts[_id(found[0])]
    auftrag = (f.get("auftrag") or "").strip()
    if f.get("runnable") != "yes" or not auftrag:
        return None
    return Definition(name=str(node.get("name") or TITLE), auftrag=auftrag, schedule=schedule_from(f.get("trigger")),
                      steps=_agent_steps(client, _id(node)))


def _agent_steps(client: Any, process_id: str) -> Tuple[str, ...]:
    """The names of the brief's steps the assistant does (``performer`` agent or agent_confirmed), in order: the
    nodes behind the process's ``has_step`` edges, nothing else (the Core admits a facts read per node id, so a
    read of every step in the Brain is refused). Best effort: unreadable steps give no checklist, the brief still
    starts."""
    try:
        ids = []
        for edge in client.graph_edges(node_id=process_id, relation="has_step") or []:
            for end in ("node_lo", "node_hi"):
                other = str(edge.get(end) or "") if isinstance(edge, dict) else ""
                if other and other != process_id and other not in ids:
                    ids.append(other)
        ids = ids[:MAX_STEPS]
        if not ids:
            return ()
        type_id = _type_id(client, "ProcessStep")
        facts = _facts(client, ids, type_id)
        names = {_id(n): str(n.get("name") or "") for n in client.graph_nodes(node_type_id=type_id) or []
                 if isinstance(n, dict)}
        steps = []
        for nid in ids:
            f = facts.get(nid, {})
            if f.get("performer") not in ("agent", "agent_confirmed"):
                continue
            name = names.get(nid, "")
            name = name.split(": ", 1)[1] if ": " in name else name
            if name:
                steps.append((int(f["order"]) if str(f.get("order", "")).isdigit() else 99, name[:MAX_ITEM]))
        return tuple(name for _, name in sorted(steps))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Morning brief: steps unreadable (%s)", type(exc).__name__)
        return ()


def signed_in(conn: Any) -> frozenset:
    """The ids of the accounts that have signed in and whose session row still exists (expired rows are purged):
    only they get a brief by themselves, so an account nobody uses costs nothing."""
    return frozenset(str(row[0]) for row in conn.execute("SELECT DISTINCT user_id FROM sessions").fetchall())


def title_for(day: date) -> str:
    return f"{TITLE} {day.strftime('%d.%m.%Y')}"


def goal_text(definition: Definition, *, person_name: str, person_key: str, day: date) -> str:
    """The thread's goal: the title line, for whom and for which day, then the Brain's instruction."""
    head = (f"{title_for(day)}\n\n"
            f"Person: {person_name or person_key} ({person_key})\n"
            f"Heute ist {WEEKDAYS_DE[day.weekday()]}, {day.day}. {MONTHS_DE[day.month - 1]} {day.year} "
            f"({day.isoformat()}).\n"
            f"Ablauf im Brain: «{definition.name}» ({PROCESS_KEY}).\n"
            f"Zuletzt, vor finish: update_checklist aufrufen und jeden Punkt als erledigt markieren.\n\n")
    return (head + definition.auftrag)[:MAX_GOAL]


def _project(client: Any, person: str, create: Callable[..., Dict[str, str]], name: str = PROJECT_NAME) -> str:
    """The key of the person's project ``name``, created (written as the person) when they have none."""
    for p in projects_of(client, person):
        if p["name"] == name and p["status"] != "archived":
            return p["key"]
    return create(client, name=name, person=person)["key"]


def brief_of_day(agents: AgentsClient, token: str, project: str, day: date) -> Optional[str]:
    """The id of the person's brief thread of ``day`` in ``project``, or None. Raises ``LookupError`` when the
    list cannot be read (then nothing is started: better no brief than two)."""
    status, payload, _ = agents.call("GET", "/threads", token=token, params={"project": project},
                                     template="/threads")
    if status != 200 or not isinstance(payload, dict):
        raise LookupError(f"threads unreadable ({status})")
    wanted = title_for(day)
    found = []
    for t in payload.get("threads") or []:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        # The list carries the title only once the service has cut it; the goal's first line is there at once.
        if str(t.get("title") or "").startswith(wanted) or str(t.get("goal") or "").lstrip().startswith(wanted):
            found.append(t)
    if not found:
        return None
    # A brief written again («neu schreiben», a demo reset) leaves the day with several: the newest counts,
    # whatever order the list comes in. Without a creation time the list's first stays the answer.
    newest = max(found, key=lambda t: str(t.get("created_at") or "")) if all(t.get("created_at") for t in found) \
        else found[0]
    return str(newest["id"])


def start_for(user: Any, *, day: date, api_client: Any, agents: AgentsClient, tokens: Any, directory: Any,
              starts: Any, grant: Callable[[Any, str, str], Any], create_project: Callable[..., Dict[str, str]],
              again: bool = False, definition: Optional[Definition] = None,
              pause: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """Start ``user``'s brief of ``day``: ``{"outcome", "thread"?}``. Everything read from the Brain is read as
    ``user``. ``again`` starts a second brief although one exists (the «neu schreiben» of the screen)."""
    with api_client.asserting_for(user):
        try:
            person = directory.person_for(user.email, reader=str(user.id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Morning brief: persons unreadable (%s)", type(exc).__name__)
            return {"outcome": FAILED}
        if person is None:
            return {"outcome": NO_PERSON}
        try:
            definition = definition or read_definition(api_client)
            if definition is None:
                return {"outcome": NO_PROCESS}
            project = _project(api_client, person, create_project)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Morning brief: Brain not readable or project not written (%s)", type(exc).__name__)
            return {"outcome": FAILED}
    token = tokens.caller(subject=str(user.id), person=person)
    try:
        existing = brief_of_day(agents, token, project, day)
    except LookupError as exc:
        logger.warning("Morning brief: %s", exc)
        return {"outcome": FAILED}
    if existing and not again:
        return {"outcome": EXISTS, "thread": existing}
    body = {"project": project, "kind": "task", "checklist": list(definition.steps)[:20],
            "goal": goal_text(definition, person_name=str(getattr(user, "display_name", "") or ""),
                              person_key=person, day=day)}
    return start_task(user, person, body, agents=agents, tokens=tokens, starts=starts, grant=grant,
                      what="Morning brief", pause=pause)


def start_task(user: Any, person: str, body: Dict[str, Any], *, agents: AgentsClient, tokens: Any, starts: Any,
               grant: Callable[[Any, str, str], Any], what: str,
               pause: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """Start one thread with ``body`` as ``user`` (Person ``person``), record the start and sign its grant at once:
    ``{"outcome": STARTED, "thread"}`` or ``{"outcome": REFUSED, "reason"}``. ``what`` names the starter in the log."""
    for attempt in range(START_ATTEMPTS):
        status, payload, _ = agents.call("POST", "/threads", token=tokens.caller(subject=str(user.id), person=person),
                                         body=body, template="/threads")
        # A project written a moment ago may not be readable by the service yet: it then answers 403.
        if status != 403 or attempt == START_ATTEMPTS - 1:
            break
        pause(START_PAUSE_SECONDS)
    thread_id = (payload or {}).get("id") if isinstance(payload, dict) else None
    if status != 201 or not isinstance(thread_id, str):
        logger.warning("%s: start refused (%s)", what, status)
        return {"outcome": REFUSED, "reason": (payload or {}).get("reason") if isinstance(payload, dict) else None}
    try:
        starts.record(thread_id, str(user.id), person)
        grant(user, person, thread_id)
    except Exception as exc:  # noqa: BLE001 - the thread runs; the grant job signs it at its next round
        logger.warning("%s: start not recorded or grant not signed (%s)", what, type(exc).__name__)
    return {"outcome": STARTED, "thread": thread_id}


def run_round(*, users: Callable[[], List[Any]], now: datetime, done: Dict[str, date],
              start: Callable[..., Dict[str, Any]], schedule_for: Callable[[Any], Optional[Schedule]],
              force: bool = False) -> Dict[str, int]:
    """One round over all active accounts. ``done`` remembers per account the day already handled, so a minute
    later nothing is read again; ``schedule_for(user)`` is the schedule that person reads from the Brain (None:
    no brief). ``force`` starts today's briefs whatever the time."""
    counts = {STARTED: 0, EXISTS: 0, NO_PERSON: 0, NO_PROCESS: 0, REFUSED: 0, FAILED: 0, "not_due": 0}
    for user in users():
        if not getattr(user, "is_active", False):
            continue
        uid = str(user.id)
        if not force and done.get(uid) == now.astimezone(ZoneInfo(DEFAULT_ZONE)).date():
            counts[EXISTS] += 1                   # settled today: the Brain is not read again
            continue
        try:
            schedule = schedule_for(user)
            if schedule is None:
                if force:
                    day = now.astimezone(ZoneInfo(DEFAULT_ZONE)).date()
                else:
                    counts[NO_PROCESS] += 1
                    continue
            else:
                day = schedule.local(now).date() if force else schedule.due_on(now)
            if day is None:
                counts["not_due"] += 1
                continue
            outcome = start(user, day=day)["outcome"]
        except Exception as exc:  # noqa: BLE001 - one account's failure never stops the round
            logger.warning("Morning brief: account skipped (%s)", type(exc).__name__)
            outcome = FAILED
        counts[outcome] += 1
        if outcome in (STARTED, EXISTS, NO_PERSON, NO_PROCESS):
            done[uid] = day                       # settled for today; a refusal or failure is tried again
    if counts[STARTED] or counts[REFUSED] or counts[FAILED]:
        logger.info("Morning brief: %s", ", ".join(f"{v} {k}" for k, v in counts.items() if v))
    return counts


class MorningJob:
    """Calls ``round_()`` every ``interval`` seconds in the worker that holds ``LEADER_LOCK``."""

    def __init__(self, *, connect: Callable[[], Any], round_: Callable[[], Any],
                 interval: float = INTERVAL_SECONDS) -> None:
        self._connect, self._round, self._interval = connect, round_, interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="agents-morning-brief", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        conn = None
        while not self._stop.wait(self._interval if conn is not None else 5.0):
            try:
                if conn is None:
                    conn = self._connect()
                    row = conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                                       (LEADER_LOCK,)).fetchone()
                    if not (row and row[0]):
                        conn.close()
                        conn = None
                        self._stop.wait(self._interval)
                        continue
                self._round()
            except Exception as exc:  # noqa: BLE001
                logger.warning("Morning brief: round failed (%s)", type(exc).__name__)
                try:
                    if conn is not None:
                        conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
