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
Perplexity AI node for the RocketRide Data Toolchain.

This node provides access to Perplexity AI's advanced language models
including sonar models with real-time web search capabilities.

The node's IGlobal fetches its ``perplexity`` connection when the pipeline
starts and hands the key to this chat, which talks to the Perplexity API.
"""

import os
import time
from depends import depends  # type: ignore

# Load the requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import Any, Dict
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase, UNBOUND_MODEL
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from ai.common.llm_adapter import report_usage_metadata
from ai.common.validation import validate_prompt
from langchain_openai import ChatOpenAI
from openai import DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The Perplexity API (OpenAI-compatible).
PERPLEXITY_URL = 'https://api.perplexity.ai'


class Chat(ChatBase):
    """
    Perplexity AI chat node with search-enhanced language models.

    One ``ChatOpenAI`` on the Perplexity API, built from the connection's key.
    """

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the Perplexity AI node.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's Perplexity connection, fetched by the IGlobal.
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
            # chat on the same URL one shared client.
            self._http_client = DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies())
            # Its own async client as well, for the SDK's async calls, which reads nothing from the
            # environment either; close() closes both clients
            self._http_async_client = DefaultAsyncHttpxClient(**httpx_kwargs(), cookies=no_cookies())

            # Initialize the language model with Perplexity API settings: one for
            # every call, each request binds its model, max_tokens and the timeout
            # its model needs; a stream asks for its usage, so its tokens are counted
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                api_key=apikey,
                base_url=PERPLEXITY_URL,
                temperature=0,
                max_retries=0,  # We handle retries ourselves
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

    def call_kwargs(self) -> Dict[str, Any]:
        """Return this call's request values, its model's timeout included (sent per request)."""
        kwargs = super().call_kwargs()
        kwargs['timeout'] = self._getModelTimeout(str(kwargs['model']))
        return kwargs

    def _getModelTokens(self, model: str) -> int:
        """
        Get the maximum token count for the specified model.
        """
        model_tokens = {
            'sonar-pro': 127072,
            'sonar': 127072,
            'sonar-reasoning-pro': 127072,
            'sonar-reasoning': 127072,
            'sonar-deep-research': 127072,
            'r1-1776': 128000,
        }
        return model_tokens.get(model, 127072)

    def _getModelTimeout(self, model: str) -> int:
        """
        Get the appropriate timeout for the specified model.

        Some models like sonar-deep-research require longer processing times.
        """
        if model == 'sonar-deep-research':
            return 180  # 3 minutes for deep research
        elif 'reasoning' in model:
            return 120  # 2 minutes for reasoning models
        else:
            return 60  # 1 minute for standard models

    def getTotalTokens(self) -> int:
        """Get the total token limit for the current model."""
        return self._getModelTokens(self.call.model)

    def getTokens(self, value: str) -> int:
        """
        Estimate token count for a given text string.

        Uses a simple word-based approximation: ~0.75 words per token.
        """
        return int(len(value.split()) / 0.75)

    def _format_user_error(self, error_msg: str) -> str:
        """
        Convert API error messages to user-friendly format.
        """
        error_lower = error_msg.lower()

        # Authentication errors
        if any(phrase in error_lower for phrase in ['unauthorized', 'invalid api key', 'authentication']):
            return "Authentication failed. Please check the API key of the node's Perplexity connection in Agent Connections."

        # Rate limiting
        if any(phrase in error_lower for phrase in ['rate limit', 'too many requests', '429']):
            return 'Rate limit exceeded. Please wait a moment before trying again or upgrade your Perplexity plan.'

        # Quota/billing issues
        if any(phrase in error_lower for phrase in ['quota', 'billing', 'insufficient', 'credits']):
            return 'API quota exceeded or billing issue. Please check your Perplexity account billing status.'

        # Input validation errors
        if any(phrase in error_lower for phrase in ['invalid input', 'bad request', '400']):
            return 'Invalid input provided. Please check your question format and try again.'

        # Model availability
        if any(phrase in error_lower for phrase in ['model not found', 'unavailable', 'not available']):
            return f"The model '{self.call.model}' is currently unavailable. Please try a different model or contact support."

        # Server errors
        if any(phrase in error_lower for phrase in ['internal server error', '500', 'service unavailable', '503']):
            return 'Perplexity service is temporarily unavailable. Please try again in a few moments.'

        # Content policy violations
        if any(phrase in error_lower for phrase in ['content policy', 'violation', 'inappropriate']):
            return "Content violates Perplexity's usage policies. Please rephrase your question appropriately."

        # Timeout errors
        if any(phrase in error_lower for phrase in ['timeout', 'timed out']):
            return f'Request timed out. The {self.call.model} model may need more time - please try again or use a faster model.'

        # Network errors
        if any(phrase in error_lower for phrase in ['connection', 'network', 'unreachable']):
            return 'Network connection issue. Please check your internet connection and try again.'

        # Generic fallback
        return f'Perplexity API error: {error_msg}. Please try again or contact support if the issue persists.'

    def _shouldRetry(self, error: Exception) -> bool:
        """Determine if an error is retryable."""
        error_msg = str(error).lower()

        # Retry on temporary network/server issues
        retryable_errors = [
            'timeout',
            'timed out',
            'connection',
            'network',
            '500',
            '502',
            '503',
            '504',
            'internal server error',
            'service unavailable',
            'bad gateway',
        ]

        return any(phrase in error_msg for phrase in retryable_errors)

    def _getRetryConfig(self, model: str) -> tuple[int, float]:
        """Get retry configuration for specific models."""
        if model == 'sonar-deep-research':
            return (3, 2.0)  # 3 retries, 2 second base delay for problematic model
        elif 'reasoning' in model:
            return (2, 1.5)  # 2 retries for reasoning models
        else:
            return (2, 1.0)  # Standard retry config

    def chat(self, question: Question) -> Answer:
        """Process a question and return an answer with retry logic."""
        prompt = validate_prompt(question.getPrompt(), self.call.total_tokens, self.getTokens)
        max_retries, base_delay = self._getRetryConfig(self.call.model)
        last_error = None
        # The call's values, bound once for every attempt
        llm = self.bound_llm()

        for attempt in range(max_retries + 1):  # +1 for initial attempt
            try:
                # Ask the model
                results = llm.invoke(prompt)

                # This override bypasses LangChainAdapter.collect(), the capture point that
                # meters every other provider, so report from here or the call is not counted.
                report_usage_metadata(getattr(results, 'usage_metadata', None), llm, provider=self.usage_provider)

                # Create and return the answer
                answer = Answer(expectJson=question.expectJson)
                answer.setAnswer(results.content)
                return answer

            except Exception as e:
                last_error = e

                # Check if we should retry
                if attempt < max_retries and self._shouldRetry(e):
                    # Calculate delay with exponential backoff
                    delay = base_delay * (2**attempt)
                    time.sleep(delay)
                    continue
                else:
                    # No more retries or non-retryable error
                    break

        # All retries failed, format and raise the error
        user_friendly_error = self._format_user_error(str(last_error))
        raise Exception(user_friendly_error)
