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

The node reaches the Gemini API through the egress proxy, on the connection
its caller's levels chose (its service declares a ``gemini`` credential): the
google-genai client is aimed at the connection's proxy URL with a placeholder
key, and the proxy writes the connection's own key into each request.
"""

import os
import time
import base64
from depends import depends  # type: ignore
from typing import Any
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.egress_chat import EgressChat
from ai.egress.client import PLACEHOLDER_KEY, Credential

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from google import genai
from google.genai.types import Part, Content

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


class Chat(EgressChat, ChatBase):
    """Google Gemini Vision chat for accessibility scene descriptions; it holds no key."""

    _model: str = ''
    _client: genai.Client

    def __init__(self, provider: str, connConfig: Any, bag: dict[str, Any], credential: Credential):
        """Initialize the Gemini Vision accessibility chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved config (defaults applied, flat): model,
                modelTotalTokens. The prompts and their modifiers are each
                call's (see ``system_prompt_for``; the question carries the prompt).
            bag: The endpoint's shared runtime state.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal).
        """
        super().__init__(provider, connConfig, bag)
        config = connConfig

        self._model = config.model

        # The client sends to the proxy's URL for the connection, through the
        # two httpx clients (EgressChat), which google-genai uses as given and
        # never closes. The SDK requires a key and sends it as x-goog-api-key,
        # where the type places the connection's: it gets a placeholder, which
        # the proxy replaces. No timeout is set on the clients: google-genai
        # sends its own with each request (HttpOptions.timeout, none by default),
        # as it did before the proxy. vertexai=False: the connection is the
        # Gemini Developer API, whatever GOOGLE_GENAI_USE_VERTEXAI says
        self._egress_begin(credential)
        try:
            self._client = genai.Client(
                vertexai=False,
                api_key=PLACEHOLDER_KEY,
                http_options={
                    'base_url': credential.url,
                    'httpx_client': self._http_client,
                    'httpx_async_client': self._http_async_client,
                },
            )
        except Exception as e:
            raise ValueError(f'Failed to initialize Google AI client: {e!s}') from e

        self._modelTotalTokens = config.modelTotalTokens

    def getTotalTokens(self) -> int:
        """Get the total token limit for the current model."""
        return self._modelTotalTokens

    def getTokens(self, value: str) -> int:
        """Approximate token count (4 chars per token heuristic)."""
        if not value.strip():
            return 0
        return len(value) // 4

    def _format_user_error(self, error_msg: str) -> str:
        """Convert API error messages to user-friendly format."""
        error_lower = error_msg.lower()
        if any(phrase in error_lower for phrase in ['unauthorized', 'invalid api key', 'authentication', 'api_key']):
            return "Authentication failed. Please check the Google AI API key of the node's Gemini connection."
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
        return f'Google AI error: {error_msg}'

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

        for attempt in range(max_retries + 1):
            try:
                response = self._client.models.generate_content(
                    model=self._model,
                    contents=contents,
                    config={
                        'system_instruction': system_prompt,
                        'temperature': 0.3,
                        'max_output_tokens': 1024,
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

        user_friendly_error = self._format_user_error(str(last_error))
        raise AccessibilityVisionError(user_friendly_error) from last_error
