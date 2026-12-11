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
Mistral AI binding for the ChatLLM.

This node provides access to Mistral AI's advanced language models,
supporting a wide range of models from large (128K context) to small (32K context).

The node's IGlobal fetches its ``mistral`` connection when the pipeline starts
and hands the key to this chat, which talks to Mistral AI with the Mistral SDK.
"""

import os
import time
from depends import depends  # type: ignore

# Load the requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import Any, Dict, Tuple
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from rocketlib import warning
from ai.common.egress_chat import sanitize_provider_message
from ai.common.utils import close_async_client, no_cookies
from ai.common.llm_adapter import report_llm_tokens
from ai.common.validation import validate_prompt

import httpx2
from mistralai.client import Mistral

#: The Mistral API, named by the node as the other nodes name their provider's API
MISTRAL_API = 'https://api.mistral.ai'


def _report_mistral_usage(response: Any, model: str, provider: str = 'mistral') -> None:
    """Report a ``chat.complete`` response's usage on the token counters.

    This node overrides ``chat()`` and calls the Mistral SDK directly, so it never
    reaches ``LangChainAdapter`` — without this its tokens go uncounted. ``UsageInfo``
    carries no cache detail, so both cache counters stay at zero.
    """
    usage = getattr(response, 'usage', None)
    if usage is None:
        return
    # Passed through raw: report_llm_tokens coerces inside its own best-effort try, so a
    # non-numeric count is swallowed there rather than costing this turn its answer.
    report_llm_tokens(
        getattr(usage, 'prompt_tokens', None),
        getattr(usage, 'completion_tokens', None),
        model=model,
        provider=provider,
    )


class Chat(ChatBase):
    """
    Create a Mistral AI chat bot.
    """

    _client: Mistral

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the Mistral AI chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's Mistral connection, fetched by the IGlobal.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # The chat's own HTTP clients, sync and async, which read no proxy, CA or .netrc from the
        # environment (the SDK's own would, and it builds its async one even when given a sync one);
        # the SDK leaves a client it was given open, so close() closes both.
        # mistralai 3 is built on httpx2: its clients are httpx2 ones
        # deferred: an engine-path import (a test may stand in for ai while the node loads)
        from ai.common.utils.outbound import httpx_kwargs

        self._http_client = httpx2.Client(
            follow_redirects=True, **httpx_kwargs(system_default=True, proxy_type=httpx2.Proxy), cookies=no_cookies()
        )
        self._http_async_client = httpx2.AsyncClient(
            follow_redirects=True, **httpx_kwargs(system_default=True, proxy_type=httpx2.Proxy), cookies=no_cookies()
        )

        # Initialize the client with error handling
        try:
            self._client = Mistral(
                api_key=apikey,
                server_url=MISTRAL_API,
                client=self._http_client,
                async_client=self._http_async_client,
            )
            # Telemetry is the node's to decide, not the environment's: left alone, the SDK reads MISTRAL_SDK_TELEMETRY on
            # the first request and can send the key to the host MISTRAL_OTLP_TRACES_ENDPOINT names. False here is
            # read by mistralai/extra/observability/telemetry.py (getattr(sdk_config, "telemetry")) before the environment
            self._client.sdk_configuration.telemetry = False
        except Exception as e:
            self._close_http_clients()
            # The SDK's text, sanitized: it is shown to the caller and logged. Not chained,
            # so no traceback shows the SDK's raw error
            raise ValueError(
                f'Failed to initialize Mistral AI client ({type(e).__name__}): {sanitize_provider_message(str(e))}'
            ) from None

    def close(self) -> None:
        """Close the Mistral client the chat opened, and the HTTP clients it sends through; never raises."""
        # A client close that fails is logged by its type alone and the HTTP clients are still closed, as in
        # the other chats: the error that ended a failed start is the one that goes up
        try:
            client = getattr(self, '_client', None)
            if client is not None:
                client.__exit__(None, None, None)
        except Exception as e:
            warning(f'Closing the Mistral client failed: {type(e).__name__}')
        finally:
            self._close_http_clients()

    def _close_http_clients(self) -> None:
        """Close the chat's own sync and async HTTP clients; never raises."""
        # A sync close that fails is logged by its type alone and the async client is still
        # closed: the error that ended a failed start is the one that goes up
        try:
            self._http_client.close()
        except Exception as e:
            warning(f'Closing an HTTP client failed: {type(e).__name__}')
        finally:
            close_async_client(self._http_async_client)

    def _getModelTokens(self, configured_tokens: int | None) -> int:
        """Get the maximum token count for this call's model."""
        model_tokens = {
            # Premier Models - Latest and Most Capable
            'mistral-large-2411': 131072,  # 128K context
            'mistral-medium-2505': 131072,  # 128K context
            'mistral-small-latest': 131072,  # 128K context
            'magistral-medium-2506': 40960,  # 40K context for reasoning
            'codestral-2501': 262144,  # 256K context for code
            'devstral-medium-2507': 131072,  # 128K context for technical tasks
            # Latest Small Models - Good for RAG
            'mistral-small-2506': 131072,  # Latest small with 128K context
            'mistral-small-2503': 131072,  # Previous small with 128K context
            'mistral-small-2501': 32768,  # Base small with 32K context
            # Specialized Models
            'magistral-small-2506': 40960,  # Specialized reasoning model
            'devstral-small-2507': 131072,  # Code/technical model
            'devstral-small-2505': 131072,  # Legacy code/technical model
            'open-mistral-nemo': 131072,  # 128K context multilingual model
            # Edge Models - Fast Inference
            'ministral-8b-2410': 131072,  # 8B params, 128K context
            'ministral-3b-2410': 131072,  # 3B params, 128K context
        }

        # If tokens were configured explicitly, use that value
        if configured_tokens is not None:
            return configured_tokens

        # Otherwise use model-specific default, falling back to 32K if model unknown
        return model_tokens.get(self.call.model, 32768)

    def _getModelTimeout(self, model: str) -> int:
        """
        Get the appropriate timeout for the specified model.

        Some models require longer processing times.
        """
        if 'large' in model:
            return 120  # 2 minutes for large models
        elif 'medium' in model or 'magistral' in model:
            return 90  # 1.5 minutes for medium/magistral models
        else:
            return 60  # 1 minute for small models

    def getTotalTokens(self) -> int:
        """Get the total token limit for the current model."""
        return self._getModelTokens(self.call.settings.get('modelTotalTokens'))

    def getTokens(self, value: str) -> int:
        """
        Estimate token count for a given text string.

        Uses an improved estimate based on words and characters.
        """
        if not value.strip():
            return 0

        # Split into words and filter out empty strings
        words = [word for word in value.split() if word.strip()]
        word_count = len(words)

        if word_count == 0:
            return 0

        # Improved token estimation algorithm
        # Base estimate: 1.25 tokens per word for better accuracy
        base_tokens = word_count * 1.25

        # Adjust for punctuation and special characters
        punctuation_count = sum(1 for char in value if char in '.,!?;:"()[]{}')
        punctuation_adjustment = punctuation_count * 0.1

        # Adjust for longer words (more likely to be split into subwords)
        long_word_count = sum(1 for word in words if len(word) > 8)
        long_word_adjustment = long_word_count * 0.2

        # Calculate final estimate
        estimated_tokens = base_tokens + punctuation_adjustment + long_word_adjustment

        return max(1, int(round(estimated_tokens)))

    def _format_user_error(self, error_msg: str) -> str:
        """
        Convert API error messages to user-friendly format.
        """
        error_lower = error_msg.lower()

        # Authentication errors
        if any(phrase in error_lower for phrase in ['unauthorized', 'invalid api key', 'authentication']):
            return "Authentication failed. Please check the Mistral AI API key of the node's Mistral connection."

        # Rate limiting
        if any(phrase in error_lower for phrase in ['rate limit', 'too many requests', '429']):
            return 'Rate limit exceeded. Please wait a moment before trying again.'

        # Quota/billing issues
        if any(phrase in error_lower for phrase in ['quota', 'billing', 'insufficient', 'credits']):
            return 'API quota exceeded or billing issue. Please check your Mistral AI account status.'

        # Input validation errors
        if any(phrase in error_lower for phrase in ['invalid input', 'bad request', '400']):
            return 'Invalid input provided. Please check your question format.'

        # Model availability
        if any(phrase in error_lower for phrase in ['model not found', 'unavailable']):
            return f"The model '{self.call.model}' is currently unavailable. Please try a different model."

        # Server errors
        if any(phrase in error_lower for phrase in ['internal server error', '500', 'service unavailable']):
            return 'Mistral AI service is temporarily unavailable. Please try again later.'

        # Content policy violations
        if any(phrase in error_lower for phrase in ['content policy', 'violation', 'inappropriate']):
            return "Content violates Mistral AI's usage policies. Please rephrase appropriately."

        # Timeout errors
        if any(phrase in error_lower for phrase in ['timeout', 'timed out']):
            return f'Request timed out. The {self.call.model} model may need more time - please try again.'

        # Network errors
        if any(phrase in error_lower for phrase in ['connection', 'network', 'unreachable']):
            return 'Network connection issue. Please check your internet connection.'

        # Generic fallback
        # Any other answer: the provider's own text, as the shared sanitizer leaves it (no host, address or key)
        return f'Mistral AI API error: {sanitize_provider_message(error_msg)}'

    def _shouldRetry(self, error: Exception) -> bool:
        """Determine if an error is retryable."""
        error_msg = str(error).lower()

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
            'rate limit',
        ]

        return any(phrase in error_msg for phrase in retryable_errors)

    def _getRetryConfig(self, model: str) -> Tuple[int, float]:
        """Get retry configuration based on model type."""
        if 'large' in model:
            return (3, 2.0)  # 3 retries, 2 second base delay for large models
        elif 'medium' in model or 'magistral' in model:
            return (2, 1.5)  # 2 retries, 1.5 second base delay for medium models
        else:
            return (2, 1.0)  # 2 retries, 1 second base delay for small models

    def chat(self, question: Question) -> Answer:
        """Send a chat message to Mistral AI and get the response."""
        prompt = validate_prompt(question.getPrompt(), self.getTotalTokens(), self.getTokens)
        max_retries, base_delay = self._getRetryConfig(self.call.model)
        last_error = None

        for attempt in range(max_retries + 1):
            try:
                # Create the chat message
                messages = [{'role': 'user', 'content': prompt}]

                # Make the API call
                chat_response = self._client.chat.complete(
                    model=self.call.model,
                    messages=messages,
                    temperature=0.0,  # Using 0 for more deterministic responses
                    max_tokens=None,  # Let model decide based on content
                    random_seed=None,  # No fixed seed for variety
                )

                _report_mistral_usage(chat_response, self.call.model, self.usage_provider)

                # Create and return the answer
                answer = Answer(expectJson=question.expectJson)
                answer.setAnswer(chat_response.choices[0].message.content)
                return answer

            except Exception as e:
                last_error = e

                if attempt < max_retries and self._shouldRetry(e):
                    # Calculate delay with exponential backoff
                    delay = base_delay * (2**attempt)
                    time.sleep(delay)
                    continue
                else:
                    break

        # All retries failed or non-retryable error
        user_friendly_error = self._format_user_error(str(last_error))
        raise Exception(user_friendly_error)
