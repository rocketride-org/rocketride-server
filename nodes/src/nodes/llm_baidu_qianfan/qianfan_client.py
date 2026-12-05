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
Baidu Qianfan binding for the ChatLLM.

The node reaches Qianfan's OpenAI-compatible API through the egress proxy, on
the connection its caller's levels chose (its service declares a ``qianfan``
credential). The connection holds the key and its region: China
(``qianfan.baidubce.com/v2``) or international (``api.baiduqianfan.ai/v1``).
Each region's API version is part of its origin, so the type has no
clientBase: the chat's clients are aimed at the connection's proxy URL as it
is, with a placeholder key, and the proxy writes the connection's own key
into each request.
"""

from typing import Any, Dict

from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import Credential
from langchain_openai import ChatOpenAI
from openai import APIConnectionError, APIError, AuthenticationError, RateLimitError

#: Where to fix a model Qianfan does not have: the node's Model, or the connection's region
#: (each region serves its own models).
_MODEL_FIX = "check the node's Model, and the region of the connection chosen for this node in Agent Connections"


class Chat(EgressChat, ChatBase):
    """
    Create a Baidu Qianfan chat bot through Qianfan's OpenAI-compatible API.

    One ``ChatOpenAI`` aimed at the egress proxy for the node's connection;
    the model and its output window are the call's (``call_kwargs``). The chat
    holds no key: the proxy writes the connection's own in.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the Baidu Qianfan chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url`` is
                the region's API base (its version path is the region's origin).
        """
        super().__init__(provider, connConfig, bag)

        # The connection and the two clients every SDK client sends through
        self._egress_begin(credential)

        # One client for every call: each request binds its model and max_tokens
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.

        Args:
            error: The provider's error.

        Returns:
            True for a rate limit or a transport failure (a timeout included).
        """
        if isinstance(error, AuthenticationError):
            return False
        elif isinstance(error, RateLimitError):
            return True
        elif isinstance(error, APIConnectionError):
            return True
        elif isinstance(error, APIError):
            return False
        else:
            return False

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what went wrong on a call in one sentence, and where to fix it.

        The sentence is the one every egress chat shows
        (``EgressChat.first_use_error``: the proxy's own refusal, a refused
        key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a refused key adds the provider's own
        message, sanitized; never a host, URL or key), with this
        node's own hint for a missing model: each region serves its own
        models. It is asked for only after the base's retries are spent. An
        error that is not an answer from the API keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        mapped = self.first_use_error(error, 'Baidu Qianfan', 'Baidu Qianfan', model_fix=_MODEL_FIX)
        return mapped or super().map_exception(error)
