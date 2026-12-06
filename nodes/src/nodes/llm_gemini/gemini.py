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
Gemini binding for the ChatLLM.

The node reaches the Gemini API through the egress proxy, on the connection
its caller's levels chose (its service declares a ``gemini`` credential): the
google-genai client is aimed at the connection's proxy URL with a placeholder
key, and the proxy writes the connection's own key into each request.
"""

from typing import Any, Dict
from ai.common.chat import ChatBase
from ai.common.egress_chat import EgressChat
from ai.common.llm_adapter import debug_usage_failure, report_llm_tokens
from ai.egress.client import PLACEHOLDER_KEY, Credential
from google import genai


def _report_gemini_usage(response: Any, model: str, provider: str = 'gemini') -> None:
    """Report a ``generate_content`` response's usage on the four token counters.

    This node overrides ``_chat`` and sets no ``_llm``, so it never reaches
    ``LangChainAdapter`` — without this the provider bills zero. Gemini counts
    ``prompt_token_count`` with the cached prefix included, so the cache is subtracted
    back out to keep the counters disjoint; ``thoughts_token_count`` is reasoning, which
    Google bills at the output rate.
    """
    um = getattr(response, 'usage_metadata', None)
    if um is None:
        return

    def _n(field: str) -> int:
        return int(getattr(um, field, 0) or 0)

    # Best-effort: this runs on a response the user already paid for, and the caller is
    # a retry loop that would read a raise as a provider error and lose the answer.
    try:
        cache_read = _n('cached_content_token_count')
        fresh_input = max(0, _n('prompt_token_count') - cache_read)
        output = _n('candidates_token_count') + _n('thoughts_token_count')
    except Exception as exc:
        debug_usage_failure(exc)
        return
    report_llm_tokens(fresh_input, output, model=model, provider=provider, cache_read_tokens=cache_read)


class GeminiNoTextError(Exception):
    """A response that carried no text: blocked, out of budget, or non-text only.

    Terminal, not transient. The API has answered — asking again sends the same
    prompt for the same verdict, and every retry is billed.
    """


class Chat(EgressChat, ChatBase):
    """
    Google GenAI chat on the Gemini Developer API.

    This class provides a standardized interface for interacting with Google's Gemini
    models through the genai library. It inherits from ChatBase and implements
    the necessary methods for chat functionality. The chat holds no key: the
    proxy writes the connection's own in.

    Attributes:
        _client (genai.Client): The Google GenAI client instance for API communication
    """

    _client: genai.Client

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the Gemini chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag (read-only; the chat lives on the IGlobal).
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal).
        """
        super().__init__(provider, connConfig, bag)

        # The client sends to the proxy's URL for the connection, through the
        # two httpx clients (EgressChat), which google-genai uses as given and
        # never closes. The SDK requires a key and sends it as x-goog-api-key,
        # where the type places the connection's: it gets a placeholder, which
        # the proxy replaces. No timeout is set on the clients: google-genai
        # sends its own with each request (HttpOptions.timeout, none by default),
        # as it did before the proxy. vertexai=False: the connection is the
        # Gemini Developer API, whatever GOOGLE_GENAI_USE_VERTEXAI says
        self._egress_begin(credential)
        self._client = genai.Client(
            vertexai=False,
            api_key=PLACEHOLDER_KEY,
            http_options={
                'base_url': credential.url,
                'httpx_client': self._http_client,
                'httpx_async_client': self._http_async_client,
            },
        )

    def getTokens(self, value: str | None) -> int:
        """
        Estimate the number of tokens in a given text string.

        This is a simplified token estimation that assumes approximately 0.75 tokens
        per word. For more accurate token counting, consider using the model's
        built-in tokenizer if available.

        Args:
            value (str | None): The text string to estimate tokens for. None is
                accepted and counts as nothing: `.text` is None for a response
                that carried no text parts, and token accounting must not be
                the place that discovers it.

        Returns:
            int: Estimated number of tokens

        Note:
            This is an approximation. Different models may have different
            tokenization schemes. For production use, consider using the
            model's native token counting method if available.
        """
        # None or empty means nothing to count. The SDK hands back None (not
        # '') for a response with no text parts, and token accounting must not
        # be the place that discovers it.
        if not value:
            return 0
        # Simple approximation: ~0.75 tokens per word
        word_count = len(value.split())
        return int(word_count / 0.75)

    def _chat(self, prompt: str) -> str:
        """
        Send a chat prompt to the Gemini model and return the response.

        This method handles the core chat functionality by sending the prompt
        to the configured Gemini model and returning the generated text response.

        Args:
            prompt (str): The user's input prompt/message

        Returns:
            str: The model's text response

        Raises:
            Exception: If the API call fails or returns an error
            AttributeError: If the model is not properly configured

        Note:
            The model and the output limit are the call's (self.call), sent per request.
            The model should be a valid Gemini model identifier (e.g., 'gemini-pro').
        """
        # Generate content on the call's model, capped at the call's output limit
        call = self.call
        model = call.model
        response = self._client.models.generate_content(
            model=model, contents=prompt, config={'max_output_tokens': call.output_tokens}
        )

        # Before the text check, deliberately: a response that carried no text
        # still burned tokens, and a safety block is exactly the run somebody
        # will be asking about when they look at the bill.
        _report_gemini_usage(response, model, self.usage_provider)

        # `.text` is None (not '') when the candidate carried no text parts:
        # safety-blocked, the token budget spent before any visible text (a
        # thinking model can burn it all mid-thought), or non-text parts only.
        # Name the API's own reasons rather than letting the None surface
        # downstream as a token-counting crash that says nothing.
        text = response.text
        if text is None:
            candidates = getattr(response, 'candidates', None) or []
            finish = getattr(candidates[0], 'finish_reason', None) if candidates else 'no candidates'
            feedback = getattr(response, 'prompt_feedback', None)
            block = getattr(feedback, 'block_reason', None) if feedback else None
            detail = f'finish_reason={finish}'
            if block:
                detail += f', block_reason={block}'
            raise GeminiNoTextError(f'Gemini returned a response with no text ({detail})')
        return text

    def is_retryable_error(self, error: Exception) -> bool:
        """
        Never retry a text-free response.

        ChatBase treats an error it does not recognise as retryable, so without
        this a safety block would be re-sent — and re-billed — up to
        ``CONST_CHAT_MAX_RETRIES`` times for the same refusal.
        """
        if isinstance(error, GeminiNoTextError):
            return False
        return super().is_retryable_error(error)
