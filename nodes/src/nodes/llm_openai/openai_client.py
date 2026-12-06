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
"""

from typing import Any, Dict
from ai.common.chat import ChatBase
from ai.common.config import Config
from ai.common.model_gateway import (
    close_http_clients,
    hosted_http_clients,
    hosted_output_tokens,
    resolve_openai_credentials,
)
from langchain_openai import ChatOpenAI
from openai import OpenAI, APIError, AuthenticationError, RateLimitError, APIConnectionError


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
    """

    # Reasoning-capable models route through the OpenAI Responses API so we can
    # stream the reasoning summary as well as the answer.
    SUPPORTS_REASONING_STREAMING = True
    SUPPORTS_NATIVE_TOOLS = True
    _responses_llm = None
    _http_clients: Dict[str, Any] = {}

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any]):
        """
        Initialize the OpenAI chat bot.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # Get the nodes configuration
        config = Config.getNodeConfig(provider, connConfig)

        # The node's own key, or on a hosted engine with no key, the run's hosted
        # models pass. Every client below gets the same key and base URL. On the
        # pass, the clients keep to the run's limits, and the SDK sends a call
        # once: the backend charges each request it takes.
        credentials = resolve_openai_credentials(provider, config.get('apikey'))
        apikey = credentials.apikey
        self._apikey = apikey
        self._hosted_models = credentials.hosted
        self._client_kwargs = {'api_key': apikey}
        if credentials.base_url:
            self._client_kwargs['base_url'] = credentials.base_url
        if credentials.hosted:
            self._modelOutputTokens = hosted_output_tokens(provider, self._modelOutputTokens, credentials.gateway)
            if self._modelOutputTokens == credentials.gateway.max_output_tokens:
                # At the pass's limit: a higher node limit would change nothing
                self._hosted_output_cap = self._modelOutputTokens
            self._http_clients = hosted_http_clients(credentials.gateway)
            self._client_kwargs['max_retries'] = 0

        # Reasoning models stream via the Responses API + max_completion_tokens.
        if self._is_reasoning:
            # Raw client for the Responses API path (reasoning models).
            self._raw_client = OpenAI(**self._client_kwargs, http_client=self._http_clients.get('http_client'))
            self._llm = ChatOpenAI(
                model=self._model,
                **self._client_kwargs,
                **self._http_clients,
                model_kwargs={'max_completion_tokens': self._modelOutputTokens},
            )
        else:
            self._raw_client = None
            self._llm = ChatOpenAI(
                model=self._model,
                **self._client_kwargs,
                **self._http_clients,
                temperature=config['temperature'] if 'temperature' in config else 0,
                max_tokens=self._modelOutputTokens,
            )

        # Save our chat class into the bag
        bag['chat'] = self

    def _turn_llm(self) -> ChatOpenAI:
        # Reasoning models take turns on the Responses API, stateless (store=False), so their
        # encrypted reasoning rides back in the conversation between tool calls.
        if not self._is_reasoning:
            return self._llm
        if self._responses_llm is None:
            self._responses_llm = _ResponsesChatOpenAI(
                model=self._model,
                **self._client_kwargs,
                **self._http_clients,
                use_responses_api=True,
                max_tokens=self._modelOutputTokens,
                reasoning={'summary': 'auto'},
                include=['reasoning.encrypted_content'],
                store=False,
            )
        return self._responses_llm

    def close(self) -> None:
        """
        Close the HTTP clients built for the hosted models pass.
        """
        close_http_clients(self._http_clients)
        self._http_clients = {}

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.
        """
        # RateLimitError and APIConnectionError subclass APIError, so they are checked first
        if isinstance(error, AuthenticationError):
            return False
        elif isinstance(error, (RateLimitError, APIConnectionError)):
            # Hosted models send each request once: the backend charges each request it takes
            return not self._hosted_models
        elif isinstance(error, APIError):
            return False
        else:
            return False

    def map_exception(self, error):
        """
        Convert unfriendly openai exceptions to friendlier ones.
        """
        if isinstance(error, AuthenticationError):
            return ValueError('Invalid API key.')
        elif isinstance(error, RateLimitError):
            return ValueError('Rate limit exceeded. Please try again later.')
        elif isinstance(error, APIConnectionError):
            return ValueError('Failed to connect to the OpenAI API.')
        elif isinstance(error, APIError):
            return ValueError('An error occurred with the OpenAI API.')
        else:
            return super().map_exception(error)
