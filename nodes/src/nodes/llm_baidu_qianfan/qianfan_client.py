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
from ai.common.provider_errors import first_use_error
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI
from openai import APIConnectionError, APIError, AuthenticationError, DefaultHttpxClient, RateLimitError
from openai import DefaultAsyncHttpxClient

#: Where to fix a model the region does not serve: the node's Model, or the region its connection chose.
_MODEL_FIX = "check the node's Model, and the region of the connection chosen for this node in Agent Connections"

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
        from ai.common.utils.outbound import httpx_kwargs

        super().__init__(provider, connConfig, bag)

        # The region's API, looked up before any client is built, so an unknown region
        # leaves nothing open
        base_url = QIANFAN_URLS.get(region)
        if base_url is None:
            raise ValueError(
                f'Baidu Qianfan: the connection names the region {region!r}, which is neither '
                f'{" nor ".join(repr(name) for name in QIANFAN_URLS)}: '
                'check the connection chosen for this node in Agent Connections'
            )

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

            # One client for every call: each request binds its model and max_tokens;
            # a stream asks for its usage, so its tokens are counted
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

        The sentence is ``ai.common.provider_errors.first_use_error``'s: a
        refused key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a 401 adds the provider's own message,
        sanitized; never a host, URL or key. A missing model's hint names
        the connection's region too: each region serves its own models. It
        is asked for only after the base's retries are spent. An error that
        is not an answer from the API keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        mapped = first_use_error(error, 'Baidu Qianfan', 'Baidu Qianfan', model_fix=_MODEL_FIX)
        return mapped or super().map_exception(error)
