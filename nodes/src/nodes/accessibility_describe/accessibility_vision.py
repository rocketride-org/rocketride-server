# =============================================================================
# MIT License
# Copyright (c) 2026 AltVision Team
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
Gemini Vision binding for accessibility scene descriptions.

The node's IGlobal fetches its ``google`` connection (API key mode) when the
pipeline starts and hands the Gemini API key to this chat, which talks to the
Gemini API with google-genai.
"""

import os
import time
import base64
from depends import depends  # type: ignore
from typing import Any
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.egress_chat import sanitize_provider_message
from ai.common.utils import close_async_client

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)


from google import genai
from google.genai.types import Part, Content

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


#: The cap on a reply of a model that answers without thinking first: the description the
#: default prompt asks for (under 150 words) fits well inside it
DESCRIPTION_TOKENS = 1024

# Hazard priority prompt modifiers
HAZARD_PROMPTS = {
    'high': '\n\nCRITICAL: You MUST lead with hazards. If no hazards exist, explicitly state the area appears safe.',
    'medium': '\n\nInclude any hazards you notice in their spatial context.',
    'low': '',
}

# Spatial format prompt modifiers
SPATIAL_PROMPTS = {
    'clock': "\n\nUse clock positions for spatial references (12 o'clock = straight ahead).",
    'relative': '\n\nUse relative directions (left, right, ahead, behind) for spatial references.',
    'both': '\n\nUse both clock positions and relative directions for spatial references.',
}


def system_prompt_for(settings: Any) -> str:
    """
    Compose one call's system instruction: its text plus the hazard and spatial modifiers.

    Args:
        settings: The call's settings (systemPrompt, prioritizeHazards, spatialFormat);
            the schema default of systemPrompt is the full accessibility prompt.

    Returns:
        The instruction sent with the request.
    """
    return (
        settings.systemPrompt
        + HAZARD_PROMPTS.get(settings.prioritizeHazards, '')
        + SPATIAL_PROMPTS.get(settings.spatialFormat, '')
    )


class AccessibilityVisionError(Exception):
    """Raised when accessibility vision analysis fails."""


class Chat(ChatBase):
    """Google Gemini Vision chat for accessibility scene descriptions."""

    _model: str = ''
    _client: genai.Client

    def __init__(self, provider: str, connConfig: Any, bag: dict[str, Any], apikey: str):
        """Initialize the Gemini Vision accessibility chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved config (defaults applied, flat): model,
                modelTotalTokens. The prompts and their modifiers are each
                call's (see ``system_prompt_for``; the question carries the prompt).
            bag: The endpoint's shared runtime state.
            apikey: The Gemini API key of the node's Google connection (API key mode), fetched by the IGlobal.
        """
        super().__init__(provider, connConfig, bag)
        config = connConfig

        self._model = config.model

        try:
            self._client = genai.Client(api_key=apikey, vertexai=False, http_options=_http_options())
        except Exception as e:
            # The SDK's text, sanitized: it is shown to the caller and logged. Not chained,
            # so no traceback shows the SDK's raw error
            raise ValueError(
                f'Failed to initialize Google AI client ({type(e).__name__}): {sanitize_provider_message(str(e))}'
            ) from None

        self._modelTotalTokens = config.modelTotalTokens

    def close(self) -> None:
        """Close the google-genai client the chat opened: its sync HTTP client, then its async one."""
        self._client.close()
        close_async_client(self._client.aio)

    def getTotalTokens(self) -> int:
        """Get the total token limit for the current model."""
        return self._modelTotalTokens

    def getTokens(self, value: str) -> int:
        """Approximate token count (4 chars per token heuristic)."""
        if not value.strip():
            return 0
        return len(value) // 4

    def _format_user_error(self, error_msg: str) -> str:
        """
        Convert API error messages to user-friendly format.

        A known case gets its fixed sentence; any other carries the provider's
        text sanitized (no URL, host or key, one bounded line), never raw: it
        reaches the caller and the log.
        """
        error_lower = error_msg.lower()
        if any(phrase in error_lower for phrase in ['unauthorized', 'invalid api key', 'authentication', 'api_key']):
            return "Authentication failed. Please check the Gemini API key of the node's Google connection."
        if any(phrase in error_lower for phrase in ['rate limit', 'too many requests', '429', 'quota']):
            return 'Rate limit exceeded. Please wait a moment before trying again.'
        if any(phrase in error_lower for phrase in ['invalid input', 'bad request', '400']):
            return 'Invalid input. Please check your image format and prompt.'
        if any(phrase in error_lower for phrase in ['model not found', 'unavailable', 'not supported']):
            return f"Model '{self._model}' is currently unavailable. Please try a different model."
        if any(phrase in error_lower for phrase in ['timeout', 'timed out']):
            return 'Request timed out. Please try again.'
        if any(phrase in error_lower for phrase in ['content policy', 'safety', 'blocked']):
            return 'Image was blocked by safety filters. Please try a different image.'
        return f'Google AI error: {sanitize_provider_message(error_msg)}'

    def _shouldRetry(self, error: Exception) -> bool:
        """Determine if an error is retryable."""
        error_msg = str(error).lower()
        retryable = ['timeout', 'connection', '500', '502', '503', '504', 'internal server error']
        return any(phrase in error_msg for phrase in retryable)

    def chat(self, question: Question, system_prompt: str = '') -> Answer:
        """Send an image to Gemini for accessibility-focused scene description.

        Args:
            question: The call's question: its first question is the prompt (the
                call's ``settings.prompt``), its context carries the image.
            system_prompt: The call's composed system instruction (``system_prompt_for``).

        Returns:
            The model's description.
        """
        max_retries = 3
        base_delay = 1.0
        last_error = None

        # Extract image data from context
        image_data = None
        prompt_text = ''
        if not question.context:
            raise ValueError('No image provided for accessibility description.')
        for context_item in question.context:
            if context_item.startswith(('data:image/', 'data:application/')):
                image_data = context_item
                break

        if question.questions:
            prompt_text = question.questions[0].text

        if not image_data:
            raise ValueError('No image provided for accessibility description.')

        # Parse the data URL outside the retry loop (deterministic)
        # Format: data:image/jpeg;base64,<data>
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

        # The reply's cap. A short description needs DESCRIPTION_TOKENS; a model that thinks first
        # (its branch's reasoning flag) spends its thinking from the same cap, so it gets its
        # declared output window (modelOutputTokens) to answer in after it thinks
        call = self.call
        max_output_tokens = call.output_tokens if call.reasoning else DESCRIPTION_TOKENS

        for attempt in range(max_retries + 1):
            try:
                response = self._client.models.generate_content(
                    model=self._model,
                    contents=contents,
                    config={
                        'system_instruction': system_prompt,
                        'temperature': 0.3,
                        'max_output_tokens': max_output_tokens,
                    },
                )

                answer = Answer(expectJson=question.expectJson)
                answer.setAnswer(response.text)
                return answer

            except Exception as e:
                last_error = e
                if attempt < max_retries and self._shouldRetry(e):
                    delay = base_delay * (2**attempt)
                    time.sleep(delay)
                    continue
                break

        # Not chained: the sanitized sentence is the whole error, and no traceback shows the SDK's raw one
        user_friendly_error = self._format_user_error(str(last_error))
        raise AccessibilityVisionError(user_friendly_error) from None
