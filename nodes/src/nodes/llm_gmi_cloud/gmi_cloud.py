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

The node's IGlobal fetches its ``gmi`` connection when the pipeline starts and
hands its key and endpoint host to this chat, which talks to GMI Cloud's
OpenAI-compatible API: the serverless API (``api.gmi-serving.com``) or a
dedicated deployment's own host under ``gmi-serving.com``.
"""

from typing import Any, Dict
from openai import AuthenticationError, APIError, RateLimitError, APIConnectionError, DefaultHttpxClient
from ai.common.chat import ChatBase, UNBOUND_MODEL
from langchain_openai import ChatOpenAI


def gmi_url(deployment: str) -> str:
    """Return the API URL of a GMI Cloud endpoint host (``api``, the serverless API, or a deployment's)."""
    return f'https://{deployment}.gmi-serving.com/v1'


class Chat(ChatBase):
    """
    Create a GMI Cloud chat bot via GMI Cloud's OpenAI-compatible API.

    One ``ChatOpenAI`` on the connection's endpoint host, built from its key;
    the model and its output window are the call's (``call_kwargs``).
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, deployment: str):
        """
        Initialize the GMI Cloud chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag (read-only; the chat lives on the IGlobal).
            apikey: The key of the node's GMI Cloud connection, fetched by the IGlobal.
            deployment: The connection's endpoint host (``gmi_url``).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies

        super().__init__(provider, connConfig, bag)

        # The chat's own HTTP client, closed by close(): without one LangChain hands every
        # chat on the same URL one shared client.
        self._http_client = DefaultHttpxClient(trust_env=False, cookies=no_cookies())

        # One client for every call: the connection names the one endpoint
        # host, and each request binds its model and max_tokens; a stream asks
        # for its usage, so its tokens are counted
        self._llm = ChatOpenAI(
            model=UNBOUND_MODEL,
            base_url=gmi_url(deployment),
            api_key=apikey,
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
        if isinstance(error, RateLimitError):
            return True
        elif isinstance(error, APIConnectionError):
            return True
        else:
            return False

    def map_exception(self, error):
        """Convert GMI Cloud API exceptions to friendlier messages."""
        if isinstance(error, AuthenticationError):
            return ValueError('Invalid API key.')
        elif isinstance(error, RateLimitError):
            return ValueError(f'GMI Cloud rate limit: {error}')
        elif isinstance(error, APIConnectionError):
            return ValueError('Failed to connect to the GMI Cloud API.')
        elif isinstance(error, APIError):
            return ValueError(f'GMI Cloud API error: {error}')
        else:
            return super().map_exception(error)
