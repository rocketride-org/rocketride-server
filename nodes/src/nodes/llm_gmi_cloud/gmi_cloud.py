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
GMI Cloud binding for the ChatLLM.

The node reaches GMI Cloud's OpenAI-compatible API through the egress proxy,
on the connection its caller's levels chose (its service declares a ``gmi``
credential). The connection holds the key and the endpoint host: the
serverless API (``api.gmi-serving.com``) or a dedicated deployment's own host
under ``gmi-serving.com``. The chat's clients are aimed at the connection's
proxy URL (which ends in the type's ``/v1``) with a placeholder key, and the
proxy writes the connection's own key into each request. No host is the
node's: the type's template keeps every connection under gmi-serving.com, so
the node checks none.
"""

from typing import Any, Dict
from openai import APIConnectionError, RateLimitError
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import Credential
from langchain_openai import ChatOpenAI

#: Where to fix a model GMI Cloud does not serve: the node's Model, or the connection's endpoint host
#: (a dedicated deployment serves only its own model).
_MODEL_FIX = (
    "check the node's Model, and that the endpoint host of the connection chosen for this node "
    'in Agent Connections serves it'
)


class Chat(EgressChat, ChatBase):
    """
    Create a GMI Cloud chat bot via GMI Cloud's OpenAI-compatible API.

    One ``ChatOpenAI`` aimed at the egress proxy for the node's connection;
    the model and its output window are the call's (``call_kwargs``). The chat
    holds no key: the proxy writes the connection's own in.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the GMI Cloud chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag (read-only; the chat lives on the IGlobal).
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url``
                already ends in the type's ``/v1``.
        """
        super().__init__(provider, connConfig, bag)

        # The connection and the two clients every SDK client sends through
        self._egress_begin(credential)

        # One client for every call: the connection names the one endpoint
        # host, and each request binds its model and max_tokens
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.

        Args:
            error: The provider's error.

        Returns:
            True for a rate limit or a transport failure (a timeout included).
        """
        if isinstance(error, RateLimitError):
            return True
        elif isinstance(error, APIConnectionError):
            return True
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
        node's own hint for a missing model: a dedicated deployment's host
        serves only its model. It is asked for only after the base's retries
        are spent. An error that is not an answer from the API keeps the
        base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        mapped = self.first_use_error(error, 'GMI Cloud', 'GMI Cloud', model_fix=_MODEL_FIX)
        return mapped or super().map_exception(error)
