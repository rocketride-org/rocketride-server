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
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_xai import ChatXAI
from openai import DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The xAI API, named here so the engine's environment (XAI_API_BASE) cannot send the key elsewhere
XAI_API = 'https://api.x.ai/v1/'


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
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        # Init the base
        super().__init__(provider, connConfig, bag)

        # Every client is built inside the try: a chat that fails to build closes the
        # clients it built, as the engine calls no endGlobal after a failed start
        self._http_client = None
        self._http_async_client = None
        try:
            # The chat's own HTTP client, closed by close(): without one ChatXAI builds two
            # OpenAI clients, each with a transport of its own, and closes neither
            self._http_client = DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies())
            # Its own async client as well, for the SDK's async calls, which reads nothing from the
            # environment either; close() closes both clients
            self._http_async_client = DefaultAsyncHttpxClient(**httpx_kwargs(), cookies=no_cookies())

            # Get the llm: one for every call, each request binds its model and max_tokens;
            # a stream asks for its usage, so its tokens are counted
            self._llm = ChatXAI(
                model=UNBOUND_MODEL,
                api_key=apikey,
                xai_api_base=XAI_API,
                temperature=0,
                stream_usage=True,
                http_client=self._http_client,
                http_async_client=self._http_async_client,
            )
            # No organization, project or extra header from the engine's environment rides on the key
            openai_ignores_the_environment(self._llm)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """Close the chat's own HTTP clients, which ChatXAI's sync and async OpenAI clients send through."""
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
