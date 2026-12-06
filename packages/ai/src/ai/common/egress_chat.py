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
from typing import Any, Dict, Optional, Sequence, Tuple
from urllib.parse import unquote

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

#: The most of a provider's raw text the sanitizer scans: :func:`sanitize_provider_message` cuts its input to this
#: before any pattern runs, so a huge error page costs little and no caller has to remember to bound it.
_RAW_SCAN_LIMIT = 4000

#: The characters that end a word at the scan limit's cut: a word the cut splits is dropped whole, so a key cut
#: short of the 24-character rule (or a URL cut before its host) cannot show its head.
_CUT_BOUNDARY = frozenset(' \t\r\n\f\v"\'<>()[]{},;')

#: The most of the provider's message a sentence carries, the ellipsis included.
PROVIDER_MESSAGE_LIMIT = 300

#: The prefix the openai SDK puts on a status error's message ("Error code: 400 - {...}").
_SDK_PREFIX = re.compile(r'^Error code: \d{3}(?: - )?')

#: A percent-encoded byte: a provider that echoes a request's query string shows a key or URL encoded.
_PERCENT_ENCODED = re.compile(r'%[0-9A-Fa-f]{2}')

#: The top-level domains a bare host is recognised by: the five converted providers' own (z.ai, bigmodel.cn,
#: moonshot.ai/.cn, minimax.io/.chat, minimaxi.com, baidubce.com, baiduqianfan.ai, gmi-serving.com), the
#: common ones, and the cluster-internal suffixes the egress proxy and its services are reached on.
_TLDS = (
    'com|net|org|io|ai|cn|chat|cloud|dev|co|us|uk|de|jp|kr|hk|sg|tw|eu|info|biz|tech|xyz|gg|site|online|top|app'
    '|local|internal|svc|example'
)

#: A single-label host only counts with a port, and only when it is ``localhost`` or carries a hyphen
#: (rr-egress-proxy:8443, the proxy's own address): "status:429" or "tokens:4096" is not a host.
_LABEL_HOST_PORT = r'(?:localhost|[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+):\d{2,5}'

#: A user and password before a host with no scheme (user:pass@host, user:pass@10.0.0.1:8080), whole. It starts
#: only after a delimiter its user and password cannot hold, so no two starts scan the same characters.
_USERINFO = re.compile(r'(?<![^\s\'"(<\[{,;])[^\s:@/\'"<>(\[{,;]+:[^\s@/\'"<>(\[{,;]+@[^\s\'"<>,;)]+')

#: A URL: one with a scheme; a bare host (a dotted name, an IPv4 address, localhost, a bracketed IPv6 address, a
#: port allowed, or a single hyphenated label with its port) followed by a path; or the egress proxy's own
#: ``/h/<type>/`` path, which names the connection type it serves.
_URL = re.compile(
    r'(?:\b(?:https?|wss?)://[^\s\'"<>]*'
    r'|(?<![\w.\-@])(?:(?:[A-Za-z0-9\-]+\.)+[A-Za-z][A-Za-z0-9\-]*|(?:\d{1,3}\.){3}\d{1,3}|localhost'
    r'|\[[0-9A-Fa-f:.]+\])(?::\d+)?/[^\s\'"<>]*'
    r'|(?<![\w.\-@])' + _LABEL_HOST_PORT + r'/[^\s\'"<>]*'
    r'|(?<![\w.\-/])/h/[A-Za-z0-9_\-]+(?:/[^\s\'"<>]*)?)',
    re.IGNORECASE,
)

#: A bare host with no path: an IPv4 address, a dotted name ending in one of :data:`_TLDS`, localhost, a single
#: hyphenated label with its port, an IPv6 address (bracketed, or bare with its ``::`` and a digit, so a path such
#: as std::vector or a::b is not one), a port allowed. A dotted
#: word that ends otherwise (a parameter path such as messages.0.content, a file name, a model id) is left alone,
#: since a 400's message often names one and the caller needs it. A host after ``@`` (an email address's) counts.
_HOST = re.compile(
    r'(?<![\w.\-/])(?:'
    r'(?:(?:[A-Za-z0-9\-]+\.)+(?:' + _TLDS + r')|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?![\w\-]|\.[A-Za-z0-9])'
    r'|' + _LABEL_HOST_PORT + r'(?![\w.:])'
    r'|localhost(?![\w\-]|\.[A-Za-z0-9])'
    r'|\[[0-9A-Fa-f:.]+\](?::\d+)?'
    r'|(?<![:])(?=[0-9A-Fa-f:]*::)(?=[0-9A-Fa-f:]*[0-9])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![\w:])'
    r')',
    re.IGNORECASE,
)

#: The scheme words an Authorization header's value starts with.
_SCHEMES = r'(?:Bearer|Basic|Token|ApiKey|Digest)'

#: A credential after its scheme word, the scheme kept: any scheme after an Authorization label
#: ("Authorization: Token abc", "Proxy-Authorization: Basic dXNlcjpwYXNz"), and a bearer token anywhere that is not
#: a plain word, so "bearer token expired" reads on. "Basic" alone is an ordinary word ("the Basic plan"), so after
#: it only a base64 pair is taken: six or more base64 characters with a digit, a "+", a "/", a "=" or a lower-case
#: letter before an upper-case one (dXNlcjpwYXNz). The value cannot start with whitespace, so the run of whitespace
#: before it is taken whole: "Bearer  token" is two spaces and a plain word, never one space and a value, and a long
#: run of spaces costs one pass, not a square.
_SCHEME = re.compile(
    r'(?i:(\bauthorization["\']?\s*(?:[:=：]\s*)?' + _SCHEMES + r'))\s+[^\s\'"<>,;]+'
    r'|(?i:(\bBearer))\s+(?![A-Za-z]+(?:[\s,;\'"]|\.(?:\s|$)|$))[^\s\'"<>,;]+'
    # Case matters in the pair's test (a lower-case letter before an upper-case one), so only the word ignores it
    r'|(?i:(\bBasic))\s+(?=[A-Za-z0-9+/]*(?:[0-9+/=]|[a-z][A-Z]))[A-Za-z0-9+/]{6,}={0,2}(?=[\s\'"<>,;.)]|$)'
)

#: A value labelled as a key, token, secret, password or authorization: the label (api key, apikey, api_key,
#: x-api-key, access token, accesstoken, access_token, secret, password, passwd, any case), a quote allowed before
#: its separator ("api-key":"abc"), the separator (":", "=", the full-width "：", " is ", or a space), and the
#: value: a quoted one to its closing quote, else up to whitespace, a quote, a bracket or one of ``,;&``. A value
#: already a placeholder, or a scheme word (the scheme rule took its credential), is not one.
_LABELLED = re.compile(
    r'(?<![A-Za-z])(api[\s_\-]?key|access[\s_\-]?token|key|token|authorization|secret|password|passwd)(?![A-Za-z])'
    r'(["\']?\s*[:=：]\s*|\s+is\s+|\s+)'
    r'(?!<|' + _SCHEMES + r'\b)'
    # A quoted value whole; a quote with no closing one on its line within 200 characters, everything to the
    # next quote within 200 characters, lines included (its first run alone would leave the rest of the
    # secret showing); else one unquoted run
    r'("[^"\n<>]{1,200}"|\'[^\'\n<>]{1,200}\''
    r'|"(?![^"\n]{0,200}")[^"]{1,200}"?|\'(?![^\'\n]{0,200}\')[^\']{1,200}\'?'
    r'|[(\[{`"\']?[^\s"\'`<>,;&()\[\]{}]+)',
    re.IGNORECASE,
)

#: The same for a Chinese label (密钥, 秘钥, API密钥, 令牌, 访问令牌): Chinese puts no space before the value, so
#: none is needed, and the value is the ASCII run after it.
_LABELLED_CJK = re.compile(
    r'(API\s*密钥|访问令牌|密钥|秘钥|令牌)(\s*[:=：]\s*|\s*)(?!<)(["\']?[A-Za-z0-9_\-.+/=*~]+["\']?)',
    re.IGNORECASE,
)

#: The words before a label that make the word after it a parameter's name, not a value: "Unknown key max_tokens2".
_NAMES_A_PARAMETER = re.compile(r'unknown\s+$', re.IGNORECASE)

#: The quotes and brackets before, and the punctuation after, a labelled value that are not part of it.
_VALUE_HEAD = '\'"([{`'
_VALUE_TAIL = '.,;:!?)]}\'"`'

#: A key by its vendor prefix (OpenAI and others sk-, xAI xai-, Google AIza, pk-, Luxor lx_, Tenki tk_, Stripe
#: sk_/rk_/pk_, Groq gsk_, Hugging Face hf_, GitHub ghp_/gho_/ghu_/ghs_/ghr_/github_pat_, GitLab glpat-, Slack
#: xox?-, GoHighLevel's Private Integration Token pit-), whole or masked: sk-abc***xyz, sk-...abcd,
#: sk-proj-****abcd, xai-...WXYZ, AIza****1234, sk-…abcd, pit-...abcd, pit-****abcd. A dot
#: is part of it only before another key or mask character, so a sentence's full stop after a key stays.
_PREFIXED_KEY = re.compile(
    r'(?<![A-Za-z0-9_\-])(?:[sS][kK]-|xai-|AIza|pk-|lx_|tk_|sk_|rk_|pk_|gsk_|hf_|gh[pousr]_|github_pat_|glpat-'
    # pit- is also an English word's head (pit-stop): only a mask, or eight key characters with a digit, follow it
    r'|xox[abposr]-|pit-(?=[.*…]|(?=[A-Za-z0-9_\-]{8})[A-Za-z0-9_\-]*\d))(?:[A-Za-z0-9_\-*…]|\.(?=[A-Za-z0-9_\-*.…]))+'
)

#: An AWS access key id (AKIA, or ASIA for a temporary one, and 16 upper-case letters or digits).
_AWS_KEY_ID = re.compile(r'(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])')

#: A masked key with no telling prefix: a run of two or more asterisks with the key characters around it
#: (ab12****wxyz, ****abcd, ab**cd**ef). It starts only where a run of key characters starts, so a long run with
#: no asterisk costs one pass, not a square.
_MASKED = re.compile(r'(?<![A-Za-z0-9_\-*])[A-Za-z0-9_\-]*\*{2,}[A-Za-z0-9_\-*]*')

#: A base64 run of 24 or more characters (an AWS secret key, a Basic pair, a signature): judged by
#: :func:`_base64_placeholder`, which takes it only when it holds a ``+`` or a ``/`` that is not a path of words.
_BASE64 = re.compile(r'(?<![A-Za-z0-9+/=_\-.])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=_\-])')

#: A run of key characters, dotted runs taken as one (a Z.ai key is <32 hex>.<16 characters>, a JWT three runs):
#: judged by :func:`_long_run_placeholder`. It starts only where such a run starts.
_LONG_RUN = re.compile(r'(?<![A-Za-z0-9_\-])(?<![A-Za-z0-9_\-]\.)[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*')

#: The fewest key characters in one dotted part that make it a key, token or id no prefix gives away.
_LONG_RUN_MIN = 24

#: A canonical dashed UUID (8-4-4-4-12 hex): an object's id where the caller says so (``keep_uuids``).
_UUID = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')

#: One part of a model id or a parameter name that is not a word: a number, or a short letters-digits-letters mark
#: (v1, 8k, 128k, k2, 32B, R1, qwen3, gpt4o).
_NAME_MARK = re.compile(r'\d{1,8}|[A-Za-z]{0,5}\d{1,4}[A-Za-z]{0,2}')

#: The most letters one word of a name has.
_NAME_WORD_MAX = 16

#: The hex digits' letters: a part of a name made of these alone (a UUID's) is not a real word.
_HEX_LETTERS = frozenset('abcdefABCDEF')

#: One segment of a slash path that is a word, not key material (projects/123456/databases).
_PATH_WORD = re.compile(r'[a-z]+|[A-Z][a-z]+|\d+')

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


def sanitize_provider_message(text: str, keep_uuids: bool = False) -> str:
    """
    Make a provider's error text safe to show a caller: no URL, host or key, one line, bounded.

    The rules, in order:

    - text longer than :data:`_RAW_SCAN_LIMIT` is cut to it before any
      pattern runs, a word the cut split dropped whole (so a key cut short
      cannot show its head), and percent-encoded bytes are decoded (a key or
      URL a provider echoes from a query string);
    - a credential after its scheme word becomes ``<redacted>``, the scheme
      kept: any scheme (Bearer, Basic, Token, ApiKey, Digest) after an
      Authorization label (``Authorization: Token <redacted>``), and a
      bearer token anywhere that is not a plain word (``Bearer <redacted>``);
    - the value after a key, token, secret, password or authorization label
      becomes ``<redacted>`` (``api key``, ``apikey``, ``api_key``,
      ``x-api-key``, ``access token``, ``accesstoken``, ``access_token``,
      ``secret``, ``password``, ``passwd``, any case; the Chinese 密钥,
      秘钥, API密钥, 令牌 and 访问令牌), a quoted value to its closing
      quote, and one whose closing quote is not on its line within 200
      characters to the next quote within 200 characters, lines included:
      always after ``:``, ``=`` or the full-width ``：`` (a quote allowed
      before it, ``"api-key":"abc"``), and after a space or " is " alone
      when it is not a plain word or a number ("key ab12cd" and "the key is
      hunter2" are redacted, "the key has expired" is kept). The word after
      "unknown key" is a parameter's name and is kept. This runs before the
      URL and host rules, so a host inside a quoted secret cannot end its
      match early; a label inside a URL (``?token=...``) is left to the URL
      rule, which takes the URL whole;
    - a user and password before a host, with no scheme
      (``user:pass@host.com``), becomes ``<url>``;
    - a URL becomes ``<url>``: one with an http, https, ws or wss scheme; a
      bare host (a dotted name, an IPv4 address, localhost, a bracketed IPv6
      address, a port allowed, or a hyphenated single label with its port)
      followed by a path; or the egress proxy's ``/h/<type>/`` path.
      Sentence punctuation after it is kept;
    - a bare host with no path becomes ``<host>``: an IPv4 address, a dotted
      name ending in a top-level domain the providers or the cluster use
      (``.com``, ``.ai``, ``.cn``, ``.chat``, ``.io``, ``.svc`` and the
      like), ``localhost``, a hyphenated single label with its port
      (``rr-egress-proxy:8443``), or an IPv6 address, a port allowed;
    - a key by its prefix (``sk-``, ``xai-``, ``AIza``, ``pk-``, ``lx_``,
      ``tk_``, Stripe's, Groq's, Hugging Face's, GitHub's, GitLab's,
      Slack's, and GoHighLevel's ``pit-``) becomes ``<redacted>``, whole or
      masked: the key characters,
      asterisks, dots and ellipses after the prefix (``sk-...abcd``,
      ``sk-proj-****abcd``, ``xai-...WXYZ``, ``AIza****1234``), a full stop
      ending the sentence kept; so does an AWS access key id;
    - any other run of two or more asterisks, with the key characters
      around it (``ab12****wxyz``), becomes ``<redacted>``;
    - a base64 run of 24 or more characters holding a ``+`` or a ``/`` (an
      AWS secret key, a signature) becomes ``<redacted>``, unless it is a
      slash path of plain words (``projects/123456/databases/default``);
    - any other run of ``[A-Za-z0-9_-]`` characters, dotted runs taken as
      one, becomes ``<redacted>`` when one of its dotted parts has 24 or
      more characters (a key, token or id with no telling prefix; a Z.ai
      key, ``<32 hex>.<16 characters>``, goes whole) or it is a JWT
      (``eyJ…`` with a dot). A model id or parameter name is kept: parts of
      words, numbers and short marks joined by ``-``, ``_`` or ``.``, one a
      real word (``moonshot-v1-8k-vision-preview-2024``,
      ``ernie-4.5-turbo-128k-preview-latest``); a canonical dashed UUID is
      not one (a legacy Pinecone key is a UUID) unless the caller passes
      ``keep_uuids`` (a provider whose objects are named by UUID and whose
      key is not one: Notion's "Could not find page with ID: ..."); one
      labelled as a key, or after a key's prefix such as ``pit-``, is
      redacted by the steps above either way;
    - whitespace runs collapse to one space, the ends stripped;
    - text longer than :data:`PROVIDER_MESSAGE_LIMIT` is cut to fit with
      ``…`` as its last character, a placeholder the cut split dropped.

    A dotted word ending otherwise (``messages.0.content``, ``config.json``,
    ``gpt-4.1``) is kept: a 400's message often names a parameter path the
    caller needs, and telling such a word from a host takes more than shape.

    Every pattern runs in time linear in the text (each starts only where a
    run starts, and no two repetitions can split the same characters), and
    the scan limit bounds the text, so a megabyte of error page costs
    milliseconds.

    Args:
        text: The provider's own message.
        keep_uuids: Keep a bare canonical dashed UUID, for a provider that
            names its objects by UUID and issues no key of that shape
            (tool_notion). Off by default: some providers' keys are UUIDs.

    Returns:
        The sanitized message; empty when nothing is left.
    """
    text = _scan_window(text)
    if _PERCENT_ENCODED.search(text):
        text = unquote(text)
    text = _SCHEME.sub(_scheme_placeholder, text)
    # A labelled value before the URL and host passes: a <url> or <host> put inside a quoted secret
    # would end its quoted match early and leave the rest of the secret showing
    urls = [match.span() for pattern in (_USERINFO, _URL) for match in pattern.finditer(text)]
    text = _LABELLED.sub(lambda match: _labelled_placeholder(match, urls), text)
    urls = [match.span() for pattern in (_USERINFO, _URL) for match in pattern.finditer(text)]
    text = _LABELLED_CJK.sub(lambda match: _labelled_placeholder(match, urls), text)
    text = _USERINFO.sub(_url_placeholder, text)
    text = _URL.sub(_url_placeholder, text)
    text = _HOST.sub('<host>', text)
    text = _AWS_KEY_ID.sub('<redacted>', text)
    text = _PREFIXED_KEY.sub('<redacted>', text)
    text = _MASKED.sub('<redacted>', text)
    text = _BASE64.sub(_base64_placeholder, text)
    text = _LONG_RUN.sub(lambda match: _long_run_placeholder(match, keep_uuids), text)
    text = ' '.join(text.split())
    if len(text) > PROVIDER_MESSAGE_LIMIT:
        cut = text[: PROVIDER_MESSAGE_LIMIT - 1]
        # A placeholder the cut split in two (``<redac``) would read as the provider's text
        cut = re.sub(r'<[a-z]*$', '', cut).rstrip()
        text = f'{cut}…'  # the ellipsis
    return text


def _scan_window(text: str) -> str:
    """
    Cut a provider's text to :data:`_RAW_SCAN_LIMIT`, dropping a word the cut split.

    The word is dropped whole, back to the last whitespace, quote, bracket,
    ``,`` or ``;``: a key cut short of the 24-character rule would show its
    head, and a URL cut before its host would not read as one.

    Args:
        text: The provider's own message, any length.

    Returns:
        The text itself when it fits, else its first :data:`_RAW_SCAN_LIMIT`
        characters less the word the cut split.
    """
    if len(text) <= _RAW_SCAN_LIMIT:
        return text
    end = _RAW_SCAN_LIMIT
    # Only a word that runs on past the cut was split; one that ends at it is whole
    if text[end] not in _CUT_BOUNDARY:
        while end and text[end - 1] not in _CUT_BOUNDARY:
            end -= 1
    return text[:end]


def _scheme_placeholder(match: re.Match) -> str:
    """
    Replace the credential after an Authorization scheme word with ``<redacted>``, keeping the scheme.

    Args:
        match: A match of the scheme pattern: the Authorization label and its
            scheme word (group 1), a bare ``Bearer`` (group 2), or a bare
            ``Basic`` before a base64 pair (group 3).

    Returns:
        The label and scheme word (or ``Bearer`` / ``Basic``), a space, then ``<redacted>``.
    """
    return f'{match.group(1) or match.group(2) or match.group(3)} <redacted>'


def _base64_placeholder(match: re.Match) -> str:
    """
    Replace a base64 run that holds a ``+`` or a ``/`` with ``<redacted>``, unless it is a path of words.

    A run with neither is left to the long-run rule. A run with a ``/`` and
    no ``+`` whose every segment is a plain word or a number
    (``projects/123456/databases/default/documents``, a resource name a
    Google 4xx names) is kept, so the caller can read it.

    Args:
        match: A match of the base64 pattern.

    Returns:
        ``<redacted>``, or the run unchanged.
    """
    run = match.group(0)
    body = run.rstrip('=')
    if '+' not in body and '/' not in body:
        return run
    if '+' not in body and body == run and all(_PATH_WORD.fullmatch(part) for part in body.split('/') if part):
        return run
    return '<redacted>'


def _is_name(run: str) -> bool:
    """
    Whether a run of key characters is a model id or a parameter name, not a key.

    A name is two or more parts joined by ``-``, ``_`` or ``.``, each a word
    (see :func:`_is_name_word`), a number or a short letters-digits-letters
    mark, and one of them a word of three or more letters, not all hex
    digits: ``moonshot-v1-8k-vision-preview-2024``, ``kimi-k2-0905-preview``,
    ``DeepSeek-R1-Distill-Qwen-32B``, ``parallel_tool_calls_enabled``. A
    UUID's parts are hex, so it is none; a key's parts are long mixed runs,
    so it is none.

    Args:
        run: A run of ``[A-Za-z0-9_.-]`` characters.

    Returns:
        True when the run reads as a name.
    """
    parts = re.split(r'[-_.]', run)
    if len(parts) < 2:
        return False
    if not all(_is_name_word(part) or _NAME_MARK.fullmatch(part) for part in parts):
        return False
    return any(_is_name_word(part) and len(part) >= 3 and not set(part) <= _HEX_LETTERS for part in parts)


def _is_name_word(part: str) -> bool:
    """
    Whether one part of a run is a word: letters only, at most 16, cased as a word is.

    A word is lower-case, Capitalised, CamelCase with one hump (``DeepSeek``,
    ``MiniMax``, ``ChatGLM``), or upper-case of at most six letters (``AWQ``).
    A run of letters whose case changes more often (``xKzP``, ``dXNlcjpw``)
    is key material, not a word.

    Args:
        part: One part of a run, between its ``-``, ``_`` or ``.``.

    Returns:
        True when the part reads as a word.
    """
    if not part.isascii() or not part.isalpha() or len(part) > _NAME_WORD_MAX:
        return False
    if part.isupper():
        return len(part) <= 6
    humps = sum(1 for before, after in zip(part, part[1:]) if before.islower() and after.isupper())
    return humps <= 1


def _long_run_placeholder(match: re.Match, keep_uuids: bool = False) -> str:
    """
    Replace a run of key characters with ``<redacted>`` when it is a key, token or id, never a name.

    The run is dotted runs taken as one, so a key in two dotted halves (a
    Z.ai key) or three (a JWT) goes whole. It is a key when one of its
    dotted parts has :data:`_LONG_RUN_MIN` or more characters, or when it is
    a JWT (``eyJ`` and a dot); a model id or parameter name (see
    :func:`_is_name`) is kept whatever its length.

    Args:
        match: A match of the long-run pattern.
        keep_uuids: Keep a bare canonical dashed UUID (the caller's provider
            names objects by UUID and issues no key of that shape).

    Returns:
        ``<redacted>``, or the run unchanged.
    """
    run = match.group(0)
    if len(run) < _LONG_RUN_MIN and not run.startswith('eyJ'):
        return run
    if _is_name(run):
        return run
    # An object's id, for a caller whose provider allows it; one labelled as a key, or after a key's
    # prefix (pit-), went in an earlier step
    if keep_uuids and _UUID.fullmatch(run):
        return run
    if run.startswith('eyJ') and '.' in run:
        return '<redacted>'
    if any(len(part) >= _LONG_RUN_MIN for part in run.split('.')):
        return '<redacted>'
    return run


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


def _labelled_placeholder(match: re.Match, urls: Sequence[Tuple[int, int]] = ()) -> str:
    """
    Replace the value after a key, token, secret, password or authorization label with ``<redacted>``.

    After ``:``, ``=`` or ``：`` the value is always replaced. After a space
    or " is " alone it is replaced only when it is not a plain word (letters
    only) or a number, so a sentence such as "the key has expired", "the
    token limit" or "token 8192 exceeded" stays readable while "key ab12cd",
    "the key is hunter2" or "token sk-...abcd" does not. The word after
    "unknown key" is a parameter's name the provider did not accept, and is
    kept ("Unknown key max_tokens2"); a key-shaped one is still caught by the
    rules after this one. A label inside a URL is left to the URL pass,
    which takes the URL whole.

    Args:
        match: A match of a labelled-value pattern.
        urls: The spans the URL and userinfo passes will replace, as
            ``(start, end)`` in the text the match was made in.

    Returns:
        The label and separator, then ``<redacted>`` and the value's trailing punctuation, or the match unchanged.
    """
    label, separator, value = match.group(1), match.group(2), match.group(3)
    # A label inside a URL (?token=..., &api_key=...), or a value that is a URL (token=https://...?sig=...),
    # is left to the URL pass, which takes the URL whole: this pass runs first, and a <redacted> put inside a
    # URL would end the URL's match early and leave the rest of its query showing
    if any(start <= match.start() < end or start <= match.start(3) < end for start, end in urls):
        return match.group(0)
    # Quotes and brackets around the value stay, so the sentence still reads
    opened = value[: len(value) - len(value.lstrip(_VALUE_HEAD))]
    bare = value[len(opened) :].rstrip(_VALUE_TAIL)
    if not bare:
        return match.group(0)
    if separator.strip().lower() in ('', 'is') and (bare.isalpha() or bare.isdigit()):
        return match.group(0)
    if _NAMES_A_PARAMETER.search(match.string, max(0, match.start() - 12), match.start()):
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
    sanitizer's 24-character rule and leave its head showing. The sanitizer
    cuts a long raw text to its scan limit itself, a split word dropped for
    the same reason.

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
