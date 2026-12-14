"""The single shell (only the chat) is the standard view where the chat is on (Siran, 14 Dec 2026)."""
import pytest

from web_interface.app import single_shell_enabled

CHAT = {"PLATFORM_CHAT_ENABLED": "true", "AGENTS_VIEW_ENABLED": "true"}


def test_on_by_default_where_the_chat_is_on():
    assert single_shell_enabled(dict(CHAT)) is True


@pytest.mark.parametrize("off", ["false", "0", "no", "off", " False "])
def test_opt_out(off):
    assert single_shell_enabled({**CHAT, "PLATFORM_SINGLE_SHELL": off}) is False


@pytest.mark.parametrize("env", [{}, {"PLATFORM_CHAT_ENABLED": "true"}, {"AGENTS_VIEW_ENABLED": "true"},
                                 {"PLATFORM_SINGLE_SHELL": "true"}])
def test_never_without_the_chat(env):
    assert single_shell_enabled(env) is False


def test_explicit_on_still_on():
    assert single_shell_enabled({**CHAT, "PLATFORM_SINGLE_SHELL": "true"}) is True
