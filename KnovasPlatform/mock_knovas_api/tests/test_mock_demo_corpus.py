"""MOCK_DEMO_CORPUS and MOCK_SEARCH: invented documents and a search by words for a test environment (PMVP-26).

With `MOCK_DEMO_CORPUS=kanzlei` the mock holds six invented documents of a law firm; with `MOCK_SEARCH=words` a
question finds them by its words. Without the two variables the mock answers exactly as before.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

MOCK_DIR = Path(__file__).resolve().parents[1]
TESTING = MOCK_DIR / "testing.py"

if not TESTING.is_file():  # pragma: no cover - a checkout without the mock
    pytest.skip("mock_knovas_api/testing.py is not in this checkout", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("knovas_mock_testing", TESTING)
testing = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(testing)

LEASE = "kanzlei/mandate/2026-0142/Mietvertrag_Seefeldstrasse_48.docx"
MEMO = "kanzlei/mandate/2026-0142/Memo_Kuendigungsmoeglichkeiten.docx"
RULES = "kanzlei/intern/Personalreglement_2025.pdf"


def _pointers(client, question):
    body = client.post("/secured/query", json={"Input": question}).get_json()
    return body["pointers"]


@pytest.fixture
def kanzlei(monkeypatch):
    monkeypatch.setenv("MOCK_DEMO_CORPUS", "kanzlei")
    monkeypatch.setenv("MOCK_SEARCH", "words")
    return testing.load_mock_app().test_client()


def test_the_corpus_is_added_only_when_asked(monkeypatch):
    monkeypatch.delenv("MOCK_DEMO_CORPUS", raising=False)
    plain = len(testing.mock_state(testing.load_mock_app()).documents)
    monkeypatch.setenv("MOCK_DEMO_CORPUS", "kanzlei")
    assert len(testing.mock_state(testing.load_mock_app()).documents) == plain + 6


def test_a_question_finds_the_lease_and_the_memo_by_its_words(kanzlei):
    found = _pointers(kanzlei, "Bis wann kann die Muster AG den Mietvertrag Seefeldstrasse k\u00fcndigen?")
    assert found[0] in (LEASE, MEMO) and {LEASE, MEMO} <= set(found)
    assert RULES not in found[:2]


def test_the_best_match_comes_first(kanzlei):
    assert _pointers(kanzlei, "Wie viele Ferientage gibt es ab 50 laut Personalreglement?")[0] == RULES


def test_common_words_alone_find_nothing(kanzlei):
    assert _pointers(kanzlei, "Was steht in den Dokumenten?") == []


def test_the_passages_are_the_documents_text(kanzlei):
    body = kanzlei.post("/secured/query", json={"Input": "Mietzins Seefeldstrasse"}).get_json()
    lease = next(r for r in body["results"] if r["pointer"] == LEASE)
    assert "CHF 8'400 netto pro Monat" in lease["ingested_summary"]["text"]


def test_without_word_search_the_whole_query_must_match(monkeypatch):
    monkeypatch.setenv("MOCK_DEMO_CORPUS", "kanzlei")
    monkeypatch.delenv("MOCK_SEARCH", raising=False)
    client = testing.load_mock_app().test_client()
    assert _pointers(client, "Bis wann kann die Muster AG den Mietvertrag k\u00fcndigen?") == []
    assert LEASE in _pointers(client, "Seefeldstrasse 48")


def test_a_hit_carries_its_text_as_the_server_serves_it(kanzlei):
    body = kanzlei.post("/secured/query", json={"Input": "Mietzins Seefeldstrasse"}).get_json()
    lease = next(r for r in body["results"] if r["pointer"] == LEASE)
    (chunk,) = lease["top_chunks"]
    assert "CHF 8'400 netto pro Monat" in chunk["original_text"]
    assert lease["snippet"] == chunk["snippet"] == chunk["original_text"][:240]
