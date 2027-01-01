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
import threading
import contextlib
import contextvars
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Any, Callable, FrozenSet, Hashable, Iterator, List, Mapping, Optional, Tuple
from rocketlib import debug, warning
from ai.common.schema import Answer, Item, JsonItem, Question, StopReason, TextItem, Tool, is_tool_call_item
from ai.common.egress_chat import sanitize_provider_message
from ai.common.scopes import setting_words
from ai.common.util import EmptyResponseError, ExplainedError, parseJson
from ai.common.utils import no_cookies
from ai.common.validation import (
    validate_model_name,
    validate_max_tokens,
    sanitize_prompt,
    validate_prompt,
)
from ai.common.llm_native_stream import PROMPT_CACHE_PREFIX_VAR, STOP_SEQUENCES_VAR, dispatch_native_chat_stream
from ai.common.llm_adapter import LangChainAdapter, NativeOpenAIResponsesAdapter, drive_adapter, usage_provider_name
from ai.common.media import MEDIA_KINDS
from ai.common.llm_tools import (
    MEDIA_INPUT_MAX_BYTES,
    MEDIA_READER_VAR,
    MEDIA_REQUEST_MAX_BYTES,
    ConversationMessage,
    InvalidTurn,
    MediaInput,
    ToolNames,
    ToolsUnsupported,
    check_media_input,
    conversation,
    from_langchain,
    is_structured,
    is_turn,
    model_origin,
    needs_native_tools,
    raw_stop_reason,
    stop_reason,
    to_langchain,
    tool_specs,
    turn_message,
)


def _output_limit(reason: Optional[str]) -> bool:
    """Whether a finish reason means the output budget ran out, however the provider spells it."""
    return stop_reason(reason, False) == 'max_tokens'


#: How many replies an expectJson question is given to be JSON, on the text path and the
#: structured path alike (``ChatBase._json_reply``): the first, then a repair for each other.
JSON_ATTEMPTS = 3

# True while ChatBase.chat runs a JSON-expecting question. A per-call context
# variable rather than an attribute, because one chat instance serves concurrent
# calls: only JSON calls skip the Responses fallback when the output limit is hit,
# since chat() then fails fast with EmptyResponseError; plain-text calls keep it.
_EXPECT_JSON_VAR: contextvars.ContextVar[bool] = contextvars.ContextVar('rocketride_chat_expect_json', default=False)

# The provider's finish reason of the request ChatBase.chat's text path is waiting on, as the
# provider named it: a one-slot list set per call (one chat serves concurrent calls), written
# where the shared code reads a reason (the on_finish of each stream, the default _chat), and
# None outside such a call. A driver whose own _chat reads none leaves it empty: end_turn.
_FINISH_VAR: contextvars.ContextVar[Optional[List[Optional[str]]]] = contextvars.ContextVar(
    'rocketride_chat_finish', default=None
)


def note_finish(reason: Optional[str]) -> None:
    """
    Keep the provider's finish reason for the text call being served, if one is and a reason was read.

    The shared text path reads it where it can (the default ``_chat``, each stream's
    on_finish); a driver whose own ``_chat`` reads the reply calls this with the reason
    the provider wrote, and ``ChatBase.chat`` makes it the answer's ``stopReason``.

    Args:
        reason: The provider's finish reason, as the provider named it; None or '' keeps nothing.
    """
    slot = _FINISH_VAR.get()
    if slot is not None and reason:
        slot[0] = reason


# How the reply of the last chat_string ended, as its path reported it; None when that path
# cannot tell (a driver's own _chat). Per call, for the same reason as _EXPECT_JSON_VAR.
_FINISH_REASON_VAR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    'rocketride_chat_finish_reason', default=None
)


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
        media_input: The model branch's ``mediaInput`` constant: the media
            kinds (``image``, ``audio``, ``video``) the model takes as input.
            Empty for a model whose branch names none: it takes text only, and
            a question with media is refused before it is sent.
    """

    settings: Mapping[str, Any]
    model: str
    total_tokens: int
    output_tokens: int
    reasoning: bool
    fixed_temperature: bool = False
    media_input: FrozenSet[str] = frozenset()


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


def _media_kinds(value: Any) -> FrozenSet[str]:
    """
    Read a model branch's ``mediaInput`` constant: the media kinds its model takes.

    Args:
        value: The constant as the settings hold it: a list of kinds, or None for a
            branch that names none.

    Returns:
        The kinds; empty for None (the model takes text only).

    Raises:
        ValueError: A value that is not a list of known kinds (a mistake in the node's services.json).
    """
    if value is None:
        return frozenset()
    if not isinstance(value, (list, tuple)) or any(kind not in MEDIA_KINDS for kind in value):
        raise ValueError(f'mediaInput must list media kinds out of {", ".join(MEDIA_KINDS)}, got {value!r}')
    return frozenset(value)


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
    # through chat_turn, and a structured one with tools (tools, or a tool call or result
    # in its history) through chat_items. LLMBase refuses both to every other driver before
    # any request; nothing is emulated. A structured Question with no tools (media, or
    # reasoning, in its items or history) goes to chat_items on every driver. A flagged
    # driver must not override chat(), which routes them.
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

        # Step 3: reasoning is the model branch's constant (stamped by the model sync), and so are
        # a temperature the provider fixes and the media kinds the model takes (pinned by hand from
        # the provider's documentation; the sync keeps them)
        return ChatCall(
            settings=settings,
            model=model,
            total_tokens=total,
            output_tokens=output,
            reasoning=bool(settings.get('reasoning')),
            fixed_temperature=bool(settings.get('fixedTemperature')),
            media_input=_media_kinds(settings.get('mediaInput')),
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

    def media_input_limit(self, kind: str) -> int:
        """
        Return the most bytes one media item of `kind` may hold, as this driver's provider takes it inline.

        ``MEDIA_INPUT_MAX_BYTES`` by default; a driver whose provider documents a smaller
        limit for media sent inline returns that.

        Args:
            kind: ``image``, ``audio`` or ``video``.

        Returns:
            The limit in bytes of the file (before base64).
        """
        return MEDIA_INPUT_MAX_BYTES

    def media_request_limit(self) -> int:
        """
        Return the most bytes of media one request may carry in all, as this driver's provider takes it inline.

        ``MEDIA_REQUEST_MAX_BYTES`` by default, so a question naming one file again and
        again is refused from the files' sizes before any is read (``LLMBase``). A driver
        whose provider limits the whole request to less returns that total.

        Returns:
            The total in bytes of the files (before base64).
        """
        return MEDIA_REQUEST_MAX_BYTES

    def media_input(self) -> MediaInput:
        """
        Return what this call may send of a question's media: its model's kinds, the limits, and the request's reader.

        The reader is the one ``LLMBase`` publishes for the request (``MEDIA_READER_VAR``);
        a chat used outside it has none, and a question with media is then refused when
        its conversation is built. One is built for each request: it counts the bytes
        that request has read.
        """
        call = self.call
        return MediaInput(
            model=call.model,
            kinds=call.media_input,
            limit=self.media_input_limit,
            total=self.media_request_limit(),
            read=MEDIA_READER_VAR.get(),
        )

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
        adapter = LangChainAdapter(self.bound_llm(), stream_kwargs=_stop_kwargs(), provider=self.usage_provider)
        text, _items = adapter.collect(prompt)
        # Why the model stopped, for the Answer's stopReason (ChatBase.chat)
        note_finish(raw_stop_reason(adapter.message))
        _FINISH_REASON_VAR.set(adapter.finish_reason)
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
                self.retry_wait(delay)

        # This should never be reached due to the raise in the loop
        raise Exception('Unexpected exit from retry loop')

    def retry_wait(self, seconds: float) -> None:
        """
        Wait between two attempts of the shared retry loop (``_with_retries``).

        Sleeps the thread by default. It is the one place the loop waits, so a chat that
        must not block on the backoff (a test of a driver's retries) replaces it on itself.

        Args:
            seconds: The backoff before the next attempt.
        """
        time.sleep(seconds)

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
            if not text and _output_limit(adapter.finish_reason) and _EXPECT_JSON_VAR.get():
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
            # Only retry non-streaming if nothing reached the UI; otherwise the full
            # fallback would arrive on top of the partial we already streamed: the failure is the call's
            if emitted is not None and emitted['any']:
                raise self._failed_after_text(e, on_finish)
            warning(
                f'Reasoning streaming disabled for model={self.call.model} ({type(e).__name__}): '
                f'{sanitize_provider_message(str(e))}.'
            )
            adapter = LangChainAdapter(self.bound_llm(), stream_kwargs=_stop_kwargs(), provider=self.usage_provider)
            content_text, _items = adapter.collect(prompt)
            # Reasoning reaches its own lane; it must never land in the visible text.
            if adapter.reasoning and on_reasoning_chunk is not None:
                on_reasoning_chunk(adapter.reasoning)
            if content_text and on_chunk is not None:
                on_chunk(content_text)
            if on_finish is not None:
                on_finish(adapter.finish_reason or 'stop')
            return content_text

    def _failed_after_text(self, error: Exception, on_finish: Optional[Callable[[Optional[str]], None]]) -> Exception:
        """
        The error of a streamed request that failed after some of its text reached the caller.

        A second request would send that text again, so there is none: the stream is
        closed with ``on_finish('error')`` and the failure is the call's, mapped as a
        non-streamed failure is (``map_exception``), for the node to answer with
        ``Answer.error``. The provider's text is logged sanitized.

        Args:
            error: What the stream raised.
            on_finish: The caller's finish callback, or None.

        Returns:
            The exception to raise.
        """
        warning(
            f'Stream failed after text was sent for model={self.call.model} ({type(error).__name__}): '
            f'{sanitize_provider_message(str(error))}'
        )
        if on_finish is not None:
            on_finish('error')
        return self.map_exception(error)

    def output_limit_error(self) -> Exception:
        """Return the error for a reply the output limit ended before any answer; a driver may name its own fix."""
        return EmptyResponseError(
            'the model reached its output limit before writing any answer, most likely while reasoning. '
            f'Raise modelOutputTokens (now {self.getOutputTokens()}), or disable reasoning for this call'
        )

    def chat_string(
        self,
        prompt: str,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
    ) -> str:
        """Run a string prompt with token checks and retry; when callbacks are given,
        stream visible/reasoning deltas as they arrive. Returns the full answer.

        Raises:
            Exception: ``output_limit_error()`` when the reply ended on the output limit
                with no answer text, whichever path served it.
        """
        # Every path reports how its reply ended: a stream through on_finish, _chat through the variable
        _FINISH_REASON_VAR.set(None)

        def on_finish_w(reason: Optional[str]) -> None:
            _FINISH_REASON_VAR.set(reason)
            if on_finish is not None:
                on_finish(reason)

        text = self._chat_string(prompt, on_chunk, on_finish_w, on_reasoning_chunk)
        if _output_limit(_FINISH_REASON_VAR.get()) and not text.strip():
            raise self.output_limit_error()
        return text

    def _chat_string(
        self,
        prompt: str,
        on_chunk: Optional[Callable[[str], None]],
        on_finish: Callable[[Optional[str]], None],
        on_reasoning_chunk: Optional[Callable[[str], None]],
    ) -> str:
        """Serve chat_string on the first path that applies, and report how the reply ended to ``on_finish``."""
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
            # driver streams through the raw client, Anthropic through its own. A handler
            # raises a failure that came after some of its text reached the caller
            try:
                native_text = dispatch_native_chat_stream(self, prompt, on_chunk_w, on_finish, on_reasoning_chunk_w)
            except Exception as e:
                if not emitted['any']:
                    raise
                raise self._failed_after_text(e, on_finish)
            if native_text is not None:
                result_tokens = self.getTokens(native_text)
                if prompt_tokens + result_tokens >= total_tokens - 5:
                    debug(f'Warning: Result ({result_tokens} tokens) was probably truncated')
                return native_text
            # A handler returns None only before any text (the built-in ones raise after it);
            # one registered that returns None after emitting chunks is not restarted through
            # a different path either: it closes with an error.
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
                # A reply the output limit ended before any text is not retried below: the same
                # request runs out the same way
                if answer or _output_limit(adapter.finish_reason):
                    result = answer
                    if on_finish is not None:
                        on_finish(adapter.finish_reason)
            except Exception as e:
                # Text already reached the UI: a second request would duplicate it, so the failure is the call's
                if emitted['any']:
                    raise self._failed_after_text(e, on_finish)
                warning(
                    f'Streaming disabled for model={self.call.model} '
                    f'({type(e).__name__}): {sanitize_provider_message(str(e))}. Falling back to non-streaming response.'
                )
        if result is None:
            # A stream that ended without an answer after text reached the UI is not sent
            # again (it would duplicate content): it closes with an error and an empty answer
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
        """True when this driver takes turn-mode and structured Questions (native tool calling)."""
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
        message = self._converse(llm, history, question.tools, on_chunk, on_reasoning_chunk)

        items, stop = from_langchain(message, names, origin)
        if on_finish is not None:
            on_finish(stop)
        return Answer(message=turn_message(items), stopReason=stop)

    def chat_items(
        self,
        question: Question,
        on_chunk: Optional[Callable[[str], None]] = None,
        on_finish: Optional[Callable[[Optional[str]], None]] = None,
        on_reasoning_chunk: Optional[Callable[[str], None]] = None,
    ) -> Answer:
        """
        Send a structured Question (``is_structured``: tools, or non-text items) and return the reply as items.

        The conversation is the question's ``history`` with the question itself as the last
        user message (``conversation``), each media item's file read once through the
        request's reader (``media_input``), and is sent by ``reply_items``. The reply's
        text, tool calls and reasoning come back as items in the provider's order, with its
        stop reason. A question with ``expectJson`` whose reply makes no call has its text
        read as one JSON item; a reply whose text is not JSON is repaired as on the text
        path (``_json_reply``): the same conversation, its media already read, is sent
        again with the repair instruction in the system prompt, up to ``JSON_ATTEMPTS``
        replies in all. A reply that calls a tool is never repaired. Streams as
        ``chat_turn`` does, but not with ``expectJson``, as the text path: a repair
        would paint a bad first reply.

        Args:
            question: The question.
            on_chunk: Receives each visible text delta.
            on_finish: Receives the stop reason once the reply is complete.
            on_reasoning_chunk: Receives each reasoning delta.

        Returns:
            Answer: The reply's items and stop reason.

        Raises:
            InvalidRequest: The conversation breaks a rule the caller must fix (``conversation``),
                a media item cannot be sent (its kind, its file, its size), or two tool
                names become one provider name.
            EmptyResponseError: An ``expectJson`` reply with no text.
            ExplainedError: The last ``expectJson`` reply's text is still not a JSON object or list.
        """
        messages = conversation(question, self.media_input())
        expect_json = bool(question.expectJson)
        stream, reasoning = (None, None) if expect_json else (on_chunk, on_reasoning_chunk)

        def send(repair: bool) -> Tuple[List[Item], StopReason]:
            system = question.getSystemPrompt(has_previous_json_failed=repair)
            return self.reply_items(question, system, messages, stream, reasoning)

        def read(reply: Tuple[List[Item], StopReason]) -> Answer:
            items, stop = reply
            if expect_json and not any(is_tool_call_item(item) for item in items):
                items = self._json_items(items)
            answer = Answer(expectJson=expect_json)
            # The provider's reason first: content settles only an unset one
            answer.stopReason = stop
            answer.setItems(items)
            return answer

        answer = self._json_reply(send, read) if expect_json else read(send(False))
        if on_finish is not None:
            on_finish(answer.stopReason)
        return answer

    def reply_items(
        self,
        question: Question,
        system: str,
        messages: List[ConversationMessage],
        on_chunk: Optional[Callable[[str], None]],
        on_reasoning_chunk: Optional[Callable[[str], None]],
    ) -> Tuple[List[Item], StopReason]:
        """
        Send a structured conversation to the model and return its reply as items, with the stop reason.

        LangChain by default: the conversation becomes the provider's messages
        (``to_langchain``, media as langchain-core's standard data blocks) on the turn's
        model (``_turn_llm``), sent with the question's tools (``_converse``), and the
        model's tool names are mapped back to the caller's (``ToolNames``). A driver
        that talks to its provider's SDK directly overrides this with its own encoding.

        Args:
            question: The question: its tools and ``cachePrefix``.
            system: The system prompt to send (``Question.getSystemPrompt``, with the JSON
                repair instruction when a reply is being repaired).
            messages: Its conversation (``conversation``), media already read.
            on_chunk: Receives each visible text delta.
            on_reasoning_chunk: Receives each reasoning delta.

        Returns:
            The reply's items in the provider's order, and its stop reason.

        Raises:
            InvalidTurn: Two tool names become one provider name.
        """
        names = ToolNames.build(question.tools, messages)
        llm = self._turn_llm()
        origin = model_origin(llm)
        cache = bool(self.SUPPORTS_PROMPT_CACHE_PREFIX and question.cachePrefix)
        history = to_langchain(system, messages, origin, cache)
        message = self._converse(llm, history, question.tools, on_chunk, on_reasoning_chunk)
        return from_langchain(message, names, origin)

    def _json_reply(self, send: Callable[[bool], Any], read: Callable[[Any], Answer]) -> Answer:
        """
        Send an expectJson question until its reply reads as JSON: the one repair loop of the text and structured paths.

        The first reply is sent as asked (``send(False)``). A reply ``read`` refuses as not
        JSON (a ``ValueError``) is sent again with the repair instruction in the system
        prompt (``send(True)``), up to ``JSON_ATTEMPTS`` replies in all. A failure our own
        code explains (``ExplainedError``: no text at all, a reply cut off mid-reasoning) is
        no formatting mistake: a repair cannot fit a budget that already overflowed, so it
        is raised at once. A last reply that is still not JSON is a failure our own code
        explains too: the sentence says so and quotes nothing of the reply, and the parse
        failure is its cause and is logged.

        Args:
            send: Sends the question and returns the model's reply; True sends the repair.
            read: Reads one reply as the Answer, raising ``ValueError`` for one that is not JSON.

        Returns:
            The Answer of the first reply that reads as JSON.

        Raises:
            ExplainedError: As ``read`` raised it; or the last reply is still not JSON (a
                ``provider_error``), raised from its parse failure.
        """
        reply = send(False)
        attempt = 1
        while True:
            try:
                return read(reply)
            except ExplainedError as e:
                debug(f'Error: {e}')
                raise
            except ValueError as e:
                if attempt == JSON_ATTEMPTS:
                    debug(f'Error: Failed to get valid JSON response after {JSON_ATTEMPTS} attempts. Cause: {e}.')
                    raise ExplainedError(
                        f"the model's reply could not be read as JSON after {JSON_ATTEMPTS} attempts"
                    ) from e
                debug(f'JSON validation failed on attempt {attempt}, retrying...')
            attempt += 1
            reply = send(True)

    def _no_text(self) -> EmptyResponseError:
        """Return the failure of an ``expectJson`` reply with no text at all, naming the setting to raise."""
        return EmptyResponseError(
            'model returned no text; it most likely used its whole output budget before '
            f'replying. Raise modelOutputTokens (now {self.getOutputTokens()}), or disable '
            'reasoning for this call'
        )

    def _json_items(self, items: List[Item]) -> List[Item]:
        """
        Read the text of a structured reply to an ``expectJson`` question as one JSON item, in the first text's place.

        Raises:
            EmptyResponseError: The reply has no text.
            ThinkTruncatedError: The text is a ``<think>`` block cut off before any JSON.
            ValueError: The text is not a JSON object or list.
        """
        texts = [item for item in items if isinstance(item, TextItem)]
        text = ''.join(item.value for item in texts)
        if not text.strip():
            raise self._no_text()
        value = parseJson(text)
        if not isinstance(value, (dict, list)):
            raise ValueError('Expected a JSON-compatible answer (dict or list).')
        first = items.index(texts[0])
        rest = [item for item in items if not isinstance(item, TextItem)]
        return [*rest[:first], JsonItem(value=value), *rest[first:]]

    def _converse(
        self,
        llm: Any,
        history: List[Any],
        tools: List[Tool],
        on_chunk: Optional[Callable[[str], None]],
        on_reasoning_chunk: Optional[Callable[[str], None]],
    ) -> Any:
        """
        Send a conversation of LangChain messages with its tools and return the model's whole message.

        Streams when on_chunk is given, falling back to one invoke with retries if the stream
        fails before any text reached the caller; a failure after it is raised through
        ``map_exception`` (``_failed_after_text``). Reasoning goes to on_reasoning_chunk.

        Args:
            llm: The LangChain chat model (``_turn_llm``), nothing of the call bound.
            history: The conversation (``to_langchain``).
            tools: The tools the model may call.
            on_chunk: Receives each visible text delta.
            on_reasoning_chunk: Receives each reasoning delta.

        Returns:
            The model's AIMessage (aggregated from the stream's chunks when streamed).
        """
        if tools:
            llm = llm.bind_tools(tool_specs(tools))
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
                # Text already reached the caller: mapped as the retried call's failure would be, and not sent again
                if emitted:
                    raise self._failed_after_text(e, None)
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
        return message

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
        """Chat with Question/Answer objects; every Answer is items with a stop reason.

        A turn-mode Question (``messages``) goes to ``chat_turn``; a structured one
        (``is_structured``: tools, or media, tool or reasoning items) to ``chat_items``;
        every other question is sent as its prompt text, its reply one text item, or with
        expectJson one JSON item (validated, with repair retries). The text path forwards
        the streaming callbacks unless expectJson, which needs the validated final answer.
        Media the call's model does not take is refused before anything is read or sent.
        """
        if is_turn(question):
            # Here as well as in LLMBase, so a caller holding the chat object gets the same refusal.
            if not self.supports_tools:
                raise ToolsUnsupported(self.call.model)
            return self.chat_turn(question, on_chunk, on_finish, on_reasoning_chunk)

        if is_structured(question):
            # Here as well as in LLMBase, so a caller holding the chat object gets the same refusals.
            call = self.call
            check_media_input(question, call.media_input, call.model)
            if needs_native_tools(question) and not self.supports_tools:
                raise ToolsUnsupported(call.model)
            return self.chat_items(question, on_chunk, on_finish, on_reasoning_chunk)

        # The provider's finish reason of the text call, read where the shared code can read one
        slot: List[Optional[str]] = [None]
        finish_token = _FINISH_VAR.set(slot)
        try:
            answer = self._chat_text(question, on_chunk, on_finish, on_reasoning_chunk)
        finally:
            _FINISH_VAR.reset(finish_token)
        answer.stopReason = stop_reason(slot[0], False)
        return answer

    def _chat_text(
        self,
        question: Question,
        on_chunk: Optional[Callable[[str], None]],
        on_finish: Optional[Callable[[Optional[str]], None]],
        on_reasoning_chunk: Optional[Callable[[str], None]],
    ) -> Answer:
        """
        Send a question as its prompt text and return one text item, or with expectJson one JSON item.

        Each request's finish reason is kept for ``chat`` (``note_finish``), the last one
        winning; the caller's on_finish still hears it on the streaming path.
        """

        def finish(reason: Optional[str]) -> None:
            note_finish(reason)
            if on_finish is not None:
                on_finish(reason)

        # No streaming for expectJson: repair retries would paint a bad first attempt.
        # Its finish reason is kept for the answer; the caller's on_finish is not called.
        stream_cbs = (None, note_finish, None) if question.expectJson else (on_chunk, finish, on_reasoning_chunk)

        def send(repair: bool) -> str:
            # chat_string handles network retries and token management. Only the first request
            # may mark a cacheable prefix: the repair prompt inserts an instruction near the top,
            # so its start differs and a cache write there would never be read back.
            if repair:
                # The reason this answer carries is the repair request's
                slot = _FINISH_VAR.get()
                if slot is not None:
                    slot[0] = None
                json_token = _EXPECT_JSON_VAR.set(True)
                try:
                    return self.chat_string(question.getPrompt(has_previous_json_failed=True), on_finish=note_finish)
                finally:
                    _EXPECT_JSON_VAR.reset(json_token)
            json_token = _EXPECT_JSON_VAR.set(bool(question.expectJson))
            token = PROMPT_CACHE_PREFIX_VAR.set(self._prompt_cache_prefix(question))
            try:
                return self.chat_string(
                    question.getPrompt(),
                    on_chunk=stream_cbs[0],
                    on_finish=stream_cbs[1],
                    on_reasoning_chunk=stream_cbs[2],
                )
            finally:
                PROMPT_CACHE_PREFIX_VAR.reset(token)
                _EXPECT_JSON_VAR.reset(json_token)

        if not question.expectJson:
            answer = Answer(expectJson=False)
            answer.setAnswer(send(False))
            return answer
        return self._json_reply(send, self._json_answer)

    def _json_answer(self, response: str) -> Answer:
        """
        Read the text of a reply to an ``expectJson`` question as an Answer of one JSON item.

        The value is parsed once (markdown fences stripped) and handed to ``setAnswer`` as
        a dict or list, so it is not parsed again from the fenced text.

        Raises:
            EmptyResponseError: The reply has no text: a reasoning model whose output budget
                ran out mid-thought, which resending the same prompt cannot fit.
            ThinkTruncatedError: The text is a ``<think>`` block cut off before any JSON.
            ValueError: The text is not a JSON object or list, or is empty from a reply that
                ended on its own (resampled like a bad parse).
        """
        # A path that reports the finish reason raised on the limit already,
        # so an empty reply it ended on its own is resampled like a bad parse.
        if not response.strip() and _FINISH_REASON_VAR.get() not in ('stop', 'end_turn'):
            raise self._no_text()
        answer = Answer(expectJson=True)
        answer.setAnswer(parseJson(response))
        return answer
