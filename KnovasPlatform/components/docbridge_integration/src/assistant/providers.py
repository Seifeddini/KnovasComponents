"""The language model the customer chooses for the Knovas Assistent (PMVP-25).

Founder, 2026-11-21: the Platform calls the language model itself, and the customer chooses the provider on the
Platform's settings page. Four installation-wide settings of the registry (``platform_settings.REGISTRY``) decide,
read through its ``Resolver`` per request, so a change applies without a restart:

- ``assistant.enabled``: ``an`` or ``aus`` (``aus`` by default; ``ASSISTANT_ENABLED`` pins it). Off,
  ``core.make_service`` returns ``core.OFF`` and nothing is searched or generated.
- ``assistant.provider``: ``knovas`` (the Core's ``/secured/llm/generate``, ``core.make_generate``, unchanged),
  ``anthropic`` (Claude, ``make_anthropic_generate`` here) or ``knovas_llm`` (the language model Knovas hosts,
  called by the Platform itself, ``make_knovas_llm_generate`` here; PMVP-26, section below).
- ``assistant.model``: with ``anthropic``, one of ``ANTHROPIC_MODELS`` (``claude-opus-5-5`` by default).
- ``assistant.anthropic_api_key``: the secret, sealed by the registry's ``SecretBox``.

``make_anthropic_generate`` gives the same ``generate(*, system_instruction, messages, max_tokens) -> str`` the
service takes from ``core.make_generate``, so the service and the check do not change. One request with the
official SDK (``client.beta.messages.create``): effort ``medium``, the server-side fallback on a policy decline,
no temperature (the current models refuse it) and no thinking setting (adaptive is the default and cannot be
switched off on Opus 5.5). ``max_tokens`` is at least ``ANTHROPIC_MIN_MAX_TOKENS``: thinking counts against it, and
a cut answer loses statements. The client waits ``ANTHROPIC_TIMEOUT_SECONDS`` and never retries (the coordinator,
2026-11-21): a 429 or 529 is "ausgelastet" at once and the person asks again, so no ``retry-after`` wait can outlast
nginx's 180 seconds (FU-08).

What the provider receives is what the service composed and nothing else (POST-02): the system instruction and
the messages, each reduced to its role and its content (the passages the person's search returned, the question
and its history).

The answer: the text is the ``text`` blocks joined. ``stop_reason == "refusal"`` -> ``CoreFailed``;
``max_tokens`` -> the text as it is (the check drops a cut last line). Errors: ``RateLimitError`` and HTTP 529 ->
``CoreBusy`` ("gerade ausgelastet"); the key refused (401, 403), any other HTTP error, no connection and a
timeout -> ``CoreFailed``. The mapped error is raised outside the SDK's ``except`` block, so it carries neither
the SDK's exception (whose request holds the key in a header) as its cause nor as its context.

The key comes from the resolved setting, passed to the client per call. This module never reads it from a file,
never logs it and never puts it into an exception or a page. Without a key no client is built (the SDK would
otherwise take credentials from the environment or a profile on disk) and the call fails with ``CoreFailed``. The
client always talks to ``ANTHROPIC_BASE_URL``, whatever the environment's ``ANTHROPIC_BASE_URL`` says.

This module's log lines carry the model's name, the stop reason, token counts, durations and exception class names
only (POST-04). The SDK's and the HTTP libraries' own loggers would print a request's body (the instruction, the
passages, the question) and a transport error's text at DEBUG; the app holds them at INFO or above whatever
``LOG_LEVEL`` says (``web_interface.app._configure_logging_for_wsgi``, FU-39).

``connection_test`` is the settings page's "Verbindung testen": one call with an invented passage and question.

<<Brain-Werkzeuge>> (PMVP-20 brain-mcp): with ``assistant.mode`` ``brain_mcp`` (only with ``anthropic``),
``make_brain_mcp_ask`` calls Claude with the MCP connector against the Knovas MCP gateway
(``assistant.brain_mcp_url``, ``https://mcp.knovas.ch/mcp`` by default, only under ``knovas.ch``) with the
company's gateway key (``assistant.brain_mcp_key``, a secret) as the server's ``authorization_token``: the same
request as above plus ``mcp_servers``, an ``mcp_toolset`` that allows only ``search`` and ``fetch``, and the beta
``mcp-client-2025-11-20``; within a wall-clock deadline (PMVP-24's numbers). ``assistant.brain_tools`` reads the
tool results and checks the answer. ``settings_problems``, ``settings_warnings`` and ``brain_mcp_refusal`` are the
settings page's lines and its refusal. Then Anthropic receives the gateway key with every question and calls the
gateway with it; the gateway reads with the company's key, not as the person.

<<Wissensgraph>> (PMVP-20 brain-graph): with ``assistant.mode`` ``brain_graph`` (only with ``anthropic``),
``make_brain_graph_turn`` makes one request of a tool loop with client tools (``assistant.brain_graph`` runs the loop,
``assistant.graph_reads`` the reads of the tenant's knowledge graph through the Core): no MCP server, no second key.

The language model Knovas hosts (PMVP-26): with ``assistant.provider`` ``knovas_llm``,
``make_knovas_llm_generate`` sends one OpenAI-style request to ``POST /llm/v1/chat/completions`` on the secured API's
own host, through ``KnovasAPIClient.hosted_llm_request``: the tenant's client certificate (the client's, renewed by
the client) and the tenant's key for the language model (``assistant.knovas_llm_api_key``, a secret) as
``Authorization: Bearer``, **no principal assertion, no actor, no signature header**. The body holds ``model``
(``assistant.knovas_llm_model``, ``knovas-llm-v1`` by default), the system instruction and the messages,
``max_tokens``, ``user`` (the asking person's pseudonym, ``identity.pseudonyms``; without one nothing is sent) and
``chat_template_kwargs: {"enable_thinking": false}``; no ``stream``, no ``cache_salt``. The answer is
``choices[0].message.content`` with every ``<think>...</think>`` block removed (``strip_thinking``); its ``usage`` is
handed to ``record_usage`` (``identity.assistant_usage``). 429 -> ``CoreBusy``; everything else -> ``CoreFailed``
with a reason code and the status, never the answer's text; never retried; one log line per call (the model, the
tokens, the milliseconds, the kind of outcome). ``knovas_llm_connection_test`` is its "Verbindung testen"
(``GET /llm/v1/models``). The modes <<Brain-Werkzeuge>> and <<Wissensgraph>> stay with ``anthropic`` only.

The model a person chooses (PMVP-27): ``assistant.models`` (with ``anthropic``) and ``assistant.knovas_llm_models``
(with ``knovas_llm``) list the models an administrator allows, names separated by commas; ``model_choice`` gives the
allowed list and the default for the provider in force (the picker, the route's check and ``core.make_service`` read
it), ``models_problem`` and ``canonical_models`` are the registry's check of the two entries, ``MODEL_LABELS`` the
picker's names. With ``knovas`` nothing may be chosen.

The SDK is imported when a call is made, not when this module is imported: the settings page imports this module.
This module is ASCII-only: umlauts are ``\\u`` escapes.
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Union

import requests

from assistant.errors import CoreBusy, CoreError, CoreFailed

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# The settings (platform_settings.REGISTRY) and their values
# ---------------------------------------------------------------------------

SETTING_ENABLED = "assistant.enabled"
SETTING_PROVIDER = "assistant.provider"
SETTING_MODEL = "assistant.model"
SETTING_API_KEY = "assistant.anthropic_api_key"
#: \u00abBrain-Werkzeuge\u00bb (PMVP-20 brain-mcp): the answer mode, the gateway's address and the company's gateway key.
SETTING_MODE = "assistant.mode"
SETTING_BRAIN_MCP_URL = "assistant.brain_mcp_url"
SETTING_BRAIN_MCP_KEY = "assistant.brain_mcp_key"
#: <<Ohne Beleg>> (the founder, 2026-11-28): whether the statements the check removed are stored and shown apart
#: (``an``; the environment also takes ``true`` and the other values of ``ON_VALUES``) or only counted (``aus``).
SETTING_SHOW_UNCHECKED = "assistant.show_unchecked"
#: <<Direkt>> (PMVP-28): whether a person may ask the language model directly, without search, passages or check
#: (``an``) or not (``aus``, the default); read per request by ``web_interface.assistant_routes.direct_released``.
SETTING_DIRECT = "assistant.direct"
#: The warning under it on the settings page (O-15).
DIRECT_WARNING = (
    "Antworten ohne Quellen werden nicht gepr\u00fcft: Sie k\u00f6nnen falsch oder erfunden sein, auch zu Ihren "
    "Mandaten, Personen und Fristen."
)

MODE_PASSAGES = "passages"
MODE_BRAIN_MCP = "brain_mcp"
#: \u00abWissensgraph\u00bb (PMVP-20 brain-graph): Claude reads the tenant's knowledge graph with tools the Platform runs.
MODE_BRAIN_GRAPH = "brain_graph"
MODES = (MODE_PASSAGES, MODE_BRAIN_MCP, MODE_BRAIN_GRAPH)

PROVIDER_KNOVAS = "knovas"
PROVIDER_ANTHROPIC = "anthropic"
#: The language model Knovas hosts, called by the Platform itself (PMVP-26).
PROVIDER_KNOVAS_LLM = "knovas_llm"
PROVIDERS = (PROVIDER_KNOVAS, PROVIDER_ANTHROPIC, PROVIDER_KNOVAS_LLM)
#: The settings of ``knovas_llm``: the tenant's key for the language model (a secret) and the model's name.
SETTING_KNOVAS_LLM_KEY = "assistant.knovas_llm_api_key"
SETTING_KNOVAS_LLM_MODEL = "assistant.knovas_llm_model"
DEFAULT_KNOVAS_LLM_MODEL = "knovas-llm-v1"

#: The models the customer may choose. ``claude-haiku-4-5`` (previous generation, still served) is offered as an
#: approximate stand-in for a smaller, self-hosted open model (the founder, 2026-11-28): it is asked without the
#: fields it does not take (``model_fields``).
ANTHROPIC_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-haiku-4-5")
#: The offered models of the previous generation: no ``output_config.effort``, no server-side refusal fallback (no
#: ``fallbacks``, no fallback beta) and no adaptive thinking (no thinking setting is sent to any model; extended
#: thinking would need ``budget_tokens`` and stays off). 200K context, 64K output; tool use as the others.
PREVIOUS_GENERATION_MODELS = frozenset({"claude-haiku-4-5"})
DEFAULT_ANTHROPIC_MODEL = "claude-opus-5-5"

#: What switches the assistant on. The page offers "an" and "aus"; a deployment's ASSISTANT_ENABLED may also say
#: true, on, yes, ja or 1. Anything else is off.
ON_VALUES = frozenset({"an", "on", "true", "yes", "ja", "1"})

# ---------------------------------------------------------------------------
# The Anthropic call
# ---------------------------------------------------------------------------

#: The only address the client talks to: an ANTHROPIC_BASE_URL in the environment is not honoured (FU-39).
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_TIMEOUT_SECONDS = 60.0
#: No retry: the SDK would wait whatever ``retry-after`` a 429 or 529 names, past nginx's 180 seconds.
ANTHROPIC_MAX_RETRIES = 0
#: The least ``max_tokens`` on this path: thinking counts against it (the probe used about 200 tokens per answer,
#: but a cut answer loses statements). The service asks for less (``service.DEFAULT_MAX_TOKENS``, sized for the
#: Core's model); here it is raised to this.
ANTHROPIC_MIN_MAX_TOKENS = 8_000
ANTHROPIC_EFFORT = "medium"
ANTHROPIC_BETAS = ("server-side-fallback-2026-07-01",)
ANTHROPIC_FALLBACKS = "default"


def model_fields(name: str, extra_betas: tuple = ()) -> Dict[str, Any]:
    """The request fields that depend on the model, in the order every request sends them: ``output_config`` (effort
    medium), ``betas`` (the server-side fallback's, then ``extra_betas``) and ``fallbacks``. A model of
    ``PREVIOUS_GENERATION_MODELS`` takes none of the three: it gets only ``betas`` with ``extra_betas`` (the MCP
    connector's), and nothing when there are none. The current models' requests are exactly as before."""
    if name in PREVIOUS_GENERATION_MODELS:
        return {"betas": list(extra_betas)} if extra_betas else {}
    return {"output_config": {"effort": ANTHROPIC_EFFORT}, "betas": list(ANTHROPIC_BETAS) + list(extra_betas),
            "fallbacks": ANTHROPIC_FALLBACKS}
#: HTTP answers that mean "busy, ask again later": rate limited, overloaded.
BUSY_STATUSES = frozenset({429, 529})

ClientFactory = Callable[..., Any]
Value = Union[None, str, Callable[[], Any]]
GenerateFn = Callable[..., str]


def is_enabled(value: Any) -> bool:
    """Whether a value of ``assistant.enabled`` (page or deployment) switches the assistant on."""
    return isinstance(value, (str, bool, int)) and str(value).strip().lower() in ON_VALUES


def chosen_provider(value: Any) -> Optional[str]:
    """The provider a value of ``assistant.provider`` names, or None for one that is not offered."""
    text = str(value).strip().lower() if isinstance(value, str) else ""
    return text if text in PROVIDERS else None


def chosen_mode(value: Any) -> Optional[str]:
    """The answer mode a value of ``assistant.mode`` names, or None for one that is not offered."""
    text = str(value).strip().lower() if isinstance(value, str) else ""
    return text if text in MODES else None


def make_anthropic_generate(*, api_key: Value, model: Value = DEFAULT_ANTHROPIC_MODEL,
                            client_factory: Optional[ClientFactory] = None,
                            time_left: Optional[Callable[[], float]] = None) -> GenerateFn:
    """``generate(*, system_instruction, messages, max_tokens) -> str`` through Claude.

    ``api_key`` and ``model`` are values or callables giving them; callables are asked on every call (the
    settings page's values, read through the Resolver). ``client_factory(api_key=..., timeout=...,
    max_retries=...)`` builds the client; by default ``anthropic.Anthropic``. Tests pass a fake. ``time_left``
    (PMVP-24): the seconds the answer's deadline leaves; the call then ends within the smaller of
    ``ANTHROPIC_TIMEOUT_SECONDS`` and that by the wall clock, however slowly Anthropic answers (the client's own
    timeout bounds each read only): it runs in a worker thread (``assistant.core.call_within``), and past its time
    the client is closed and the answer fails as a timeout, which the answer's deadline reads as busy. Without
    ``time_left``, the client waits ``ANTHROPIC_TIMEOUT_SECONDS`` per read, as before.
    """

    def generate(*, system_instruction: str, messages: List[Dict[str, str]], max_tokens: int) -> str:
        key = _text(_read(api_key))
        if not key:
            logger.warning("Knovas Assistent: provider anthropic has no API key")
            raise CoreFailed("anthropic_key_missing")
        name = _text(_read(model)) or DEFAULT_ANTHROPIC_MODEL
        if name not in ANTHROPIC_MODELS:
            logger.warning("Knovas Assistent: the model is not one of %s", ", ".join(ANTHROPIC_MODELS))
            raise CoreFailed("anthropic_model_unknown")
        request = {
            "model": name,
            "max_tokens": max(int(max_tokens), ANTHROPIC_MIN_MAX_TOKENS),
            "system": system_instruction,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            **model_fields(name),
        }
        import anthropic  # the SDK; imported here so that the settings page does not load it

        from assistant.core import OutOfTime, call_within

        factory = client_factory or _sdk_client
        started = time.monotonic()
        response: Any = None
        failure: Optional[CoreError] = None
        client: Any = None
        try:
            timeout = ANTHROPIC_TIMEOUT_SECONDS if time_left is None else max(
                1.0, min(ANTHROPIC_TIMEOUT_SECONDS, float(time_left())))
            client = factory(api_key=key, timeout=timeout, max_retries=ANTHROPIC_MAX_RETRIES)
            if time_left is None:
                response = client.beta.messages.create(**request)
            else:
                response = call_within(timeout, lambda: client.beta.messages.create(**request),
                                       on_overrun=lambda: _close(client), name="anthropic")
        except anthropic.AnthropicError as exc:
            failure = _mapped(exc, anthropic)
            logger.warning("Knovas Assistent: anthropic call failed (%s%s) model=%s ms=%d",
                           type(exc).__name__, _status_note(failure), name, _ms(started))
        except OutOfTime:
            failure = CoreFailed("anthropic_timeout")
            logger.warning("Knovas Assistent: anthropic call ran out of time model=%s ms=%d", name, _ms(started))
        finally:
            _close(client)
        if failure is not None:
            # Raised here, outside the except block: the SDK's exception is neither cause nor context.
            raise failure

        stop = getattr(response, "stop_reason", None)
        usage = getattr(response, "usage", None)
        logger.info("Knovas Assistent: anthropic model=%s served_by=%s stop=%s input_tokens=%s output_tokens=%s "
                    "ms=%d", name, _safe_name(getattr(response, "model", None)), _safe_name(stop),
                    _count(getattr(usage, "input_tokens", None)), _count(getattr(usage, "output_tokens", None)),
                    _ms(started))
        if stop == "refusal":
            raise CoreFailed("anthropic_refusal")
        return "".join(
            block.text for block in (getattr(response, "content", None) or ())
            if getattr(block, "type", None) == "text" and isinstance(getattr(block, "text", None), str)
        )

    return generate


def unavailable_generate(reason: str) -> GenerateFn:
    """A generate that always fails: the settings name no provider this module offers."""

    def generate(*, system_instruction: str, messages: List[Dict[str, str]], max_tokens: int) -> str:
        logger.warning("Knovas Assistent: no usable provider (%s)", reason)
        raise CoreFailed(reason)

    return generate


# ---------------------------------------------------------------------------
# \u00abBrain-Werkzeuge\u00bb: Claude calls the Knovas MCP gateway itself (PMVP-20 brain-mcp)
# ---------------------------------------------------------------------------

#: The gateway's address by default (KnowledgeBase knovas_mcp/gateway; FEAT-2026-11-16-copilot-mcp-gateway).
DEFAULT_BRAIN_MCP_URL = "https://mcp.knovas.ch/mcp"
#: The only domain the gateway may be at: Anthropic sends the company's gateway key to this address, so an address
#: elsewhere would hand the key to whoever runs it. Checked on the settings page and again before every call.
BRAIN_MCP_DOMAIN = "knovas.ch"
#: The name of the gateway in ``mcp_servers`` and its toolset (``mcp_server_name``).
BRAIN_MCP_SERVER_NAME = "knovas-brain"
#: The MCP connector's beta (claude-api skill, shared/tool-use-concepts.md, "MCP Connector (Beta)").
BRAIN_MCP_BETA = "mcp-client-2025-11-20"
#: The gateway's tools Claude may call (the toolset's allowlist: every other tool of the server stays off).
BRAIN_MCP_TOOLS = ("search", "fetch")
#: How often a paused turn (``stop_reason == "pause_turn"``, the server's tool loop at its limit) is continued.
BRAIN_MCP_MAX_CONTINUATIONS = 2

#: The warning under the mode on the settings page (the founder's words of 2026-11-22).
BRAIN_MCP_WARNING = (
    "Brain-Werkzeuge mit anthropic lesen alles, was der Schl\u00fcssel Ihres Unternehmens sieht, unabh\u00e4ngig von "
    "den Rollen der Person. Nur ohne \u00abEin\u00bb verwenden. Mit knovas_llm sucht Knovas mit den Rechten der "
    "fragenden Person."
)
#: Why the page refuses ``brain_mcp`` (and the problem lines it shows when a deployment set it all the same).
BRAIN_MCP_NEEDS_ANTHROPIC = (
    "Brain-Werkzeuge gehen nur mit dem Sprachmodell anthropic oder knovas_llm: das Sprachmodell ruft das "
    "Knovas-Gateway selbst auf."
)
#: The providers whose model calls the Knovas MCP gateway itself (knovas_llm: BET-2026-12-llm-hosting, 2026-12-03).
BRAIN_MCP_PROVIDERS = ("anthropic", "knovas_llm")
BRAIN_MCP_NEEDS_API_KEY = (
    "Brain-Werkzeuge brauchen den Schl\u00fcssel f\u00fcr die Claude API (Knovas Assistent): bitte zuerst setzen."
)
BRAIN_MCP_NEEDS_GATEWAY_KEY = (
    "Brain-Werkzeuge brauchen den Schl\u00fcssel des Knovas-Gateways: bitte zuerst setzen."
)


def brain_mcp_url_problem(value: Any) -> Optional[str]:
    """Why ``value`` cannot be the gateway's address (a German text for the page), or None when it can.

    Only ``https://`` on ``knovas.ch`` or a name under it, written in ASCII alone, without user, password, query or
    fragment, and without white space or control characters: Anthropic sends the gateway key to this address.
    """
    from urllib.parse import urlsplit

    text = value.strip() if isinstance(value, str) else ""
    if not text:
        return "Die Adresse des Knovas-Gateways fehlt."
    if not text.isascii():
        return "Die Adresse des Knovas-Gateways darf nur ASCII-Zeichen enthalten."
    if (any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char == chr(92) for char in text)
            or len(text) > 500):
        return "Die Adresse des Knovas-Gateways ist keine g\u00fcltige Adresse."
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        parts.port  # noqa: B018 - a bad port raises here
    except ValueError:
        return "Die Adresse des Knovas-Gateways ist keine g\u00fcltige Adresse."
    if parts.scheme.lower() != "https" or not host:
        return "Die Adresse des Knovas-Gateways muss mit https:// beginnen."
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return "Die Adresse des Knovas-Gateways darf weder Benutzer noch Abfrage noch Anker enthalten."
    if (host != BRAIN_MCP_DOMAIN and not host.endswith("." + BRAIN_MCP_DOMAIN)) or not _HOST_NAME.fullmatch(host):
        return ("Das Knovas-Gateway liegt unter knovas.ch; eine andere Adresse ist nicht erlaubt (Anthropic schickt "
                "den Gateway-Schl\u00fcssel dorthin).")
    return None


#: A host name as the check accepts it: letters, digits, dots and hyphens only (no percent sign, no bracket).
_HOST_NAME = re.compile("[a-z0-9.-]{1,253}")


class BrainCall:
    """What one answer through the Brain's tools brought back: every response of the turn, in order (more than one
    only when a paused turn was continued). The caller reads the tool results and the final text from them."""

    def __init__(self, responses: List[Any], model: str) -> None:
        self.responses = list(responses)
        self.model = model

    @property
    def stop(self) -> Any:
        return getattr(self.responses[-1], "stop_reason", None) if self.responses else None


AskFn = Callable[..., BrainCall]


def make_brain_mcp_ask(*, api_key: Value, model: Value = DEFAULT_ANTHROPIC_MODEL, gateway_url: Value = None,
                       gateway_key: Value, client_factory: Optional[ClientFactory] = None,
                       clock: Callable[[], float] = time.monotonic) -> AskFn:
    """``ask(*, system_instruction, messages, max_tokens, deadline_at, min_seconds) -> BrainCall`` through Claude
    with the MCP connector, against the Knovas MCP gateway (\u00abBrain-Werkzeuge\u00bb).

    The request is today's (``make_anthropic_generate``: the model, effort medium, the server-side fallback, no
    temperature, no thinking setting, at least ``ANTHROPIC_MIN_MAX_TOKENS``) plus the connector: ``mcp_servers``
    with the gateway's address and the company's gateway key as ``authorization_token``, a ``tools`` entry
    ``mcp_toolset`` for that server that allows only ``BRAIN_MCP_TOOLS``, and the beta ``BRAIN_MCP_BETA``. The
    client is today's too: the key of the settings, the pinned address, no retry.

    The deadline (as PMVP-24's order): ``deadline_at`` is a ``clock()`` reading by which the whole turn must end. A
    request is not started with less than ``min_seconds`` left (``CoreBusy``; a continuation is then left out and
    the turn ends as it is). Each request runs on a worker thread with the client's timeout at most the time left
    (``ANTHROPIC_TIMEOUT_SECONDS`` otherwise), and the caller waits for it only until ``deadline_at``: then the
    client is closed and the answer is ``CoreBusy``. A timeout is busy (PMVP-24, decision D1); every other error is
    mapped as ``make_anthropic_generate`` maps it.

    ``api_key``, ``model``, ``gateway_url`` and ``gateway_key`` are values or callables giving them (the settings,
    read on every call). Without either key, or with an address ``brain_mcp_url_problem`` refuses, nothing is sent
    (``CoreFailed``). The gateway key goes into the request body and nowhere else: never a log line, an exception
    or a page. The SDK's DEBUG line of the request's options is held back for these requests whatever level its
    logger has (``_NoBrainRequestOptions``).
    """

    def ask(*, system_instruction: str, messages: List[Dict[str, Any]], max_tokens: int, deadline_at: float,
            min_seconds: float) -> BrainCall:
        key = _text(_read(api_key))
        if not key:
            logger.warning("Knovas Assistent: brain tools need the Claude API key")
            raise CoreFailed("anthropic_key_missing")
        name = _text(_read(model)) or DEFAULT_ANTHROPIC_MODEL
        if name not in ANTHROPIC_MODELS:
            logger.warning("Knovas Assistent: the model is not one of %s", ", ".join(ANTHROPIC_MODELS))
            raise CoreFailed("anthropic_model_unknown")
        url = _text(_read(gateway_url)) or DEFAULT_BRAIN_MCP_URL
        if brain_mcp_url_problem(url) is not None:
            logger.warning("Knovas Assistent: brain tools refused the gateway's address")
            raise CoreFailed("brain_mcp_url_refused")
        token = _text(_read(gateway_key))
        if not token:
            logger.warning("Knovas Assistent: brain tools have no gateway key")
            raise CoreFailed("brain_mcp_key_missing")
        request: Dict[str, Any] = {
            "model": name,
            "max_tokens": max(int(max_tokens), ANTHROPIC_MIN_MAX_TOKENS),
            "system": system_instruction,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            **model_fields(name, (BRAIN_MCP_BETA,)),
            "mcp_servers": [{"type": "url", "url": url, "name": BRAIN_MCP_SERVER_NAME,
                             "authorization_token": token}],
            "tools": [{"type": "mcp_toolset", "mcp_server_name": BRAIN_MCP_SERVER_NAME,
                       "default_config": {"enabled": False},
                       "configs": {tool: {"enabled": True} for tool in BRAIN_MCP_TOOLS}}],
        }
        import anthropic  # the SDK; imported here so that the settings page does not load it

        _hold_back_brain_request_options()
        factory = client_factory or _sdk_client
        responses: List[Any] = []
        asked = list(request["messages"])
        paused: List[Any] = []
        for turn in range(1 + BRAIN_MCP_MAX_CONTINUATIONS):
            left = deadline_at - clock()
            if left < min_seconds:
                logger.warning("Knovas Assistent: deadline step=%s not started left_ms=%d",
                               "brain_tools" if turn == 0 else "brain_tools_continuation", int(left * 1000))
                if turn == 0:
                    raise CoreBusy("no_time_to_generate")
                break
            response = _request_by_deadline(factory, key, request, deadline_at, clock, anthropic, name)
            responses.append(response)
            if getattr(response, "stop_reason", None) != "pause_turn":
                break
            # A paused turn goes back as it came, after the question, and the server resumes it: no extra user
            # message (claude-api skill, shared/tool-use-concepts.md, "Stop reasons for server-side tools"). After a
            # second pause the assistant's content so far stays one message, so the roles still alternate.
            paused.extend(getattr(response, "content", None) or [])
            request["messages"] = asked + [{"role": "assistant", "content": list(paused)}]
        call = BrainCall(responses, name)
        if call.stop == "refusal":
            raise CoreFailed("anthropic_refusal")
        return call

    return ask


def unavailable_ask(reason: str) -> AskFn:
    """An ask that always fails: \u00abBrain-Werkzeuge\u00bb are chosen without what they need (e.g. another provider)."""

    def ask(**_kwargs: Any) -> BrainCall:
        logger.warning("Knovas Assistent: brain tools not usable (%s)", reason)
        raise CoreFailed(reason)

    return ask


def _request_by_deadline(factory: ClientFactory, key: str, request: Dict[str, Any], deadline_at: float,
                         clock: Callable[[], float], anthropic: Any, name: str) -> Any:
    """One request, waited for until ``deadline_at`` by the wall clock whatever the socket does: PMVP-24's
    ``core.call_within`` (a worker thread; past the time the client is closed and the answer is busy)."""
    from assistant.core import OutOfTime, call_within

    left = deadline_at - clock()
    timeout = max(0.1, min(ANTHROPIC_TIMEOUT_SECONDS, left))
    started = time.monotonic()
    client: Any = None
    response: Any = None
    failure: Optional[CoreError] = None
    try:
        client = factory(api_key=key, timeout=timeout, max_retries=ANTHROPIC_MAX_RETRIES)
        response = call_within(max(0.0, left), lambda: client.beta.messages.create(**request),
                               on_overrun=lambda: _close(client), name="brain-tools")
    except OutOfTime:
        failure = CoreBusy("brain_tools_deadline")
        logger.warning("Knovas Assistent: deadline step=brain_tools ran out of time model=%s ms=%d", name,
                       _ms(started))
    except Exception as exc:  # noqa: BLE001 - mapped; an error outside the SDK fails with nothing of its text
        failure = _mapped_brain(exc, anthropic)
        logger.warning("Knovas Assistent: anthropic call failed (%s%s) model=%s ms=%d", type(exc).__name__,
                       _status_note(failure), name, _ms(started))
    finally:
        _close(client)
    if failure is not None:
        # Raised here, outside any handler: the SDK's exception (its request holds both keys) is neither cause nor
        # context.
        raise failure
    usage = getattr(response, "usage", None)
    logger.info("Knovas Assistent: anthropic model=%s served_by=%s stop=%s input_tokens=%s output_tokens=%s ms=%d",
                name, _safe_name(getattr(response, "model", None)),
                _safe_name(getattr(response, "stop_reason", None)),
                _count(getattr(usage, "input_tokens", None)), _count(getattr(usage, "output_tokens", None)),
                _ms(started))
    return response


def _mapped_brain(exc: BaseException, anthropic: Any) -> CoreError:
    """As ``_mapped``, but a timeout is busy (PMVP-24, D1), and an error outside the SDK fails with no text of it."""
    if isinstance(exc, anthropic.APITimeoutError):
        return CoreBusy("anthropic_timeout")
    if isinstance(exc, anthropic.AnthropicError):
        return _mapped(exc, anthropic)
    return CoreFailed("anthropic_error")


class _NoBrainRequestOptions(logging.Filter):
    """Drops the SDK's DEBUG "Request options" record of a request that carries ``mcp_servers``.

    Its body holds the company's gateway key (``authorization_token``), the question and the chat. The app holds the
    SDK's loggers at INFO (FU-39); this filter keeps that true for these requests when a test or an operator sets
    the logger to DEBUG all the same (FU-46). Other requests' records are left alone.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno > logging.DEBUG:
            return True
        args = record.args
        options = args[0] if isinstance(args, tuple) and args else args
        body = options.get("json_data") if isinstance(options, dict) else None
        return not (isinstance(body, dict) and "mcp_servers" in body)


_SDK_REQUEST_LOGGER = "anthropic._base_client"
_REQUEST_OPTIONS_GUARD = _NoBrainRequestOptions()


def _hold_back_brain_request_options() -> None:
    target = logging.getLogger(_SDK_REQUEST_LOGGER)
    if _REQUEST_OPTIONS_GUARD not in target.filters:
        target.addFilter(_REQUEST_OPTIONS_GUARD)


def _mapped(exc: BaseException, anthropic: Any) -> CoreError:
    """The SDK's error as the service reads it: busy or failed, with a status and a reason code only."""
    status = getattr(exc, "status_code", None)
    status = status if isinstance(status, int) and not isinstance(status, bool) else None
    if isinstance(exc, anthropic.RateLimitError) or status in BUSY_STATUSES:
        return CoreBusy("anthropic_busy", status=status)
    if isinstance(exc, anthropic.AuthenticationError):
        return CoreFailed("anthropic_key_refused", status=status)
    if isinstance(exc, anthropic.PermissionDeniedError):
        return CoreFailed("anthropic_permission_denied", status=status)
    if isinstance(exc, anthropic.APIStatusError):
        return CoreFailed("anthropic_http_error", status=status)
    if isinstance(exc, anthropic.APITimeoutError):
        return CoreFailed("anthropic_timeout")
    if isinstance(exc, anthropic.APIConnectionError):
        return CoreFailed("anthropic_no_connection")
    return CoreFailed("anthropic_error")


def _sdk_client(**kwargs: Any) -> Any:
    import anthropic

    return anthropic.Anthropic(**{**kwargs, "base_url": ANTHROPIC_BASE_URL})


def _close(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:  # noqa: BLE001 - closing never fails an answer
            logger.debug("Knovas Assistent: anthropic client not closed (%s)", type(exc).__name__)


# ---------------------------------------------------------------------------
# \u00abWissensgraph\u00bb: Claude reads the knowledge graph with tools the Platform runs (PMVP-20 brain-graph)
# ---------------------------------------------------------------------------

#: The warning under the mode for \u00abWissensgraph\u00bb, in the words of \u00abBrain-Werkzeuge\u00bb's warning.
BRAIN_GRAPH_WARNING = (
    "Wissensgraph liest den Wissensgraphen mit dem Zertifikat Ihres Unternehmens, unabh\u00e4ngig von den Rollen der "
    "Person. Nur ohne \u00abEin\u00bb verwenden."
)
BRAIN_GRAPH_NEEDS_ANTHROPIC = (
    "Wissensgraph geht nur mit dem Sprachmodell anthropic: Claude ruft die Werkzeuge der Plattform selbst auf."
)
BRAIN_GRAPH_NEEDS_API_KEY = (
    "Wissensgraph braucht den Schl\u00fcssel f\u00fcr die Claude API (Knovas Assistent): bitte zuerst setzen."
)

TurnFn = Callable[..., Any]


def make_brain_graph_turn(*, api_key: Value, model: Value = DEFAULT_ANTHROPIC_MODEL,
                          client_factory: Optional[ClientFactory] = None,
                          clock: Callable[[], float] = time.monotonic) -> TurnFn:
    """``turn(*, system_instruction, messages, tools, tool_choice, max_tokens, deadline_at, min_seconds) -> response``:
    one request of \u00abWissensgraph\u00bb's tool loop (``assistant.brain_graph``), with client tools the Platform runs.

    The request is today's (``make_anthropic_generate``: the model, effort medium, the server-side fallback, no
    temperature, no thinking setting, at least ``ANTHROPIC_MIN_MAX_TOKENS``) plus ``tools`` (client tools, no MCP
    server) and ``tool_choice`` (``auto``, or ``none`` for the last request; a forced tool is refused by the current
    models). The messages go as they are: the assistant's content of earlier rounds unchanged (its thinking blocks
    included) and the tool results. Not started with less than ``min_seconds`` before ``deadline_at``
    (``CoreBusy``); waited for until ``deadline_at`` by the wall clock (``_request_by_deadline``: a timeout is busy,
    every other error mapped as ``make_anthropic_generate`` maps it). ``stop_reason`` ``refusal`` -> ``CoreFailed``.
    Without a key nothing is sent (``CoreFailed``). The key is never logged; the one log line per request carries
    the model, the stop reason, token counts and milliseconds.
    """

    def turn(*, system_instruction: str, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]],
             tool_choice: Dict[str, Any], max_tokens: int, deadline_at: float, min_seconds: float) -> Any:
        key = _text(_read(api_key))
        if not key:
            logger.warning("Knovas Assistent: the knowledge graph mode needs the Claude API key")
            raise CoreFailed("anthropic_key_missing")
        name = _text(_read(model)) or DEFAULT_ANTHROPIC_MODEL
        if name not in ANTHROPIC_MODELS:
            logger.warning("Knovas Assistent: the model is not one of %s", ", ".join(ANTHROPIC_MODELS))
            raise CoreFailed("anthropic_model_unknown")
        left = deadline_at - clock()
        if left < min_seconds:
            logger.warning("Knovas Assistent: deadline step=brain_graph not started left_ms=%d", int(left * 1000))
            raise CoreBusy("no_time_to_generate")
        request: Dict[str, Any] = {
            "model": name,
            "max_tokens": max(int(max_tokens), ANTHROPIC_MIN_MAX_TOKENS),
            "system": system_instruction,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "tools": list(tools),
            "tool_choice": dict(tool_choice),
            **model_fields(name),
        }
        import anthropic  # the SDK; imported here so that the settings page does not load it

        response = _request_by_deadline(client_factory or _sdk_client, key, request, deadline_at, clock, anthropic,
                                        name)
        if getattr(response, "stop_reason", None) == "refusal":
            raise CoreFailed("anthropic_refusal")
        return response

    return turn


def unavailable_turn(reason: str) -> TurnFn:
    """A turn that always fails: \u00abWissensgraph\u00bb is chosen without what it needs (another provider, no
    secured API)."""

    def turn(**_kwargs: Any) -> Any:
        logger.warning("Knovas Assistent: the knowledge graph mode is not usable (%s)", reason)
        raise CoreFailed(reason)

    return turn


# ---------------------------------------------------------------------------
# The language model Knovas hosts: the Platform calls it itself (PMVP-26)
# ---------------------------------------------------------------------------

#: The two routes, on the secured API's host (``KnovasAPIClient.hosted_llm_request`` sends no other). Planned on the
#: other side, not final: the client's constants are the one place to change.
KNOVAS_LLM_CHAT_PATH = "/llm/v1/chat/completions"
KNOVAS_LLM_MODELS_PATH = "/llm/v1/models"
#: How long one generation may take: the Core's own time for a generation (``api.llm_generate_timeout``). Inside an
#: answer's deadline it is at most the time left (``KnovasAPIClient.within_time``, PMVP-24).
KNOVAS_LLM_TIMEOUT_SECONDS = 120.0
#: "Verbindung testen" waits this long for the list of models.
KNOVAS_LLM_TEST_TIMEOUT_SECONDS = 15.0
#: The one HTTP answer that means "busy, ask again later" (the order: 429; every other status fails).
KNOVAS_LLM_BUSY_STATUSES = frozenset({429})

#: A model's name as the setting and the request take it.
_KNOVAS_LLM_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}")
#: A pseudonym as ``identity.pseudonyms`` makes it: 64 lower-case hex characters. Anything else is never sent.
_PSEUDONYM = re.compile(r"[0-9a-f]{64}")
_THINK_OPEN, _THINK_CLOSE = "<think>", "</think>"

PseudonymFn = Callable[[], Optional[str]]
UsageFn = Callable[..., None]


def knovas_llm_model_problem(value: Any) -> Optional[str]:
    """Why ``value`` cannot be the model's name (a German text for the settings page), or None when it can."""
    if isinstance(value, str) and _KNOVAS_LLM_MODEL.fullmatch(value.strip()):
        return None
    return ("Der Name des Modells besteht aus Buchstaben, Ziffern und . _ : / - (h\u00f6chstens 100 Zeichen), "
            "zum Beispiel knovas-llm-v1.")


def strip_thinking(text: str) -> str:
    """``text`` without the model's thinking: every ``<think>...</think>`` block is removed, and a block that was
    opened but not closed (an answer cut off inside it) is removed to the end. The rest is trimmed.

    The Core does this for the provider ``knovas`` (its ``llm_service``); this provider goes past the Core. A plain
    scan, so its time grows with the length of the text only.
    """
    kept: List[str] = []
    position = 0
    while True:
        start = text.find(_THINK_OPEN, position)
        if start < 0:
            kept.append(text[position:])
            break
        kept.append(text[position:start])
        end = text.find(_THINK_CLOSE, start + len(_THINK_OPEN))
        if end < 0:
            break
        position = end + len(_THINK_CLOSE)
    return "".join(kept).strip()


def _usable_key(value: Any) -> str:
    """The key as a header may carry it, or "": printable ASCII without white space. (A key the HTTP library
    refuses would raise an error whose text holds the key.)"""
    key = _text(value)
    if key and key.isascii() and key.isprintable() and not any(char.isspace() for char in key):
        return key
    return ""


def _within_time(client: Any, time_left: Optional[Callable[[], float]]):
    """``client.within_time(time_left)`` (PMVP-24: the request ends by the wall clock, ``core.call_within``), or
    nothing without a deadline or on a client that has no such bound."""
    bound = getattr(client, "within_time", None)
    if time_left is None or not callable(bound):
        return contextlib.nullcontext()
    return bound(time_left)


def _secured(client: Any) -> bool:
    probe = getattr(client, "secured_mode", None)
    try:
        return bool(probe()) if callable(probe) else False
    except Exception:  # noqa: BLE001 - unknown means not secured
        return False


def _tokens(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _knovas_llm_failure(status: int) -> "tuple[str, CoreError]":
    """A status other than 200 as ``(kind of outcome, the service's error)``: 429 busy, everything else failed."""
    if status in KNOVAS_LLM_BUSY_STATUSES:
        return "busy", CoreBusy("knovas_llm_busy", status=status)
    if status == 401:
        return "key_refused", CoreFailed("knovas_llm_key_refused", status=status)
    if status == 403:
        return "forbidden", CoreFailed("knovas_llm_forbidden", status=status)
    return "http_error", CoreFailed("knovas_llm_http_error", status=status)


def _hosted_llm_call(client: Any, method: str, path: str, *, key: str, body: Optional[Dict[str, Any]],
                     timeout: float, time_left: Optional[Callable[[], float]] = None) -> "tuple[Any, str, Any]":
    """One request through the client: ``(response, "", None)``, or ``(None, kind of outcome, the error)`` when no
    answer came. Nothing of an exception is kept: its text or its request may hold the key."""
    try:
        with _within_time(client, time_left):
            return client.hosted_llm_request(method, path, bearer=key, body=body, timeout=timeout), "", None
    except requests.exceptions.Timeout:
        return None, "timeout", CoreFailed("knovas_llm_timeout")
    except requests.exceptions.RequestException:
        return None, "no_connection", CoreFailed("knovas_llm_no_connection")
    except Exception:  # noqa: BLE001 - anything else (a header the HTTP library refuses): no text of it travels on
        return None, "error", CoreFailed("knovas_llm_error")


def make_knovas_llm_generate(client: Any, *, api_key: Value, model: Value = DEFAULT_KNOVAS_LLM_MODEL,
                             pseudonym: Optional[PseudonymFn] = None, record_usage: Optional[UsageFn] = None,
                             time_left: Optional[Callable[[], float]] = None) -> GenerateFn:
    """``generate(*, system_instruction, messages, max_tokens) -> str`` through the language model Knovas hosts.

    ``client`` is the app's ``KnovasAPIClient``: the request presents its certificate (and the client renews it).
    ``api_key`` and ``model`` are values or callables giving them, asked on every call (the settings, read through
    the Resolver). ``pseudonym()`` gives the asking person's pseudonym (``identity.pseudonyms.pseudonym_for``) or
    None when nobody is signed in: without a pseudonym of the right form nothing is sent. ``record_usage(provider=,
    model=, input_tokens=, output_tokens=)`` is called once for every answer of the model (HTTP 200 with a JSON
    object), with the tokens its ``usage`` names (0 for a count it does not name); a failure of it is logged by
    its type and does not take the answer. ``time_left`` (PMVP-24): the seconds the answer's deadline leaves; the
    request then ends by the wall clock within the smaller of ``KNOVAS_LLM_TIMEOUT_SECONDS`` and that
    (``KnovasAPIClient.within_time``, which runs it through ``core.call_within``).

    Never retried. Errors (each with a reason code and the status, never the answer's text): 429 ``CoreBusy``;
    401, 403, every other status, a timeout, no connection, an answer that is not the expected shape, no key, no
    pseudonym, no certificate (the secured API is not configured) ``CoreFailed``. One log line per call: the
    model, the tokens, the milliseconds and the kind of outcome. Never the key, the question, a passage, the answer
    or the pseudonym.
    """

    def generate(*, system_instruction: str, messages: List[Dict[str, str]], max_tokens: int) -> str:
        started = time.monotonic()
        name = _text(_read(model)) or DEFAULT_KNOVAS_LLM_MODEL
        key = _usable_key(_read(api_key))
        status: Optional[int] = None
        tokens_in: Optional[int] = None
        tokens_out: Optional[int] = None
        answer: Optional[str] = None
        outcome = "not_sent"
        failure: Optional[CoreError] = None
        person: Optional[str] = None
        if not key:
            failure = CoreFailed("knovas_llm_key_missing")
        elif not _KNOVAS_LLM_MODEL.fullmatch(name):
            failure = CoreFailed("knovas_llm_model_unknown")
        elif not _secured(client):
            failure = CoreFailed("secured_api_required")
        else:
            try:
                person = pseudonym() if callable(pseudonym) else None
            except Exception:  # noqa: BLE001 - no pseudonym, no request; its error is the pseudonym module's to log
                person = None
            if not isinstance(person, str) or not _PSEUDONYM.fullmatch(person):
                failure = CoreFailed("knovas_llm_no_pseudonym")
        if failure is None:
            body: Dict[str, Any] = {
                "model": name,
                "messages": ([{"role": "system", "content": system_instruction}] if system_instruction else [])
                + [{"role": m["role"], "content": m["content"]} for m in messages],
                "max_tokens": int(max_tokens),
                "user": person,
                "chat_template_kwargs": {"enable_thinking": False},
            }
            response, outcome, failure = _hosted_llm_call(
                client, "POST", KNOVAS_LLM_CHAT_PATH, key=key, body=body, timeout=KNOVAS_LLM_TIMEOUT_SECONDS,
                time_left=time_left)
            if response is not None:
                raw_status = getattr(response, "status_code", None)
                status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else 0
                if status != 200:
                    outcome, failure = _knovas_llm_failure(status)
                else:
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict):
                        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
                        tokens_in, tokens_out = _tokens(usage.get("prompt_tokens")), _tokens(
                            usage.get("completion_tokens"))
                        _count_usage(record_usage, name, tokens_in, tokens_out)
                        answer = _chat_content(payload)
                    if answer is None:
                        outcome, failure = "malformed", CoreFailed("knovas_llm_malformed", status=status)
                    else:
                        outcome = "ok"
        logger.log(logging.INFO if failure is None else logging.WARNING,
                   "Knovas Assistent: knovas_llm model=%s outcome=%s reason=%s status=%s prompt_tokens=%s "
                   "completion_tokens=%s ms=%d", _safe_name(name), outcome,
                   failure.reason if failure is not None else "-", _count(status), _count(tokens_in),
                   _count(tokens_out), _ms(started))
        if failure is not None:
            # Raised here, outside every handler: no exception that may hold the key is its cause or its context.
            raise failure
        return strip_thinking(answer or "")

    return generate


# ---------------------------------------------------------------------------
# <<Brain-Werkzeuge>> with the language model Knovas hosts (BET-2026-12-llm-hosting, decided 2026-12-03)
# ---------------------------------------------------------------------------

#: The hosted model's gateway (LiteLLM) runs the Knovas MCP server's tools itself: a tool entry of this form makes it
#: list the server's tools, give them to the model, call what the model asks for and ask the model once more with the
#: results. LiteLLM's server name is ``knovas``; the hook there refuses any other MCP server.
KNOVAS_LLM_MCP_TOOL = {"type": "mcp", "server_label": "knovas", "server_url": "litellm_proxy/mcp/knovas",
                       "require_approval": "never"}
#: How LiteLLM names a tool of that server for the model (``<server>-<tool>``).
KNOVAS_LLM_MCP_PREFIX = "knovas-"
#: What a failed tool call's result starts with in LiteLLM 1.110.3 (seen on janik-lab, 2026-12-03).
_LITELLM_TOOL_FAILED = "Tool call failed"
_STOP_REASONS = {"stop": "end_turn", "length": "max_tokens", "tool_calls": "tool_use", "content_filter": "refusal"}


class _HostedResponse:
    """One answer of the hosted model in the shape ``assistant.brain_tools`` reads (Claude's content blocks):
    ``mcp_tool_use`` and ``mcp_tool_result`` for each tool call LiteLLM ran, then the text."""

    def __init__(self, content: List[Dict[str, Any]], stop_reason: Optional[str], response_id: Any) -> None:
        self.content = content
        self.stop_reason = stop_reason
        self.id = response_id


def hosted_brain_blocks(payload: Dict[str, Any]) -> "tuple[List[Dict[str, Any]], Optional[str]]":
    """The content blocks and the stop reason of one OpenAI-style answer of LiteLLM with MCP tools.

    LiteLLM puts the calls and their results into ``choices[0].message.provider_specific_fields``
    (``mcp_tool_calls``: ``id`` and ``function.name``/``arguments``; ``mcp_call_results``: ``tool_call_id``, ``name``,
    ``result``). A call of a tool of another server, or with arguments that are not a JSON object, keeps its block but
    names no tool of ours (``brain_tools`` counts it as other). A result that starts with LiteLLM's failure text is an
    error. The text is the message's content without thinking."""
    import json as _json

    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    fields = message.get("provider_specific_fields") if isinstance(message.get("provider_specific_fields"), dict) \
        else {}
    blocks: List[Dict[str, Any]] = []
    for call in fields.get("mcp_tool_calls") or ():
        if not isinstance(call, dict) or not isinstance(call.get("id"), str):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = function.get("name") if isinstance(function.get("name"), str) else ""
        try:
            arguments = _json.loads(function.get("arguments") or "{}")
        except (TypeError, ValueError):
            arguments = None
        ours = name.startswith(KNOVAS_LLM_MCP_PREFIX) and isinstance(arguments, dict)
        blocks.append({"type": "mcp_tool_use", "id": call["id"],
                       "name": name[len(KNOVAS_LLM_MCP_PREFIX):] if ours else name,
                       "server_name": BRAIN_MCP_SERVER_NAME if ours else "other",
                       "input": arguments if isinstance(arguments, dict) else {}})
    for result in fields.get("mcp_call_results") or ():
        if not isinstance(result, dict) or not isinstance(result.get("tool_call_id"), str):
            continue
        text = result.get("result")
        text = text if isinstance(text, str) else ""
        blocks.append({"type": "mcp_tool_result", "tool_use_id": result["tool_call_id"],
                       "is_error": text.startswith(_LITELLM_TOOL_FAILED),
                       "content": [{"type": "text", "text": text}]})
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        blocks.append({"type": "text", "text": strip_thinking(content)})
    finish = first.get("finish_reason")
    return blocks, _STOP_REASONS.get(finish, finish if isinstance(finish, str) else None)


def make_knovas_llm_brain_ask(client: Any, *, api_key: Value, model: Value = DEFAULT_KNOVAS_LLM_MODEL,
                              gateway_key: Value, pseudonym: Optional[PseudonymFn] = None,
                              record_usage: Optional[UsageFn] = None,
                              clock: Callable[[], float] = time.monotonic) -> AskFn:
    """``ask(*, system_instruction, messages, max_tokens, deadline_at, min_seconds) -> BrainCall`` through the
    language model Knovas hosts, which searches Knovas with the Knovas MCP gateway's ``search`` as the asking person.

    One request, as ``make_knovas_llm_generate`` sends it (the tenant's certificate and key for the model, the
    person's pseudonym in ``user``, thinking off), plus ``tools`` with ``KNOVAS_LLM_MCP_TOOL`` and, through
    ``KnovasAPIClient.hosted_llm_request(mcp_gateway_key=...)``, the company's gateway key and a principal assertion
    signed now for the principal in force. No ``tool_choice``: LiteLLM sends the request's ``tool_choice`` again with
    the tool results, so a forced call would be forced once more instead of answered (seen on janik-lab, 2026-12-03).
    LiteLLM runs one round: the model's tool calls, then one more answer; ``fetch`` is not offered (the assertion is
    single use and a fetch grant is not bound to the person).

    The answer becomes one ``BrainCall`` whose response holds the tool calls, their results and the text
    (``hosted_brain_blocks``), so ``assistant.brain_tools`` reads and checks it as Claude's. Usage is counted as for
    ``make_knovas_llm_generate`` (both rounds, as LiteLLM sums them). A request is not started with less than
    ``min_seconds`` before ``deadline_at`` (``CoreBusy``) and ends by it. Errors as ``make_knovas_llm_generate``:
    429 ``CoreBusy``, everything else ``CoreFailed`` with a reason code; no gateway key ``CoreFailed
    ("brain_mcp_key_missing")``; no principal ``CoreFailed("knovas_llm_no_principal")``. One log line per call: the
    model, the outcome, the counts of tool calls and results, the tokens and the milliseconds; never the key, the
    assertion, the question, a search text, a result or the answer.
    """

    def ask(*, system_instruction: str, messages: List[Dict[str, Any]], max_tokens: int, deadline_at: float,
            min_seconds: float) -> BrainCall:
        started = time.monotonic()
        name = _text(_read(model)) or DEFAULT_KNOVAS_LLM_MODEL
        key = _usable_key(_read(api_key))
        token = _usable_key(_read(gateway_key))
        status: Optional[int] = None
        tokens_in: Optional[int] = None
        tokens_out: Optional[int] = None
        outcome = "not_sent"
        failure: Optional[CoreError] = None
        blocks: List[Dict[str, Any]] = []
        stop: Optional[str] = None
        response_id: Any = None
        person: Optional[str] = None
        if not key:
            failure = CoreFailed("knovas_llm_key_missing")
        elif not token:
            failure = CoreFailed("brain_mcp_key_missing")
        elif not _KNOVAS_LLM_MODEL.fullmatch(name):
            failure = CoreFailed("knovas_llm_model_unknown")
        elif not _secured(client):
            failure = CoreFailed("secured_api_required")
        else:
            try:
                person = pseudonym() if callable(pseudonym) else None
            except Exception:  # noqa: BLE001 - no pseudonym, no request
                person = None
            if not isinstance(person, str) or not _PSEUDONYM.fullmatch(person):
                failure = CoreFailed("knovas_llm_no_pseudonym")
        if failure is None and deadline_at - clock() < min_seconds:
            outcome, failure = "no_time", CoreBusy("no_time_to_generate")
        if failure is None:
            body: Dict[str, Any] = {
                "model": name,
                "messages": ([{"role": "system", "content": system_instruction}] if system_instruction else [])
                + [{"role": m["role"], "content": m["content"]} for m in messages],
                "max_tokens": int(max_tokens),
                "user": person,
                "chat_template_kwargs": {"enable_thinking": False},
                "tools": [dict(KNOVAS_LLM_MCP_TOOL)],
            }
            try:
                with _within_time(client, lambda: deadline_at - clock()):
                    response = client.hosted_llm_request("POST", KNOVAS_LLM_CHAT_PATH, bearer=key, body=body,
                                                         timeout=KNOVAS_LLM_TIMEOUT_SECONDS, mcp_gateway_key=token)
            except PermissionError:
                response, outcome, failure = None, "no_principal", CoreFailed("knovas_llm_no_principal")
            except requests.exceptions.Timeout:
                response, outcome, failure = None, "timeout", CoreBusy("knovas_llm_timeout")
            except requests.exceptions.RequestException:
                response, outcome, failure = None, "no_connection", CoreFailed("knovas_llm_no_connection")
            except Exception:  # noqa: BLE001 - no text of it travels on (it may hold a key)
                response, outcome, failure = None, "error", CoreFailed("knovas_llm_error")
            if response is not None:
                raw_status = getattr(response, "status_code", None)
                status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else 0
                if status != 200:
                    outcome, failure = _knovas_llm_failure(status)
                else:
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict) and isinstance(payload.get("choices"), list):
                        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
                        tokens_in, tokens_out = _tokens(usage.get("prompt_tokens")), _tokens(
                            usage.get("completion_tokens"))
                        _count_usage(record_usage, name, tokens_in, tokens_out)
                        blocks, stop = hosted_brain_blocks(payload)
                        response_id = payload.get("id")
                        outcome = "ok"
                    else:
                        outcome, failure = "malformed", CoreFailed("knovas_llm_malformed", status=status)
        calls = sum(1 for b in blocks if b.get("type") == "mcp_tool_use")
        results = sum(1 for b in blocks if b.get("type") == "mcp_tool_result")
        logger.log(logging.INFO if failure is None else logging.WARNING,
                   "Knovas Assistent: knovas_llm brain tools model=%s outcome=%s reason=%s status=%s tool_calls=%d "
                   "tool_results=%d prompt_tokens=%s completion_tokens=%s ms=%d", _safe_name(name), outcome,
                   failure.reason if failure is not None else "-", _count(status), calls, results,
                   _count(tokens_in), _count(tokens_out), _ms(started))
        if failure is not None:
            raise failure
        return BrainCall([_HostedResponse(blocks, stop, response_id)], name)

    return ask


def _chat_content(payload: Dict[str, Any]) -> Optional[str]:
    """``choices[0].message.content`` of an OpenAI-style answer when it is text, else None."""
    choices = payload.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, str) else None


def _count_usage(record_usage: Optional[UsageFn], model: str, tokens_in: Optional[int],
                 tokens_out: Optional[int]) -> None:
    if record_usage is None:
        return
    try:
        record_usage(provider=PROVIDER_KNOVAS_LLM, model=model, input_tokens=tokens_in or 0,
                     output_tokens=tokens_out or 0)
    except Exception as exc:  # noqa: BLE001 - the answer stands; the missing count is reported, by its type only
        logger.error("Knovas Assistent: knovas_llm usage not recorded (%s)", type(exc).__name__)


#: What the page shows for each outcome of this provider's connection test: today's words (``TEST_TEXTS``) where
#: there are any.
KNOVAS_LLM_TEST_ERROR_TEXT = "Fehler des Knovas LLM"
KNOVAS_LLM_NO_CERTIFICATE_TEXT = "kein Zertifikat eingerichtet (gesicherte Knovas-API)"


def knovas_llm_connection_test(client: Any, api_key: Optional[str], model: Any = None) -> Dict[str, Any]:
    """The settings page's "Verbindung testen" for ``knovas_llm``: one ``GET /llm/v1/models`` with the key typed
    or saved, through ``client`` (its certificate). No question, no passage and no pseudonym is sent.

    ``{"ok": True, "message": "funktioniert", "model": ...}`` or ``{"ok": False, "error": <plain text>, "outcome":
    <code>}``, in the words of ``connection_test``. When the answer is a list of models in the OpenAI shape and the
    chosen model is not in it, the outcome is ``model_unknown``; an answer of another shape counts as working.
    When the answer names models, both carry ``models``: their ids as plain names (``offered_model_ids``), which
    the settings page lists under ``assistant.knovas_llm_models`` (PMVP-27); nothing checks the released names
    against them (O-3).
    Never echoes the key; logs the outcome code only.
    """
    name = _text(model) or DEFAULT_KNOVAS_LLM_MODEL
    outcome = "ok"
    status: Optional[int] = None
    offered: List[str] = []
    key = _usable_key(api_key)
    if not key:
        outcome = "no_key"
    elif client is None or not _secured(client):
        outcome = "no_certificate"
    else:
        response, kind, _failure = _hosted_llm_call(client, "GET", KNOVAS_LLM_MODELS_PATH, key=key, body=None,
                                                    timeout=KNOVAS_LLM_TEST_TIMEOUT_SECONDS)
        if response is None:
            outcome = "no_connection" if kind in ("timeout", "no_connection") else "error"
        else:
            raw_status = getattr(response, "status_code", None)
            status = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else 0
            if status == 200:
                offered = offered_model_ids(response)
                if not _offers_model(response, name):
                    outcome = "model_unknown"
            elif status in KNOVAS_LLM_BUSY_STATUSES:
                outcome = "busy"
            elif status in (401, 403):
                outcome = "key_refused"
            else:
                outcome = "error"
    logger.info("Knovas Assistent: connection test knovas_llm %s", outcome)
    listed = {"models": offered} if offered else {}
    if outcome == "ok":
        return {"ok": True, "message": TEST_TEXTS["ok"], "model": name, **listed}
    if outcome == "no_certificate":
        text = KNOVAS_LLM_NO_CERTIFICATE_TEXT
    elif outcome == "error":
        text = KNOVAS_LLM_TEST_ERROR_TEXT + (f" (HTTP {status})" if status else "")
    else:
        text = TEST_TEXTS[outcome]
        if outcome == "key_refused" and status == 403:
            text += " (HTTP 403)"
    return {"ok": False, "error": text, "outcome": outcome, **listed}


def _offers_model(response: Any, name: str) -> bool:
    """False only when the answer is a list of models in the OpenAI shape (``{"data": [{"id": ...}]}``) that does
    not name ``name``. Any other answer says nothing about the model and counts as offering it."""
    try:
        payload = response.json()
    except ValueError:
        return True
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or not data:
        return True
    ids = [item.get("id") for item in data if isinstance(item, dict)]
    if len(ids) != len(data) or not all(isinstance(i, str) for i in ids):
        return True
    return name in ids


def offered_model_ids(response: Any) -> List[str]:
    """The model ids an answer of ``GET /llm/v1/models`` names (the OpenAI shape ``{"data": [{"id": ...}]}``), in
    its order, as plain names (at most 50, each a name ``knovas_llm_model_problem`` accepts); [] for any other
    answer. Shown under ``assistant.knovas_llm_models`` by "Verbindung testen" (PMVP-27)."""
    try:
        payload = response.json()
    except ValueError:
        return []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    ids: List[str] = []
    for item in data:
        name = item.get("id") if isinstance(item, dict) else None
        if isinstance(name, str) and knovas_llm_model_problem(name) is None and name.strip() not in ids:
            ids.append(name.strip())
    return ids[:50]


# ---------------------------------------------------------------------------
# The models a person may choose (PMVP-27)
# ---------------------------------------------------------------------------

#: The models people may choose with ``anthropic`` and with ``knovas_llm``: names separated by commas, released by
#: an administrator on the settings page (``platform_settings.REGISTRY``; ``ASSISTANT_MODELS`` and
#: ``ASSISTANT_KNOVAS_LLM_MODELS`` pin them). Not set: the one model of ``assistant.model`` /
#: ``assistant.knovas_llm_model``.
SETTING_MODELS = "assistant.models"
SETTING_KNOVAS_LLM_MODELS = "assistant.knovas_llm_models"

#: What the picker shows for each model of ``anthropic`` (the founding engineer, 2026-11-30, O-1). A Knovas LLM model
#: is shown by its name.
MODEL_LABELS = {
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-haiku-4-5": "Claude Haiku 4.5",
}


def model_label(name: str) -> str:
    """The name the picker shows for a model: its label (``MODEL_LABELS``), else the name itself."""
    return MODEL_LABELS.get(name, name)


def model_names(value: Any) -> List[str]:
    """The names a value of ``assistant.models`` / ``assistant.knovas_llm_models`` lists: separated by commas,
    white space around each ignored, empty ones and repeats dropped, the administrator's order kept."""
    names: List[str] = []
    for part in (value if isinstance(value, str) else "").split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    return names


def models_problem(value: Any, provider: str) -> Optional[str]:
    """Why ``value`` cannot be the list of models of ``provider`` (a German text for the settings page), or None.

    With ``anthropic`` each name is one of ``ANTHROPIC_MODELS``; with ``knovas_llm`` each is a name
    ``knovas_llm_model_problem`` accepts (whether the gateway offers it is not checked: O-3)."""
    names = model_names(value)
    if not names:
        return "Mindestens ein Modell, durch Kommas getrennt."
    for name in names:
        if provider == PROVIDER_ANTHROPIC and name not in ANTHROPIC_MODELS:
            return (f"{name!r} wird nicht angeboten. Angeboten sind: {', '.join(ANTHROPIC_MODELS)} "
                    "(durch Kommas getrennt).")
        if provider == PROVIDER_KNOVAS_LLM and knovas_llm_model_problem(name) is not None:
            return f"{name!r}: " + str(knovas_llm_model_problem(name))
    return None


def canonical_models(value: Any) -> str:
    """A list of models as it is stored: ``name, name`` (``model_names``)."""
    return ", ".join(model_names(value))


def _listed(settings: Any, key: str, valid: Callable[[str], bool]) -> List[str]:
    names = model_names(settings.value(key))
    kept = [name for name in names if valid(name)]
    if len(kept) != len(names):  # only a deployment's pin can hold one; its name stays out of the log
        logger.warning("Knovas Assistent: %d name(s) of %s are not a model of the provider", len(names) - len(kept),
                       key)
    return kept


def model_choice(settings: Any) -> "tuple[tuple[str, ...], Optional[str]]":
    """``(allowed, default)`` for the provider in force, read now through ``settings`` (the Resolver).

    ``anthropic``: the names of ``assistant.models`` that are ``ANTHROPIC_MODELS``, else the one model of
    ``assistant.model``; ``knovas_llm``: the names of ``assistant.knovas_llm_models``, else the one model of
    ``assistant.knovas_llm_model``. The default is ``assistant.model`` / ``assistant.knovas_llm_model`` when it is
    allowed, else the first allowed model (O-5). ``knovas`` (the Core) and a provider that is not offered: ``((),
    None)``: no picker, no model is taken from a form."""
    provider = chosen_provider(settings.value(SETTING_PROVIDER))
    if provider == PROVIDER_ANTHROPIC:
        single = _text(settings.value(SETTING_MODEL)) or DEFAULT_ANTHROPIC_MODEL
        listed = _listed(settings, SETTING_MODELS, lambda name: name in ANTHROPIC_MODELS)
    elif provider == PROVIDER_KNOVAS_LLM:
        single = _text(settings.value(SETTING_KNOVAS_LLM_MODEL)) or DEFAULT_KNOVAS_LLM_MODEL
        listed = _listed(settings, SETTING_KNOVAS_LLM_MODELS, lambda name: knovas_llm_model_problem(name) is None)
    else:
        return (), None
    allowed = tuple(listed) if listed else (single,)
    return allowed, (single if single in allowed else allowed[0])


def allowed_models(settings: Any) -> "tuple[str, ...]":
    """The models a person may choose now (``model_choice``)."""
    return model_choice(settings)[0]


def default_model(settings: Any) -> Optional[str]:
    """The model a question without a chosen one is answered with (``model_choice``); None with ``knovas``."""
    return model_choice(settings)[1]


# ---------------------------------------------------------------------------
# The settings page: "Verbindung testen" and what is missing
# ---------------------------------------------------------------------------

#: The connection test's passage and question: invented, never a customer's text.
TEST_PASSAGE = "Die Beispiel AG mit Sitz in Musterstadt wurde am 3. Mai 2021 gegr\u00fcndet."
TEST_QUESTION = "Wann wurde die Beispiel AG gegr\u00fcndet?"

#: What the page shows for each outcome of the connection test.
TEST_TEXTS = {
    "ok": "funktioniert",
    "no_key": "kein Schl\u00fcssel gesetzt",
    "key_refused": "Schl\u00fcssel abgelehnt",
    "permission_denied": "Schl\u00fcssel abgelehnt: keine Berechtigung f\u00fcr dieses Modell",
    "busy": "ausgelastet, bitte gleich noch einmal versuchen",
    "no_connection": "keine Verbindung",
    "refused": "die Testfrage wurde abgelehnt",
    "model_unknown": "dieses Modell wird nicht angeboten",
    "error": "Fehler der Claude API",
}
_OUTCOME_BY_REASON = {
    "anthropic_key_missing": "no_key",
    "anthropic_key_refused": "key_refused",
    "anthropic_permission_denied": "permission_denied",
    "anthropic_no_connection": "no_connection",
    "anthropic_timeout": "no_connection",
    "anthropic_refusal": "refused",
    "anthropic_model_unknown": "model_unknown",
}

KEY_MISSING_TEXT = (
    "Anbieter anthropic ist gew\u00e4hlt, aber es ist kein lesbarer Schl\u00fcssel gesetzt: "
    "So kann der Knovas Assistent nicht antworten."
)
#: The same for the language model Knovas hosts (PMVP-26).
KNOVAS_LLM_KEY_MISSING_TEXT = (
    "Anbieter knovas_llm ist gew\u00e4hlt, aber es ist kein lesbarer Schl\u00fcssel gesetzt: "
    "So kann der Knovas Assistent nicht antworten."
)
#: ``knovas_llm`` sends a pseudonym, whose secret is sealed with the installation's settings key.
KNOVAS_LLM_NEEDS_SETTINGS_KEY_TEXT = (
    "Anbieter knovas_llm braucht den Schl\u00fcssel der Installation f\u00fcr Geheimnisse (PLATFORM_SETTINGS_KEY): "
    "Ohne ihn gibt es kein Pseudonym, und der Knovas Assistent schickt nichts."
)


def connection_test(api_key: Optional[str], model: Any, *,
                    client_factory: Optional[ClientFactory] = None) -> Dict[str, Any]:
    """One call to Claude with an invented passage and question, as the assistant would make it.

    ``{"ok": True, "message": "funktioniert", "model": ...}`` or ``{"ok": False, "error": <plain text>,
    "outcome": <code>}``. Never echoes the key; logs the outcome code only.
    """
    from assistant.service import DEFAULT_MAX_TOKENS, Passage, compose

    name = _text(model) or DEFAULT_ANTHROPIC_MODEL
    outcome = "ok"
    status: Optional[int] = None
    if not _text(api_key):
        outcome = "no_key"
    else:
        passage = Passage(number=1, pointer="verbindungstest", title="Verbindungstest", page=None,
                          text=TEST_PASSAGE)
        system_instruction, messages = compose(TEST_QUESTION, [passage])
        generate = make_anthropic_generate(api_key=api_key, model=name, client_factory=client_factory)
        try:
            generate(system_instruction=system_instruction, messages=messages, max_tokens=DEFAULT_MAX_TOKENS)
        except CoreBusy as exc:
            outcome, status = "busy", exc.status
        except CoreFailed as exc:
            outcome, status = _OUTCOME_BY_REASON.get(exc.reason, "error"), exc.status
        except Exception as exc:  # noqa: BLE001 - e.g. a key the HTTP library refuses as a header; its text may
            # hold the key, so only the class is logged and nothing of it is returned
            logger.warning("Knovas Assistent: connection test raised %s", type(exc).__name__)
            outcome = "error"
    logger.info("Knovas Assistent: connection test %s", outcome)
    if outcome == "ok":
        return {"ok": True, "message": TEST_TEXTS["ok"], "model": name}
    text = TEST_TEXTS[outcome]
    if outcome == "error" and status is not None:
        text += f" (HTTP {status})"
    return {"ok": False, "error": text, "outcome": outcome}


BRAIN_MCP_KEY_MISSING_TEXT = (
    "Brain-Werkzeuge sind gew\u00e4hlt, aber es ist kein lesbarer Schl\u00fcssel des Knovas-Gateways gesetzt: "
    "So kann der Knovas Assistent nicht antworten."
)


def settings_problems(settings: Any) -> Dict[str, str]:
    """What the settings page says next to a setting: the key is missing while anthropic is chosen (or the key of
    the language model Knovas hosts while knovas_llm is, PMVP-26, which also needs the installation's settings key
    for its pseudonyms); and, with \u00abBrain-Werkzeuge\u00bb chosen (a deployment may pin them past the page's refusal),
    another provider, no gateway key or an address that is refused."""
    problems: Dict[str, str] = {}
    try:
        provider = chosen_provider(settings.value(SETTING_PROVIDER))
        if provider == PROVIDER_ANTHROPIC and not _text(settings.secret(SETTING_API_KEY)):
            problems[SETTING_API_KEY] = KEY_MISSING_TEXT
        if provider == PROVIDER_KNOVAS_LLM:
            if not _text(settings.secret(SETTING_KNOVAS_LLM_KEY)):
                problems[SETTING_KNOVAS_LLM_KEY] = KNOVAS_LLM_KEY_MISSING_TEXT
            box = getattr(settings, "box", None)
            if box is not None and not getattr(box, "available", True):
                problems[SETTING_PROVIDER] = KNOVAS_LLM_NEEDS_SETTINGS_KEY_TEXT
        mode = chosen_mode(settings.value(SETTING_MODE))
        if mode == MODE_BRAIN_GRAPH and provider != PROVIDER_ANTHROPIC:
            problems[SETTING_MODE] = BRAIN_GRAPH_NEEDS_ANTHROPIC
        if mode == MODE_BRAIN_MCP:
            if provider not in BRAIN_MCP_PROVIDERS:
                problems[SETTING_MODE] = BRAIN_MCP_NEEDS_ANTHROPIC
            if not _text(settings.secret(SETTING_BRAIN_MCP_KEY)):
                problems[SETTING_BRAIN_MCP_KEY] = BRAIN_MCP_KEY_MISSING_TEXT
            if provider != PROVIDER_KNOVAS_LLM:
                # knovas_llm reaches the gateway through the model's gateway, never through this address.
                url_problem = brain_mcp_url_problem(settings.value(SETTING_BRAIN_MCP_URL) or DEFAULT_BRAIN_MCP_URL)
                if url_problem:
                    problems[SETTING_BRAIN_MCP_URL] = url_problem
    except Exception as exc:  # noqa: BLE001 - the page still loads; it just says nothing here
        logger.warning("Knovas Assistent: settings not readable (%s)", type(exc).__name__)
        return {}
    return problems


def settings_warnings() -> Dict[str, str]:
    """The lines the settings page always shows under a setting: the warning under the answer mode (both modes
    that read with the company's own credentials, \u00abBrain-Werkzeuge\u00bb and \u00abWissensgraph\u00bb), and the one
    under \u00abDirekte Antworten erlauben\u00bb (PMVP-28, O-15)."""
    return {SETTING_MODE: BRAIN_MCP_WARNING + " " + BRAIN_GRAPH_WARNING, SETTING_DIRECT: DIRECT_WARNING}


#: What a removed page value falls back to (config.yaml's defaults of the two choices).
_FALLBACKS = {SETTING_MODE: MODE_PASSAGES, SETTING_PROVIDER: PROVIDER_KNOVAS}


def brain_mcp_refusal(settings: Any, values: Any) -> Optional[str]:
    """Why a save of the settings page is refused, or None: it would leave \u00abBrain-Werkzeuge\u00bb chosen without
    the provider anthropic (with its Claude API key) or knovas_llm, or without the gateway key, or \u00abWissensgraph\u00bb
    without the provider
    anthropic or the Claude API key.

    ``values`` is what the page sends (a key's new value, or None or an empty text to remove the page's value);
    what it leaves out is read from ``settings``. Only a save that touches the mode, the provider or one of the two
    keys is looked at, so an unrelated save is never refused for a deployment's choice.
    """
    watched = (SETTING_MODE, SETTING_PROVIDER, SETTING_API_KEY, SETTING_BRAIN_MCP_KEY)
    if not isinstance(values, dict) or not any(key in values for key in watched):
        return None

    def removed(raw: Any) -> bool:
        return raw is None or (isinstance(raw, str) and not raw.strip())

    def choice(key: str) -> Any:
        if key in values:
            return _FALLBACKS[key] if removed(values[key]) else values[key]
        return settings.value(key)

    def has_secret(key: str) -> bool:
        if key in values:
            return not removed(values[key])
        return bool(_text(settings.secret(key)))

    mode = chosen_mode(choice(SETTING_MODE))
    if mode == MODE_BRAIN_GRAPH:
        if chosen_provider(choice(SETTING_PROVIDER)) != PROVIDER_ANTHROPIC:
            return BRAIN_GRAPH_NEEDS_ANTHROPIC
        if not has_secret(SETTING_API_KEY):
            return BRAIN_GRAPH_NEEDS_API_KEY
        return None
    if mode != MODE_BRAIN_MCP:
        return None
    provider = chosen_provider(choice(SETTING_PROVIDER))
    if provider == PROVIDER_KNOVAS_LLM:
        return None if has_secret(SETTING_BRAIN_MCP_KEY) else BRAIN_MCP_NEEDS_GATEWAY_KEY
    if provider != PROVIDER_ANTHROPIC:
        return BRAIN_MCP_NEEDS_ANTHROPIC
    if not has_secret(SETTING_API_KEY):
        return BRAIN_MCP_NEEDS_API_KEY
    if not has_secret(SETTING_BRAIN_MCP_KEY):
        return BRAIN_MCP_NEEDS_GATEWAY_KEY
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _read(value: Value) -> Any:
    return value() if callable(value) else value


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _ms(since: float) -> int:
    return int((time.monotonic() - since) * 1000)


def _status_note(exc: CoreError) -> str:
    return f", HTTP {exc.status}" if exc.status is not None else ""


def _safe_name(value: Any) -> str:
    """A model name or stop reason for a log line: short, no spaces, else a placeholder."""
    if isinstance(value, str) and 0 < len(value) <= 64 and value.replace("-", "").replace("_", "").replace(
            ".", "").isalnum():
        return value
    return "-"


def _count(value: Any) -> str:
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else "-"

