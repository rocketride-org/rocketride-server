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
MiniMax binding for the ChatLLM.

The node's IGlobal fetches its ``minimax`` connection when the pipeline starts
and hands its key and region to this chat, which talks to that region's
MiniMax API.
"""

import re
from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.provider_errors import first_use_error
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from ai.common.llm_adapter import report_usage_metadata
from ai.common.util import ThinkTruncatedError
from langchain_openai import ChatOpenAI
from openai import DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The MiniMax API of each region of the ``minimax`` type; a connection with no region is International.
MINIMAX_URLS = {
    'global': 'https://api.minimax.io/v1',
    'china': 'https://api.minimaxi.com/v1',
}

# MiniMax M2-series models return chain-of-thought wrapped in <think>...</think>
# inside the `content` field (per the OpenAI-compatible spec at
# https://platform.minimax.io/docs/api-reference/text-chat-openai). The block is
# stripped here so downstream pipeline nodes only see the final answer.
_THINK_BLOCK_RE = re.compile(r'<think>.*?</think>\s*', re.DOTALL | re.IGNORECASE)
# A block left open runs to the end: the model hit its output limit while still reasoning
_OPEN_THINK_RE = re.compile(r'<think>.*', re.DOTALL | re.IGNORECASE)


class Chat(ChatBase):
    """
    Creates a MiniMax chat bot.

    One ``ChatOpenAI`` on the region's MiniMax API, built from the
    connection's key; the model, its output window and the temperature its
    model accepts are the call's (``call_kwargs``), so one client serves every model.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, region: str):
        """Initialize the MiniMax chat bot.

        Args:
            provider (str): Provider name
            connConfig (Dict[str, Any]): Node configuration
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)
            apikey (str): The key of the node's MiniMax connection, fetched by the IGlobal.
            region (str): The connection's region (``MINIMAX_URLS``).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        # Init the base
        super().__init__(provider, connConfig, bag)

        # The region's API, looked up before any client is built, so an unknown region
        # leaves nothing open
        base_url = MINIMAX_URLS.get(region)
        if base_url is None:
            raise ValueError(
                f'MiniMax: the connection names the region {region!r}, which is neither '
                f'{" nor ".join(repr(name) for name in MINIMAX_URLS)}: '
                'check the connection chosen for this node in Agent Connections'
            )

        # Every client is built inside the try: a chat that fails to build closes the
        # clients it built, as the engine calls no endGlobal after a failed start
        self._http_client = None
        self._http_async_client = None
        try:
            # The chat's own HTTP client, closed by close(): without one LangChain hands every
            # chat on the same URL one shared client.
            self._http_client = DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies())
            # Its own async client as well, for the SDK's async calls, which reads nothing from the
            # environment either; close() closes both clients
            self._http_async_client = DefaultAsyncHttpxClient(**httpx_kwargs(), cookies=no_cookies())

            # Get the llm: one for every call, each request binds its model, max_tokens and
            # the temperature its model accepts; a stream asks for its usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                base_url=base_url,
                api_key=apikey,
                stream_usage=True,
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

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what went wrong on a call in one sentence, and where to fix it.

        The sentence is ``ai.common.provider_errors.first_use_error``'s: a
        refused key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a 401 adds the provider's own message,
        sanitized; never a host, URL or key. It is asked for only after the
        base's retries are spent. An error that is not an answer from the API
        keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        return first_use_error(error, 'MiniMax', 'MiniMax') or super().map_exception(error)

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values, the temperature its model accepts included.

        MiniMax fixes the temperature of its current models; their branches pin
        ``fixedTemperature``, so their requests carry none. Every other model gets 0.

        Returns:
            dict: ``model`` and ``max_tokens`` of the call, and its ``temperature`` unless the model fixes it.
        """
        return {**super().call_kwargs(), **self.temperature_kwargs(0)}

    def is_retryable_error(self, error: Exception) -> bool:
        """Never retry a reply cut off mid-reasoning: the same call runs out of output again."""
        return not isinstance(error, ThinkTruncatedError) and super().is_retryable_error(error)

    def _chat(self, prompt: str) -> str:
        """
        Invoke the LLM and strip any <think>...</think> reasoning block from the response.

        Args:
            prompt: The complete prompt.

        Returns:
            The answer, without its reasoning block.

        Raises:
            ThinkTruncatedError: The output limit was reached while reasoning, so no answer is left.
        """
        llm = self.bound_llm()
        results = llm.invoke(prompt)
        # This override bypasses LangChainAdapter.collect(), the capture point that
        # meters every other non-streaming call, so report from here or the call is not counted.
        report_usage_metadata(getattr(results, 'usage_metadata', None), llm, provider=self.usage_provider)
        answer = _THINK_BLOCK_RE.sub('', results.content)
        cut = _OPEN_THINK_RE.sub('', answer)
        if cut != answer and not cut.strip():
            raise ThinkTruncatedError(
                'MiniMax: the model reached its output limit while still reasoning and gave no answer; '
                'raise modelOutputTokens, or disable reasoning for this call'
            )
        return cut
