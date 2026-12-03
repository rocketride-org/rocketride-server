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

And :meth:`EgressChat.close`, which the IGlobal's ``endGlobal`` calls.
"""

from __future__ import annotations

from typing import Any, Dict, Tuple

from rocketlib import debug

from ai.egress.client import PLACEHOLDER_KEY, Credential
from ai.egress.sdk import UNSET, chat_openai_kwargs, sdk_http2_clients, sdk_http_clients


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

    def close(self) -> None:
        """
        Close the sync client, which every SDK client of the chat sends through.

        The async client closes only on an event loop, which ``endGlobal`` does
        not run; it is let go with the chat.
        """
        client = getattr(self, '_http_client', None)
        if client is not None:
            client.close()
