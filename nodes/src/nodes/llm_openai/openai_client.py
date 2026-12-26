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
OpenAI binding for the ChatLLM.

The node's IGlobal fetches its ``openai`` connection when the pipeline starts
and hands the key to this chat, which talks to OpenAI with the OpenAI SDK.
"""

from typing import Any, Dict

from ai.common.chat import ChatBase, UNBOUND_MODEL
from rocketlib import warning
from ai.common.util import ExplainedError
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI
from openai import OpenAI, APIError, AuthenticationError, DefaultHttpxClient, RateLimitError, APIConnectionError
from openai import DefaultAsyncHttpxClient

#: The OpenAI API, named here so the engine's environment (OPENAI_BASE_URL, OPENAI_API_BASE) cannot send the key elsewhere
OPENAI_API = 'https://api.openai.com/v1'


class _ResponsesChatOpenAI(ChatOpenAI):
    """ChatOpenAI on the Responses API, for turns on reasoning models.

    LangChain forwards a stream_usage kwarg into Responses.create, which rejects it; the
    Responses stream reports usage on its own.
    """

    def _stream(self, *args, **kwargs):
        kwargs.pop('stream_usage', None)
        return super()._stream(*args, **kwargs)


class Chat(ChatBase):
    """
    Create an OpenAI chat bot.

    One ``ChatOpenAI`` and one raw ``OpenAI`` client, both built from the
    connection's key on the chat's own HTTP client; the model, its output
    window and the temperature are the call's (``call_kwargs``), so one chat
    serves every model.
    """

    # Reasoning-capable models route through the OpenAI Responses API so we can
    # stream the reasoning summary as well as the answer.
    SUPPORTS_REASONING_STREAMING = True
    SUPPORTS_NATIVE_TOOLS = True

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the OpenAI chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's OpenAI connection, fetched by the IGlobal.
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
            # The chat's own HTTP client, closed by close(): without one LangChain hands every
            # chat on the same URL one shared client. The async client the SDK takes for async
            # calls is the chat's own too, so it reads nothing from the environment either.
            self._http_client = DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies())
            self._http_async_client = DefaultAsyncHttpxClient(**httpx_kwargs(), cookies=no_cookies())

            # Raw client for the Responses API path (reasoning models), and the
            # LangChain object every other request binds its values onto. stream_usage is on:
            # LangChain turns it on by itself only when given no client and no base URL, and a
            # stream reports its token usage only when it is on.
            self._raw_client = openai_ignores_the_environment(
                OpenAI(api_key=apikey, base_url=OPENAI_API, http_client=self._http_client)
            )
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                api_key=apikey,
                base_url=OPENAI_API,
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
        """Close the chat's own HTTP clients, which every client of the chat sends through."""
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

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values.

        A reasoning model (the branch's ``reasoning`` constant) takes
        ``max_completion_tokens`` and no temperature; any other model takes
        ``max_tokens`` and the call's temperature.
        """
        call = self.call
        if call.reasoning:
            return {'model': call.model, 'max_completion_tokens': call.output_tokens}
        return {'model': call.model, 'max_tokens': call.output_tokens, 'temperature': call.settings['temperature']}

    def _turn_llm(self) -> ChatOpenAI:
        """
        Return the client a turn runs on: the Responses API for a reasoning model.

        Reasoning models take turns on the Responses API, stateless
        (store=False), so their encrypted reasoning rides back in the
        conversation between tool calls. One client serves every reasoning
        model: it is built from the same key on the chat's own HTTP client
        (closed by ``close``) and kept in the keyed cache, and the turn binds
        the call's model and output window (``call_kwargs``; the Responses
        payload takes ``max_completion_tokens`` as its ``max_output_tokens``).
        """
        if not self.call.reasoning:
            return self._llm

        def build() -> ChatOpenAI:
            llm = _ResponsesChatOpenAI(
                model=UNBOUND_MODEL,
                api_key=self._llm.openai_api_key,
                base_url=OPENAI_API,
                stream_usage=True,
                use_responses_api=True,
                reasoning={'summary': 'auto'},
                include=['reasoning.encrypted_content'],
                store=False,
                http_client=self._http_client,
                http_async_client=self._http_async_client,
                openai_proxy=None,
            )
            # Held to the node's own values, like the chat's other clients
            return openai_ignores_the_environment(llm)

        return self._keyed_handle('responses_turn', build)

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
        Word a failed openai call as one of this node's own sentences (``ExplainedError``), never the provider's text.

        A rate limit and a connection error are told apart before any other API error, which both are.
        """
        if isinstance(error, AuthenticationError):
            return ExplainedError('Invalid API key.')
        elif isinstance(error, RateLimitError):
            return ExplainedError('Rate limit exceeded. Please try again later.')
        elif isinstance(error, APIConnectionError):
            return ExplainedError('Failed to connect to the OpenAI API.')
        elif isinstance(error, APIError):
            return ExplainedError('An error occurred with the OpenAI API.')
        else:
            return super().map_exception(error)
