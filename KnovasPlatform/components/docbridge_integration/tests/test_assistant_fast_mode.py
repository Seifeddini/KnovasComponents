"""Fast mode for <<Wissensgraph>> (the founder, 2026-11-30: an answer took about 8 s).

Claude Opus 5.5's requests of the knowledge graph mode ask for ``speed: "fast"`` (same model, faster output, twice
the token price); a fast request that fails is sent once more at standard speed; other models never ask for it; the
environment can switch it off. No test reaches Anthropic. ASCII-only.
"""
from __future__ import annotations

import time

import pytest

from assistant import providers
from test_assistant_brain_graph import FakeAnthropic, message, text

KEY = "sk-ant-test-not-a-key"  # obviously fake


@pytest.fixture(autouse=True)
def no_real_anthropic(monkeypatch):
    def refuse(**kwargs):
        raise AssertionError("a test tried to build a real Anthropic client")

    monkeypatch.setattr(providers, "_sdk_client", refuse)
    monkeypatch.delenv(providers.FAST_MODE_ENV, raising=False)


def _turn(model, fake):
    return providers.make_brain_graph_turn(api_key=KEY, model=model, client_factory=fake)(
        system_instruction="Regeln", messages=[{"role": "user", "content": "Frage"}], tools=[],
        tool_choice={"type": "auto"}, max_tokens=1536, deadline_at=time.monotonic() + 100, min_seconds=1)


def _answer():
    return message(text('{"no_answer": true}'))


def test_opus_5_5_asks_for_fast_mode():
    fake = FakeAnthropic(_answer())
    _turn("claude-opus-5-5", fake)
    assert len(fake.requests) == 1 and fake.requests[0]["speed"] == "fast"
    assert fake.requests[0]["model"] == "claude-opus-5-5"


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-haiku-5-5", "claude-haiku-4-5"])
def test_other_models_never_ask_for_it(model):
    fake = FakeAnthropic(_answer())
    _turn(model, fake)
    assert "speed" not in fake.requests[0]


@pytest.mark.parametrize("value", ["aus", "off", "0", "false", "Nein"])
def test_the_environment_switches_it_off(monkeypatch, value):
    monkeypatch.setenv(providers.FAST_MODE_ENV, value)
    fake = FakeAnthropic(_answer())
    _turn("claude-opus-5-5", fake)
    assert "speed" not in fake.requests[0]


def test_a_failed_fast_request_is_sent_again_at_standard_speed():
    fake = FakeAnthropic(RuntimeError("fast mode rate limit"), _answer())
    response = _turn("claude-opus-5-5", fake)
    assert response is not None
    assert [r.get("speed") for r in fake.requests] == ["fast", None]
    first, second = (dict(r) for r in fake.requests)
    first.pop("speed")
    assert first == second  # the same request, only the speed differs
