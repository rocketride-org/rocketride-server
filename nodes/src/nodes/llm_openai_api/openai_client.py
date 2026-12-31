# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
OpenAI-compatible API binding for the ChatLLM.

Reaches any server with the OpenAI API (Featherless, Together, Groq, Ollama, a
server of your own, ...) on the node's connection, which the IGlobal fetches
when the pipeline starts: the llm_openai_api service declares an
``openai_compatible`` credential (the connection holds the server's URL and
its key) and the llm_nebius preset a ``nebius`` one (its key; the Nebius API
is ``NEBIUS_URL``).
"""

import contextlib
import contextvars
import re
import threading
from typing import Any, Dict, Iterator, Mapping, Optional, Tuple

import httpx
from pydantic import PrivateAttr
from rocketlib import warning
from ai.common.chat import KEYLESS_API_KEY, ChatBase, ChatCall, SettingMissing, UNBOUND_MODEL
from ai.common.provider_errors import first_use_error
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI as _LangChainChatOpenAI
from openai import (
    APIConnectionError,
    APIError,
    APIStatusError,
    AuthenticationError,
    DefaultAsyncHttpxClient,
    DefaultHttpxClient,
    RateLimitError,
)

#: The Nebius Token Factory API, which the llm_nebius preset reaches.
NEBIUS_URL = 'https://api.tokenfactory.nebius.com/v1'

#: Seconds to wait for a connection, matching the OpenAI SDK's default.
CONNECT_TIMEOUT = 5.0

#: Per-operation request timeout (read/write/pool, plus the SDK's connect timeout).
#: Passed explicitly to ChatOpenAI because LangChain defaults request_timeout to None
#: and forwards timeout=None, which the OpenAI SDK treats as no timeout at all.
REQUEST_TIMEOUT = httpx.Timeout(60.0, connect=CONNECT_TIMEOUT)

# The parameter name as a word of its own: `temperature`, 'temperature', temperature=0.0.
_TEMPERATURE_WORD = re.compile(r'\btemperature\b', re.IGNORECASE)

# Statuses an endpoint answers a request it refuses as written: 400 from the providers and
# LiteLLM, 422 from FastAPI-based servers such as vLLM's.
_REJECTED_REQUEST_STATUSES = (400, 422)

# One client is shared by every pipeline thread of a run; the lock makes them drop the
# value, and warn about it, once.
_DROP_LOCK = threading.Lock()

# The most models one client remembers a refused temperature for: it lives on the control's
# IGlobal, where a cache is bounded. A model it has forgotten is sent its temperature again,
# which costs one more refused request and the same retry.
_REMEMBERED_MODELS = 16

# The call's models whose temperature was refused, each with the refusal and the value sent. The
# shared layer may send a failed request again within the call, and a client serves several calls at
# once, so this belongs to the call (Chat.calling). None outside a call.
_REFUSED_IN_CALL: contextvars.ContextVar[Optional[Dict[str, Tuple[Exception, Any]]]] = contextvars.ContextVar(
    'llm_openai_api_refused_in_call', default=None
)

# A temperature and its value as a copied request holds them: 'temperature': 0.0 or "temperature":0.
# A copy can be as long as the prompt, so neither pattern looks at a run of characters twice.
_TEMPERATURE_ITEM = re.compile(r"""(?<![\\"'])[\\"']*\btemperature\b[\\"']*\s*[:=]\s*[-+.\deE]+""", re.IGNORECASE)
# What two refusals of one reason may differ by: spacing, commas, and words that hold a digit
_NOT_COMPARED = re.compile(r'[\s,]|\b(?=[^\W\d]*\d)\w+')


def rejects_temperature(error: Exception) -> bool:
    """
    Tell whether an endpoint refused a request because of its temperature.

    OpenAI names the parameter in the error's `param`, which then decides. A FastAPI-based
    server lists what it refused: the field is the last step of an item's `loc`, or for a
    check on the whole request is named in its `msg`, or in a `message` beside the list;
    the `input` it copies back is not looked at. Anthropic's OpenAI-compatible endpoint,
    LiteLLM and gateways that wrap a provider's error name the parameter only somewhere in
    the error text.

    This leans towards yes. A wrong yes costs one more request on a call that was failing
    anyway and changes nothing (see ChatOpenAI). A wrong no leaves the endpoint unusable.
    So an error text that names the temperature anywhere counts, including a server that
    copies the request into its message: no attempt is made to tell that copy from a
    statement about the parameter, which may sit beside it.
    """
    if not isinstance(error, APIStatusError):
        return False
    if getattr(error, 'status_code', None) not in _REJECTED_REQUEST_STATUSES:
        return False
    param = getattr(error, 'param', None)
    if param:
        return param == 'temperature'
    body = getattr(error, 'body', None)
    detail = body.get('detail') if isinstance(body, dict) else None
    if isinstance(detail, list):
        items = [item for item in detail if isinstance(item, dict)]
        if any(
            list(item.get('loc') or [])[-1:] == ['temperature']
            or _TEMPERATURE_WORD.search(str(item.get('msg') or '')) is not None
            for item in items
        ):
            return True
        # Only the `message` beside the list: the whole error text carries the `input` copies.
        return _TEMPERATURE_WORD.search(str(body.get('message') or '')) is not None
    return _TEMPERATURE_WORD.search(str(error)) is not None


def _without_temperature(values: Dict[str, Any]) -> Dict[str, Any]:
    """Return a request's bound values with the temperature left out."""
    return {key: value for key, value in values.items() if key != 'temperature'}


def _only_copied(refusal: Exception, second: Exception) -> bool:
    """
    Tell whether a refusal named the temperature only because it copies the request.

    ``second`` refused the same request without a temperature. When it says the same and only the
    copied value is gone, the endpoint refuses both for one reason, and it is not the temperature.
    Numbers and ids are not compared: some servers give each refusal its own.
    """
    texts = str(refusal), str(second)
    named, named_still = (len(_TEMPERATURE_WORD.findall(text)) for text in texts)
    said, said_still = (_NOT_COMPARED.sub('', _TEMPERATURE_ITEM.sub('', text)) for text in texts)
    return named > named_still and said == said_still


class ChatOpenAI(_LangChainChatOpenAI):
    """
    ChatOpenAI that stops sending a temperature the endpoint does not accept.

    Models that run only at their own default (Claude Opus 4.7 and 4.8, the Claude 5
    models, OpenAI's reasoning models) answer a request that carries any other
    temperature with HTTP 400, and so does a gateway in front of one. A request refused
    that way is sent once more without a temperature. If it then goes through, this
    client remembers the request's model and sends that model's requests without a
    temperature for the rest of the run. If it is refused again, nothing is remembered
    for the run and that second refusal is raised, not the first: it says what the endpoint
    still does not accept, and the shared layer (ai.common.llm_adapter) retries without `stop`
    or streaming usage only when it is handed the refusal that names them. Those retries are
    the same call's, so they leave the temperature out from the start, unless the refusal
    named it only in a copy of the request (``_only_copied``). Nothing here looks at the
    model name to decide: behind a gateway it is a deployment name. The name only keys
    what was learned, because one client serves every model a call names.

    The temperature is a call value, bound onto each request with the model
    (Chat.call_kwargs). The client itself is built without one, so leaving it out of a
    request's bound values leaves it out of the request.

    Only the sync methods are wrapped, because the engine drives a chat model through
    `invoke` and `stream` (ai.common.llm_adapter).

    The class keeps the name ChatOpenAI because ai.common.llm_tools.model_origin() tags a
    turn's reasoning state with the model class name and replays it only to that name.
    """

    # The models whose endpoint refused a temperature this run, oldest first
    _refused_temperature: Dict[str, None] = PrivateAttr(default_factory=dict)

    def _request_values(self, kwargs: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        """Return a request's model, and its bound values without a temperature that model's endpoint refused."""
        model = str(kwargs.get('model') or self.model_name)
        if model in self._refused_temperature or model in (_REFUSED_IN_CALL.get() or {}):
            kwargs = _without_temperature(kwargs)
        return model, kwargs

    def _refused_again(self, model: str, refusal: Exception, sent: Any, second: Exception) -> None:
        """Leave the temperature out of the call's later requests: it was refused, and so was the one without it."""
        in_call = _REFUSED_IN_CALL.get()
        if in_call is not None and not _only_copied(refusal, second):
            in_call[model] = (refusal, sent)

    def _went_through(self, model: str) -> None:
        """Remember for the run a temperature refused earlier in the call: a request has gone through without it."""
        earlier = (_REFUSED_IN_CALL.get() or {}).pop(model, None)
        if earlier is not None:
            self._keep_temperature_dropped(model, *earlier)

    def _keep_temperature_dropped(self, model: str, refusal: Exception, sent: Any) -> None:
        """
        Stop sending the model's temperature: a request refused with it has gone through without it.

        Several pipeline threads can get here for requests that were in flight together;
        only the first one remembers the model and warns.
        """
        with _DROP_LOCK:
            if model not in self._refused_temperature:
                # The endpoint's own message is left out: some copy the request into it, prompt included.
                status = getattr(refusal, 'status_code', None)
                warning(
                    f'{model}: the endpoint rejected temperature={sent} '
                    f'({type(refusal).__name__}, HTTP {status}). The request went through without a '
                    f'temperature, so it is left out for the rest of this run.'
                )
                self._refused_temperature[model] = None
                while len(self._refused_temperature) > _REMEMBERED_MODELS:
                    del self._refused_temperature[next(iter(self._refused_temperature))]

    def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> Any:
        """Send one request, and once more without a temperature if the endpoint rejects it."""
        model, kwargs = self._request_values(kwargs)
        sent = kwargs.get('temperature')
        try:
            result = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        except Exception as e:
            if sent is None or not rejects_temperature(e):
                raise
            refusal = e
        else:
            self._went_through(model)
            return result
        # The library's own method, so this second request is never sent a third time.
        # If it is refused, that refusal is the one raised (see the class docstring).
        try:
            result = super()._generate(messages, stop=stop, run_manager=run_manager, **_without_temperature(kwargs))
        except Exception as e:
            self._refused_again(model, refusal, sent, e)
            raise
        self._keep_temperature_dropped(model, refusal, sent)
        return result

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        """Stream one request, and once more without a temperature if the endpoint rejects it."""
        model, kwargs = self._request_values(kwargs)
        sent = kwargs.get('temperature')
        chunks = super()._stream(*args, **kwargs)
        try:
            # The request goes out when the first chunk is pulled, so a rejection is
            # raised here, before anything has been yielded to the caller.
            first = next(chunks)
        except StopIteration:
            self._went_through(model)
            return
        except Exception as e:
            if sent is None or not rejects_temperature(e):
                raise
            chunks = super()._stream(*args, **_without_temperature(kwargs))
            try:
                first = next(chunks)
            except StopIteration:
                first = None
            except Exception as second:
                self._refused_again(model, e, sent, second)
                raise
            # Reached only when the second request was accepted.
            self._keep_temperature_dropped(model, e, sent)
            if first is None:
                return
        else:
            self._went_through(model)
        yield first
        yield from chunks


class Chat(ChatBase):
    """
    Create an OpenAI-compatible API chat bot on the node's connection.

    One ``ChatOpenAI`` on the connection's server, built from its key; the
    model, its output window and the temperature are the call's
    (``call_kwargs``).
    """

    _llm: ChatOpenAI

    #: The node's logical type, which names it in a failed call's sentence; a chat built without
    #: ``__init__`` (a test's ``__new__``) is the OpenAI-Compatible API one
    _provider: str = ''

    SUPPORTS_NATIVE_TOOLS = True

    def __init__(
        self,
        provider: str,
        connConfig: Dict[str, Any],
        bag: Dict[str, Any],
        apikey: str,
        base_url: str,
        ca_pem: str = '',
    ):
        """
        Initialize the OpenAI-compatible chat bot.

        Args:
            provider: The node's logical type (llm_openai_api, or the llm_nebius preset).
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's connection, fetched by the IGlobal; empty for a
                server that takes no key.
            base_url: The server's API base: the connection's URL, or ``NEBIUS_URL``.
            ca_pem: The connection's CA certificate (PEM text), trusted beside the usual roots and the
                server's outbound CA; '' for none, as the Nebius preset always has.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import connection_httpx_kwargs

        # Init the base
        super().__init__(provider, connConfig, bag)
        self._provider = provider

        # Every client is built inside the try: a chat that fails to build closes the
        # clients it built, as the engine calls no endGlobal after a failed start
        self._http_client = None
        self._http_async_client = None
        try:
            # Both clients trust certifi's roots, which httpx verified with before, with the server's outbound CA
            # and the connection's own CA beside them, never in place of them
            # The chat's own HTTP client, closed by close(): without one LangChain hands every
            # chat on the same URL one shared client.
            self._http_client = DefaultHttpxClient(
                **connection_httpx_kwargs(ca_pem, base='certifi'), cookies=no_cookies()
            )
            # Its own async client as well, for the SDK's async calls, which reads nothing from the
            # environment either; close() closes both clients
            self._http_async_client = DefaultAsyncHttpxClient(
                **connection_httpx_kwargs(ca_pem, base='certifi'), cookies=no_cookies()
            )

            # Get the llm: one client for every call, each request binds its
            # model, max_tokens and temperature (call_kwargs); a server that takes
            # no key is sent a dummy one, as the SDK requires a key; a stream asks
            # for its usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                api_key=apikey or KEYLESS_API_KEY,
                base_url=base_url,
                stream_usage=True,
                timeout=REQUEST_TIMEOUT,
                http_client=self._http_client,
                http_async_client=self._http_async_client,
                openai_proxy=None,
            )
            # No organization, project or extra header from the engine's environment rides on the key
            openai_ignores_the_environment(self._llm)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """Close the chat's own HTTP clients, and nothing another chat shares."""
        # A start that failed may have built neither client. A sync close that fails is logged by its
        # type alone and the async client is still closed: close never raises, so the error that ended
        # a failed start is the one that goes up
        try:
            if self._http_client is not None:
                self._http_client.close()
        except Exception as e:
            warning(f'Closing an HTTP client failed: {type(e).__name__}')
        finally:
            close_async_client(self._http_async_client)

    def resolve_call(self, settings: Mapping[str, Any]) -> ChatCall:
        """
        Build one call's values, refusing a call that names no model.

        The generic endpoint lists no models and has no default, so a pipeline
        may leave the model unset and have each call name its own (the
        ``model`` parameter): one running node then serves every model on its
        one client, each request binding its own. A call that names none
        would reach the server under ``UNBOUND_MODEL``, so it is refused here,
        before anything is sent.

        Args:
            settings: The call's effective configuration.

        Returns:
            ChatCall: The call's model, limits and reasoning flag.

        Raises:
            SettingMissing: The call names no model.
            ValueError: Its values are refused by ``ChatBase.resolve_call``.
        """
        call = super().resolve_call(settings)
        if call.model is None:
            raise SettingMissing('model')
        return call

    @contextlib.contextmanager
    def calling(self, call: ChatCall) -> Iterator[ChatCall]:
        """Serve ``call`` as ``ChatBase`` does, with its own memory of what the endpoint refused."""
        token = _REFUSED_IN_CALL.set({})
        try:
            with super().calling(call) as serving:
                yield serving
        finally:
            _REFUSED_IN_CALL.reset(token)

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values, its temperature included.

        0 unless the call's settings set a value; the Nebius preset declares no
        Temperature, so it sends 0. A value the endpoint does not accept is dropped
        by ChatOpenAI above.
        """
        kwargs = super().call_kwargs()
        settings = self.call.settings
        kwargs['temperature'] = settings['temperature'] if 'temperature' in settings else 0
        return kwargs

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.
        """
        if isinstance(error, (RateLimitError, APIConnectionError)):
            return True
        if isinstance(error, (AuthenticationError, APIError)):
            return False
        return super().is_retryable_error(error)

    def map_exception(self, error: Exception) -> Exception:
        """
        Word a failed openai call as one of this node's own sentences (``ExplainedError``), never the provider's text.

        The sentence is ``ai.common.provider_errors.first_use_error``'s: a refused key, a model that does not exist,
        an unreachable / timed-out / TLS-refused endpoint, a rate limit, or any other answer named by its HTTP
        status; the provider's words are in the run log only.
        """
        if self._provider == 'rocketride.llm_nebius':
            node, service = 'Nebius', 'Nebius'
        else:
            node, service = 'OpenAI-Compatible API', 'the endpoint'
        return first_use_error(error, node, service) or super().map_exception(error)
