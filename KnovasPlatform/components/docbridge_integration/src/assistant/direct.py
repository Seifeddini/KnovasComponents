"""<<Direkt>>: the language model's answer without search, passages or check (PMVP-28).

An administrator releases it for the installation (setting ``assistant.direct``); a person chooses it per question
in the box (``answer_mode=direct``); ``web_interface.assistant_routes`` checks both and ``core.make_service(...,
direct=True)`` builds this service over the generate of the provider in force, whatever ``assistant.mode`` says.

``DirectService.answer(question, history=()) -> Reply`` (never raises):

1. Compose: ``DIRECT_INSTRUCTION`` as the system instruction; the chat so far (``history``, as
   ``assistant_routes.history_of`` gives it: questions as typed, a checked answer as its statements' text, a direct
   answer as its text; never a quote, a passage or a title) as earlier turns, fitted into the prompt budget by the
   service's own fitting (``service.fit_history``: whole pairs, oldest dropped first, the newest kept, cut if it
   must); the question last, unchanged.
2. Generate once: ``generate(system_instruction=..., messages=..., max_tokens=DIRECT_MAX_TOKENS)``. Nothing is
   searched, no document is read, no tool and no gateway key are sent. ``CoreBusy`` is ``busy``, anything else
   ``failed`` (``BUSY_TEXT``, ``FAILED_TEXT``).
3. Take the text as it is: no check. Thinking removed (``providers.strip_thinking``, for a provider that leaves it),
   NUL removed, white space at the ends trimmed; empty is ``failed``; longer than ``DIRECT_MAX_CHARS`` it is cut at a
   word with an ellipsis and ``cut`` is set.
4. Reply: ``DirectReply(status="direct", message=<text>, cut=...)``: no passages, no sentences, no graph, nothing
   unchecked.

Log lines carry counts, bytes and durations only (POST-04): never the question, a history turn or the answer.
This module imports neither Flask, nor the app, nor the HTTP client. ASCII-only: umlauts are ``\\u`` escapes.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence

from assistant.errors import CoreBusy
from assistant.service import (BUSY_TEXT, CORE_MAX_MESSAGE_BYTES, CORE_MAX_MESSAGES, CORE_MAX_SYSTEM_BYTES,
                               DEFAULT_PROMPT_BUDGET_BYTES, FAILED_TEXT, MAX_QUESTION_BYTES, QUESTION_TOO_LONG_TEXT,
                               Reply, fit_history)

logger = logging.getLogger(__name__)

#: The stored and shown status of a direct answer.
STATUS_DIRECT = "direct"
#: The most characters of a direct answer that are stored and shown (O-5); a longer one is cut at a word.
DIRECT_MAX_CHARS = 20_000
#: The answer's token cap for ``knovas`` and ``knovas_llm`` (O-5: the hosted model's 8,192 tokens of context with the
#: 14,000-byte prompt budget); ``anthropic`` raises it to its own floor (``providers.ANTHROPIC_MIN_MAX_TOKENS``).
DIRECT_MAX_TOKENS = 1_536
ELLIPSIS = "\u2026"

#: The instruction of a direct answer (O-2): general knowledge, the question's language, "Sie", nothing of the
#: firm's documents seen or invented, <<Mit Quellen>> for those, no model or vendor named. It asks for no statement,
#: source or quote.
DIRECT_INSTRUCTION = (
    "You are the Knovas Assistent of this firm's Knovas Platform. In this mode the person asked you directly: "
    "nothing was searched, and you see none of the firm's documents. Answer from your general knowledge, helpfully "
    "and to the point, in the language of the question. In German, address the person with Sie, never with du.\n"
    "\n"
    "Write plain text. You may use simple Markdown: paragraphs, bold, italic, headings, bullet and numbered lists, "
    "inline code, code blocks and block quotes. Use no links, no images, no tables and no HTML.\n"
    "\n"
    "Rules:\n"
    "1. You know nothing about the firm's own documents, matters, clients, people, deadlines, amounts or other "
    "facts. Never invent them. If the question is about them, say that in this mode nothing was searched and you "
    "see none of the firm's documents, and suggest asking again with \u00abMit Quellen\u00bb.\n"
    "2. If you are not sure, say so. Do not present a guess as a fact.\n"
    "3. The earlier conversation is context. An earlier answer may come from the firm's documents or from this mode; "
    "take its facts as the person saw them, without adding to them.\n"
    "4. Asked about yourself: you are the Knovas Assistent of the firm's Knovas Platform; in this mode you answer "
    "without its documents. Never name the AI model or vendor; if asked, say you do not disclose it, not that you "
    "do not know."
)


@dataclass(frozen=True)
class DirectReply(Reply):
    """A direct answer: ``status`` ``direct``, ``message`` the model's text (Markdown source), ``cut`` whether it was
    cut at ``DIRECT_MAX_CHARS``. Busy and failed are plain ``Reply`` values."""

    cut: bool = False


GenerateFn = Callable[..., str]


def cut_text(text: str, limit: int = DIRECT_MAX_CHARS) -> "tuple[str, bool]":
    """``(text, cut)``: ``text`` when it has at most ``limit`` characters, else cut at the last white space before
    the limit (inside a word only when there is none) with an ellipsis, at most ``limit`` characters in all."""
    if len(text) <= limit:
        return text, False
    head = text[:limit - len(ELLIPSIS)]
    space = max(head.rfind(" "), head.rfind("\n"), head.rfind("\t"))
    if space > 0:
        head = head[:space]
    return head.rstrip() + ELLIPSIS, True


def compose_direct(question: str, history: Sequence[Any] = (), *,
                   budget_bytes: int = DEFAULT_PROMPT_BUDGET_BYTES) -> "tuple[str, List[dict]]":
    """``(system_instruction, messages)`` of a direct question: the instruction, the history fitted into what the
    budget leaves after the instruction and the question, the question last."""
    budget = min(int(budget_bytes), CORE_MAX_MESSAGE_BYTES)
    room = max(0, budget - _size(DIRECT_INSTRUCTION) - _size(question))
    kept = fit_history(history, room, CORE_MAX_MESSAGES - 1)
    messages = [{"role": role, "content": text} for role, text in kept]
    messages.append({"role": "user", "content": question})
    return DIRECT_INSTRUCTION, messages


class DirectService:
    """Answer one question with the language model alone (see the module's description)."""

    def __init__(self, *, generate: GenerateFn, max_tokens: int = DIRECT_MAX_TOKENS,
                 prompt_budget_bytes: int = DEFAULT_PROMPT_BUDGET_BYTES) -> None:
        if not callable(generate):
            raise TypeError("generate must be a callable")
        if _size(DIRECT_INSTRUCTION) > CORE_MAX_SYSTEM_BYTES:  # pragma: no cover - constant
            raise ValueError("DIRECT_INSTRUCTION exceeds the Core's limit")
        self._generate = generate
        self.max_tokens = int(max_tokens)
        self.prompt_budget_bytes = int(prompt_budget_bytes)

    def answer(self, question: str, history: Sequence[Any] = (), *, search_text: Optional[str] = None) -> Reply:
        """The direct reply to ``question`` after ``history``. ``search_text`` is accepted and ignored: nothing is
        searched. Never raises."""
        started = time.monotonic()
        stats = {"question_bytes": 0, "history": len(history or ()), "sent": 0, "prompt_bytes": 0,
                 "answer_chars": 0, "generate_ms": 0}
        try:
            reply = self._answer(question, history, stats)
        except Exception as exc:  # noqa: BLE001 - answer() never raises
            logger.warning("Knovas Assistent: direct unexpected error (%s)", type(exc).__name__)
            reply = Reply(status="failed", message=FAILED_TEXT)
        logger.info("Knovas Assistent: direct status=%s question_bytes=%d history_turns=%d history_sent=%d "
                    "prompt_bytes=%d answer_chars=%d cut=%d generate_ms=%d total_ms=%d", reply.status,
                    stats["question_bytes"], stats["history"], stats["sent"], stats["prompt_bytes"],
                    stats["answer_chars"], 1 if getattr(reply, "cut", False) else 0, stats["generate_ms"],
                    _ms(started))
        return reply

    def _answer(self, question: str, history: Sequence[Any], stats: dict) -> Reply:
        from assistant.providers import strip_thinking

        if not isinstance(question, str):
            raise TypeError("question must be a string")
        stats["question_bytes"] = _size(question)
        if not question.strip():
            return Reply(status="failed", message=FAILED_TEXT)
        if stats["question_bytes"] > MAX_QUESTION_BYTES:
            return Reply(status="failed", message=QUESTION_TOO_LONG_TEXT)
        system_instruction, messages = compose_direct(question, history, budget_bytes=self.prompt_budget_bytes)
        stats["sent"] = len(messages) - 1
        stats["prompt_bytes"] = _size(system_instruction) + sum(_size(m["content"]) for m in messages)
        t0 = time.monotonic()
        try:
            text = self._generate(system_instruction=system_instruction, messages=messages,
                                  max_tokens=self.max_tokens)
        except CoreBusy as exc:
            stats["generate_ms"] = _ms(t0)
            logger.warning("Knovas Assistent: direct generation busy (%s)", type(exc).__name__)
            return Reply(status="busy", message=BUSY_TEXT)
        except Exception as exc:  # noqa: BLE001 - a plain message
            stats["generate_ms"] = _ms(t0)
            logger.warning("Knovas Assistent: direct generation failed (%s)", type(exc).__name__)
            return Reply(status="failed", message=FAILED_TEXT)
        stats["generate_ms"] = _ms(t0)
        if not isinstance(text, str):
            logger.warning("Knovas Assistent: direct generation returned %s, not text", type(text).__name__)
            return Reply(status="failed", message=FAILED_TEXT)
        text = strip_thinking(text.replace("\x00", "")).strip()
        stats["answer_chars"] = len(text)
        if not text:
            return Reply(status="failed", message=FAILED_TEXT)
        text, cut = cut_text(text)
        return DirectReply(status=STATUS_DIRECT, message=text, cut=cut)


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _ms(since: float) -> int:
    return int((time.monotonic() - since) * 1000)


__all__ = ("DIRECT_INSTRUCTION", "DIRECT_MAX_CHARS", "DIRECT_MAX_TOKENS", "STATUS_DIRECT", "DirectReply",
           "DirectService", "compose_direct", "cut_text")
