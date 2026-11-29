"""PMVP-26: what the Knovas Assistent used of a language model, counted per person (identity/assistant_usage.py,
migration 0029_assistant_usage).

The migration (a new table only, numbers only, hanging on the person and on nothing else), the counts (requests and
tokens per person, day, provider and model; right after three answers; two answers at once both count), the two
reads (a person's own; the installation's sum, never a person), the months, and what the order asks of the chats:
deleting a chat leaves the usage, removing the person removes it.

On the test database. This file is ASCII-only.
"""
from __future__ import annotations

import threading
import uuid
from datetime import date, datetime

import psycopg
import pytest

from conftest import PLATFORM_DB_TEST_DSN, platform_db_reachable
from identity import migrate
from identity.assistant_usage import Usage, UsageStore, local_today, month_before, month_of
from identity.chats import ChatStore

needs_db = pytest.mark.skipif(not platform_db_reachable(), reason="No PostgreSQL at the identity test DSN")

PASSWORD = "korrektes-pferd-batterie"
LLM = {"provider": "knovas_llm", "model": "knovas-llm-v1"}


class _NoDatabase:
    """A connection that fails the test if anything reaches it."""

    def execute(self, *args, **kwargs):
        raise AssertionError("the database was touched")


@pytest.fixture
def store(platform_db):
    return UsageStore(platform_db)


@pytest.fixture
def mia(identity_repo):
    return identity_repo.create(email="mia@kanzlei.ch", display_name="Mia", password=PASSWORD)


@pytest.fixture
def tom(identity_repo):
    return identity_repo.create(email="tom@kanzlei.ch", display_name="Tom", password=PASSWORD)


def _rows(conn):
    return conn.execute("SELECT user_id, day, provider, model, requests, input_count, output_count "
                        "FROM assistant_usage ORDER BY day, provider, model").fetchall()


# --- the migration ------------------------------------------------------------------------------------


def _migration_sql():
    [m] = [m for m in migrate.discover() if m.version == "0029_assistant_usage"]
    return m.sql


def _statements(sql):
    without_comments = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    return [s.strip() for s in without_comments.split(";") if s.strip()]


def test_the_migration_is_the_next_number_and_the_newest():
    versions = [m.version for m in migrate.discover()]
    assert [v for v in versions if v.startswith("0029_")] == ["0029_assistant_usage"]
    assert versions.index("0029_assistant_usage") == versions.index("0028_agents") + 1


def test_the_migration_only_creates_its_own_table_and_index():
    statements = _statements(_migration_sql())
    assert len(statements) == 2
    assert statements[0].startswith("CREATE TABLE IF NOT EXISTS assistant_usage (")
    assert statements[1].startswith("CREATE INDEX IF NOT EXISTS idx_assistant_usage_day ON assistant_usage ")
    # Both statements create; nothing in them alters, drops or writes (the one DELETE is the cascade's).
    joined = " ".join(statements).upper().replace("ON DELETE CASCADE", "")
    for forbidden in ("ALTER ", "DROP ", "UPDATE ", "DELETE ", "INSERT ", "TRUNCATE ", "TRIGGER", "CREATE OR REPLACE"):
        assert forbidden not in joined


def _shape(conn):
    """Every table's columns, constraints and indexes, as text."""
    schema = conn.execute("SELECT current_schema()").fetchone()[0]
    shape = {}
    for table, column, kind, nullable, default in conn.execute(
            "SELECT table_name, column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = %s ORDER BY table_name, ordinal_position", (schema,)):
        shape.setdefault(table, []).append(("column", f"{column} {kind} {nullable} {default}"))
    for table, name, definition in conn.execute(
            "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
            "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s ORDER BY c.relname, k.conname", (schema,)):
        shape.setdefault(table, []).append(("constraint", f"{name} {definition}"))
    for table, name, definition in conn.execute(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = %s ORDER BY tablename, indexname",
            (schema,)):
        shape.setdefault(table, []).append(("index", f"{name} {definition.replace(schema + '.', '')}"))
    return shape


@needs_db
def test_the_migration_adds_one_table_and_changes_no_existing_one():
    schema = f"t{uuid.uuid4().hex[:12]}"
    with psycopg.connect(PLATFORM_DB_TEST_DSN, autocommit=True) as conn:
        conn.execute(f'CREATE SCHEMA "{schema}"')
        try:
            conn.execute(f'SET search_path TO "{schema}"')
            earlier = [m for m in migrate.discover() if m.version < "0029_"]
            migrate.apply(conn, migrations=earlier)
            before = _shape(conn)
            migrate.apply(conn)
            after = _shape(conn)
        finally:
            conn.execute(f'DROP SCHEMA "{schema}" CASCADE')
    assert {table: after.get(table) for table in before} == before
    assert set(after) - set(before) == {"assistant_usage"}


@needs_db
def test_the_table_holds_numbers_and_hangs_on_the_person_only(platform_db):
    columns = dict(platform_db.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'assistant_usage' "
        "AND table_schema = current_schema()").fetchall())
    assert columns == {"user_id": "uuid", "day": "date", "provider": "text", "model": "text",
                       "requests": "bigint", "input_count": "bigint", "output_count": "bigint"}
    references = platform_db.execute(
        "SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.relname = 'assistant_usage' AND k.contype = 'f' "
        "AND n.nspname = current_schema()").fetchall()
    assert [r[0] for r in references] == ["FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE"]


# --- counting -----------------------------------------------------------------------------------------


@needs_db
def test_the_usage_of_a_person_is_right_after_three_answers(store, mia, platform_db):
    today = local_today()
    for tokens_in, tokens_out in ((1200, 180), (900, 60), (1500, 240)):
        store.add(mia.id, input_tokens=tokens_in, output_tokens=tokens_out, **LLM)
    start, end = month_of(today)
    assert store.of_person(mia.id, start=start, end=end) == Usage(requests=3, input_tokens=3600, output_tokens=480)
    assert _rows(platform_db) == [(mia.id, today, "knovas_llm", "knovas-llm-v1", 3, 3600, 480)]


@needs_db
def test_one_row_per_person_day_provider_and_model(store, mia, tom, platform_db):
    monday, tuesday = date(2026, 11, 16), date(2026, 11, 17)
    store.add(mia.id, day=monday, input_tokens=10, output_tokens=1, **LLM)
    store.add(mia.id, day=monday, input_tokens=10, output_tokens=1, **LLM)
    store.add(mia.id, day=tuesday, input_tokens=20, output_tokens=2, **LLM)
    store.add(mia.id, day=monday, provider="knovas_llm", model="knovas-llm-v2", input_tokens=30, output_tokens=3)
    store.add(mia.id, day=monday, provider="anthropic", model="claude-opus-5-5", input_tokens=40, output_tokens=4)
    store.add(tom.id, day=monday, input_tokens=50, output_tokens=5, **LLM)
    counted = sorted((str(u) == str(mia.id), d, p, m, r, i, o) for u, d, p, m, r, i, o in _rows(platform_db))
    assert counted == sorted([
        (True, monday, "knovas_llm", "knovas-llm-v1", 2, 20, 2),
        (True, tuesday, "knovas_llm", "knovas-llm-v1", 1, 20, 2),
        (True, monday, "knovas_llm", "knovas-llm-v2", 1, 30, 3),
        (True, monday, "anthropic", "claude-opus-5-5", 1, 40, 4),     # the table takes other providers
        (False, monday, "knovas_llm", "knovas-llm-v1", 1, 50, 5),
    ])


@needs_db
def test_two_answers_at_once_both_count(store, mia, platform_db):
    schema = platform_db.execute("SELECT current_schema()").fetchone()[0]
    errors = []
    start = threading.Barrier(8)

    def worker():
        try:
            with psycopg.connect(PLATFORM_DB_TEST_DSN, autocommit=True) as conn:
                conn.execute(f'SET search_path TO "{schema}"')
                start.wait(timeout=10)
                for _ in range(5):
                    UsageStore(conn).add(mia.id, input_tokens=100, output_tokens=10, **LLM)
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert errors == []
    span = month_of(local_today())
    assert store.of_person(mia.id, start=span[0], end=span[1]) == Usage(40, 4000, 400)


@needs_db
def test_an_answer_without_token_counts_is_a_request_of_zero_tokens(store, mia):
    store.add(mia.id, input_tokens=0, output_tokens=0, **LLM)
    span = month_of(local_today())
    assert store.of_person(mia.id, start=span[0], end=span[1]) == Usage(1, 0, 0)


@pytest.mark.parametrize("change", [
    {"provider": ""}, {"provider": "zwei worte"}, {"provider": "x" * 41}, {"provider": None},
    {"model": ""}, {"model": "Welche Frist gilt?"}, {"model": "x" * 101}, {"model": 7},
    {"input_tokens": -1}, {"input_tokens": 1.5}, {"input_tokens": "12"}, {"input_tokens": True},
    {"output_tokens": -1}, {"output_tokens": None}, {"requests": -1}, {"requests": "1"},
    {"day": "2026-11-16"}, {"day": datetime(2026, 11, 16, 9, 0)},
])
def test_a_bad_value_is_refused_before_the_database(change):
    values = {"input_tokens": 1, "output_tokens": 1, **LLM, **change}
    with pytest.raises(ValueError) as caught:
        UsageStore(_NoDatabase()).add(str(uuid.uuid4()), **values)
    assert "Welche Frist" not in str(caught.value)


@pytest.mark.parametrize("person", [None, "", "mia@kanzlei.ch", 4711])
def test_a_person_that_is_not_an_id_is_refused_before_the_database(person):
    store = UsageStore(_NoDatabase())
    with pytest.raises(ValueError):
        store.add(person, input_tokens=1, output_tokens=1, **LLM)
    with pytest.raises(ValueError):
        store.of_person(person, start=date(2026, 11, 1), end=date(2026, 12, 1))


@needs_db
def test_an_unknown_person_cannot_be_counted(store):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.add(str(uuid.uuid4()), input_tokens=1, output_tokens=1, **LLM)


# --- reading ------------------------------------------------------------------------------------------


@needs_db
def test_a_person_reads_their_own_usage_and_the_installation_the_sum(store, mia, tom):
    day = date(2026, 11, 16)
    store.add(mia.id, day=day, input_tokens=100, output_tokens=10, **LLM)
    store.add(mia.id, day=day, input_tokens=100, output_tokens=10, **LLM)
    store.add(tom.id, day=day, input_tokens=1000, output_tokens=500, **LLM)
    span = {"start": date(2026, 11, 1), "end": date(2026, 12, 1)}
    assert store.of_person(mia.id, **span) == Usage(2, 200, 20)
    assert store.of_person(tom.id, **span) == Usage(1, 1000, 500)
    assert store.of_installation(**span) == Usage(3, 1200, 520)


def test_the_store_offers_no_way_to_list_the_usage_of_each_person():
    """The planner's assumption: an administrator sees the installation's sum, not single people."""
    reads = sorted(name for name in vars(UsageStore) if not name.startswith("_") and name != "add")
    assert reads == ["of_installation", "of_person"]
    import inspect

    assert "user_id" not in inspect.signature(UsageStore.of_installation).parameters


@needs_db
def test_the_running_and_the_last_month(store, mia):
    for day, tokens in ((date(2026, 9, 30), 1), (date(2026, 10, 1), 10), (date(2026, 10, 31), 100),
                        (date(2026, 11, 1), 1000), (date(2026, 11, 30), 10000), (date(2026, 12, 1), 100000)):
        store.add(mia.id, day=day, input_tokens=tokens, output_tokens=0, **LLM)
    today = date(2026, 11, 17)
    this, last = month_of(today), month_before(today)
    assert (this, last) == ((date(2026, 11, 1), date(2026, 12, 1)), (date(2026, 10, 1), date(2026, 11, 1)))
    assert store.of_person(mia.id, start=this[0], end=this[1]) == Usage(2, 11000, 0)
    assert store.of_person(mia.id, start=last[0], end=last[1]) == Usage(2, 110, 0)


@pytest.mark.parametrize("today, this, last", [
    (date(2026, 1, 15), (date(2026, 1, 1), date(2026, 2, 1)), (date(2025, 12, 1), date(2026, 1, 1))),
    (date(2026, 12, 31), (date(2026, 12, 1), date(2027, 1, 1)), (date(2026, 11, 1), date(2026, 12, 1))),
    (date(2028, 3, 31), (date(2028, 3, 1), date(2028, 4, 1)), (date(2028, 2, 1), date(2028, 3, 1))),
])
def test_months_across_the_turn_of_the_year(today, this, last):
    assert month_of(today) == this and month_before(today) == last


@needs_db
def test_nothing_counted_reads_as_zero(store, mia):
    span = {"start": date(2026, 11, 1), "end": date(2026, 12, 1)}
    assert store.of_person(mia.id, **span) == Usage(0, 0, 0) == store.of_installation(**span)


# --- the chats and the person -------------------------------------------------------------------------


@needs_db
def test_the_usage_stays_when_the_chat_is_deleted(store, mia, platform_db):
    """The order's acceptance point: right after three answers, and still there once the chat is gone."""
    chats = ChatStore(platform_db)
    chat_id = chats.create_chat(owner=mia.id, title="Welche Frist gilt?")
    for number in range(3):
        chats.add_message(chat_id, owner=mia.id, role="user", text=f"Frage {number}")
        chats.add_message(chat_id, owner=mia.id, role="assistant", text="{}")
        store.add(mia.id, input_tokens=1000, output_tokens=100, **LLM)
    span = month_of(local_today())
    counted = Usage(3, 3000, 300)
    assert store.of_person(mia.id, start=span[0], end=span[1]) == counted
    chats.delete_chat(chat_id, owner=mia.id)
    assert platform_db.execute("SELECT count(*) FROM assistant_chats").fetchone()[0] == 0
    assert platform_db.execute("SELECT count(*) FROM assistant_messages").fetchone()[0] == 0
    assert store.of_person(mia.id, start=span[0], end=span[1]) == counted
    assert store.of_installation(start=span[0], end=span[1]) == counted


@needs_db
def test_the_usage_goes_with_the_person(store, mia, tom, platform_db):
    store.add(mia.id, input_tokens=1000, output_tokens=100, **LLM)
    store.add(tom.id, input_tokens=10, output_tokens=1, **LLM)
    platform_db.execute("DELETE FROM users WHERE id = %s", (mia.id,))
    span = month_of(local_today())
    assert [str(row[0]) for row in _rows(platform_db)] == [str(tom.id)]
    assert store.of_installation(start=span[0], end=span[1]) == Usage(1, 10, 1)


@needs_db
def test_the_table_holds_no_text(store, mia, platform_db):
    store.add(mia.id, input_tokens=1000, output_tokens=100, **LLM)
    ((row,),) = platform_db.execute("SELECT row_to_json(t)::text FROM assistant_usage t").fetchall()
    assert set(__import__("json").loads(row)) == {"user_id", "day", "provider", "model", "requests", "input_count",
                                                  "output_count"}
