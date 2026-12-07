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
Qwen (DashScope) binding for the ChatLLM.

The node reaches DashScope's OpenAI-compatible API through the egress proxy,
on the connection its caller's levels chose (its service declares a
``dashscope`` credential). The connection holds the key and the URL of the
region that issued it; the chat's clients are aimed at the connection's proxy
URL (which ends in the type's ``/compatible-mode/v1``) with a placeholder key,
and the proxy writes the connection's own key into each request.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import Credential
from langchain_openai import ChatOpenAI
from openai import APIError, AuthenticationError, RateLimitError, APIConnectionError


class Chat(EgressChat, ChatBase):
    """
    Create a Qwen chat bot via DashScope's OpenAI-compatible API.

    One ``ChatOpenAI`` aimed at the egress proxy for the node's connection;
    the model and its output window are the call's (``call_kwargs``). The chat
    holds no key: the proxy writes the connection's own in.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the Qwen chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url``
                already ends in the type's ``/compatible-mode/v1``.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # The connection and the two clients every SDK client sends through
        self._egress_begin(credential)

        # Get the llm using OpenAI-compatible endpoint: one for every call,
        # each request binds its model and max_tokens
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.
        """
        if isinstance(error, AuthenticationError):
            return False
        elif isinstance(error, APIError):
            return False
        elif isinstance(error, RateLimitError):
            return True
        elif isinstance(error, APIConnectionError):
            return True
        else:
            return False

    def map_exception(self, error):
        """
        Convert unfriendly exceptions to friendlier ones.
        """
        if isinstance(error, AuthenticationError):
            return ValueError('Invalid DashScope API key.')
        elif isinstance(error, APIError):
            return ValueError('An error occurred with the DashScope API.')
        elif isinstance(error, RateLimitError):
            return ValueError('Rate limit exceeded. Please try again later.')
        elif isinstance(error, APIConnectionError):
            return ValueError('Failed to connect to the DashScope API.')
        else:
            return super().map_exception(error)
