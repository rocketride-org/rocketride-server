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
and :meth:`EgressChat.close`, which the IGlobal's ``endGlobal`` calls.
"""

from __future__ import annotations

import ssl
from typing import Any, Dict, Optional, Tuple

from rocketlib import debug

from ai.egress.client import PLACEHOLDER_KEY, Credential, proxy_refusal
from ai.egress.sdk import UNSET, chat_openai_kwargs, sdk_http2_clients, sdk_http_clients

#: Where a converted node's key, region and host are fixed: its connection, never a field of its own.
CONNECTION_FIX = 'check the connection chosen for this node in Agent Connections'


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
        rate limit, and any other answer with an HTTP status (a 400, a 5xx),
        which names its status and points to the run log. The sentence names
        no host, URL or key and none of the provider's own text, which stays
        in the log through the error's ``__cause__``.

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
        if refused:
            message = f'{node}: {refused}'
        elif isinstance(error, (AuthenticationError, PermissionDeniedError)):
            message = f'{node}: {service} refused the key: {CONNECTION_FIX}'
        elif isinstance(error, NotFoundError):
            message = f'{node}: the model does not exist at {service}: {model_fix}'
        # A timeout is a connection error too, so it is told apart first
        elif isinstance(error, APITimeoutError):
            message = f'{node}: could not reach {service} (timed out): {CONNECTION_FIX}'
        elif isinstance(error, APIConnectionError):
            reason = 'TLS refused' if _caused_by_tls(error) else 'unreachable'
            message = f'{node}: could not reach {service} ({reason}): {CONNECTION_FIX}'
        elif isinstance(error, RateLimitError):
            message = f'{node}: {service} is limiting requests (rate limit): try again later'
        # Any other answer (a 400, a 5xx): its status only, never its body's text
        elif isinstance(error, APIStatusError):
            status = error.status_code
            message = f'{node}: {service} answered with an error (HTTP {status}): the run log holds its message'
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
