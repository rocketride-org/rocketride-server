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
Kimi (Moonshot) binding for the ChatLLM.

The node's IGlobal fetches its ``moonshot`` connection when the pipeline
starts and hands its key and region to this chat, which talks to that
region's Moonshot AI API.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.provider_errors import first_use_error
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI
from openai import DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The Moonshot AI API of each region of the ``moonshot`` type; a connection with no region is International.
KIMI_URLS = {
    'global': 'https://api.moonshot.ai/v1',
    'china': 'https://api.moonshot.cn/v1',
    'kimi_code': 'https://api.kimi.com/coding/v1',
}

#: The model families whose temperature Moonshot fixes: a custom model id in one is sent none, as a catalog one is
FIXED_TEMPERATURE_FAMILIES = ('kimi-k2', 'kimi-k3')


class Chat(ChatBase):
    """
    Creates a Kimi (Moonshot) chat bot.

    One ``ChatOpenAI`` on the region's Moonshot AI API, built from the
    connection's key; the model, its output window and the temperature its
    model accepts are the call's (``call_kwargs``).
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, region: str):
        """Initialize the Kimi (Moonshot) chat bot.

        Args:
            provider (str): Provider name
            connConfig (Dict[str, Any]): Node configuration
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)
            apikey (str): The key of the node's Moonshot AI connection, fetched by the IGlobal.
            region (str): The connection's region (``KIMI_URLS``).
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        # Init the base
        super().__init__(provider, connConfig, bag)

        # The region's API, looked up before any client is built, so an unknown region
        # leaves nothing open
        base_url = KIMI_URLS.get(region)
        if base_url is None:
            raise ValueError(
                f'Kimi (Moonshot): the connection names the region {region!r}, which is none of '
                f'{", ".join(repr(name) for name in KIMI_URLS)}: '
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

            # Get the llm: one for every call, each request binds its model,
            # max_tokens and the temperature its model accepts; a stream asks for
            # its usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                base_url=base_url,
                api_key=apikey,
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

    def map_exception(self, error: Exception) -> Exception:
        """
        Name what went wrong on a call in one sentence, and where to fix it.

        The sentence is ``ai.common.provider_errors.first_use_error``'s: a
        refused key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a 401 adds the provider's own message,
        sanitized; never a host, URL or key. It is asked for only after the
        base's retries are spent. An error that is not an answer from the API
        keeps the base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        return first_use_error(error, 'Kimi (Moonshot)', 'Moonshot AI') or super().map_exception(error)

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values, the temperature its model accepts included.

        Moonshot fixes the temperature of the K3 and K2 reasoning models and
        refuses any other value; their branches pin ``fixedTemperature``, so
        their requests carry none. A custom model id in one of those families
        (``FIXED_TEMPERATURE_FAMILIES``) carries none either. Every other model
        gets 0 for repeatable pipeline output.

        Returns:
            dict: ``model`` and ``max_tokens`` of the call, and its ``temperature`` unless the model fixes it.
        """
        kwargs = super().call_kwargs()
        if str(kwargs['model']).startswith(FIXED_TEMPERATURE_FAMILIES):
            return kwargs
        return {**kwargs, **self.temperature_kwargs(0)}
