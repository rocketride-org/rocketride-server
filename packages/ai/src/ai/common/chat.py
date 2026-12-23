# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
ChatBase - Abstract Base Class for AI Chat Drivers.

This module provides the foundation for all chat-based AI drivers in the system.
It handles token management, configuration loading, and provides a consistent
interface for interacting with different AI providers.

The ChatBase class is designed to be subclassed by specific AI provider
implementations (e.g., OpenAI, Anthropic, etc.) that handle the actual
communication with their respective APIs.

One chat serves every call of its control (plan 4.1 rule 1), and the model,
its token limits and the tuning leaves are per-call parameters (rule 4): the
chat holds only what the environment decides (a client, a key, an endpoint),
and every request reads the call's values from the ``ChatCall`` that
``LLMBase`` publishes for it (``ChatBase.calling``). A LangChain driver keeps
ONE object built from the environment and binds the call's values onto it per
request (``ChatBase.bound_llm``).
"""

import re
import ssl
import time
import json
import threading
import contextlib
import contextvars
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Any, Callable, Hashable, Iterator, Mapping, Optional, Tuple
from rocketlib import debug, warning
from ai.common.schema import Answer, Question
from ai.common.stopped_requests import refuse_stopped
from ai.common.egress_chat import sanitize_provider_message
from ai.common.scopes import setting_words
from ai.common.util import EmptyResponseError, ThinkTruncatedError, parseJson
from ai.common.utils import no_cookies
from ai.common.validation import (
    validate_model_name,
    validate_max_tokens,
    sanitize_prompt,
    validate_prompt,
)
from ai.common.llm_native_stream import PROMPT_CACHE_PREFIX_VAR, STOP_SEQUENCES_VAR, dispatch_native_chat_stream
from ai.common.llm_adapter import LangChainAdapter, NativeOpenAIResponsesAdapter, drive_adapter, usage_provider_name
from ai.common.llm_tools import (
    InvalidTurn,
    ToolNames,
    ToolsUnsupported,
    from_langchain,
    is_turn,
    model_origin,
    to_langchain,
    tool_specs,
)


# Finish reasons that mean the model ran out of output budget, as the Responses API
# (max_output_tokens) and Chat Completions (length) report them.
_OUTPUT_LIMIT_REASONS = ('length', 'max_output_tokens')

# True while ChatBase.chat runs a JSON-expecting question. A per-call context
# variable rather than an attribute, because one chat instance serves concurrent
# calls: only JSON calls skip the Responses fallback when the output limit is hit,
# since chat() then fails fast with EmptyResponseError; plain-text calls keep it.
_EXPECT_JSON_VAR: contextvars.ContextVar[bool] = contextvars.ContextVar('rocketride_chat_expect_json', default=False)


# ==== The call ===================================================================


class SettingMissing(ValueError):
    """
    A call refused before anything is sent: the node holds no value for a setting it cannot answer without.

    Its text is the log's. A person reads the node's own sentence (``LLMBase``), which names the node and the
    setting.

    Args:
        setting: The setting's short name (``model``).
    """

    def __init__(self, setting: str) -> None:
        super().__init__(f"No {setting_words(setting)}: set it in the node's settings, or name it with the call")
        self.setting = setting


@dataclass(frozen=True)
class ChatCall:
    """
    The generation values of ONE call (plan 4.1 rule 4).

    The model, its token limits and the tuning leaves of an LLM node are
    per-call parameters: one control serves a call on one model and the next
    call on another. ``ChatBase.resolve_call`` builds this record from the
    call's ``settings``; ``ChatBase.calling`` publishes it for the duration of
    the call, and every request the chat sends reads it.

    Attributes:
        settings: The call's settings view; a driver reads its own leaves
            (``temperature``, ``extendedThinking``, ``serverbase``, ...) here.
        model: The model id (the custom branch's free-text id included).
        total_tokens: The model's context window.
        output_tokens: The most tokens one reply may hold.
        reasoning: The model branch's ``reasoning`` constant.
        fixed_temperature: The model branch's ``fixedTemperature`` constant:
            the provider fixes the model's sampling temperature, so a request
            sends none (``ChatBase.temperature_kwargs``).
    """

    settings: Mapping[str, Any]
    model: str
    total_tokens: int
    output_tokens: int
    reasoning: bool
    fixed_temperature: bool = False


#: The call a chat is serving on this thread, with the chat it belongs to. A
#: context variable, like the stop sequences, because one chat serves the
#: concurrent bindings of its control: nothing per call may sit on the chat.
CHAT_CALL_VAR: contextvars.ContextVar[Optional[Tuple[Any, ChatCall]]] = contextvars.ContextVar(
    'rocketride_chat_call', default=None
)

#: The model leaves a schema may flag as per-call parameters.
_CALL_KEYS = frozenset({'model', 'customModel', 'modelTotalTokens', 'modelOutputTokens'})

#: The model a driver's LangChain object is constructed with. Every request
#: binds the call's model over it; a request that did not would be refused by
#: the provider under this name instead of running on a default model.
UNBOUND_MODEL = 'model-is-bound-per-call'

#: The key an OpenAI-compatible client is given for a local server that takes any
#: key (Ollama and the like). The ``openai`` SDK and LangChain read OPENAI_API_KEY
#: when the key is None, and refuse an empty one in their own words, so a keyless
#: endpoint gets this fixed text instead.
KEYLESS_API_KEY = 'dummy-key'

#: The most handles one chat keeps in its keyed cache (plan 4.1 rule 4: a
#: cache on the control's IGlobal is bounded). Each is rebuilt on demand.
_KEYED_LIMIT = 16


def _count_tokens(llm: Any, model: str, value: str) -> int:
    """
    Count tokens with a LangChain object's tokenizer for the call's model.

    An OpenAI-family object counts with the tiktoken encoding of the model it
    names, and the driver's object names ``UNBOUND_MODEL``; a shallow copy
    naming the call's model counts as the request is billed (the copy builds
    no client, and tiktoken caches its encodings process-wide). An object
    with its own counter (``custom_get_token_ids``) counts the same for every
    model.

    Args:
        llm: The LangChain chat model.
        model: The call's model id.
        value: The text to count.

    Returns:
        int: The token count.
    """
    if hasattr(llm, 'tiktoken_model_name') and getattr(llm, 'custom_get_token_ids', None) is None:
        llm = llm.model_copy(update={'tiktoken_model_name': model})
    return llm.get_num_tokens(value)


def _stop_kwargs() -> dict:
    """Return ``{'stop': [...]}`` only when stop sequences are active for this call.

    Passing ``stop=`` unconditionally (even ``stop=None``) breaks model backends and
    test mocks whose ``invoke``/``stream`` signature does not accept a ``stop`` kwarg, so
    the argument is omitted entirely for the common no-stop path.

    INVARIANT: this is read within the synchronous ``ask()`` call, while
    ``LLMBase._question`` still holds the contextvar (before its ``finally`` reset).
    Do not defer consumption (e.g. by returning a lazy generator to the caller) —
    the value would then read ``None`` after the reset and silently send no stop.
    """
    stop = STOP_SEQUENCES_VAR.get()
    return {'stop': stop} if stop else {}


#: 401 or 403 where a status is actually being reported: after "error code", "status",
#: "status code", "http", "http status" or "code", with an optional separator, and as a WHOLE
#: number. The lookarounds are the point: "port 4010" and "timed out after 4031 ms" contain the
#: digits and are transient, and a refusal to retry them would be a worse defect than the one
#: this check is for.
_STATUS_REFUSAL = re.compile(
    r'(?:error\s*code|status(?:\s*code)?|http(?:\s*status)?|code)\s*[:=]?\s*[\(\[]?(?<![0-9])(?:401|403)(?![0-9])'
)


class ChatBase:
    """
    Abstract base class for all chat drivers with configurable token allocation.

    This class provides the foundation for AI chat implementations by handling:
    - Token counting and management
    - Configuration loading and validation
    - Input validation and sanitization
    - Consistent interface for chat operations
    - Warning systems for token limits

    Subclasses must implement the abstract methods _chat() and getTokens()
    to provide provider-specific functionality.

    The model, its limits and the tuning leaves are the CALL's (``self.call``),
    never the chat's: one chat serves every call of its control, concurrently.
    A node whose schema keeps the model leaves as config (none of them flagged
    ``param``) has one call shape per control, resolved here once; its driver
    code may still read ``_model``, ``_modelTotalTokens`` and
    ``_modelOutputTokens``, which exist only on such a chat.
    """

    # Opt-in: subclass sets True + sets self._raw_client to route through the
    # OpenAI Responses API for reasoning-summary streaming.
    SUPPORTS_REASONING_STREAMING: bool = False
    _raw_client = None

    # Opt-in: a driver sets True when its request builder reads PROMPT_CACHE_PREFIX_VAR
    # and marks that prefix for the provider's prompt cache (Anthropic).
    SUPPORTS_PROMPT_CACHE_PREFIX: bool = False

    # Opt-in: a driver sets True when its model takes a turn-mode Question natively
    # through chat_turn. LLMBase refuses turns to every other driver before any request;
    # nothing is emulated. A flagged driver must not override chat(), which routes turns.
    SUPPORTS_NATIVE_TOOLS: bool = False

    # The driver's LangChain object, built from the environment; None for a
    # driver that talks to its provider's SDK directly
    _llm: Any = None

    # The HTTP client the raw ``openai`` client sends through when the driver
    # keeps no ``_http_client`` of its own; built on first use, closed by close()
    _raw_http_client: Any = None

    # The call shape of a node that keeps its model leaves as config; None
    # when they are per-call parameters (the call then comes from LLMBase)
    _control_call: Optional[ChatCall] = None

    # The node that makes this chat's calls, as its usage counters name it
    # (set from the provider name in __init__); '' names none, and the
    # model's package names the call instead
    usage_provider: str = ''

    # The node's connection (the Credential its IGlobal fetched), which every
    # call's model is checked against (``calling``). The IGlobal hands it over
    # once the chat is built; None for a chat whose node takes no connection
    # (a local server such as Ollama)
    connection: Any = None

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any]):
        """
        Initialize the ChatBase instance with provider configuration.

        Args:
            provider (str): The name of the AI provider (e.g., 'openai', 'anthropic')
            connConfig (Dict[str, Any]): The control's resolved configuration
                (the IGlobal's ``self.config``)
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)

        Raises:
            ValueError: A credential is unresolved, or a config model leaf is invalid.
        """
        # connConfig is the resolver's view of the node's config (the IGlobal's
        # self.config): defaults applied, the active branch flattened, keys read
        # by path. The provider subclasses read their own control-level keys
        # (apikey, serverbase, region, ...) from here, never resolving again.
        config = connConfig
        self._config = config

        # The node that makes this chat's calls, as its usage counters name it:
        # its provider name without the kind (llm_deepseek: deepseek),
        # never the client library it calls through
        self.usage_provider = usage_provider_name(provider)

        # The keyed cache of handles a driver builds per call value (an
        # endpoint, a model id); bounded, and shared by the control's bindings
        self._keyed: 'OrderedDict[Hashable, Any]' = OrderedDict()
        self._keyed_lock = threading.Lock()

        # A node that keeps its model leaves as config resolves its one call
        # shape here (reading a param-flagged leaf here would raise)
        if not (_CALL_KEYS & getattr(config, 'param_keys', frozenset())):
            call = self.resolve_call(config)
            self._control_call = call
            self._model = call.model
            self._modelTotalTokens = call.total_tokens
            self._modelOutputTokens = call.output_tokens

    # ---- The call ------------------------------------------------------------

    def resolve_call(self, settings: Mapping[str, Any]) -> ChatCall:
        """
        Build the generation values of one call from its settings.

        The model selector may have a "custom" branch whose free-text id lives
        in ``customModel``; that leaf is reachable only on that branch, so its
        presence (not the selector value) says the id lives there. An unset
        optional leaf resolves to None (defaults are never written): only None
        takes the fallback, so a configured 0 still reaches
        ``validate_max_tokens`` and is refused there.

        Args:
            settings: The call's effective configuration (``IInstance.settings``),
                or the control's configuration for a node that keeps its model
                leaves as config.

        Returns:
            ChatCall: The call's model, limits and reasoning flag.

        Raises:
            ValueError: The model id is malformed, or the output window is below 1024.
        """
        # Step 1: the model id, the custom branch's included
        model = validate_model_name(settings.get('customModel') or settings.get('model'))

        # Step 2: the limits, the output clamped against the known maximums
        total = settings.get('modelTotalTokens')
        output = settings.get('modelOutputTokens')
        total = 16384 if total is None else total
        output = validate_max_tokens(4096 if output is None else output, total)

        # We really can't work with a model that has a very small output window
        if output < 1024:
            raise ValueError(f'Model output tokens ({output}) must be at least 1024')

        # Step 3: reasoning is the model branch's constant (stamped by the model sync), and so is
        # a temperature the provider fixes (pinned by hand; the sync keeps it)
        return ChatCall(
            settings=settings,
            model=model,
            total_tokens=total,
            output_tokens=output,
            reasoning=bool(settings.get('reasoning')),
            fixed_temperature=bool(settings.get('fixedTemperature')),
        )

    @contextlib.contextmanager
    def calling(self, call: ChatCall) -> Iterator[ChatCall]:
        """
        Serve ``call`` on this chat for the duration of the block.

        Every request the chat sends inside the block reads the call's values;
        the previous call (an outer one on this thread) is restored on exit.
        The call's model is one the node's connection allows, or the call is
        refused here, before anything is sent: the model the request uses,
        whether the node's own, a parameter of the call, or the id typed for
        the Custom choice.

        Args:
            call: The call's generation values (``resolve_call``).

        Yields:
            ChatCall: The same call.

        Raises:
            CredentialRefused: The node's connection does not allow the call's model (code ``not_allowed``).
        """
        if self.connection is not None:
            self.connection.require('model', call.model)
        token = CHAT_CALL_VAR.set((self, call))
        try:
            yield call
        finally:
            CHAT_CALL_VAR.reset(token)

    @property
    def call(self) -> ChatCall:
        """
        The call this chat is serving on this thread.

        Raises:
            RuntimeError: No call is being served and the node's model is a
                per-call parameter (``LLMBase`` publishes one per request).
        """
        published = CHAT_CALL_VAR.get()
        if published is not None and published[0] is self:
            return published[1]
        if self._control_call is not None:
            return self._control_call
        raise RuntimeError(
            'no call is being served: the model is a per-call parameter, so a request runs inside '
            'ChatBase.calling(resolve_call(settings)), as LLMBase does'
        )

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return the request values this call binds onto the LangChain object.

        A driver adds its own per-call leaves (temperature, a timeout, ...)
        read from ``self.call.settings``.

        Returns:
            dict: ``model`` and ``max_tokens`` of the call, by default.
        """
        call = self.call
        return {'model': call.model, 'max_tokens': call.output_tokens}

    def temperature_kwargs(self, temperature: Any) -> Dict[str, Any]:
        """
        Return the temperature this call's request carries.

        A model whose provider fixes its sampling temperature (its branch pins
        ``fixedTemperature``) takes none: such a provider refuses any other
        value, and its documentation asks for the field to be left out.

        Args:
            temperature: The temperature the driver sends to any other model.

        Returns:
            dict: ``{'temperature': temperature}``, or ``{}`` for a model with a fixed temperature.
        """
        return {} if self.call.fixed_temperature else {'temperature': temperature}

    def _llm_for(self) -> Any:
        """
        Return the LangChain object this call's request goes through.

        One object built from the environment by default; a driver whose
        endpoint or model handle varies with the call returns one from its
        keyed cache (``_keyed_handle``).
        """
        return self._llm

    def bound_llm(self) -> Any:
        """Return the LangChain object with this call's values bound (a binding: no client, no network)."""
        return self._llm_for().bind(**self.call_kwargs())

    def _keyed_handle(self, key: Hashable, build: Callable[[], Any]) -> Any:
        """
        Return the handle cached under ``key``, building it once.

        The cache is bounded (the oldest handle leaves first) and every handle
        in it is rebuildable from the environment and a call value, so losing
        one costs time, never correctness (plan 4.1 rule 1).

        Args:
            key: The call value(s) the handle depends on.
            build: Builds the handle; runs under the cache lock.

        Returns:
            The handle.
        """
        with self._keyed_lock:
            handle = self._keyed.get(key)
            if handle is None:
                handle = build()
                self._keyed[key] = handle
                while len(self._keyed) > _KEYED_LIMIT:
                    self._keyed.popitem(last=False)
            else:
                self._keyed.move_to_end(key)
            return handle

    def native_stream_key(self) -> str:
        """
        Return the native stream handler that serves this call, or ''.

        An OpenAI-compatible driver (a LangChain object with a base URL) streams
        a reasoning model through the raw ``openai`` client so its reasoning
        deltas survive; a driver with its own handler (Anthropic) overrides this.
        """
        if not self.call.reasoning:
            return ''
        return 'openai_compat_reasoning' if self.raw_openai_client() is not None else ''

    def raw_openai_client(self) -> Any:
        """
        Return the raw ``openai`` client of this call's endpoint, or None.

        Built once per endpoint from the LangChain object's base URL and the key
        that object holds, so a driver whose endpoint varies with the call gets
        the matching client. An object that holds no key belongs to a node that
        accepted a keyless endpoint (its own base URL, a local server), and the
        client gets ``KEYLESS_API_KEY``: never None, which the SDK would replace
        with OPENAI_API_KEY. None for a driver without a base URL (plain OpenAI,
        Anthropic) or without the ``openai`` SDK.

        The client sends through the driver's own ``_http_client`` when it has
        one, so the driver's close() closes it with everything else; otherwise
        through one client of the chat's own, closed by ``ChatBase.close``,
        that checks the server against the system's trust store. Either way it
        reads no proxy, CA or ``.netrc`` from the environment.
        """
        llm = self._llm_for()
        base_url = getattr(llm, 'openai_api_base', None)
        if not base_url:
            return None
        key = getattr(llm, 'openai_api_key', None)
        api_key = key.get_secret_value() if hasattr(key, 'get_secret_value') else key
        if api_key is None or (isinstance(api_key, str) and not api_key.strip()):
            api_key = KEYLESS_API_KEY

        def build() -> Any:
            try:
                from openai import DefaultHttpxClient, OpenAI

                from ai.common.utils import openai_ignores_the_environment

                # Runs under the keyed cache lock, so the chat builds its own client once. A base
                # URL can name the user's own server, so it is checked against the system's trust store
                http_client = getattr(self, '_http_client', None)
                if http_client is None:
                    if self._raw_http_client is None:
                        # Kept until close(), so it keeps no cookies either: a cookie the provider
                        # set on one request would ride on every later one of this chat's
                        self._raw_http_client = DefaultHttpxClient(
                            trust_env=False, cookies=no_cookies(), verify=ssl.create_default_context()
                        )
                    http_client = self._raw_http_client
                # No organization, project or extra header from the engine's environment rides on the key
                return openai_ignores_the_environment(
                    OpenAI(api_key=api_key, base_url=str(base_url), http_client=http_client)
                )
            except Exception as e:  # openai SDK missing / bad client → fall back to generic stream
                debug(f'    Native reasoning stream unavailable: {type(e).__name__}: {e}')
                return False

        client = self._keyed_handle(('raw_openai', str(base_url)), build)
        return client or None

    def close(self) -> None:
        """
        Close the HTTP client this chat built for its raw ``openai`` client, if any.

        A driver with its own clients overrides this to close them; a driver
        that keeps an ``_http_client`` never gets a client built here.
        """
        client, self._raw_http_client = self._raw_http_client, None
        if client is not None:
            client.close()

    def getTotalTokens(self) -> int:
        """
        Return the total number of tokens that the call's model can handle.

        This represents the maximum context window size for the model,
        including both input prompt and output response tokens.

        Returns:
            int: Maximum total tokens supported by the model
        """
        return self.call.total_tokens

    def getOutputTokens(self) -> int:
        """
        Return the number of tokens allocated for the call's model output.

        Returns:
            int: Maximum total tokens that can be output by the model
        """
        return self.call.output_tokens

    def _chat(self, prompt: str) -> str:
        """
        Send prompt, recieve response.

        This method is pretty common since we are using langchain.

        This method, if implemented by subclasses, should provide the actual
        communication with the AI provider's API. It should handle:
        - Authentication with the provider
        - Request formatting
        - Response parsing
        - Error handling for API failures

        Args:
            prompt (str): The complete prompt to send to the AI model

        Returns:
            str: The raw response from the AI model

        Raises:
            Should raise appropriate exceptions for API failures, authentication
            errors, or other provider-specific issues
        """
        # Non-streaming: invoke through the adapter — same shared normalization as streaming,
        # but a genuinely different mechanism, so the streaming fallback can still recover.
        text, _items = LangChainAdapter(
            self.bound_llm(), stream_kwargs=_stop_kwargs(), provider=self.usage_provider
        ).collect(prompt)
        return text

    def getTokens(self, value: str) -> int:
        """
        Determine how many tokens the given string contains.

        This method, if implemented by subclasses, should provide accurate
        token counting for the specific model being used. Different providers
        and models use different tokenization schemes.

        Token counting is crucial for:
        - Ensuring prompts don't exceed model limits
        - Detecting potential response truncation
        - Cost estimation for API usage

        Args:
            value (str): The string to count tokens for

        Returns:
            int: Number of tokens in the input string

        Note:
            Implementation should use the same tokenizer as the target model
            to ensure accuracy
        """
        return _count_tokens(self._llm_for(), self.call.model, value)

    def map_exception(self, error: Exception) -> Exception:
        """
        Call to map llm specific exceptions to friendlier messages.

        Args:
            error (Exception): The original exception raised by the LLM provider
        Returns:
            Exception: A mapped exception with a clearer message, or the original error
        """
        return error

    def is_retryable_error(self, error: Exception) -> bool:
        """
        Determine if an error is retryable based on common API and network error patterns.

        This method checks for various types of transient errors that are typically
        worth retrying, such as network timeouts, rate limits, and temporary server issues.

        Args:
            error (Exception): The exception to evaluate

        Returns:
            bool: True if the error is retryable, False otherwise
        """
        error_str = str(error).lower()
        error_type = type(error).__name__.lower()

        # A refusal of the CREDENTIAL is decided first, before any word below can make the error
        # look transient. A provider's refusal names the provider -- "Error code: 401 ... openai"
        # -- so the retryable words matched it and the call was retried, which sent the same
        # rejected key again on every attempt. Six attempts, six sends of a key the provider has
        # already refused. Nothing about an authentication failure improves by waiting, so there is
        # no case on the other side of the trade.
        #
        # Deliberately narrow: only the verdicts where retrying re-sends a credential are moved
        # ahead. The rest of the order below is untouched, so no other verdict changes.
        # The status is read as a STATUS, from the exception where it carries one. Reading '401'
        # as a substring of the message was wrong in the other direction: a connection reset on
        # port 4010, "timed out after 4031 ms", or a 503 whose body quotes a request id with 401
        # in it all contain those digits, and every one of them is transient. Before this check
        # existed the retryable words won those cases, and a substring test took that away.
        for attribute in ('status_code', 'code'):
            value = getattr(error, attribute, None)
            if isinstance(value, int) and value in (401, 403):
                return False
        response_status = getattr(getattr(error, 'response', None), 'status_code', None)
        if isinstance(response_status, int) and response_status in (401, 403):
            return False

        # The worded refusals are unambiguous, so they are read as they were
        credential_refusals = [
            'unauthorized',
            'forbidden',
            'authentication',
            'invalid api key',
            'incorrect api key',
            'permission denied',
            'access denied',
        ]
        if any(pattern in error_str for pattern in credential_refusals):
            return False

        # And in the text, only in a status POSITION and only as a whole number: "error code:
        # 401", "status 403", "HTTP 401". Never as digits that happen to sit inside another
        # number, which is what the four examples above are.
        if _STATUS_REFUSAL.search(error_str):
            return False

        # Network-related errors (typically retryable)
        retryable_patterns = [
            # Network timeouts and connection issues
            'timeout',
            'timed out',
            'connection',
            'network',
            'socket',
            'connection reset',
            'connection refused',
            'connection aborted',
            'broken pipe',
            'network is unreachable',
            # Rate limiting (common across providers)
            'rate limit',
            'rate_limit',
            'ratelimit',
            'too many requests',
            'quota exceeded',
            'throttled',
            'throttling',
            # Server errors (5xx HTTP status codes)
            'internal server error',
            'bad gateway',
            'service unavailable',
            'gateway timeout',
            'server error',
            '502',
            '503',
            '504',
            '500',
            # Common API temporary errors
            'temporary',
            'temporarily',
            'unavailable',
            'overloaded',
            'maintenance',
            'service degraded',
            # Provider-specific retryable errors
            'openai',
            'anthropic',
            'model overloaded',
            'capacity',
        ]

        # Exception types that are typically retryable
        retryable_types = ['timeouterror', 'connectionerror', 'httperror', 'requestexception', 'urlerror', 'sslerror']

        # Check if error message contains retryable patterns
        for pattern in retryable_patterns:
            if pattern in error_str:
                return True

        # Check if error type is retryable
        if error_type in retryable_types:
            return True

        # Check for HTTP status codes in error messages
        if any(code in error_str for code in ['429', '502', '503', '504', '500']):
            return True

        # Non-retryable errors (authentication, validation, etc.)
        non_retryable_patterns = [
            'authentication',
            'unauthorized',
            'forbidden',
            'invalid api key',
            'permission denied',
            'access denied',
            '401',
            '403',
            'not found',
            '404',
            'method not allowed',
            '405',
            'bad request',
            '400',
            'unprocessable entity',
            '422',
        ]

        for pattern in non_retryable_patterns:
            if pattern in error_str:
                return False

        # Default to retryable for unknown errors (conservative approach)
        return True

    def _chat_with_retries(self, prompt: str) -> str:
        """
        Handle chat requests with retries for transient errors.

        This method wraps the actual chat implementation with robust retry logic
        for handling network failures, rate limits, and other transient errors
        using exponential backoff.

        Args:
            prompt (str): The complete prompt to send to the AI model

        Returns:
            str: The raw response from the AI model

        Raises:
            Exception: If network/API retries are exhausted or non-retryable
                      errors occur
        """
        return self._with_retries(lambda: self._chat(prompt))

    def _with_retries(self, call: Callable[[], Any]) -> Any:
        """Run one model call, retrying transient errors with exponential backoff (see _chat_with_retries)."""
        from ai.constants import CONST_CHAT_MAX_RETRIES, CONST_CHAT_BASE_DELAY, CONST_CHAT_MAX_DELAY

        max_network_retries = CONST_CHAT_MAX_RETRIES
        base_delay = CONST_CHAT_BASE_DELAY
        max_delay = CONST_CHAT_MAX_DELAY

        for attempt in range(max_network_retries):
            refuse_stopped()
            try:
                # Call the actual chat implementation provided by the subclass
                return call()

            except Exception as e:
                # Determine if this is a retryable error
                is_retryable = self.is_retryable_error(e)

                if not is_retryable or attempt == max_network_retries - 1:
                    # Non-retryable error or max retries reached
                    debug(f'Chat failed after {attempt + 1} attempts: {sanitize_provider_message(str(e))}')

                    # Surface the provider's message in the UI Errors tab before map_exception()
                    # collapses it into a vaguer ValueError, sanitized as every sentence a caller sees
                    # is: the raw text can name a host or echo the key (a 401 body masks the real one).
                    # The debug line above is sanitized too: a log line carries no part of a key either.
                    warning(
                        f'Chat failed for model={self.call.model} ({type(e).__name__}): '
                        f'{sanitize_provider_message(str(e))}'
                    )

                    # Map to a friendlier exception if possible
                    raise self.map_exception(e)

                # Calculate exponential backoff delay
                delay = min(base_delay * (2**attempt), max_delay)

                debug(
                    f'Network/API error on attempt {attempt + 1}/{max_network_retries}: '
                    f'{sanitize_provider_message(str(e))}. Retrying in {delay:.1f} seconds...'
                )

                # Wait before retrying
                time.sleep(delay)

        # This should never be reached due to the raise in the loop
        raise Exception('Unexpected exit from retry loop')

    def _chat_string_responses(
        self,
        prompt: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
        emitted: Optional[Dict[str, bool]] = None,
    ) -> str:
        """Stream the answer and reasoning summary via the OpenAI Responses API,
        falling back to non-streaming invoke() only if nothing reached the UI yet.
        """
        prompt = validate_prompt(prompt, self.getTotalTokens(), self.getTokens)
        try:
            adapter = NativeOpenAIResponsesAdapter(self)
            text, _items = drive_adapter(adapter, prompt, on_chunk, on_reasoning_chunk)
            if not text and adapter.finish_reason in _OUTPUT_LIMIT_REASONS and _EXPECT_JSON_VAR.get():
                # The model spent its whole output budget (usually on reasoning) before
                # writing anything. The fallback below would send the same request with
                # the same budget and fail the same way, at the price of a second call.
                # For a JSON call, chat() turns this empty reply into EmptyResponseError.
                if on_finish is not None:
                    on_finish(adapter.finish_reason)
                return ''
            if not text:
                # No text (e.g. response.failed) → route to the fallback below, like the Anthropic path.
                raise RuntimeError('OpenAI Responses stream produced no text')
            if on_finish is not None:
                on_finish(adapter.finish_reason)
            return text
        except Exception as e:
            warning(
                f'Reasoning streaming disabled for model={self.call.model} ({type(e).__name__}): '
                f'{sanitize_provider_message(str(e))}.'
            )
            # Only retry non-streaming if nothing reached the UI; otherwise the full
            # fallback would arrive on top of the partial we already streamed.
            if emitted is None or not emitted['any']:
                adapter = LangChainAdapter(self.bound_llm(), stream_kwargs=_stop_kwargs(), provider=self.usage_provider)
                content_text, _items = adapter.collect(prompt)
                # Reasoning reaches its own lane; it must never land in the visible text.
                if adapter.reasoning and on_reasoning_chunk is not None:
                    on_reasoning_chunk(adapter.reasoning)
                if content_text and on_chunk is not None:
                    on_chunk(content_text)
                if on_finish is not None:
                    on_finish('stop')
                return content_text
            if on_finish is not None:
                on_finish('error')
            return ''

    def chat_string(
        self,
        prompt: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Run a string prompt with token checks and retry; when callbacks are given,
        stream visible/reasoning deltas as they arrive. Returns the full answer.
        """
        # A repeat for valid JSON comes here too: not for a run stopped meanwhile
        refuse_stopped()

        # The call's context window bounds the prompt and the truncation checks
        total_tokens = self.getTotalTokens()

        # Validate and sanitize the prompt before processing
        prompt = validate_prompt(prompt, total_tokens, self.getTokens)

        # Count tokens in the input prompt to check against limits
        # This is important for preventing API errors and ensuring quality responses
        prompt_tokens = self.getTokens(prompt)

        # Check if the prompt is too long, leaving insufficient space for response
        # We reserve 100 tokens for the response to ensure the model has room to answer
        # This is a conservative estimate - adjust based on your use case
        if prompt_tokens >= total_tokens - 100:
            debug(f'Warning: Prompt ({prompt_tokens} tokens) exceeds input allocation ({total_tokens} tokens)')

        # True once visible text reached the UI; fallback then skips the non-stream
        # retry to avoid duplication. Only on_chunk flips it (not reasoning).
        emitted = {'any': False}

        if on_chunk is None:
            on_chunk_w = None
        else:

            def on_chunk_w(t):
                emitted['any'] = True
                on_chunk(t)

        on_reasoning_chunk_w = on_reasoning_chunk

        # Responses API path for opt-in reasoning models (OpenAI o-series / gpt-5).
        if (
            self.SUPPORTS_REASONING_STREAMING
            and self.call.reasoning
            and self._raw_client is not None
            and hasattr(self._raw_client, 'responses')
        ):
            return self._chat_string_responses(
                prompt,
                on_chunk=on_chunk_w,
                on_finish=on_finish,
                on_reasoning_chunk=on_reasoning_chunk_w,
                emitted=emitted,
            )

        # Provider-native streaming (generic openai_compat reasoning, Anthropic extended thinking).
        if on_chunk is not None:
            # The handler is the call's: a reasoning model of an OpenAI-compatible
            # driver streams through the raw client, Anthropic through its own
            native_text = dispatch_native_chat_stream(self, prompt, on_chunk_w, on_finish, on_reasoning_chunk_w)
            if native_text is not None:
                result_tokens = self.getTokens(native_text)
                if prompt_tokens + result_tokens >= total_tokens - 5:
                    debug(f'Warning: Result ({result_tokens} tokens) was probably truncated')
                return native_text
            # Native handler returned None after emitting chunks: don't restart
            # the request through a different path, just close with an error.
            if emitted['any']:
                if on_finish is not None:
                    on_finish('error')
                return ''

        _llm = self._llm_for()

        # Call the chat implementation with network retry logic
        # This is where the real communication with the AI provider happens
        # Use chat_string when a per-token callback is provided; .stream() if available, else fall back.
        result = None
        if on_chunk_w is not None and _llm is not None and hasattr(_llm, 'stream'):
            try:
                # Stream the LangChain path through the normalized adapter; drive_adapter
                # fans text/thinking to the callbacks and returns the joined answer.
                adapter = LangChainAdapter(self.bound_llm(), stream_kwargs=_stop_kwargs(), provider=self.usage_provider)
                answer, _items = drive_adapter(adapter, prompt, on_chunk_w, on_reasoning_chunk_w)
                if answer:
                    result = answer
                    if on_finish is not None:
                        on_finish(adapter.finish_reason)
            except Exception as e:
                warning(
                    f'Streaming disabled for model={self.call.model} '
                    f'({type(e).__name__}): {sanitize_provider_message(str(e))}. Falling back to non-streaming response.'
                )
        if result is None:
            # If anything already reached the UI we can't restart the request
            # (would duplicate content); close with an error and return partials.
            if emitted['any']:
                if on_finish is not None:
                    on_finish('error')
                result = ''
            else:
                result = self._chat_with_retries(prompt)

        # Count tokens in the response to check for potential truncation
        # This helps identify cases where the model's response was cut off
        result_tokens = self.getTokens(result)

        # Check if the total token usage suggests the response was truncated
        # We use a small buffer (5 tokens) to account for tokenization differences
        # between our counting and the model's internal counting
        if prompt_tokens + result_tokens >= total_tokens - 5:
            debug(f'Warning: Result ({result_tokens} tokens) was probably truncated')

        # Return the model's response
        return result

    @property
    def supports_tools(self) -> bool:
        """True when this driver takes turn-mode Questions (native tool calling)."""
        return self.SUPPORTS_NATIVE_TOOLS

    def _turn_llm(self) -> Any:
        """
        Return the LangChain chat model a turn runs on, with nothing of the call bound.

        The call's handle by default (``_llm_for``). A driver whose turns run on
        another client returns it here (OpenAI's Responses API for a reasoning
        model), from its keyed cache: nothing per call sits on the chat.
        """
        return self._llm_for()

    def turn_kwargs(self) -> Dict[str, Any]:
        """
        Return the request values a turn binds onto ``_turn_llm()``.

        The call's values (``call_kwargs``) by default. A driver adds what a
        turn alone carries (Anthropic keeps extended thinking on through a
        tool loop).
        """
        return self.call_kwargs()

    def chat_turn(
        self,
        question: Question,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
    ) -> Answer:
        """Send one turn of a turn-mode Question natively and return the model's message.

        Streams when on_chunk is given, falling back to one invoke with retries if the stream
        fails before any text reached the caller. Reasoning goes to on_reasoning_chunk.
        """
        try:
            question.checkTurn()
        except ValueError as e:
            raise InvalidTurn(str(e)) from e
        names = ToolNames.build(question.tools, question.messages)
        llm = self._turn_llm()
        origin = model_origin(llm)
        cache = bool(self.SUPPORTS_PROMPT_CACHE_PREFIX and question.cachePrefix)
        history = to_langchain(question.getSystemPrompt(), question.getTurnMessages(), origin, cache)
        if question.tools:
            llm = llm.bind_tools(tool_specs(question.tools))
        # The call's model and limits, bound AFTER the tools: bind_tools is the
        # model's own method, so called on a binding it would drop what was bound
        llm = llm.bind(**self.turn_kwargs())

        message = None
        emitted = False
        if on_chunk is not None and hasattr(llm, 'stream'):

            def on_text(text: str) -> None:
                nonlocal emitted
                emitted = True
                on_chunk(text)

            adapter = LangChainAdapter(
                llm, history=list(history), stream_kwargs=_stop_kwargs(), provider=self.usage_provider
            )
            try:
                drive_adapter(adapter, None, on_text, on_reasoning_chunk)
                message = adapter.message
            except Exception as e:
                if emitted:
                    raise
                warning(
                    f'Streaming disabled for model={self.call.model} '
                    f'({type(e).__name__}): {sanitize_provider_message(str(e))}. Falling back to non-streaming response.'
                )
        if message is None:

            def invoke() -> LangChainAdapter:
                adapter = LangChainAdapter(
                    llm, history=list(history), stream_kwargs=_stop_kwargs(), provider=self.usage_provider
                )
                adapter.collect(None)
                return adapter

            adapter = self._with_retries(invoke)
            message = adapter.message
            if adapter.reasoning and on_reasoning_chunk is not None:
                on_reasoning_chunk(adapter.reasoning)

        turn, stop = from_langchain(message, names, origin)
        if on_finish is not None:
            on_finish(stop)
        return Answer(message=turn, stopReason=stop)

    def _prompt_cache_prefix(self, question: Question) -> Optional[str]:
        """Return the start of *question*'s prompt that stays the same between calls.

        That is the prompt rendered without its context, documents, goals and
        questions: role, instructions, examples and history come first in getPrompt,
        so this rendering is always a prefix of the full prompt. Only for drivers that
        support it and questions that ask for it (Question.cachePrefix).
        """
        if not (self.SUPPORTS_PROMPT_CACHE_PREFIX and getattr(question, 'cachePrefix', False)):
            return None
        stable = question.model_copy(update={'context': [], 'documents': [], 'goals': [], 'questions': []})
        # chat_string sanitizes the full prompt; sanitize this the same way so it stays a prefix.
        return sanitize_prompt(stable.getPrompt()) or None

    def chat(
        self,
        question: Question,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
    ) -> Answer:
        """Chat with Question/Answer objects (JSON validation + retry); forwards the
        streaming callbacks unless expectJson, which needs the validated final answer.
        """
        if is_turn(question):
            # Here as well as in LLMBase, so a caller holding the chat object gets the same refusal.
            if not self.supports_tools:
                raise ToolsUnsupported(self.call.model)
            return self.chat_turn(question, on_chunk, on_finish, on_reasoning_chunk)

        # No streaming for expectJson: repair retries would paint a bad first attempt.
        stream_cbs = (None, None, None) if question.expectJson else (on_chunk, on_finish, on_reasoning_chunk)

        # Use chat_string which already handles network retries and token management.
        # Only this first call may mark a cacheable prefix: a JSON repair prompt below
        # inserts an instruction near the top, so its start differs and a cache write
        # there would never be read back.
        json_token = _EXPECT_JSON_VAR.set(bool(question.expectJson))
        token = PROMPT_CACHE_PREFIX_VAR.set(self._prompt_cache_prefix(question))
        try:
            response = self.chat_string(
                question.getPrompt(),
                on_chunk=stream_cbs[0],
                on_finish=stream_cbs[1],
                on_reasoning_chunk=stream_cbs[2],
            )
        finally:
            PROMPT_CACHE_PREFIX_VAR.reset(token)
            _EXPECT_JSON_VAR.reset(json_token)

        # If JSON output is expected, validate the response and retry if needed.
        # Store the parsed result so setAnswer receives a dict/list directly —
        # avoiding a second parse through Answer.parseJson with the raw fenced string.
        parsed_response = None
        if question.expectJson:
            max_retries = 3

            for retry_count in range(max_retries):
                if not response.strip():
                    # Nothing to repair: the model wrote no text at all. A reasoning
                    # model does this when its output budget runs out mid-thought, and
                    # resending the same prompt cannot fit a budget that overflowed.
                    raise EmptyResponseError(
                        'model returned no text; it most likely used its whole output budget before '
                        f'replying. Raise modelOutputTokens (now {self.getOutputTokens()}), or disable '
                        'reasoning for this call'
                    )
                try:
                    # Parse (and strip any markdown fences) — reuse the result below
                    parsed_response = parseJson(response)

                    # Create the json answer and return it
                    answer = Answer(expectJson=True)
                    answer.setAnswer(parsed_response)
                    return answer

                # Listed before the generic arm below, which would otherwise swallow it —
                # ThinkTruncatedError IS a ValueError.
                except ThinkTruncatedError as e:
                    # Not a formatting mistake: the model never reached the JSON because it
                    # ran out of output budget mid-reasoning. The repair prompt tells it to
                    # "examine your JSON", which is the wrong instruction, and a resample
                    # rarely fits a budget that has already overflowed. So surface the cause
                    # now instead of buying two more model calls to arrive at a message that
                    # no longer names it.
                    debug(f'Error: {e}')
                    raise

                except (json.JSONDecodeError, ValueError) as e:
                    # JSON parsing failed
                    if retry_count < max_retries - 1:
                        debug(f'JSON validation failed on attempt {retry_count + 1}, retrying...')

                        # Retry the chat with the additional instruction
                        # This will again use chat_string with full network retry logic
                        json_token = _EXPECT_JSON_VAR.set(True)
                        try:
                            response = self.chat_string(question.getPrompt(has_previous_json_failed=True))
                        finally:
                            _EXPECT_JSON_VAR.reset(json_token)
                    else:
                        # Max retries reached, raise ValueError. Carry the last parse error:
                        # without it the caller sees only a truncated response and has to
                        # guess what was wrong with it.
                        error_msg = (
                            f'Failed to get valid JSON response after {max_retries} attempts. '
                            f'Cause: {e}. Last response: {response[:200]}...'
                        )
                        debug(f'Error: {error_msg}')
                        raise ValueError(error_msg) from e

        else:
            # Create the answer and assign the text
            answer = Answer(expectJson=False)
            answer.setAnswer(response)

            # And return it
            return answer
