"""SS-963 NS-4: passages mode takes node hits, and a quote from draft text is labelled.

``POST /secured/query`` can return ``node_results[]`` when ``include_nodes`` is true.
With ``assistant.node_passages`` off (the default) the assistant does not ask for them
and does not turn them into passages. On, a node hit becomes one passage: its head
(the name) plus its context facts, merged with the document hits by stage-2 score.
``check_quote`` is unchanged and runs on that text. A statement whose quote stands in
a draft fact is labelled draft; one whose quote stands only in accepted text is not.

This file is ASCII-only.
"""
from __future__ import annotations

import contextlib
import json
import types

import pytest

from assistant.core import make_search, make_service
from assistant.service import (
    AssistantService,
    Passage,
    Sentence,
    node_passage_text,
    passages_from_rows,
    quote_from_draft,
)
from knovas_client import KnovasAPIClient
from platform_settings import REGISTRY
from web_interface.assistant_routes import stored_answer, stored_reply

NODE = "6f1c2c1e-0000-4000-8000-000000000001"
OTHER = "6f1c2c1e-0000-4000-8000-000000000002"
ACCEPTED = "Rollen legen fest wer lesen darf."
DRAFT = "Der Zugriff wird je Rolle geprueft."
HEAD = "Wie funktioniert RBAC"
DOC = "Die Frist betraegt drei Monate zum Monatsende."


def _node(**overrides):
    row = {
        "node_id": NODE,
        "type": "Question",
        "key": "MOD-RBAC/Q-HOW",
        "name": HEAD,
        "status": "draft",
        "score": 0.8,
        "matched_head": True,
        "context": [
            {"attribute": "answer", "text": ACCEPTED, "draft": False},
            {"attribute": "draft_text", "text": DRAFT, "draft": True},
        ],
    }
    row.update(overrides)
    return row


def _doc(text=DOC, pointer="mandate/frist.pdf", title="Frist", score=0.2, final_score=None):
    row = {"snippet": text, "doc_id": pointer, "title": title, "score": score, "page_number": 2}
    if final_score is not None:
        row["final_score"] = final_score
    return row


def _st(statement, source, quote):
    return json.dumps({"statement": statement, "source": source, "quote": quote}, ensure_ascii=False)


class _Rows(list):
    def __init__(self, rows, node_results=None):
        super().__init__(rows)
        self.node_results = list(node_results or [])


class _Search:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def __call__(self, question, limit):
        self.calls.append((question, limit))
        return self.rows


class _Generate:
    def __init__(self, text):
        self.text = text
        self.calls = []

    def __call__(self, *, system_instruction, messages, max_tokens):
        self.calls.append({"system_instruction": system_instruction, "messages": messages, "max_tokens": max_tokens})
        return self.text


class _Settings:
    def __init__(self, values):
        self.values = dict(values)

    def value(self, key):
        return self.values.get(key)

    def secret(self, key):
        return None


class _StubConfig:
    def __init__(self, values):
        self._v = dict(values)

    def get(self, key, default=None):
        return self._v.get(key, default)

    def get_bool(self, key, default=False):
        return bool(self._v.get(key, default))

    def get_int(self, key, default=0):
        return int(self._v.get(key, default))


def _message(text, references):
    return types.SimpleNamespace(text=text, references=references)


# --- the flag ---------------------------------------------------------------------------------------


def test_the_flag_defaults_to_off():
    setting = REGISTRY["assistant.node_passages"]
    assert setting.fallback == "aus"
    assert setting.choices == ("aus", "an")
    assert setting.kind == "choice"
    assert setting.env == ("ASSISTANT_NODE_PASSAGES",)
    from assistant import providers

    assert providers.SETTING_NODE_PASSAGES == "assistant.node_passages"


def test_passages_mode_uses_node_results_only_when_the_flag_is_on():
    client = types.SimpleNamespace()
    split = lambda answer: (answer, [])  # noqa: E731
    off = make_service(_Settings({"assistant.enabled": "an", "assistant.provider": "knovas",
                                  "assistant.mode": "passages"}),
                       client, split=split)
    on = make_service(_Settings({"assistant.enabled": "an", "assistant.provider": "knovas",
                                 "assistant.mode": "passages", "assistant.node_passages": "an"}),
                      client, split=split)
    assert off.node_passages is False
    assert on.node_passages is True


def test_the_query_body_gains_include_nodes_only_when_asked():
    body = KnovasAPIClient._secured_query_request_body(object(), "Frage", limit=8)
    assert body == {"Input": "Frage", "limit": 8}
    asked = KnovasAPIClient._secured_query_request_body(object(), "Frage", limit=8, include_nodes=True)
    assert asked["include_nodes"] is True
    assert {k: v for k, v in asked.items() if k != "include_nodes"} == body


def test_a_secured_query_keeps_node_results_only_when_it_asked_for_them():
    node = _node()
    captured = {}

    class Response:
        def json(self):
            return {"results": [{"pointer": "mandate/frist.pdf", "title": "Frist", "text": DOC,
                                 "final_score": 0.2}],
                    "node_results": [node]}

    client = KnovasAPIClient(_StubConfig({"api.base_url": "https://knovas.test"}))
    client.mtls_enabled = True

    def _make_request(method, endpoint, data=None, **kwargs):
        captured["data"] = data
        return Response()

    client._make_request = _make_request
    asked = client.search_documents("Frage", limit=4, include_nodes=True)
    assert captured["data"]["include_nodes"] is True
    assert asked["node_results"] == [node]
    assert asked["results"]

    plain = client.search_documents("Frage", limit=4)
    assert "include_nodes" not in captured["data"]
    assert "node_results" not in plain


def test_search_asks_for_nodes_only_when_the_flag_is_on(monkeypatch):
    from web_interface import doc_fields_routes

    seen = {}

    def run_search(client, plan, *, query, limit, filters, include_nodes=False):
        seen["include_nodes"] = include_nodes
        return {"results": [_doc()], "node_results": [_node()]}

    monkeypatch.setattr(doc_fields_routes, "run_search", run_search)
    monkeypatch.setattr(doc_fields_routes, "search_plan",
                        lambda *args, **kwargs: types.SimpleNamespace(refusal=None))
    client = types.SimpleNamespace(secured_mode=lambda: True,
                                   keeping_snippets=lambda: contextlib.nullcontext())
    split = lambda answer: (answer, [])  # noqa: E731

    off = make_search(client, split=split, include_nodes=False)("Frage", 5)
    assert seen["include_nodes"] is False
    assert isinstance(off, list) and not hasattr(off, "node_results")

    on = make_search(client, split=split, include_nodes=True)("Frage", 5)
    assert seen["include_nodes"] is True
    assert [row["node_id"] for row in on.node_results] == [NODE]


# --- passages ---------------------------------------------------------------------------------------


def test_without_node_results_document_rows_stay_in_search_order():
    rows = [_doc(score=0.1, final_score=0.1), _doc(text="Ein zweiter Satz im Dokument.", pointer="b.pdf",
                                                   title="Zweiter", score=0.9, final_score=0.9)]
    passages = passages_from_rows(rows)
    assert [p.pointer for p in passages] == ["mandate/frist.pdf", "b.pdf"]
    assert [p.number for p in passages] == [1, 2]
    assert all(p.kind == "document" and p.node_id is None and p.fact_id is None for p in passages)


def test_a_node_passage_is_its_head_plus_its_context_facts():
    text = node_passage_text(HEAD, _node()["context"])
    assert text.index(HEAD) < text.index(ACCEPTED) < text.index(DRAFT)
    passages = passages_from_rows([], node_results=[_node(matched_head=False)])
    (passage,) = passages
    assert passage == Passage(
        number=1, pointer="node:" + NODE, title=HEAD, page=None, text=text, score=0.8,
        kind="node", node_id=NODE, status="draft",
        draft_spans=passage.draft_spans,
    )
    assert passage.text == text
    assert DRAFT in passage.text and ACCEPTED in passage.text
    assert quote_from_draft(passage, DRAFT) is True
    assert quote_from_draft(passage, ACCEPTED) is False
    assert quote_from_draft(passage, HEAD) is False


def test_at_most_three_context_facts_become_the_passage():
    facts = [{"attribute": "a%d" % n, "text": "Fakt Nummer %d steht hier." % n, "draft": False} for n in range(1, 6)]
    (passage,) = passages_from_rows([], node_results=[_node(context=facts, status="accepted")])
    assert "Fakt Nummer 3 steht hier." in passage.text
    assert "Fakt Nummer 4 steht hier." not in passage.text
    assert passage.status == "accepted"


def test_node_and_document_passages_merge_by_stage_two_score():
    rows = [
        _doc(final_score=0.95, score=0.1, pointer="high.pdf", title="Hoch"),
        _doc(final_score=0.1, score=0.99, pointer="low.pdf", title="Tief"),
    ]
    nodes = [_node(score=0.5), _node(node_id=OTHER, name="Ein anderer Knoten", score=0.2,
                                     context=[{"attribute": "answer", "text": "Nachbartext mit drei Worten.",
                                               "draft": False}],
                                     status="accepted")]
    passages = passages_from_rows(rows, node_results=nodes)
    assert [(p.kind, p.pointer) for p in passages] == [
        ("document", "high.pdf"),
        ("node", "node:" + NODE),
        ("node", "node:" + OTHER),
        ("document", "low.pdf"),
    ]
    assert [p.number for p in passages] == [1, 2, 3, 4]


def test_the_merged_list_keeps_at_most_the_limit():
    rows = [_doc(final_score=0.4, pointer="a.pdf"), _doc(final_score=0.3, pointer="b.pdf",
                                                         text="Zweiter Dokumenttext mit Worten.")]
    nodes = [_node(score=0.9), _node(node_id=OTHER, score=0.1, name="Kleiner Knoten",
                                     context=[{"attribute": "answer", "text": "Wenig relevante Worte hier.",
                                               "draft": False}])]
    passages = passages_from_rows(rows, node_results=nodes, limit=2)
    assert [(p.kind, p.node_id or p.pointer) for p in passages] == [("node", NODE), ("document", "a.pdf")]
    assert [p.number for p in passages] == [1, 2]


def test_a_node_without_text_or_with_a_bad_id_is_not_a_passage():
    blank = _node(name="  ", context=[{"attribute": "answer", "text": "  ", "draft": False}])
    bad = _node(node_id="../etc/passwd", name="Nein")
    passages = passages_from_rows([_doc()], node_results=[blank, bad, "not a row"])
    assert [p.kind for p in passages] == ["document"]


def test_one_fact_id_is_kept_on_the_passage():
    (passage,) = passages_from_rows([], node_results=[_node(
        context=[{"attribute": "answer", "text": ACCEPTED, "draft": False, "fact_id": "fact-7"}])])
    assert passage.fact_id == "fact-7"
    (several,) = passages_from_rows([], node_results=[_node()])
    assert several.fact_id is None


def test_the_flag_off_ignores_node_results_the_search_attached():
    rows = _Rows([_doc()], [_node()])
    reply = AssistantService(search=_Search(rows), generate=_Generate('{"no_answer": true}'),
                             node_passages=False).answer("Wie funktioniert RBAC?")
    assert [p.kind for p in reply.passages] == ["document"]
    assert all(p.node_id is None for p in reply.passages)


def test_a_statement_quoted_from_draft_text_is_labelled_and_one_from_accepted_text_is_not():
    rows = _Rows([_doc(final_score=0.1)], [_node(score=0.9)])
    answer = "\n".join([
        _st("Der Zugriff wird je Rolle geprueft.", 1, DRAFT),
        _st(ACCEPTED, 1, ACCEPTED),
        _st("Die Frist betraegt drei Monate.", 2, "Frist betraegt drei Monate"),
    ])
    reply = AssistantService(search=_Search(rows), generate=_Generate(answer),
                             node_passages=True).answer("Wie funktioniert RBAC?")
    assert [(s.text, s.draft, s.refs) for s in reply.sentences] == [
        ("Der Zugriff wird je Rolle geprueft.", True, (1,)),
        ("Rollen legen fest wer lesen darf.", False, (1,)),
        ("Die Frist betraegt drei Monate.", False, (2,)),
    ]
    assert reply.sentences[0].quote == DRAFT
    assert reply.passages[0].kind == "node" and reply.passages[0].node_id == NODE
    assert DRAFT in reply.passages[0].text
    text, references = stored_answer(reply)
    stored = json.loads(text)
    assert stored["statements"][0]["draft"] is True
    assert "draft" not in stored["statements"][1]
    restored = stored_reply(_message(text, references))
    assert [(s.draft, s.quote) for s in restored.sentences] == [
        (True, DRAFT), (False, ACCEPTED), (False, "Frist betraegt drei Monate"),
    ]


def test_quoting_only_the_head_of_a_draft_node_is_not_labelled_draft():
    rows = _Rows([], [_node()])
    reply = AssistantService(
        search=_Search(rows), generate=_Generate(_st(HEAD + " im Detail.", 1, "Wie funktioniert RBAC")),
        node_passages=True).answer("Wie funktioniert RBAC?")
    assert reply.sentences == [Sentence(text=HEAD + " im Detail.", refs=(1,), quote=HEAD, draft=False)]


def test_the_prompt_holds_the_node_text_the_check_reads():
    rows = _Rows([], [_node()])
    generate = _Generate(_st("Der Zugriff wird je Rolle geprueft.", 1, DRAFT))
    AssistantService(search=_Search(rows), generate=generate, node_passages=True).answer("Wie funktioniert RBAC?")
    prompt = generate.calls[0]["messages"][-1]["content"]
    assert HEAD in prompt and DRAFT in prompt and ACCEPTED in prompt
