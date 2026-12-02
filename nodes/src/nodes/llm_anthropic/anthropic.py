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
Anthropic binding for the ChatLLM.

Extended-thinking streaming is handled globally via
``ai.common.llm_native_stream`` (``native_stream_key()`` names 'anthropic' for a thinking call).

The node reaches Anthropic through the egress proxy, on the connection its
caller's levels chose (its service declares an ``anthropic`` credential): the
client is aimed at the connection's proxy URL with a placeholder key, and the
proxy writes the connection's own key into each request.
"""

from typing import Any, Dict, Tuple

import httpx2
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.egress.client import PLACEHOLDER_KEY, Credential, EgressAuth
from ai.common.llm_native_stream import (
    PROMPT_CACHE_PREFIX_VAR,
    apply_prompt_cache_breakpoint,
    build_anthropic_thinking_kwargs,
    gate_model_name,
)
from ai.common.utils import parse_bool
from langchain_anthropic import ChatAnthropic


def _estimate_token_ids(text: str) -> list:
    """Estimate token ids at ~4 chars/token."""
    return [0] * max(1, (len(text) + 3) // 4)


class _EgressAuth(httpx2.Auth):
    """
    The proxy's hook (``EgressAuth``) for an ``httpx2`` client.

    The ``anthropic`` SDK is built on ``httpx2`` and refuses an ``httpx``
    client, and an ``httpx2`` client takes only an ``httpx2.Auth``. This one
    runs ``EgressAuth``'s own flow, so the label and the engine's token stay
    inside that object, as they do for every other client.
    """

    def __init__(self, auth: EgressAuth) -> None:
        """
        Args:
            auth: The proxy's hook for the node's connection.
        """
        self._auth = auth

    def auth_flow(self, request: httpx2.Request):
        """Add the two headers when the request is for the proxy, then send."""
        yield from self._auth.auth_flow(request)


def _egress_clients(credential: Credential) -> Tuple[httpx2.Client, httpx2.AsyncClient]:
    """
    Build the httpx2 clients that carry the node's requests to the egress proxy.

    ``auth`` adds the connection's label and the engine's token to each
    request for the proxy, the request hook strips both from any request that
    leaves the proxy's origin (a redirect), ``verify`` is the hop's TLS
    setting and ``trust_env`` is off, so a request already addressed to the
    proxy is not tunnelled through the engine's ``HTTPS_PROXY``. No timeout is
    set here: ChatAnthropic gives the SDK its own (``default_request_timeout``),
    which the SDK sends with each request, as it did before.

    Args:
        credential: The node's connection at the proxy.

    Returns:
        ``(sync, async)``: the clients ChatAnthropic builds its SDK clients on.
    """
    egress = EgressAuth(credential)
    auth = _EgressAuth(egress)
    sync_client = httpx2.Client(
        auth=auth,
        event_hooks={'request': [egress.on_request]},
        verify=credential.verify,
        trust_env=False,
    )
    async_client = httpx2.AsyncClient(
        auth=auth,
        event_hooks={'request': [egress.on_request_async]},
        verify=credential.verify,
        trust_env=False,
    )
    return sync_client, async_client


class _ChatAnthropic(ChatAnthropic):
    """ChatAnthropic that marks the cacheable start of the prompt, when there is one.

    Every request is built here, whether invoked, streamed through LangChain, or
    streamed by the native extended-thinking adapter, so one override covers all three.
    """

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        return apply_prompt_cache_breakpoint(payload, PROMPT_CACHE_PREFIX_VAR.get())


class Chat(ChatBase):
    """
    Create an Anthropic chat bot.
    """

    _llm: ChatAnthropic

    # Anthropic caches only up to an explicit marker, so the driver places one at the
    # end of the prompt's unchanging start (see apply_prompt_cache_breakpoint).
    SUPPORTS_PROMPT_CACHE_PREFIX = True
    SUPPORTS_NATIVE_TOOLS = True

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the Anthropic chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal).
        """
        # Init the chat base. The model, its output window and extended
        # thinking are the call's.
        super().__init__(provider, connConfig, bag)

        # The client sends to the proxy's URL for the connection; the SDK
        # requires a key, so it gets a placeholder, which the proxy replaces
        # with the connection's own. The native thinking stream uses the
        # same SDK client (ChatAnthropic's _client), so it goes there too
        self._http_client, self._http_async_client = _egress_clients(credential)

        # One client for every call: each request binds its model and max_tokens
        self._llm = _ChatAnthropic(
            model=UNBOUND_MODEL,
            base_url=credential.url,
            api_key=PLACEHOLDER_KEY,
            http_client=self._http_client,
            http_async_client=self._http_async_client,
            custom_get_token_ids=_estimate_token_ids,
        )

    def close(self) -> None:
        """
        Close the sync httpx2 client, which the chat's SDK client sends through.

        The async client closes only on an event loop, which ``endGlobal``
        does not run; it is let go with the chat.
        """
        self._http_client.close()

    def thinking_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's extended-thinking request values, or ``{}``.

        Extended thinking is opt-in per call (``extendedThinking``, default off)
        and only for reasoning models. It is NOT baked into the client: the
        native streaming adapter adds it per call, so thinking activates on the
        interactive streaming path only, never on the agent / expectJson path
        (which has no streaming and stays on the plain LangChain request).
        """
        call = self.call
        if not (call.reasoning and parse_bool(call.settings.get('extendedThinking'))):
            return {}
        return build_anthropic_thinking_kwargs(gate_model_name(str(call.model or '')), call.output_tokens)

    def native_stream_key(self) -> str:
        """Stream through the native Messages API when this call thinks; otherwise the LangChain stream."""
        return 'anthropic' if self.thinking_kwargs() else ''

    def turn_kwargs(self) -> Dict[str, Any]:
        """
        Return the request values of a turn: the call's, with its extended thinking.

        A turn keeps the signed thinking blocks in its messages, so thinking
        can stay on through a tool loop on any path, not only the native text
        stream. The thinking values are this call's (``thinking_kwargs``) and
        are bound onto the request, never onto the client.
        """
        return {**self.call_kwargs(), **self.thinking_kwargs()}
