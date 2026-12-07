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

The node's IGlobal fetches its ``xai`` connection when the pipeline starts and
hands the key to this chat, which talks to xAI with LangChain's ``ChatXAI``.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from langchain_xai import ChatXAI


class Chat(ChatBase):
    """
    Create an XAI chat bot.

    One ``ChatXAI`` built from the connection's key; the model and its output
    window are the call's (``call_kwargs``).
    """

    _llm: ChatXAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the XAI chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's xAI connection, fetched by the IGlobal.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # Get the llm: one for every call, each request binds its model and max_tokens;
        # a stream asks for its usage, so its tokens are counted
        self._llm = ChatXAI(model=UNBOUND_MODEL, api_key=apikey, temperature=0, stream_usage=True)

    def close(self) -> None:
        """Close the xAI client the chat opened."""
        client = getattr(self._llm, 'root_client', None)
        if client is not None:
            client.close()
