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
XAI binding for the ChatLLM.

The node reaches xAI through the egress proxy, on the connection its caller's
levels chose (its service declares an ``xai`` credential): the client is aimed
at the connection's proxy URL with a placeholder key, and the proxy writes the
connection's own key into each request.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import Credential
from langchain_xai import ChatXAI


class Chat(EgressChat, ChatBase):
    """
    Create an XAI chat bot.

    One ``ChatXAI`` aimed at the egress proxy for the node's connection; the
    model and its output window are the call's (``call_kwargs``). The chat
    holds no key: the proxy writes the connection's own in.
    """

    _llm: ChatXAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the XAI chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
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
        self._llm = ChatXAI(model=UNBOUND_MODEL, temperature=0, **self._chat_openai_kwargs())
