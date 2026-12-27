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
Mistral AI vision binding for the ChatLLM.

The node's IGlobal fetches its ``mistral`` connection when the pipeline starts
and hands the key to this chat, which talks to Mistral AI with the Mistral SDK.
"""

import os
import time
from depends import depends  # type: ignore
from typing import Any, Dict, Tuple
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.llm_tools import stop_reason
from rocketlib import warning
from ai.common.egress_chat import sanitize_provider_message
from ai.common.util import ExplainedError
from ai.common.utils import close_async_client, no_cookies

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

import httpx2
from mistralai.client import Mistral

#: The Mistral API, named by the node as the other nodes name their provider's API
MISTRAL_API = 'https://api.mistral.ai'
from mistral_common.tokens.tokenizers.mistral import MistralTokenizer


class Chat(ChatBase):
    """
    Mistral Vision AI chat bot.

    The model and its context window are the call's (``self.call``, which
    ``ChatBase.calling`` publishes for the request): one chat serves every
    call of its control. The SDK client is model-agnostic; the tokenizer of
    each model is built once, in the chat's bounded keyed cache.
    """

    _client: Mistral

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the Mistral Vision chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's Mistral connection, fetched by the IGlobal.
        """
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

        # The SDK sends its own timeout with each request (300 s unless a call names one)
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

    def _tokenizer(self) -> MistralTokenizer:
        """Return the tokenizer of the call's model, built once per model."""
        model = self.call.model

        def build() -> MistralTokenizer:
            try:
                return MistralTokenizer.from_model(model, strict=True)
            except Exception:
                return MistralTokenizer.v3()

        return self._keyed_handle(('tokenizer', model), build)

    def _getModelTimeout(self, model: str) -> int:
        """Get the appropriate timeout for the specified vision model."""
        if 'large' in model:
            return 120
        elif 'medium' in model:
            return 90
        else:
            return 60

    def _validateImageInput(self, image_data: str) -> bool:
        """
        Tell whether an image input is one the node sends to Mistral.

        Only two forms are accepted: an ``http://`` or ``https://`` URL, which
        Mistral fetches (the engine never does), and a ``data:image/...`` or
        ``data:application/...`` URI. Anything else, a local file path or a
        ``file://`` URL included, is refused here, before any file-system
        call: whoever controls the input must not get the node to read a file
        the engine can read and upload it.
        """
        if not image_data or not image_data.strip():
            return False
        if image_data.startswith(('http://', 'https://')):
            return True
        if image_data.startswith('data:image/') or image_data.startswith('data:application/'):
            return True
        return False

    def _processImageInput(self, image_data: str) -> Dict[str, Any]:
        """
        Return the image input as Mistral's image part, passed through unchanged.

        Raises:
            ValueError: The input is not an http(s) URL or a data: URI. A
                local file path is not accepted, and is refused before any
                file-system call.
        """
        if not self._validateImageInput(image_data):
            raise ValueError(
                'Invalid image input: the image must be an http(s) URL or a data: URI; '
                'a local file path is not accepted.'
            )
        return {'type': 'image_url', 'image_url': image_data}

    def getTokens(self, value: str) -> int:
        """Count tokens using the official Mistral tokenizer SDK, for the call's model."""
        if not value.strip():
            return 0
        return len(self._tokenizer().encode(value))

    def _format_user_error(self, error_msg: str) -> str:
        """
        Word a failed call as one of this node's own sentences, chosen by the words of the provider's error.

        The provider's text only chooses the sentence and is never part of it: it can hold request
        ids, organization names or an echo of the key, and it is in the run log (``chat`` writes it
        there, sanitized). A sentence names at most the call's model.
        """
        error_lower = error_msg.lower()
        if any(phrase in error_lower for phrase in ['unauthorized', 'invalid api key', 'authentication']):
            return "Authentication failed. Please check the Mistral AI API key of the node's Mistral connection."
        if any(phrase in error_lower for phrase in ['rate limit', 'too many requests', '429']):
            return 'Rate limit exceeded. Please wait a moment before trying again.'
        if any(phrase in error_lower for phrase in ['quota', 'billing', 'insufficient', 'credits']):
            return 'API quota exceeded or billing issue. Please check your Mistral AI account status.'
        if any(phrase in error_lower for phrase in ['invalid input', 'bad request', '400']):
            return 'Invalid input provided. Please check your image format and prompt.'
        if any(phrase in error_lower for phrase in ['model not found', 'unavailable']):
            return f"The vision model '{self.call.model}' is currently unavailable. Please try a different model."
        if any(phrase in error_lower for phrase in ['image', 'vision', 'multimodal']):
            return 'Image processing error. Please check that your image is in a supported format (JPEG, PNG, GIF, WEBP) and under 10MB.'
        if any(phrase in error_lower for phrase in ['internal server error', '500', 'service unavailable']):
            return 'Mistral AI vision service is temporarily unavailable. Please try again later.'
        if any(phrase in error_lower for phrase in ['content policy', 'violation', 'inappropriate']):
            return "Image content violates Mistral AI's usage policies. Please use a different image."
        if any(phrase in error_lower for phrase in ['timeout', 'timed out']):
            return f'Vision request timed out. The {self.call.model} model may need more time - please try again.'
        if any(phrase in error_lower for phrase in ['connection', 'network', 'unreachable']):
            return 'Network connection issue. Please check your internet connection.'
        # Any other answer
        return 'Mistral Vision API error: the run log holds its message.'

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
            'service temporarily unavailable',
            'bad gateway',
        ]
        return any(phrase in error_msg for phrase in retryable_errors)

    def _getRetryConfig(self, model: str) -> Tuple[int, float]:
        """Get retry configuration based on vision model type."""
        if 'large' in model:
            return (3, 2.0)
        elif 'medium' in model:
            return (3, 1.5)
        else:
            return (3, 1.0)

    @staticmethod
    def _answer_text(content: Any) -> Any:
        """
        Return the answer a message's content holds.

        With reasoning on, Mistral answers a list of chunks: ``thinking`` chunks
        hold the reasoning trace and ``text`` chunks the answer. The answer is
        the text chunks alone, joined. Any other content is returned as it is.

        Args:
            content: The message's content: a string, or a list of chunks.

        Returns:
            The answer's text, or the content unchanged when it is not a list.
        """
        if not isinstance(content, list):
            return content
        return ''.join(chunk.text for chunk in content if getattr(chunk, 'type', None) == 'text')

    def chat(self, question: Question) -> Answer:
        """Send a vision request to Mistral AI and get the response.

        Args:
            question: The call's question: its first question is the prompt (the call's
                ``settings.prompt``), its context carries the image.

        Returns:
            The model's answer.
        """
        # The call's system prompt: every path into this chat (the lanes, ``ask``,
        # ``writeQuestions``) runs under ``calling``, so the call carries it
        system_prompt = self.call.settings.get('systemPrompt') or ''

        # The call's model, its output cap and its retry configuration
        model = self.call.model
        max_tokens = self.call.output_tokens
        max_retries, base_delay = self._getRetryConfig(model)
        last_error = None
        # Extract image data from context and prompt from questions
        image_data = None
        prompt_text = ''
        for context_item in question.context:
            if context_item.startswith('data:image/') or context_item.startswith('data:application/'):
                image_data = context_item
                break
        # Look for prompt in questions
        if question.questions and len(question.questions) > 0:
            prompt_text = question.questions[0].text

        # Validate image input
        if not image_data or not self._validateImageInput(image_data):
            raise ValueError(
                'Invalid image input: the image must be an http(s) URL or a data: URI; '
                'a local file path is not accepted.'
            )
        for attempt in range(max_retries + 1):
            try:
                # Process the image input
                image_content = self._processImageInput(image_data)
                # Create the messages with system role, user prompt, and image content
                messages = [
                    {'role': 'system', 'content': [{'type': 'text', 'text': system_prompt}]},
                    {'role': 'user', 'content': [{'type': 'text', 'text': prompt_text}, image_content]},
                ]
                api_params = {
                    'model': model,
                    'messages': messages,
                    'temperature': 0.0,
                    'max_tokens': max_tokens,
                }
                # A model whose branch names a reasoning effort is sent it; any other is sent none
                effort = self.call.settings.get('reasoningEffort')
                if effort:
                    api_params['reasoning_effort'] = effort
                chat_response = self._client.chat.complete(**api_params)
                # Create and return the answer: one item, stopped for the reason the reply gives
                choice = chat_response.choices[0]
                answer = Answer(expectJson=question.expectJson)
                answer.stopReason = stop_reason(getattr(choice, 'finish_reason', None), False)
                answer.setAnswer(self._answer_text(choice.message.content))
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

        # All retries failed or non-retryable error. The provider's words go to the run log alone,
        # sanitized: the caller is answered the node's sentence
        warning(
            f'Mistral Vision: the call failed ({type(last_error).__name__}): '
            f'{sanitize_provider_message(str(last_error))}'
        )
        # Not chained: the sentence is the whole error, and no traceback shows the SDK's raw one
        raise ExplainedError(self._format_user_error(str(last_error))) from None
