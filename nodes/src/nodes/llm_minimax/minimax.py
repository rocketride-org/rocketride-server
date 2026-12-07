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

The node reaches the MiniMax API through the egress proxy, on the connection
its caller's levels chose (its service declares a ``minimax`` credential).
The connection holds the key and the region (International,
``api.minimax.io``, or China, ``api.minimaxi.com``); the chat's clients are
aimed at the connection's proxy URL (which ends in the type's ``/v1``) with a
placeholder key, and the proxy writes the connection's own key into each request.
"""

import re
from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.common.llm_adapter import report_usage_metadata
from ai.egress.client import Credential
from langchain_openai import ChatOpenAI

# MiniMax M2-series models return chain-of-thought wrapped in <think>...</think>
# inside the `content` field (per the OpenAI-compatible spec at
# https://platform.minimax.io/docs/api-reference/text-chat-openai). The block is
# stripped here so downstream pipeline nodes only see the final answer.
_THINK_BLOCK_RE = re.compile(r'<think>.*?</think>\s*', re.DOTALL | re.IGNORECASE)


class Chat(EgressChat, ChatBase):
    """
    Creates a MiniMax chat bot.

    One ``ChatOpenAI`` aimed at the egress proxy for the node's connection;
    the model and its output window are the call's (``call_kwargs``), so one
    client serves every model. The chat holds no key: the proxy writes the
    connection's own in.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """Initialize the MiniMax chat bot.

        Args:
            provider (str): Provider name
            connConfig (Dict[str, Any]): Node configuration
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)
            credential (Credential): The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url``
                already ends in the type's ``/v1``.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # The client sends to the proxy's URL for the connection, through the
        # two httpx clients EgressChat builds; the SDK requires a key, so it
        # gets a placeholder, which the proxy replaces with the connection's own
        self._egress_begin(credential)

        # Get the llm: one for every call, each request binds its model and max_tokens
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())

    def _chat(self, prompt: str) -> str:
        """
        Invoke the LLM and strip any <think>...</think> reasoning block from the response.

        Args:
            prompt: The complete prompt.

        Returns:
            The answer, without its reasoning block.
        """
        llm = self.bound_llm()
        results = llm.invoke(prompt)
        # This override bypasses LangChainAdapter.collect(), the capture point that
        # meters every other non-streaming call, so report from here or the call is not counted.
        report_usage_metadata(getattr(results, 'usage_metadata', None), llm, provider=self.usage_provider)
        return _THINK_BLOCK_RE.sub('', results.content)

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what went wrong on a call in one sentence, and where to fix it.

        The sentence is the one every egress chat shows
        (``EgressChat.first_use_error``: the proxy's own refusal, a refused
        key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a 401 adds the provider's own
        message, sanitized; never a host, URL or key). It is
        asked for only after the base's retries are spent. An error that is
        not an answer from the API keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        return self.first_use_error(error, 'MiniMax', 'MiniMax') or super().map_exception(error)
