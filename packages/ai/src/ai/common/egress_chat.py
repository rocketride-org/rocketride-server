# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
A chat whose provider SDK reaches its API through the egress proxy (E3a).

Mixed into a ``ChatBase`` subclass, before ``ChatBase``. The chat holds no
key: it is built on the node's connection (``self.server.credential()`` in
the IGlobal, passed to the chat), every SDK client it builds sends through the
two httpx clients :func:`~ai.egress.sdk.sdk_http_clients` makes, and the
proxy writes the connection's own key into each request.

Three things every such chat needs, so no node copies them:

- :meth:`EgressChat._egress_begin`: the connection and its two clients
  (``httpx2`` ones when the SDK is built on ``httpx2``).
- :meth:`EgressChat._chat_openai_kwargs`: what aims a LangChain ``ChatOpenAI``
  at an OpenAI-compatible connection (``stream_usage`` on, or a stream
  reports no token usage).
- :meth:`EgressChat.raw_openai_client`: the raw ``openai`` client a reasoning
  model streams through (``ChatBase.native_stream_key``). The base builds one
  from the LangChain object's base URL and key, WITHOUT the proxy's hooks, so
  the proxy would refuse it; this one sends through the chat's clients.

And :meth:`EgressChat.first_use_error`, the one sentence an OpenAI-SDK call's
failure is shown as (the save-time probe that used to say it is gone, R418),
with :func:`sanitize_provider_message` for the provider's own words every
answer but a 401 shows, and :meth:`EgressChat.close`, which the IGlobal's
``endGlobal`` calls.
"""

from __future__ import annotations

import re
import ssl
from typing import Any, Dict, Optional, Tuple

from rocketlib import debug

from ai.egress.client import PLACEHOLDER_KEY, Credential, _folded, proxy_refusal
from ai.egress.sdk import UNSET, chat_openai_kwargs, sdk_http2_clients, sdk_http_clients

#: Where a converted node's key, region and host are fixed: its connection, never a field of its own.
CONNECTION_FIX = 'check the connection chosen for this node in Agent Connections'

#: What an answer's sentence ends with when the provider gave no words of its own.
_SEE_THE_LOG = 'the run log holds its message'

#: The statuses whose sentence never carries the provider's words: a 401 only says the key is wrong, and its body
#: (OpenAI's names a masked key) is the likeliest to echo it.
_NO_PROVIDER_TEXT = frozenset({401})

#: The most of a provider's raw text the sanitizer is given, so a huge error page costs little to scan.
_RAW_SCAN_LIMIT = 4000

#: The most of the provider's message a sentence carries, the ellipsis included.
PROVIDER_MESSAGE_LIMIT = 300

#: The prefix the openai SDK puts on a status error's message ("Error code: 400 - {...}").
_SDK_PREFIX = re.compile(r'^Error code: \d{3}(?: - )?')

#: A URL with a scheme, or a bare host (a dotted name or an IPv4 address, a port allowed) followed by a path.
_URL = re.compile(
    r'(?:\b(?:https?|wss?)://[^\s\'"<>]*'
    r'|(?<![\w.\-@])(?:(?:[A-Za-z0-9\-]+\.)+[A-Za-z][A-Za-z0-9\-]*|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?/[^\s\'"<>]*)',
    re.IGNORECASE,
)

#: A bare host with no path: an IPv4 address, or a dotted name ending in a common top-level domain. A dotted word
#: that ends otherwise (a parameter path such as messages.0.content, a file name, a model id) is left alone, since
#: a 400's message often names one and the caller needs it.
_HOST = re.compile(
    r'(?<![\w.\-@/])(?:(?:[A-Za-z0-9\-]+\.)+'
    r'(?:com|net|org|io|ai|cn|cloud|dev|co|us|uk|de|jp|kr|eu|info|biz|tech|xyz|gg|site|online|local|internal'
    r'|example)'
    r'|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?![\w\-]|\.[A-Za-z0-9])',
    re.IGNORECASE,
)

#: A credential after its Authorization scheme word: a bearer token anywhere (one that is not a plain word, so
#: "bearer token expired" reads on), or a Basic pair (base64 of user:password) after an Authorization label;
#: "Basic" alone is an ordinary word ("the Basic plan").
_BEARER = re.compile(
    r'(\bBearer(?=\s+(?![A-Za-z]+(?:[\s,;\'"]|\.(?:\s|$)|$)))|\bauthorization\s*[:=]?\s*Basic)\s+[^\s\'"<>,;]+',
    re.IGNORECASE,
)

#: A value labelled as a key, token or authorization ("key: x", "api_key=x", "token x"): the label, its separator
#: and the value up to the next whitespace. A value already a placeholder, or the Bearer / Basic scheme word (the
#: bearer rule took its token), is not one.
_LABELLED = re.compile(
    r'(?<![A-Za-z])(key|token|authorization)(?![A-Za-z])(\s*[:=]\s*|\s+)(?!<|(?:Bearer|Basic)\b)(\S+)',
    re.IGNORECASE,
)

#: The quotes and brackets before, and the punctuation after, a labelled value that are not part of it.
_VALUE_HEAD = '\'"([{`'
_VALUE_TAIL = '.,;:!?)]}\'"`'

#: A key by its vendor prefix (OpenAI and others sk-, xAI xai-, Google AIza, pk-, Luxor lx_, Tenki tk_), whole or
#: masked: sk-abc***xyz, sk-...abcd, sk-proj-****abcd, xai-...WXYZ, AIza****1234, sk-…abcd. A dot is part of it
#: only before another key or mask character, so a sentence's full stop after a key stays.
_PREFIXED_KEY = re.compile(
    r'(?<![A-Za-z0-9_\-])(?:sk-|xai-|AIza|pk-|lx_|tk_)(?:[A-Za-z0-9_\-*…]|\.(?=[A-Za-z0-9_\-*.…]))+'
)

#: A masked key with no telling prefix: a run of two or more asterisks with the key characters around it
#: (ab12****wxyz, ****abcd).
_MASKED = re.compile(r'[A-Za-z0-9_\-]*\*{2,}[A-Za-z0-9_\-]*')

#: Any run of 24 or more key characters: a key, token or id no prefix gives away.
_LONG_RUN = re.compile(r'[A-Za-z0-9_\-]{24,}')

#: Characters a URL match gives back: sentence punctuation after a URL is not part of it.
_URL_TAIL = '.,;:!?)]}'


class EgressChat:
    """
    Mixin for a ``ChatBase`` whose SDK reaches its provider through the egress proxy.

    The subclass calls :meth:`_egress_begin` in its ``__init__`` (after
    ``ChatBase.__init__``) and builds its SDK clients from what it sets.
    """

    #: The node's connection at the proxy; its ``url`` is the provider's API base.
    _credential: Credential
    #: The clients every SDK client of the chat sends through.
    _http_client: Any
    _http_async_client: Any

    def _egress_begin(self, credential: Credential, *, http2: bool = False, timeout: Any = UNSET) -> None:
        """
        Hold the node's connection and build the two clients the SDK sends through.

        Args:
            credential: The node's connection at the proxy.
            http2: Build ``httpx2`` clients, for an SDK built on ``httpx2``.
            timeout: The clients' default timeout, for an SDK that does not
                send its own with each request (see ``sdk_http_clients``).
        """
        self._credential = credential
        self._egress_timeout = timeout
        self._http_client, self._http_async_client = self._egress_clients(credential, http2)

    def _egress_clients(self, credential: Credential, http2: bool) -> Tuple[Any, Any]:
        """
        Build the ``(sync, async)`` clients the SDK sends through.

        The seam a test replaces (on its own loaded module's ``Chat`` class) to
        answer from a mocked transport.

        Args:
            credential: The node's connection at the proxy.
            http2: Build ``httpx2`` clients.

        Returns:
            The two clients.
        """
        build = sdk_http2_clients if http2 else sdk_http_clients
        return build(credential, timeout=getattr(self, '_egress_timeout', UNSET))

    def _chat_openai_kwargs(self) -> Dict[str, Any]:
        """
        Return the arguments that aim a LangChain ``ChatOpenAI`` at the connection.

        Returns:
            ``base_url``, the placeholder ``api_key``, both clients and ``stream_usage``.
        """
        return chat_openai_kwargs(self._credential, self._http_client, self._http_async_client)

    def raw_openai_client(self) -> Any:
        """
        Return the raw ``openai`` client of the connection, sending through the proxy's hooks.

        Built once and kept in the chat's keyed cache. None, exactly as the
        base answers, for a LangChain object without an OpenAI base URL (an
        Anthropic or Gemini chat: not OpenAI-compatible), and when the
        ``openai`` SDK is missing, so the call falls back to the generic stream.

        Returns:
            The client, or None.
        """
        if not getattr(self._llm_for(), 'openai_api_base', None):  # type: ignore[attr-defined]
            return None
        url = self._credential.url

        def build() -> Any:
            try:
                from openai import OpenAI

                return OpenAI(base_url=url, api_key=PLACEHOLDER_KEY, http_client=self._http_client)
            except Exception as e:  # openai SDK missing / bad client → fall back to generic stream
                debug(f'    Native reasoning stream unavailable: {type(e).__name__}: {e}')
                return False

        client = self._keyed_handle(('raw_openai', url), build)  # type: ignore[attr-defined]
        return client or None

    def first_use_error(
        self, error: Exception, node: str, service: str, model_fix: str = "check the node's Model"
    ) -> Optional[Exception]:
        """
        Name what went wrong on an OpenAI-SDK call in one sentence, and where to fix it.

        The save-time probe that used to report a refused key or an
        unreachable API is gone (R418), so the first call says it instead, by
        a fixed classification: the egress proxy's own refusal (shown as the
        proxy words it: the connection's type and what was refused, never a
        value), a refused key, a model that does not exist, or a service that
        could not be reached (timed out, TLS refused, unreachable); then a
        rate limit, and any other answer with an HTTP status (a 400, a 422, a
        5xx), which names its status.

        Every answer but a 401 carries the provider's own message, through
        :func:`sanitize_provider_message`, so a caller learns why (a context
        too long, an unknown parameter, an exhausted balance, a model not on
        the plan, a region not permitted): a 403's or a missing model's
        sentence adds it in parentheses, a rate limit's replaces "try again
        later" with it, and any other answer's follows its status, or points
        to the run log when the provider gave none. A 401's sentence never
        does: it only says the key is wrong, and its body is the likeliest to
        echo the key. No sentence names a host, URL or key, masked or whole;
        the provider's whole error stays in the log through the error's
        ``__cause__``.

        Retries are not affected: ``ChatBase._with_retries`` asks
        ``is_retryable_error`` of the raw error and calls ``map_exception``
        only once it gives up (a non-retryable error, or its retries spent),
        so a rate limit is still retried before this sentence is shown.

        A node's ``map_exception`` returns this, or the base's mapping when it
        is None (an error that is not an answer from the API: no status, or
        not the SDK's).

        Args:
            error: The exception the call raised.
            node: The node's title, which starts the sentence.
            service: The service the node reaches, as the sentence names it.
            model_fix: Where to fix a model the service does not have.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; None for an
            error with no fixed classification.
        """
        # Imported here, so this module stays importable without the openai SDK
        from openai import (
            APIConnectionError,
            APIStatusError,
            APITimeoutError,
            AuthenticationError,
            NotFoundError,
            PermissionDeniedError,
            RateLimitError,
        )

        # The proxy's own refusal (no connection grant, a rule) is not the provider's: its sentence is safe to show
        refused = proxy_refusal(getattr(error, 'response', None)) if isinstance(error, APIStatusError) else None
        # The provider's own words, sanitized (no URL, no key, masked keys included, one bounded line), for every
        # answer but a 401: they say why (a context too long, an unknown parameter, an exhausted balance, a model
        # not on the plan, a region not permitted), which the caller needs to fix it, and the nodes before E3a
        # showed them. A 401 says only that the key is wrong, and its body is the likeliest to echo it.
        answered = isinstance(error, APIStatusError)
        said = _provider_message(error) if answered and error.status_code not in _NO_PROVIDER_TEXT else None
        if refused:
            message = f'{node}: {refused}'
        # A 403 keeps the refused-key lead (the connection is where the key, its plan and its region are chosen),
        # with the provider's words saying which of them it was
        elif isinstance(error, (AuthenticationError, PermissionDeniedError)):
            message = f'{node}: {service} refused the key: {CONNECTION_FIX}' + (f' ({said})' if said else '')
        elif isinstance(error, NotFoundError):
            message = f'{node}: the model does not exist at {service}: {model_fix}' + (f' ({said})' if said else '')
        # A timeout is a connection error too, so it is told apart first
        elif isinstance(error, APITimeoutError):
            message = f'{node}: could not reach {service} (timed out): {CONNECTION_FIX}'
        elif isinstance(error, APIConnectionError):
            reason = 'TLS refused' if _caused_by_tls(error) else 'unreachable'
            message = f'{node}: could not reach {service} ({reason}): {CONNECTION_FIX}'
        # Some providers answer 429 for an exhausted balance or quota, which waiting does not cure: their words
        # replace the advice when they give any
        elif isinstance(error, RateLimitError):
            message = f'{node}: {service} is limiting requests (rate limit): {said or "try again later"}'
        # Any other answer, a 4xx or a 5xx: its status, then the provider's words, or where they are
        elif isinstance(error, APIStatusError):
            message = f'{node}: {service} answered with an error (HTTP {error.status_code}): {said or _SEE_THE_LOG}'
        else:
            return None

        mapped = ValueError(message)
        # Raised by ChatBase as `raise self.map_exception(e)`: the cause keeps the driver's text in the log
        mapped.__cause__ = error
        return mapped

    def close(self) -> None:
        """
        Close the sync client, which every SDK client of the chat sends through.

        The async client closes only on an event loop, which ``endGlobal`` does
        not run; it is let go with the chat.
        """
        client = getattr(self, '_http_client', None)
        if client is not None:
            client.close()


def sanitize_provider_message(text: str) -> str:
    """
    Make a provider's error text safe to show a caller: no URL, host or key, one line, bounded.

    The rules, in order:

    - a credential after its scheme word becomes ``<redacted>``: a bearer
      token (``Bearer <redacted>``), and a Basic pair after an Authorization
      label (``Authorization: Basic <redacted>``);
    - a URL becomes ``<url>``: one with an http, https, ws or wss scheme, or
      a bare host (a dotted name or an IPv4 address, a port allowed) followed
      by a path; sentence punctuation after it is kept;
    - a bare host with no path becomes ``<host>``: an IPv4 address (a port
      allowed), or a dotted name ending in a common top-level domain
      (``.com``, ``.ai``, ``.cn``, ``.cloud`` and the like);
    - the value after a ``key``, ``token`` or ``authorization`` label (any
      case, ``api_key`` and ``x-api-key`` included) up to the next
      whitespace becomes ``<redacted>``: always after ``:`` or ``=``, and
      after a space alone when it is not a plain word ("key ab12cd" is
      redacted, "the key has expired" is kept);
    - a key by its prefix (``sk-``, ``xai-``, ``AIza``, ``pk-``, ``lx_``,
      ``tk_``) becomes ``<redacted>``, whole or masked: the key characters,
      asterisks, dots and ellipses after the prefix (``sk-...abcd``,
      ``sk-proj-****abcd``, ``xai-...WXYZ``, ``AIza****1234``), a full stop
      ending the sentence kept;
    - any other run of two or more asterisks, with the key characters
      around it (``ab12****wxyz``), becomes ``<redacted>``;
    - any other run of 24 or more ``[A-Za-z0-9_-]`` characters (a key, token
      or id with no telling prefix) becomes ``<redacted>``;
    - whitespace runs collapse to one space, the ends stripped;
    - text longer than :data:`PROVIDER_MESSAGE_LIMIT` is cut to fit with
      ``…`` as its last character, a placeholder the cut split dropped.

    A dotted word ending otherwise (``messages.0.content``, ``config.json``,
    ``gpt-4.1``) is kept: a 400's message often names a parameter path the
    caller needs, and telling such a word from a host takes more than shape.

    Args:
        text: The provider's own message.

    Returns:
        The sanitized message; empty when nothing is left.
    """
    text = _BEARER.sub(r'\1 <redacted>', text)
    text = _URL.sub(_url_placeholder, text)
    text = _HOST.sub('<host>', text)
    text = _LABELLED.sub(_labelled_placeholder, text)
    text = _PREFIXED_KEY.sub('<redacted>', text)
    text = _MASKED.sub('<redacted>', text)
    text = _LONG_RUN.sub('<redacted>', text)
    text = ' '.join(text.split())
    if len(text) > PROVIDER_MESSAGE_LIMIT:
        cut = text[: PROVIDER_MESSAGE_LIMIT - 1]
        # A placeholder the cut split in two (``<redac``) would read as the provider's text
        cut = re.sub(r'<[a-z]*$', '', cut).rstrip()
        text = f'{cut}…'  # the ellipsis
    return text


def _url_placeholder(match: re.Match) -> str:
    """
    Replace one URL match with ``<url>``, giving back the sentence punctuation the match swallowed.

    Args:
        match: A match of the URL pattern.

    Returns:
        ``<url>`` followed by the trailing punctuation.
    """
    url = match.group(0)
    kept = url.rstrip(_URL_TAIL)
    return '<url>' + url[len(kept) :]


def _labelled_placeholder(match: re.Match) -> str:
    """
    Replace the value after a key, token or authorization label with ``<redacted>``, keeping the label.

    After ``:`` or ``=`` the value is always replaced. After a space alone it
    is replaced only when it is not a plain word (letters only), so a
    sentence such as "the key has expired" or "the token limit" stays
    readable while "key ab12cd" or "token sk-...abcd" does not.

    Args:
        match: A match of the labelled-value pattern.

    Returns:
        The label and separator, then ``<redacted>`` and the value's trailing punctuation, or the match unchanged.
    """
    label, separator, value = match.group(1), match.group(2), match.group(3)
    # Quotes and brackets around the value stay, so the sentence still reads
    opened = value[: len(value) - len(value.lstrip(_VALUE_HEAD))]
    bare = value[len(opened) :].rstrip(_VALUE_TAIL)
    if not bare or (not separator.strip() and bare.isalpha()):
        return match.group(0)
    return f'{label}{separator}{opened}<redacted>{value[len(opened) + len(bare) :]}'


def _provider_message(error: Any) -> Optional[str]:
    """
    The provider's own message on an openai status error, sanitized, or None when it gave none.

    Read from the error's parsed body first (the openai SDK keeps the body's
    ``error`` object as ``body``, so ``body['message']`` is the usual place;
    ``body['error']['message']`` and a plain ``body['error']`` string are read
    too, for a body kept whole), else from the error's message with the SDK's
    ``Error code: NNN - `` prefix removed.

    The text is sanitized before ``_folded`` (the egress client's one-line,
    bounded form) sees it: a bound applied first could cut a key short of the
    sanitizer's 24-character rule and leave its head showing. The raw text is
    cut to :data:`_RAW_SCAN_LIMIT` first, its last partial run of key
    characters dropped for the same reason.

    Args:
        error: The ``APIStatusError`` the call raised.

    Returns:
        The sanitized one-line message, or None when there is none.
    """
    body = getattr(error, 'body', None)
    text = ''
    if isinstance(body, dict):
        inner = body.get('error')
        if isinstance(inner, dict) and isinstance(inner.get('message'), str):
            text = inner['message']
        elif isinstance(body.get('message'), str):
            text = body['message']
        elif isinstance(inner, str):
            text = inner
    if not text.strip():
        text = _SDK_PREFIX.sub('', str(getattr(error, 'message', '') or ''), count=1)
    if len(text) > _RAW_SCAN_LIMIT:
        text = re.sub(r'[A-Za-z0-9_\-*]+$', '', text[:_RAW_SCAN_LIMIT])
    return _folded(sanitize_provider_message(text))


def _caused_by_tls(error: BaseException) -> bool:
    """
    Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Follows ``__cause__``, else ``__context__``, and stops at an error it has
    already seen, so a chain that loops back on itself ends.

    Args:
        error: The connection error.

    Returns:
        True when an ``ssl.SSLError`` caused it.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False
