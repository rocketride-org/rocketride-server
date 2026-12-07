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

import os
import time
from depends import depends  # type: ignore
from typing import Any, Dict
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.egress_chat import EgressChat
from ai.egress.client import PLACEHOLDER_KEY, Credential
from ai.egress.sdk import sdk_http_client
from rocketlib import warning

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

import httpx
import openai as openai_sdk


class Chat(EgressChat, ChatBase):
    """
    OpenAI Vision chat for general-purpose image analysis.

    The model and its context window are the call's (``self.call``, which
    ``ChatBase.calling`` publishes for the request): one chat serves every
    call of its control. The chat holds no key: every request goes to the
    egress proxy for the node's connection with a placeholder key, and the
    proxy writes the connection's own key in.
    """

    def __init__(
        self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential, process: Any
    ):
        """
        Initialize the OpenAI Vision chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url``
                already ends in the type's ``/v1``.
            process: The IGlobal's ``self.process``.
        """
        super().__init__(provider, connConfig, bag)

        # The IGlobal's self.process: each request's inference thread is started through it
        self._process = process

        # The connection at the proxy. Each attempt builds its own egress
        # clients on it (see chat), so the chat keeps no client of its own
        self._credential = credential

    def _attempt_client(self) -> httpx.Client:
        """
        The egress client one attempt sends through: the sync client alone.

        The node calls the SDK synchronously on its worker thread, so an async
        client would only be built to be thrown away unclosed.

        Returns:
            A client with the proxy's hooks, which the attempt's thread closes.
        """
        return sdk_http_client(self._credential)

    def getTokens(self, value: str) -> int:
        """Approximate token count (4 chars per token heuristic)."""
        if not value.strip():
            return 0
        return len(value) // 4

    def _format_user_error(self, error_msg: str) -> str:
        """Convert API error messages to user-friendly format."""
        error_lower = error_msg.lower()
        if any(p in error_lower for p in ['authentication', 'invalid api key', 'incorrect api key', 'unauthorized']):
            return 'Authentication failed. Please check your OpenAI API key.'
        if any(p in error_lower for p in ['rate limit', 'too many requests', '429']):
            return 'Rate limit exceeded. Please wait a moment before trying again.'
        if any(p in error_lower for p in ['quota', 'billing', 'insufficient', 'credit']):
            return 'API quota exceeded or billing issue. Please check your OpenAI account status.'
        if any(p in error_lower for p in ['invalid request', 'bad request', '400']):
            return 'Invalid input. Please check your image format and prompt.'
        if any(p in error_lower for p in ['model not found', 'not found', '404']):
            return f"Model '{self.call.model}' not found. Please check the model name."
        if any(p in error_lower for p in ['timeout', 'timed out']):
            return 'Request timed out. Please try again.'
        if any(p in error_lower for p in ['server error', '500', '502', '503', '504']):
            return 'OpenAI API is temporarily unavailable. Please try again later.'
        return f'OpenAI error: {error_msg}'

    def _shouldRetry(self, error: Exception) -> bool:
        """Determine if an error is retryable."""
        # Use typed checks for OpenAI SDK exceptions first — more reliable than string matching
        if isinstance(error, openai_sdk.RateLimitError):
            return True
        if isinstance(error, openai_sdk.APIConnectionError):
            return True
        error_msg = str(error).lower()
        retryable = ['timeout', 'timed out', '500', '502', '503', '504', 'server error']
        return any(p in error_msg for p in retryable)

    def chat(self, question: Question) -> Answer:
        """Send an image to OpenAI Vision and get the response.

        Args:
            question: The call's question: its first question is the prompt (the call's
                ``settings.prompt``), its context carries the image.

        Returns:
            The model's answer.
        """
        max_retries = 1
        base_delay = 1.0
        last_error = None

        # The call's system prompt: every path into this chat (the lanes, ``ask``,
        # ``writeQuestions``) runs under ``calling``, so the call carries it
        system_prompt = self.call.settings.get('systemPrompt') or ''

        # The call's model, read once here before the inference thread starts
        model = self.call.model
        # and its output cap, sent as max_completion_tokens (reasoning models refuse max_tokens)
        max_tokens = self.call.output_tokens

        # Extract image data from context
        image_data = None
        prompt_text = ''
        for context_item in question.context:
            if context_item.startswith(('data:image/', 'data:application/')):
                image_data = context_item
                break

        if question.questions and len(question.questions) > 0:
            prompt_text = question.questions[0].text

        if not image_data:
            raise ValueError('No image provided. Please connect an image source to this node.')

        # Validate the data URL is well-formed before entering the retry loop
        try:
            _header, _ = image_data.split(',', 1)
            _header.split(':')[1].split(';')[0]  # ensure mime type segment exists
        except (ValueError, IndexError) as e:
            raise ValueError('Malformed image data URL. Expected format: data:<mime>;base64,<data>') from e

        hard_timeout = 30

        for attempt in range(max_retries + 1):
            try:
                result = [None]
                exc = [None]

                def _invoke():
                    # Fresh client per attempt, on an egress client of its own — avoids exhausting
                    # a shared HTTP connection pool when daemon threads from prior timed-out
                    # attempts are still running; the thread closes it when its request ends
                    http_client = self._attempt_client()
                    try:
                        client = openai_sdk.OpenAI(
                            base_url=self._credential.url,
                            api_key=PLACEHOLDER_KEY,
                            http_client=http_client,
                            max_retries=0,
                        )

                        content = [
                            {
                                'type': 'image_url',
                                'image_url': {
                                    'url': image_data,
                                    'detail': 'auto',
                                },
                            },
                            {'type': 'text', 'text': prompt_text},
                        ]

                        messages = []
                        if system_prompt:
                            messages.append({'role': 'system', 'content': system_prompt})
                        messages.append({'role': 'user', 'content': content})

                        result[0] = client.chat.completions.create(
                            model=model,
                            messages=messages,
                            max_completion_tokens=max_tokens,
                        )
                    except Exception as e:
                        exc[0] = e
                    finally:
                        http_client.close()

                t = self._process.thread(_invoke, daemon=True)
                t.join(timeout=hard_timeout)
                if t.is_alive():
                    warning(
                        f'OpenAI Vision: inference timed out after {hard_timeout}s (attempt {attempt + 1}/{max_retries + 1}) — daemon thread still running'
                    )
                    raise TimeoutError(f'Vision inference timed out after {hard_timeout}s (attempt {attempt + 1})')
                if exc[0]:
                    raise exc[0]

                response = result[0]
                if not response.choices:
                    raise ValueError('OpenAI returned an empty response')
                text = response.choices[0].message.content or ''
                answer = Answer(expectJson=question.expectJson)
                answer.setAnswer(text)
                return answer
            except Exception as e:
                last_error = e
                # Don't spin on repeated timeouts — a second 30s wait is enough.
                if isinstance(e, TimeoutError) and attempt >= 1:
                    break
                if attempt < max_retries and self._shouldRetry(e):
                    if isinstance(e, openai_sdk.RateLimitError):
                        # Respect the retry-after header; default to 60s if absent.
                        retry_after = 60
                        try:
                            retry_after = int(e.response.headers.get('retry-after', 60))
                        except Exception:
                            pass
                        warning(f'OpenAI Vision: rate limited — waiting {retry_after}s before retry')
                        time.sleep(retry_after)
                    else:
                        time.sleep(base_delay * (2**attempt))
                    continue
                break

        user_friendly_error = self._format_user_error(str(last_error))
        raise Exception(user_friendly_error) from last_error
