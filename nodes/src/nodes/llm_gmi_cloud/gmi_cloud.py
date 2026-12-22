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
from openai import RateLimitError, APIConnectionError, DefaultHttpxClient
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.provider_errors import first_use_error
from openai import DefaultAsyncHttpxClient
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI


#: Where to fix a model the endpoint does not serve: the node's Model, or the host its connection chose.
_MODEL_FIX = (
    "check the node's Model, and that the endpoint host of the connection chosen for this node "
    'in Agent Connections serves it'
)


def gmi_url(deployment: str) -> str:
    """Return the API URL of a GMI Cloud endpoint host (``api``, the serverless API, or a deployment's)."""
    return f'https://{deployment}.gmi-serving.com/v1'


class Chat(ChatBase):
    """
    Create a GMI Cloud chat bot via GMI Cloud's OpenAI-compatible API.

    One ``ChatOpenAI`` on the connection's endpoint host, built from its key;
    the model, its output window and the temperature its model accepts are
    the call's (``call_kwargs``).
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
        from ai.common.utils.outbound import httpx_kwargs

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

            # One client for every call: the connection names the one endpoint
            # host, and each request binds its model, max_tokens and the temperature
            # its model accepts; a stream asks for its usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                base_url=gmi_url(deployment),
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

        The sentence is ``ai.common.provider_errors.first_use_error``'s: a
        refused key, a model that does not exist, an unreachable / timed-out /
        TLS-refused API, a rate limit, or any other answer named by its HTTP
        status; every answer but a 401 adds the provider's own message,
        sanitized; never a host, URL or key. A missing model's hint names
        the connection's endpoint host too: a dedicated deployment serves
        only its own models. It is asked for only after the base's retries
        are spent. An error that is not an answer from the API keeps the
        base's handling.

        Args:
            error: The exception the call raised.

        Returns:
            A ``ValueError`` with the sentence, caused by ``error``; else what
            ``ChatBase.map_exception`` returns.
        """
        mapped = first_use_error(error, 'GMI Cloud', 'GMI Cloud', model_fix=_MODEL_FIX)
        return mapped or super().map_exception(error)

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values, the temperature its model accepts included.

        A resold model whose vendor fixes its temperature (OpenAI's reasoning
        models, Claude from 4.7 on) pins ``fixedTemperature`` on its branch, so
        its requests carry none. Every other model gets 0.

        Returns:
            dict: ``model`` and ``max_tokens`` of the call, and its ``temperature`` unless the model fixes it.
        """
        return {**super().call_kwargs(), **self.temperature_kwargs(0)}
