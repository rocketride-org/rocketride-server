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
Gemini Vision binding for the ChatLLM.

The node's IGlobal fetches its ``google`` connection (API key mode) when the
pipeline starts and hands the Gemini API key to this chat, which talks to the
Gemini API with google-genai.
"""

import os
import time
import base64
from depends import depends  # type: ignore
from typing import Any, Dict
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.utils import close_async_client
from rocketlib import warning

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)


from google import genai
from google.genai.types import Part, Content

#: How long a call waits for its worker thread, in seconds.
_HARD_TIMEOUT = 30

#: Each request's own limit, in milliseconds (HttpOptions.timeout): a call that gave
#: up on its worker after _HARD_TIMEOUT waits this long more for the request to end.
_REQUEST_TIMEOUT_MS = 35_000

#: The Gemini API, named so the engine's environment (GOOGLE_GEMINI_BASE_URL) cannot send the key elsewhere.
#: The client arguments here are added to the ones :func:`_http_options` builds from the outbound setting
#: (a test adds its transport here); a node never reads a proxy, CA bundle or .netrc from the environment
HTTP_OPTIONS = {
    'base_url': 'https://generativelanguage.googleapis.com/',
    'client_args': {},
    'async_client_args': {},
}


def _http_options() -> dict:
    """
    The SDK's options for one client: the API by name, and both its clients' trust and proxy from the outbound setting.

    The sync client is an httpx one: ``trust_env`` off and ``verify`` True, as before, with the operator's
    CA as a context beside certifi's roots and the proxy when the install names them. The async path is the
    SDK's aiohttp session when aiohttp is installed, else an httpx one: ``ssl`` is the CA context aiohttp
    verifies with (certifi's roots, as before, with the operator's CA beside them; without one the SDK builds
    it from SSL_CERT_FILE / SSL_CERT_DIR), and ``proxy`` the operator's proxy URL, a string both take.
    """
    # deferred: an engine-path import (a test may stand in for ai while the node loads)
    from ai.common.utils.outbound import aiohttp_kwargs, httpx_kwargs

    sync = {**httpx_kwargs(verify=True), **HTTP_OPTIONS['client_args']}
    asynchronous = {**httpx_kwargs(verify=True), **aiohttp_kwargs(), **HTTP_OPTIONS['async_client_args']}
    return {**HTTP_OPTIONS, 'client_args': sync, 'async_client_args': asynchronous}


class Chat(ChatBase):
    """
    Google Gemini Vision chat for general-purpose image analysis.

    The model and its context window are the call's (``self.call``, which
    ``ChatBase.calling`` publishes for the request): one chat serves every
    call of its control.
    """

    _client: genai.Client

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], process: Any, apikey: str):
        """
        Initialize the Gemini Vision chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            process: The IGlobal's ``self.process``.
            apikey: The Gemini API key of the node's Google connection (API key mode), fetched by the IGlobal.
        """
        super().__init__(provider, connConfig, bag)

        # The IGlobal's self.process: each request's inference thread is started through it
        self._process = process

        try:
            self._api_key = apikey
            self._client = self._genai_client()
        except Exception as e:
            raise ValueError(f'Failed to initialize Google AI client: {e!s}') from e

    def _genai_client(self) -> genai.Client:
        """
        Build a google-genai client from the connection's key.

        Each request is bounded at _REQUEST_TIMEOUT_MS. google-genai sends
        HttpOptions.timeout with every request (none by default, which httpx
        takes as no limit). A call that gives up on its worker thread after
        _HARD_TIMEOUT closes the attempt's client, which does not wake a
        blocked request, and waits for the request to end on this limit.

        Returns:
            The client.
        """
        return genai.Client(
            api_key=self._api_key, vertexai=False, http_options={**_http_options(), 'timeout': _REQUEST_TIMEOUT_MS}
        )

    def close(self) -> None:
        """Close the google-genai client the chat opened: its sync HTTP client, then its async one."""
        self._client.close()
        close_async_client(self._client.aio)

    def getTokens(self, value: str) -> int:
        """Approximate token count (4 chars per token heuristic)."""
        if not value.strip():
            return 0
        return len(value) // 4

    def _format_user_error(self, error_msg: str) -> str:
        """Convert API error messages to user-friendly format."""
        error_lower = error_msg.lower()
        if any(p in error_lower for p in ['unauthorized', 'invalid api key', 'authentication', 'api_key']):
            return "Authentication failed. Please check the Gemini API key of the node's Google connection."
        if any(p in error_lower for p in ['rate limit', 'too many requests', '429', 'quota']):
            return 'Rate limit exceeded. Please wait a moment before trying again.'
        if any(p in error_lower for p in ['billing', 'insufficient', 'credits']):
            return 'API quota exceeded or billing issue. Please check your Google AI account status.'
        if any(p in error_lower for p in ['invalid input', 'bad request', '400']):
            return 'Invalid input. Please check your image format and prompt.'
        if any(p in error_lower for p in ['model not found', 'unavailable', 'not supported']):
            return f"Model '{self.call.model}' is currently unavailable. Please try a different model."
        if any(p in error_lower for p in ['timeout', 'timed out']):
            return 'Request timed out. Please try again.'
        if any(p in error_lower for p in ['content policy', 'safety', 'blocked']):
            return 'Image was blocked by safety filters. Please try a different image.'
        if any(p in error_lower for p in ['internal server error', '500', '502', '503', '504']):
            return 'Google AI vision service is temporarily unavailable. Please try again later.'
        return f'Google AI error: {error_msg}'

    def _shouldRetry(self, error: Exception) -> bool:
        """Determine if an error is retryable."""
        error_msg = str(error).lower()
        retryable = [
            'timeout',
            'timed out',
            'connection',
            '500',
            '502',
            '503',
            '504',
            'internal server error',
            'service unavailable',
        ]
        return any(p in error_msg for p in retryable)

    def chat(self, question: Question) -> Answer:
        """Send an image to Gemini Vision and get the response.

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

        # Parse the data URL once outside the retry loop
        try:
            header, b64_data = image_data.split(',', 1)
            mime_type = header.split(':')[1].split(';')[0]
            image_bytes = base64.b64decode(b64_data)
        except (ValueError, IndexError, base64.binascii.Error) as e:
            raise ValueError('Malformed image data URL. Expected format: data:<mime>;base64,<data>') from e

        # Build request contents once (deterministic, no need to rebuild per retry)
        contents = [
            Content(
                role='user',
                parts=[
                    Part.from_bytes(data=image_bytes, mime_type=mime_type),
                    Part.from_text(text=prompt_text),
                ],
            )
        ]

        # The call's output cap (the model branch's modelOutputTokens)
        generate_config: Dict[str, Any] = {'max_output_tokens': self.call.output_tokens}
        if system_prompt:
            generate_config['system_instruction'] = system_prompt

        # The call's model, read once here before the inference thread starts
        model = self.call.model

        hard_timeout = _HARD_TIMEOUT

        for attempt in range(max_retries + 1):
            try:
                result = [None]
                exc = [None]
                still_out = False

                def _invoke(client, result, exc):
                    # The attempt's client and slots come in as arguments: a closure would read
                    # the loop's names, which the retry rebinds before a request given up on ends
                    try:
                        # Both its HTTP clients, the sync one (by the with) and the async one,
                        # are closed here when the request ends
                        with client:
                            try:
                                result[0] = client.models.generate_content(
                                    model=model,
                                    contents=contents,
                                    config=generate_config if generate_config else None,
                                )
                            finally:
                                close_async_client(client.aio)
                    except Exception as e:
                        exc[0] = e

                # Fresh SDK client per attempt, so concurrent calls from multiple threads share no SDK state
                client = self._genai_client()
                try:
                    t = self._process.thread(_invoke, client, result, exc, daemon=True)
                except BaseException:
                    # No thread owns the client, so nothing else would close it
                    client.close()
                    close_async_client(client.aio)
                    raise
                t.join(timeout=hard_timeout)
                if t.is_alive():
                    # close() does not wake a blocked sync request: wait for it to end on its own
                    # limit, and retry only once it has, so a retry never overlaps it
                    client.close()
                    close_async_client(client.aio)
                    t.join(timeout=_REQUEST_TIMEOUT_MS / 1000)
                    still_out = t.is_alive()
                    warning(
                        f'Gemini Vision: inference timed out after {hard_timeout}s (attempt {attempt + 1}/{max_retries + 1}); '
                        + ('its request is still out, not retrying' if still_out else 'its request has ended')
                    )
                    raise TimeoutError(f'Vision inference timed out after {hard_timeout}s (attempt {attempt + 1})')
                if exc[0]:
                    raise exc[0]

                answer = Answer(expectJson=question.expectJson)
                answer.setAnswer(result[0].text)
                return answer
            except Exception as e:
                last_error = e
                # Don't spin on repeated timeouts — a second 30s wait is enough.
                if isinstance(e, TimeoutError) and (attempt >= 1 or still_out):
                    break
                if attempt < max_retries and self._shouldRetry(e):
                    delay = base_delay * (2**attempt)
                    time.sleep(delay)
                    continue
                break

        user_friendly_error = self._format_user_error(str(last_error))
        raise Exception(user_friendly_error) from last_error
