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

The node's IGlobal fetches its ``anthropic`` connection when the pipeline
starts and hands the key to this chat.
"""

from typing import Any, Dict

from anthropic import DefaultAsyncHttpxClient, DefaultHttpxClient
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.llm_native_stream import (
    PROMPT_CACHE_PREFIX_VAR,
    apply_prompt_cache_breakpoint,
    build_anthropic_thinking_kwargs,
    gate_model_name,
)
from rocketlib import warning
from ai.common.utils import close_async_client, parse_bool
from langchain_anthropic import ChatAnthropic

#: The Anthropic API, named here so the engine's environment (ANTHROPIC_API_URL, ANTHROPIC_BASE_URL) cannot send the key elsewhere
ANTHROPIC_API = 'https://api.anthropic.com'

#: The most bytes of one image sent inline: "The maximum size per image is: 10 MB (base64-encoded)
#: on the Claude API" (platform.claude.com/docs/en/build-with-claude/vision), so 3/4 of that before base64
IMAGE_INPUT_MAX_BYTES = 7_500_000


def _estimate_token_ids(text: str) -> list:
    """Estimate token ids at ~4 chars/token."""
    return [0] * max(1, (len(text) + 3) // 4)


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

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the Anthropic chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's Anthropic connection, fetched by the IGlobal.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs
        import httpx2  # the anthropic SDK's clients are httpx2 ones: an https proxy takes httpx2's Proxy

        # Init the chat base. The model, its output window and extended
        # thinking are the call's.
        super().__init__(provider, connConfig, bag)

        # Every client is built inside the try: a chat that fails to build closes the
        # clients it built, as the engine calls no endGlobal after a failed start
        self._http_client = None
        self._http_async_client = None
        try:
            # The chat's own HTTP client, closed by close(): without one LangChain hands every
            # chat on the same URL one shared client. The async client the SDK takes for async
            # calls is the chat's own too, so it reads nothing from the environment either.
            self._http_client = DefaultHttpxClient(
                **httpx_kwargs(system_default=True, proxy_type=httpx2.Proxy), cookies=no_cookies()
            )
            self._http_async_client = DefaultAsyncHttpxClient(
                **httpx_kwargs(system_default=True, proxy_type=httpx2.Proxy), cookies=no_cookies()
            )

            # One client for every call: each request binds its model and max_tokens
            self._llm = _ChatAnthropic(
                model=UNBOUND_MODEL,
                api_key=apikey,
                base_url=ANTHROPIC_API,
                custom_get_token_ids=_estimate_token_ids,
                http_client=self._http_client,
                http_async_client=self._http_async_client,
                anthropic_proxy=None,
            )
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

    def media_input_limit(self, kind: str) -> int:
        """
        Return the most bytes one media item of `kind` may hold: the Claude API's image limit for an image.

        Args:
            kind: ``image``, ``audio`` or ``video``; Claude models take images only (their
                branches' ``mediaInput``), so no other kind reaches a request.

        Returns:
            ``IMAGE_INPUT_MAX_BYTES`` for an image, the shared default otherwise.
        """
        return IMAGE_INPUT_MAX_BYTES if kind == 'image' else super().media_input_limit(kind)
