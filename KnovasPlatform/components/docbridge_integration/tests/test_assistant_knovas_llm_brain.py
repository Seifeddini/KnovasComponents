"""BET-2026-12-llm-hosting (decided 2026-12-03): <<Brain-Werkzeuge>> with the language model Knovas hosts.

The person asks in the Platform; the Platform sends one request to the hosted model's gateway (LiteLLM) with the
Knovas MCP server as a tool, the company's gateway key and the person's principal assertion in LiteLLM's
``x-mcp-knovas-*`` headers; LiteLLM runs the model's ``knovas-search`` and asks the model once more with the results,
and returns the calls and results in ``provider_specific_fields`` (seen on janik-lab with LiteLLM 1.110.3). The
other side is ``tests/fake_knovas_llm.py`` (a real HTTPS server on 127.0.0.1 with a client certificate), reached by the
real ``KnovasAPIClient``.

Pinned: the request (tool entry, no tool_choice, the two headers and nothing else of the person, the assertion freshly
signed for the person and verifiable with the broker's public key), the answer read and checked as Claude's, the
settings rules, the failures (no gateway key, no person), and that no log line holds a key, the assertion, the
question, a search text, a passage or the answer. This file is ASCII-only.
"""
from __future__ import annotations

import json
import logging

import pytest

import fake_knovas_llm as fake
from assistant import providers
from assistant.brain_tools import BRAIN_SYSTEM_INSTRUCTION, HOSTED_BRAIN_SYSTEM_INSTRUCTION, BrainToolsService
from assistant.core import make_service
from identity.assertion import AssertionVerifier
from identity.broker_key import load_or_create_signer, public_pem
from knovas_client import HOSTED_LLM_MCP_ASSERTION_HEADER, HOSTED_LLM_MCP_KEY_HEADER
from test_assistant_knovas_llm import (  # noqa: F401 - fixtures
    KEY, PSEUDONYM, USER_ID, _Usage, _save, key_dir, llm, pki, settings, signed_client, split,
)

GW_KEY = "knovas_gw_test-not-a-key"
QUESTION = "Bis wann muss die Kuendigung Seefeldstrasse eintreffen?"
SEARCH_TEXT = "Kuendigung Seefeldstrasse Eintreffen"
POINTER = "Mietvertraege/Seefeldstrasse/mietvertrag.pdf"
PASSAGE = "Die Kuendigung muss spaetestens am 31. Maerz 2027 beim Vermieter eintreffen."
QUOTE = "muss spaetestens am 31. Maerz 2027 beim Vermieter eintreffen"
ANSWER = json.dumps({"statement": "Die Kuendigung muss bis 31. Maerz 2027 eintreffen.", "source": POINTER,
                     "quote": QUOTE})
NEVER_LOGGED = (KEY, GW_KEY, QUESTION, SEARCH_TEXT, PASSAGE, "Seefeldstrasse", PSEUDONYM, USER_ID)


def _search_result(*results):
    return json.dumps({"notice": "quoted", "result_count": len(results), "results": list(results)})


def litellm_payload(content=ANSWER, *, tool="knovas-search", arguments=None, result=None, finish="stop"):
    """LiteLLM 1.110.3's answer to a chat completion with MCP tools, as janik-lab returned it."""
    arguments = json.dumps({"query": SEARCH_TEXT}) if arguments is None else arguments
    result = _search_result({"title": POINTER, "passages": [PASSAGE]}) if result is None else result
    payload = fake.chat_payload(content, prompt_tokens=2085, completion_tokens=72)
    payload["choices"][0]["finish_reason"] = finish
    payload["choices"][0]["message"]["provider_specific_fields"] = {
        "mcp_list_tools": [{"type": "function", "function": {"name": "knovas-search"}}],
        "mcp_tool_calls": [{"id": "call_1", "type": "function", "function": {"name": tool, "arguments": arguments}}],
        "mcp_call_results": [{"tool_call_id": "call_1", "name": tool, "result": result}],
    }
    return payload


def _on(settings, **more):
    values = dict(enabled="an", provider="knovas_llm", knovas_llm_api_key=KEY, mode="brain_mcp", brain_mcp_key=GW_KEY)
    values.update(more)
    _save(settings, **{k: v for k, v in values.items() if v is not None})


def _service(settings, client, usage=None):
    return make_service(settings, client, split=None, pseudonym=lambda: PSEUDONYM, usage=usage)


def test_the_hosted_model_searches_as_the_person_and_its_answer_is_checked(llm, signed_client, settings, key_dir):
    _on(settings)
    llm.chat = fake.Answer(payload=litellm_payload())
    usage = _Usage()
    service = _service(settings, signed_client, usage)
    assert isinstance(service, BrainToolsService) and service.instruction == HOSTED_BRAIN_SYSTEM_INSTRUCTION

    reply = service.answer(QUESTION)

    assert reply.status == "answered"
    assert [s.text for s in reply.sentences] == ["Die Kuendigung muss bis 31. Maerz 2027 eintreffen."]
    assert [p.pointer for p in reply.passages] == [POINTER]
    (sent,) = llm.sent(fake.CHAT_PATH)
    assert llm.sent(fake.QUERY_PATH) == []                     # the Platform searches nothing itself
    body = sent.body
    assert body["tools"] == [{"type": "mcp", "server_label": "knovas", "server_url": "litellm_proxy/mcp/knovas",
                              "require_approval": "never"}]
    assert "tool_choice" not in body                           # LiteLLM would force a second call with it
    assert body["user"] == PSEUDONYM and body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0] == {"role": "system", "content": HOSTED_BRAIN_SYSTEM_INSTRUCTION}
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers[HOSTED_LLM_MCP_KEY_HEADER] == f"Bearer {GW_KEY}"
    kid = (key_dir / "broker_ed25519.kid").read_text().strip()
    claims = AssertionVerifier({kid: public_pem(key_dir)}).verify(sent.headers[HOSTED_LLM_MCP_ASSERTION_HEADER],
                                                                   tenant=fake.TENANT)
    assert claims.subject == USER_ID and claims.tenant == fake.TENANT
    assert sent.client_cn == fake.TENANT                       # the tenant's certificate
    assert "principal_assertion" not in sent.raw.decode() and "actor" not in body
    assert usage.calls and usage.calls[0]["input_tokens"] == 2085


def test_each_request_carries_a_fresh_assertion(llm, signed_client, settings):
    _on(settings)
    llm.chat = fake.Answer(payload=litellm_payload())
    service = _service(settings, signed_client)
    service.answer(QUESTION)
    service.answer(QUESTION)
    first, second = (r.headers[HOSTED_LLM_MCP_ASSERTION_HEADER] for r in llm.sent(fake.CHAT_PATH))
    assert first != second                                     # single use at the Core: never one twice


def test_the_instruction_allows_one_search_and_no_fetch():
    assert "exactly once" in HOSTED_BRAIN_SYSTEM_INSTRUCTION and "knovas-search" in HOSTED_BRAIN_SYSTEM_INSTRUCTION
    assert "Call fetch" not in HOSTED_BRAIN_SYSTEM_INSTRUCTION and "Call fetch" in BRAIN_SYSTEM_INSTRUCTION
    assert HOSTED_BRAIN_SYSTEM_INSTRUCTION.split("How to work")[0] == BRAIN_SYSTEM_INSTRUCTION.split("How to work")[0]


def test_without_a_signed_in_person_nothing_is_sent(llm, settings):
    _on(settings)
    llm.chat = fake.Answer(payload=litellm_payload())
    unsigned = fake.real_client(llm)                           # no principal broker
    reply = _service(settings, unsigned).answer(QUESTION)
    assert reply.status == "failed" and llm.sent(fake.CHAT_PATH) == []


def test_without_a_gateway_key_nothing_is_sent(llm, signed_client, settings):
    _on(settings, brain_mcp_key=None)
    reply = _service(settings, signed_client).answer(QUESTION)
    assert reply.status == "failed" and llm.requests == []


@pytest.mark.parametrize("tool, arguments, result", [
    ("other-search", None, None),                              # a tool of another server
    ("knovas-search", "not json", None),                       # arguments that are no object
    ("knovas-search", None, "Tool call failed: {'error': 'tool_not_allowed'}"),
])
def test_a_foreign_or_failed_tool_call_gives_no_passage(llm, signed_client, settings, tool, arguments, result):
    _on(settings)
    llm.chat = fake.Answer(payload=litellm_payload(tool=tool, arguments=arguments, result=result))
    reply = _service(settings, signed_client).answer(QUESTION)
    assert reply.status != "answered" and reply.passages == []


def test_a_busy_gateway_is_busy(llm, signed_client, settings):
    _on(settings)
    llm.chat = fake.Answer(status=429, payload={"error": {"message": "busy"}})
    assert _service(settings, signed_client).answer(QUESTION).status == "busy"


def test_no_log_line_holds_a_key_the_assertion_or_any_text(llm, signed_client, settings, caplog):
    _on(settings)
    llm.chat = fake.Answer(payload=litellm_payload())
    with caplog.at_level(logging.DEBUG):
        _service(settings, signed_client).answer(QUESTION)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assertion = llm.sent(fake.CHAT_PATH)[0].headers[HOSTED_LLM_MCP_ASSERTION_HEADER]
    for secret in NEVER_LOGGED + (assertion,):
        assert secret not in text
    assert "knovas_llm brain tools" in text and "tool_calls=1 tool_results=1" in text


def test_the_blocks_name_only_our_tools():
    blocks, stop = providers.hosted_brain_blocks(litellm_payload())
    assert [b["type"] for b in blocks] == ["mcp_tool_use", "mcp_tool_result", "text"]
    assert blocks[0]["name"] == "search" and blocks[0]["server_name"] == providers.BRAIN_MCP_SERVER_NAME
    assert blocks[0]["input"] == {"query": SEARCH_TEXT} and stop == "end_turn"
    foreign, _ = providers.hosted_brain_blocks(litellm_payload(tool="other-search"))
    assert foreign[0]["server_name"] != providers.BRAIN_MCP_SERVER_NAME


def test_the_page_takes_brain_tools_with_knovas_llm_and_a_gateway_key(settings):
    values = {"assistant.mode": "brain_mcp", "assistant.provider": "knovas_llm"}
    assert providers.brain_mcp_refusal(settings, values) == providers.BRAIN_MCP_NEEDS_GATEWAY_KEY
    assert providers.brain_mcp_refusal(settings, {**values, "assistant.brain_mcp_key": GW_KEY}) is None
    _on(settings)
    problems = providers.settings_problems(settings)
    assert providers.SETTING_MODE not in problems and providers.SETTING_BRAIN_MCP_KEY not in problems
