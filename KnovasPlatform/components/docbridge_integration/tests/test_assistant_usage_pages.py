"""PMVP-26: the Knovas Assistent's usage and the way back from a pseudonym, on the pages of the real app.

- ``/settings``: a person sees their own usage of the running and the last month; an administrator also the
  installation's sum, never a single person's; nobody else sees the administrators' card.
- ``POST /settings/pseudonym``: an administrator reads the person a pseudonym belongs to; found, not found, refused,
  aborted (an expired form, a text that is no pseudonym) and error each leave their row in the audit log, and
  without that row nothing is shown.
- the whole way through the pages with ``assistant.provider = knovas_llm``: every question of a person goes to the
  model with that person's pseudonym and without any claim, the usage is right after three answers and stays when
  the chat is deleted (the order's acceptance points).

The app is the real one on the test database; its Knovas client is a stand-in that records what the hosted model
would be sent (the wire itself is pinned in test_assistant_knovas_llm.py). Nothing reaches Knovas. ASCII-only.
"""
from __future__ import annotations

import contextlib
import html as html_lib
import json
import logging
import re
from datetime import date

import pytest
from cryptography.fernet import Fernet

pytest.importorskip("flask")

import conftest  # noqa: E402
import fake_knovas_llm as fake  # noqa: E402
import platform_settings as ps  # noqa: E402
from identity import audit, pseudonyms  # noqa: E402
from identity.assistant_usage import UsageStore, local_today, month_before  # noqa: E402
from web_interface import assistant_usage_routes as pages  # noqa: E402

pytestmark = pytest.mark.skipif(not conftest.platform_db_reachable(),
                                reason="No PostgreSQL at the identity test DSN")

KEY = "knovas-llm-test-not-a-key"
QUESTION = "Welche Kuendigungsfrist gilt im Mandat Hardturm?"
PASSAGE = "Die Kuendigungsfrist betraegt drei Monate zum Monatsende."
POINTER = "mandate/Hardturm/Mietvertrag_Hardturm.pdf"
ANSWER = json.dumps({"statement": "Die Kuendigungsfrist betraegt drei Monate.", "source": 1,
                     "quote": "Kuendigungsfrist betraegt drei Monate"})
LLM = {"provider": "knovas_llm", "model": "knovas-llm-v1"}
UUID_PATH = re.compile(r"/fragen/([0-9a-fA-F-]{36})")


class _Answer:
    """What the stand-in's hosted model answers: a status and a JSON body."""

    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


class HostedClient(conftest.DummyKnovasClient):
    """The app's Knovas client on the secured API, with the hosted language model's route: it records every request
    the model would get and the principal in force around it."""

    secured = True
    current = None

    def __init__(self, config):
        super().__init__(config)
        self.search_results = [{"doc_id": POINTER, "title": "Mietvertrag_Hardturm.pdf", "page_number": 7,
                                "snippet": PASSAGE}]
        self.llm_requests = []
        self.principal = None
        self.status = 200
        HostedClient.current = self

    @contextlib.contextmanager
    def asserting_for(self, user):
        previous, self.principal = self.principal, user
        try:
            yield
        finally:
            self.principal = previous

    @contextlib.contextmanager
    def keeping_snippets(self):
        yield

    @contextlib.contextmanager
    def within_time(self, time_left):
        yield

    def hosted_llm_request(self, method, path, *, bearer, body=None, timeout=None):
        self.llm_requests.append({"method": method, "path": path, "bearer": bearer, "body": body,
                                  "principal_in_force": self.principal is not None})
        if self.status != 200:
            return _Answer(self.status, {"error": "FEHLERTEXT-DER-GEGENSEITE"})
        return _Answer(200, fake.chat_payload("<think>GEDANKEN</think>" + ANSWER, prompt_tokens=1200,
                                              completion_tokens=160))


@pytest.fixture
def settings_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("PLATFORM_SETTINGS_KEY", key)
    return key


@pytest.fixture
def app(platform_db, tmp_path, monkeypatch, settings_key):
    monkeypatch.setenv("ASSISTANT_ENABLED", "true")
    monkeypatch.setenv("ASSISTANT_PROVIDER", "knovas_llm")
    return conftest._identity_app(platform_db, tmp_path, monkeypatch, client_cls=HostedClient)


@pytest.fixture
def other_provider_app(platform_db, tmp_path, monkeypatch, settings_key):
    monkeypatch.delenv("ASSISTANT_PROVIDER", raising=False)
    return conftest._identity_app(platform_db, tmp_path, monkeypatch, client_cls=HostedClient)


@pytest.fixture
def people(identity_repo):
    return {"admin": conftest._person(identity_repo, "chef@kanzlei.ch", "Chef", "admin"),
            "mia": conftest._person(identity_repo, "mia@kanzlei.ch", "Mia Muster", "member"),
            "tom": conftest._person(identity_repo, "tom@kanzlei.ch", "Tom Test", "member")}


def _in(app, person):
    return conftest._signed_in(app, person.email)


def _box(app):
    return app.extensions["platform_settings"].box


def _main(page):
    return re.search(r"<main\b.*?</main>", page, flags=re.S).group(0)


def _text(fragment):
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def _card(page, card_id):
    found = re.search(r'<section class="settings-card" id="%s".*?</section>' % card_id, page, flags=re.S)
    return _text(found.group(0)) if found else None


def _settings(client):
    response = client.get("/settings")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _resolve(client, pseudonym, token=None):
    return client.post("/settings/pseudonym", data={"pseudonym": pseudonym,
                                                    "csrf_token": client._token if token is None else token})


def _audit_rows(conn):
    return [dict(r) for r in audit.recent(conn, action=pseudonyms.RESOLVE_ACTION, limit=50)][::-1]


def _save_key(app, admin):
    answer = _in(app, admin).post("/api/settings/platform", json={"values": {"assistant.knovas_llm_api_key": KEY}})
    assert answer.status_code == 200, answer.get_data(as_text=True)


# --- the usage cards ----------------------------------------------------------------------------------


def test_a_person_sees_their_own_usage_and_nothing_of_the_installation(app, people, platform_db):
    store = UsageStore(platform_db)
    for tokens_in, tokens_out in ((1200, 160), (1200, 160), (1200, 160)):
        store.add(people["mia"].id, input_tokens=tokens_in, output_tokens=tokens_out, **LLM)
    store.add(people["tom"].id, input_tokens=90000, output_tokens=7000, **LLM)
    page = _settings(_in(app, people["mia"]))
    card = _card(page, "assistantUsage")
    today = local_today()
    assert "Verbrauch des Knovas Assistenten" in card
    assert f"{pages.MONTHS[today.month - 1]} {today.year} (laufender Monat) 3 Anfragen" in card
    assert "3\u2019600 Tokens hinein" in card and "480 Tokens heraus" in card
    assert "(letzter Monat) 0 Anfragen" in card
    assert _card(page, "assistantUsageAdmin") is None
    assert "Pseudonym aufl" not in page and "/settings/pseudonym" not in page
    assert "90\u2019000" not in page and "93\u2019600" not in page          # neither Tom's nor the sum


def test_an_administrator_sees_the_sum_and_no_single_persons_usage(app, people, platform_db):
    store = UsageStore(platform_db)
    store.add(people["mia"].id, input_tokens=3601, output_tokens=481, requests=3, **LLM)
    store.add(people["tom"].id, input_tokens=90000, output_tokens=7000, **LLM)
    page = _settings(_in(app, people["admin"]))
    total = _card(page, "assistantUsageAdmin")
    assert "Knovas LLM: Verbrauch und Pseudonyme" in total
    assert "4 Anfragen \u00b7 93\u2019601 Tokens hinein \u00b7 7\u2019481 Tokens heraus" in total
    assert "Der Verbrauch einzelner Personen wird hier nicht gezeigt" in total
    own = _card(page, "assistantUsage")
    assert "(laufender Monat) 0 Anfragen" in own                 # the administrator's own usage: none
    main = _text(_main(page))
    for single in ("3 Anfragen", "1 Anfrage", "\u00b7 3\u2019601 Tokens", "481 Tokens heraus \u00b7", " 481 Tokens",
                   "\u00b7 90\u2019000 Tokens", "\u00b7 7\u2019000 Tokens", "Mia Muster", "Tom Test",
                   "mia@kanzlei.ch", "tom@kanzlei.ch"):
        assert single not in main, single
    assert 'action="/settings/pseudonym"' in page and "Pseudonym aufl\u00f6sen" in page


def test_the_last_month_stands_beside_the_running_one(app, people, platform_db):
    today = local_today()
    last_start, _ = month_before(today)
    store = UsageStore(platform_db)
    store.add(people["mia"].id, day=last_start, input_tokens=500, output_tokens=50, requests=2, **LLM)
    store.add(people["mia"].id, day=today, input_tokens=100, output_tokens=10, **LLM)
    card = _card(_settings(_in(app, people["mia"])), "assistantUsage")
    assert f"{pages.MONTHS[last_start.month - 1]} {last_start.year} (letzter Monat) 2 Anfragen" in card
    assert "(laufender Monat) 1 Anfrage \u00b7 100 Tokens hinein \u00b7 10 Tokens heraus" in card


def test_with_another_provider_and_no_usage_a_person_has_no_card(other_provider_app, people, platform_db):
    assert _card(_settings(_in(other_provider_app, people["mia"])), "assistantUsage") is None
    UsageStore(platform_db).add(people["mia"].id, input_tokens=100, output_tokens=10, **LLM)
    card = _card(_settings(_in(other_provider_app, people["mia"])), "assistantUsage")
    assert "(laufender Monat) 1 Anfrage" in card              # what was used earlier still shows


def test_usage_that_cannot_be_read_says_so_and_the_page_still_loads(app, people, monkeypatch):
    def broken(self, *args, **kwargs):
        raise RuntimeError("the database said no")

    monkeypatch.setattr(UsageStore, "of_person", broken)
    page = _settings(_in(app, people["admin"]))
    assert pages.UNAVAILABLE_TEXT in _card(page, "assistantUsage")
    assert pages.UNAVAILABLE_TEXT in _card(page, "assistantUsageAdmin")
    assert "the database said no" not in page


def test_the_numbers_and_the_months_in_words():
    from identity.assistant_usage import Usage

    assert pages.number(0) == "0" and pages.number(999) == "999" and pages.number(1234567) == "1\u2019234\u2019567"
    assert pages.usage_line(Usage(1, 1200, 180)) == "1 Anfrage \u00b7 1\u2019200 Tokens hinein \u00b7 180 Tokens heraus"
    rows, used = pages.two_months(lambda start, end: Usage(0, 0, 0), date(2026, 1, 15))
    assert [r["label"] for r in rows] == ["Januar 2026 (laufender Monat)", "Dezember 2025 (letzter Monat)"]
    assert used is False and pages.MONTHS[2] == "M\u00e4rz" and len(pages.MONTHS) == 12


def test_without_personal_accounts_the_settings_page_is_as_it_was(docbridge_app):
    client = docbridge_app.test_client()
    page = client.get("/login").get_data(as_text=True)
    client.post("/login", data={"login_name": "healthuser", "password": "healthpass123",
                                "csrf_token": conftest._csrf_from(page)})
    answer = client.get("/settings")
    assert answer.status_code == 200
    text = answer.get_data(as_text=True)
    assert "assistantUsage" not in text and "/settings/pseudonym" not in text
    assert client.post("/settings/pseudonym", data={"pseudonym": "ab" * 32}).status_code in (403, 404, 405)


# --- the way back from a pseudonym --------------------------------------------------------------------


def test_an_administrator_resolves_a_pseudonym_and_the_call_is_audited(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["mia"].id)
    answer = _resolve(_in(app, people["admin"]), wanted)
    assert answer.status_code == 200 and "Location" not in answer.headers       # never in an address
    page = answer.get_data(as_text=True)
    result = re.search(r'<p id="pseudonymResult"[^>]*data-result="([a-z_]+)"[^>]*>(.*?)</p>', page, flags=re.S)
    assert result.group(1) == "found"
    assert html_lib.unescape(result.group(2)) == "Das Pseudonym geh\u00f6rt zu Mia Muster (mia@kanzlei.ch)."
    (row,) = _audit_rows(platform_db)
    assert (row["outcome"], row["actor_email"]) == ("ok", "chef@kanzlei.ch")
    assert row["detail"] == {"result": "found", "pseudonym": wanted}


def test_the_form_post_needs_no_header_token_only_its_own_field(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    plain = conftest._signed_in(app, people["admin"].email, with_csrf=False)    # sends no X-CSRF-Token header
    token = conftest._csrf_from(plain.get("/settings").get_data(as_text=True))
    answer = plain.post("/settings/pseudonym", data={"pseudonym": wanted, "csrf_token": token})
    assert answer.status_code == 200 and "Tom Test (tom@kanzlei.ch)" in html_lib.unescape(
        answer.get_data(as_text=True))


def test_an_unknown_pseudonym_is_not_found_and_the_call_is_audited(app, people, platform_db):
    pseudonyms.pseudonym_for(platform_db, _box(app), people["mia"].id)
    answer = _resolve(_in(app, people["admin"]), "ab" * 32)
    assert answer.status_code == 200
    assert pages.NOT_FOUND_TEXT in html_lib.unescape(answer.get_data(as_text=True))
    assert 'data-result="not_found"' in answer.get_data(as_text=True)
    (row,) = _audit_rows(platform_db)
    assert row["outcome"] == "ok" and row["detail"] == {"result": "not_found", "pseudonym": "ab" * 32}


def test_someone_who_is_not_an_administrator_is_refused_and_the_call_is_audited(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    answer = _resolve(_in(app, people["mia"]), wanted)
    assert answer.status_code == 403
    page = html_lib.unescape(answer.get_data(as_text=True))
    assert pages.REFUSED_TEXT in page and 'data-result="refused"' in page
    assert "Tom Test" not in page and "tom@kanzlei.ch" not in page
    assert 'action="/settings/pseudonym"' not in page          # no form for her either
    (row,) = _audit_rows(platform_db)
    assert (row["outcome"], row["actor_email"]) == ("denied", "mia@kanzlei.ch")
    assert row["detail"] == {"result": "refused", "pseudonym": wanted}


def test_a_member_is_refused_whatever_the_forms_token(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    answer = _resolve(_in(app, people["mia"]), wanted, token="falsch")
    assert answer.status_code == 403 and "Tom Test" not in answer.get_data(as_text=True)
    assert [r["detail"]["result"] for r in _audit_rows(platform_db)] == ["refused"]


def test_an_expired_form_aborts_nothing_is_resolved_and_the_call_is_audited(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    for token in ("", "falsch"):
        answer = _resolve(_in(app, people["admin"]), wanted, token=token)
        assert answer.status_code == 400
        page = html_lib.unescape(answer.get_data(as_text=True))
        assert pages.EXPIRED_TEXT in page and "Tom Test" not in page and "tom@kanzlei.ch" not in page
    rows = _audit_rows(platform_db)
    assert [(r["outcome"], r["actor_email"]) for r in rows] == [("error", "chef@kanzlei.ch")] * 2
    assert rows[0]["detail"] == {"result": "aborted", "pseudonym": wanted, "reason": "form_expired"}


@pytest.mark.parametrize("typed", ["", "Mia Muster", "ab" * 31, "44444444-4444-4444-4444-444444444444"])
def test_a_text_that_is_no_pseudonym_aborts_and_the_call_is_audited(app, people, platform_db, typed):
    answer = _resolve(_in(app, people["admin"]), typed)
    assert answer.status_code == 400
    assert pages.NOT_A_PSEUDONYM_TEXT in html_lib.unescape(answer.get_data(as_text=True))
    (row,) = _audit_rows(platform_db)
    assert row["outcome"] == "error" and row["detail"]["result"] == "aborted"
    assert row["detail"]["pseudonym"] is None and row["detail"]["input_length"] == len(typed)


def test_a_secret_that_does_not_open_is_an_error_and_the_call_is_audited(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["mia"].id)
    app.extensions["platform_settings"].box = ps.SecretBox(Fernet.generate_key().decode())   # the key changed
    answer = _resolve(_in(app, people["admin"]), wanted)
    assert answer.status_code == 503
    page = html_lib.unescape(answer.get_data(as_text=True))
    assert pages.ERROR_REASON_TEXT["not_readable"] in page and "Mia Muster" not in _text(_main(page))
    (row,) = _audit_rows(platform_db)
    assert row["outcome"] == "error"
    assert row["detail"] == {"result": "error", "pseudonym": wanted, "reason": "not_readable"}


def test_without_the_audit_row_nothing_is_shown(app, people, platform_db, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)

    def no_audit(*args, **kwargs):
        raise RuntimeError("the audit table is gone")

    monkeypatch.setattr(pseudonyms.audit, "record_or_raise", no_audit)
    answer = _resolve(_in(app, people["admin"]), wanted)
    assert answer.status_code == 503
    page = html_lib.unescape(answer.get_data(as_text=True))
    assert pages.AUDIT_TEXT in page and "Tom Test" not in page and "tom@kanzlei.ch" not in page
    assert _audit_rows(platform_db) == []
    assert "AUDIT WRITE FAILED" in caplog.text
    assert wanted not in caplog.text and "tom@kanzlei.ch" not in caplog.text


def test_nobody_signed_in_reaches_nothing(app, people, platform_db):
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    answer = app.test_client().post("/settings/pseudonym", data={"pseudonym": wanted})
    assert answer.status_code in (302, 401) and "Tom Test" not in answer.get_data(as_text=True)
    assert _audit_rows(platform_db) == []


def test_resolving_writes_no_pseudonym_and_no_person_to_a_log(app, people, platform_db, caplog):
    caplog.set_level(logging.DEBUG)
    wanted = pseudonyms.pseudonym_for(platform_db, _box(app), people["mia"].id)
    admin = _in(app, people["admin"])
    _resolve(admin, wanted)
    _resolve(admin, "ab" * 32)
    for hidden in (wanted, "ab" * 32, "mia@kanzlei.ch", "Mia Muster", str(people["mia"].id)):
        assert hidden not in caplog.text, hidden


# --- the whole way through the pages ------------------------------------------------------------------


def _ask(client, question=QUESTION, url="/fragen"):
    return client.post(url, data={"question": question, "csrf_token": client._token})


def _chat_id(response):
    assert response.status_code == 303, (response.status_code, response.get_data(as_text=True)[:300])
    return UUID_PATH.search(response.headers["Location"]).group(1)


def test_three_answers_carry_the_persons_pseudonym_count_and_outlast_the_chat(app, people, platform_db, caplog):
    """The order's acceptance points, through the pages: the request carries the key and the pseudonym but no
    claim; the same person always the same pseudonym, another person another; the usage is right after three
    answers and stays when the chat is deleted."""
    caplog.set_level(logging.DEBUG)
    _save_key(app, people["admin"])
    mia = _in(app, people["mia"])
    hosted = HostedClient.current

    chat = _chat_id(_ask(mia))
    assert _chat_id(_ask(mia, "Und ab wann laeuft sie?", url=f"/fragen/{chat}")) == chat
    assert _chat_id(_ask(mia, "Und fuer wen gilt sie?", url=f"/fragen/{chat}")) == chat

    assert len(hosted.llm_requests) == 3
    expected = pseudonyms.pseudonym_for(platform_db, _box(app), people["mia"].id)
    for sent in hosted.llm_requests:
        assert (sent["method"], sent["path"], sent["bearer"]) == ("POST", "/llm/v1/chat/completions", KEY)
        assert sent["body"]["user"] == expected                 # the same person, always the same pseudonym
        assert set(sent["body"]) == {"model", "messages", "max_tokens", "user", "chat_template_kwargs"}
        text = json.dumps(sent["body"])
        for hidden in (str(people["mia"].id), "mia@kanzlei.ch", "Mia Muster", "principal_assertion", "actor"):
            assert hidden not in text
    page = mia.get(f"/fragen/{chat}").get_data(as_text=True)
    assert "Die Kuendigungsfrist betraegt drei Monate" in page and "GEDANKEN" not in page

    card = _card(_settings(mia), "assistantUsage")
    assert "(laufender Monat) 3 Anfragen \u00b7 3\u2019600 Tokens hinein \u00b7 480 Tokens heraus" in card

    assert mia.post(f"/fragen/{chat}/loeschen", data={"csrf_token": mia._token}).status_code == 303
    assert platform_db.execute("SELECT count(*) FROM assistant_chats").fetchone()[0] == 0
    card = _card(_settings(mia), "assistantUsage")
    assert "(laufender Monat) 3 Anfragen \u00b7 3\u2019600 Tokens hinein \u00b7 480 Tokens heraus" in card

    tom = _in(app, people["tom"])
    _ask(tom)
    other = hosted.llm_requests[-1]["body"]["user"]
    assert other != expected and other == pseudonyms.pseudonym_for(platform_db, _box(app), people["tom"].id)
    total = _card(_settings(_in(app, people["admin"])), "assistantUsageAdmin")
    assert "4 Anfragen \u00b7 4\u2019800 Tokens hinein \u00b7 640 Tokens heraus" in total

    # An administrator finds Mia by the pseudonym the model was sent.
    found = _resolve(_in(app, people["admin"]), expected)
    assert "Mia Muster (mia@kanzlei.ch)" in html_lib.unescape(found.get_data(as_text=True))

    for hidden in (expected, other, KEY, QUESTION, PASSAGE, "Kuendigungsfrist betraegt"):
        assert hidden not in caplog.text, hidden


def test_a_failed_answer_counts_nothing_and_shows_the_plain_message(app, people, platform_db):
    from assistant.service import BUSY_TEXT, FAILED_TEXT

    _save_key(app, people["admin"])
    mia = _in(app, people["mia"])
    for status, message in ((429, BUSY_TEXT), (401, FAILED_TEXT), (500, FAILED_TEXT)):
        HostedClient.current.status = status
        answer = _ask(mia)
        assert answer.status_code == 200
        assert message in html_lib.unescape(answer.get_data(as_text=True))
    assert platform_db.execute("SELECT count(*) FROM assistant_usage").fetchone()[0] == 0
    assert "FEHLERTEXT" not in answer.get_data(as_text=True)


def test_without_the_key_nothing_is_sent_to_the_model(app, people, platform_db):
    mia = _in(app, people["mia"])
    answer = _ask(mia)
    assert answer.status_code == 200 and HostedClient.current.llm_requests == []
    assert platform_db.execute("SELECT count(*) FROM platform_settings WHERE key = %s",
                               (pseudonyms.SECRET_KEY,)).fetchone()[0] == 0     # no pseudonym was needed either


def test_the_pseudonyms_secret_never_reaches_a_page(app, people, platform_db):
    _save_key(app, people["admin"])
    _ask(_in(app, people["mia"]))
    secret = pseudonyms.PseudonymSecret(platform_db, _box(app)).read()
    admin = _in(app, people["admin"])
    shown = _settings(admin) + admin.get("/api/settings/platform").get_data(as_text=True)
    assert secret.hex() not in shown and pseudonyms.SECRET_KEY not in shown
    refused = admin.post("/api/settings/platform", json={"values": {pseudonyms.SECRET_KEY: "neu"}})
    assert refused.status_code == 400
    assert pseudonyms.PseudonymSecret(platform_db, _box(app)).read() == secret
