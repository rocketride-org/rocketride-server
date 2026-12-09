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

The node's IGlobal fetches its ``dashscope`` connection when the pipeline
starts and hands its key and region URL to this chat, which talks to that
region's OpenAI-compatible API.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI
from openai import APIError, AuthenticationError, RateLimitError, APIConnectionError, DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The path of DashScope's OpenAI-compatible API under a region's host.
DASHSCOPE_PATH = '/compatible-mode/v1'


class Chat(ChatBase):
    """
    Create a Qwen chat bot via DashScope's OpenAI-compatible API.

    One ``ChatOpenAI`` on the region's API, built from the connection's key;
    the model and its output window are the call's (``call_kwargs``).
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, url: str):
        """
        Initialize the Qwen chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's DashScope connection, fetched by the IGlobal.
            url: The connection's region host, such as https://dashscope-intl.aliyuncs.com.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import httpx_kwargs

        base_url = url.rstrip('/').removesuffix(DASHSCOPE_PATH) + DASHSCOPE_PATH
        if apikey:
            # Before any client holds the key: a key crossing a network unencrypted is refused, a server on this
            # machine excepted
            refuse_key_in_clear(base_url, sender='This Qwen connection', secret='its API key')

        # Init the base
        super().__init__(provider, connConfig, bag)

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

            # Get the llm using OpenAI-compatible endpoint: one for every call,
            # each request binds its model and max_tokens; a stream asks for its
            # usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                api_key=apikey,
                base_url=base_url,
                temperature=0,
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
