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
Zhipu AI GLM binding for the ChatLLM.

The node reaches the Z.ai API through the egress proxy, on the connection its
caller's levels chose (its service declares a ``zai`` credential). The
connection holds the key and the region (International, ``api.z.ai``, or China
mainland, ``open.bigmodel.cn``, each with its general API or its GLM Coding
Plan API), and the region's origin carries the API path. The chat's clients
are aimed at the connection's proxy URL with a placeholder key and send
``/chat/completions`` under it; the proxy appends that to the region's origin
and writes the connection's own key into each request.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import Credential
from langchain_openai import ChatOpenAI


class Chat(EgressChat, ChatBase):
    """
    Creates a Zhipu AI GLM chat bot.

    One ``ChatOpenAI`` aimed at the egress proxy for the node's connection;
    the model and its output window are the call's (``call_kwargs``), so one
    client serves every model. The chat holds no key: the proxy writes the
    connection's own in.

    No local <think>-block handling is needed: ChatBase._chat returns text
    through the shared LangChainAdapter, whose think-tag splitter already
    strips reasoning blocks (unterminated ones included) and routes them to
    the thinking lane. Do not re-add a local strip here. A reasoning model's
    stream goes through ``EgressChat.raw_openai_client``, on the same clients.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """Initialize the Zhipu AI GLM chat bot.

        Args:
            provider (str): Provider name
            connConfig (Dict[str, Any]): Node configuration
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)
            credential (Credential): The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url`` is
                the client's base, and the region's origin behind it carries
                the API path.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # The client sends to the proxy's URL for the connection, through the
        # two httpx clients EgressChat builds; the SDK requires a key, so it
        # gets a placeholder, which the proxy replaces with the connection's own
        self._egress_begin(credential)

        # Get the llm via the OpenAI-compatible client: one for every call,
        # each request binds its model and max_tokens
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what went wrong on a call in one sentence, and where to fix it.

        The sentence is the one every egress chat shows
        (``EgressChat.first_use_error``: the proxy's own refusal, a refused
        key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a refused key adds the provider's own
        message, sanitized; never a host, URL or key). It is
        asked for only after the base's retries are spent. An error that is
        not an answer from the API keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        return self.first_use_error(error, 'GLM (Z.ai)', 'Z.ai') or super().map_exception(error)
