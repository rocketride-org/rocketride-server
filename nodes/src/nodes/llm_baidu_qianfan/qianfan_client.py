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

The node's IGlobal fetches its ``qianfan`` connection when the pipeline starts
and hands its key and region to this chat, which talks to that region's
OpenAI-compatible API.
"""

from typing import Any, Dict

from ai.common.chat import ChatBase, UNBOUND_MODEL
from langchain_openai import ChatOpenAI
from openai import APIConnectionError, APIError, AuthenticationError, DefaultHttpxClient, RateLimitError

#: The Qianfan API of each region of the ``qianfan`` type; a connection with no region is China's.
QIANFAN_URLS = {
    'china': 'https://qianfan.baidubce.com/v2',
    'global': 'https://api.baiduqianfan.ai/v1',
}


class Chat(ChatBase):
    """
    Create a Baidu Qianfan chat bot through Qianfan's OpenAI-compatible API.

    One ``ChatOpenAI`` on the region's API, built from the connection's key;
    the model and its output window are the call's (``call_kwargs``).
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, region: str):
        """
        Initialize the Baidu Qianfan chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's Qianfan connection, fetched by the IGlobal.
            region: The connection's region (``QIANFAN_URLS``).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies

        super().__init__(provider, connConfig, bag)

        # The chat's own HTTP client, closed by close(): without one LangChain hands every
        # chat on the same URL one shared client.
        self._http_client = DefaultHttpxClient(trust_env=False, cookies=no_cookies())

        # One client for every call: each request binds its model and max_tokens;
        # a stream asks for its usage, so its tokens are counted
        self._llm = ChatOpenAI(
            model=UNBOUND_MODEL,
            api_key=apikey,
            base_url=QIANFAN_URLS[region],
            temperature=0,
            stream_usage=True,
            http_client=self._http_client,
            openai_proxy=None,
        )

    def close(self) -> None:
        """Close the chat's own HTTP client, and nothing another chat shares."""
        self._http_client.close()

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

    def map_exception(self, error):
        """
        Convert provider exceptions to user-facing errors.
        """
        if isinstance(error, AuthenticationError):
            return ValueError('Baidu Qianfan API key is invalid or unauthorized.')
        elif isinstance(error, RateLimitError):
            return ValueError('Baidu Qianfan rate limit exceeded. Please try again later.')
        elif isinstance(error, APIConnectionError):
            return ValueError('Failed to connect to the Baidu Qianfan API.')
        elif isinstance(error, APIError):
            return ValueError('An error occurred with the Baidu Qianfan API.')
        else:
            return super().map_exception(error)
