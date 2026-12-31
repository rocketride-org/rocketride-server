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

The node's IGlobal fetches its ``google`` connection (API key mode) when the
pipeline starts and hands the Gemini API key to this chat, which talks to the
Gemini API with google-genai.

A question as text goes through ``_chat``; a question with tools or media (images, audio,
video, read once from the caller's ``.tmp`` by the shared code) goes through
``reply_items``, which sends the conversation as google-genai ``Content``: each medium as
inline bytes (``Part.from_bytes``), each tool call and result as a function call and
response, with the thought signatures Gemini asks to have back.
"""

import base64
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from ai.common.chat import ChatBase, note_finish
from ai.common.utils import close_async_client
from ai.common.llm_adapter import debug_usage_failure, report_llm_tokens
from ai.common.llm_tools import (
    ConversationMessage,
    MediaBlock,
    ToolNames,
    provider_tool_name,
    stop_reason,
    tool_specs,
)
from ai.common.schema import (
    Item,
    Question,
    ReasoningBlock,
    ReasoningItem,
    ReasoningValue,
    StopReason,
    TextBlock,
    TextItem,
    ToolCallBlock,
    ToolCallItem,
    ToolCallValue,
    ToolResultBlock,
)
from ai.common.util import ExplainedError
from ai.common.validation import sanitize_prompt
from nodes.core.gemini_http import http_options

from google import genai
from google.genai.types import Content, Part

#: The most bytes of media, all of a request's media together, the node sends inline. Google limits a request
#: with inline data to 20 MB in all, and states no limit of one medium: "Inline image data limits your total
#: request size (text prompts, system instructions, and inline bytes) to 20MB"
#: (aistudio.google.com/docs/image-understanding), "Maximum request size is 20 MB total (including prompts and
#: all files)" (aistudio.google.com/docs/audio); base64 makes the bytes a third larger, and Google's own CLI caps
#: inline inputs "at ~14 MB combined raw data per request (20 MB body with base64)"
#: (aistudio.google.com/docs/file-input-methods), which is the figure used here.
INLINE_MAX_BYTES = 14_000_000

#: Marks the reasoning state this node wrote, so another provider's is never sent to Gemini
_ORIGIN = 'gemini'

#: The signature Google documents for a function call Gemini did not write itself (a conversation begun on another
#: model): without one the API refuses the request (aistudio.google.com/docs/thought-signatures, FAQs)
_NO_SIGNATURE = b'skip_thought_signature_validator'


def _report_gemini_usage(response: Any, model: str, provider: str = 'gemini') -> None:
    """Report a ``generate_content`` response's usage on the four token counters.

    This node overrides ``_chat`` and sets no ``_llm``, so it never reaches
    ``LangChainAdapter`` — without this its tokens go uncounted. Gemini counts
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


class GeminiNoTextError(ExplainedError):
    """A response that carried no text: blocked, out of budget, or non-text only.

    Terminal, not transient. The API has answered — asking again sends the same
    prompt for the same verdict, and every retry is billed.

    An ``ExplainedError`` (a ``provider_error``): its sentence is the caller's
    ``error.message``, built only from the finish and block reasons, the API's
    own fixed names (``SAFETY``, ``MAX_TOKENS``, ...), never from free text.
    """


def _finish_name(response: Any) -> Optional[str]:
    """The first candidate's finish reason as the API names it (``STOP``, ``MAX_TOKENS``, ...); None for none."""
    candidates = getattr(response, 'candidates', None) or []
    raw = getattr(candidates[0], 'finish_reason', None) if candidates else None
    return str(getattr(raw, 'value', raw)) if raw else None


def _reply_text(response: Any) -> str:
    """
    The text of a ``generate_content`` response.

    ``.text`` is None (not '') when the candidate carried no text parts: safety-blocked,
    the token budget spent before any visible text (a thinking model can burn it all
    mid-thought), or non-text parts only. The API's own reasons are named rather than
    letting the None surface downstream as a token-counting crash that says nothing.

    Raises:
        GeminiNoTextError: The response carried no text.
    """
    text = response.text
    if text is None:
        candidates = getattr(response, 'candidates', None) or []
        finish = _finish_name(response) if candidates else 'no candidates'
        feedback = getattr(response, 'prompt_feedback', None)
        block = getattr(feedback, 'block_reason', None) if feedback else None
        detail = f'finish_reason={finish}'
        if block:
            detail += f', block_reason={getattr(block, "value", block)}'
        raise GeminiNoTextError(f'Gemini returned a response with no text ({detail})')
    return text


def _gemini_contents(messages: List[ConversationMessage]) -> List[Content]:
    """
    Encode the structured conversation as the ``Content`` list google-genai sends.

    The model's messages are role ``model``, every other one ``user``. Text is a text part;
    a medium (an image, audio clip or video the shared code read for this request) is its
    bytes inline, with its MIME type (``Part.from_bytes``); only a user message holds one.
    A tool call is a function call part under its thought signature (``_reply_items``), and a
    tool result the function response that names the call it answers.

    Args:
        messages: The user and assistant messages (``conversation``).

    Returns:
        One ``Content`` for each message.
    """
    contents: List[Content] = []
    # The provider name of each call: Gemini asks for it with the call's result
    called: Dict[str, str] = {}
    for message in messages:
        role = 'model' if message.role == 'assistant' else 'user'
        blocks = [TextBlock(text=message.content)] if isinstance(message.content, str) else message.content
        states = [b.state for b in blocks if isinstance(b, ReasoningBlock) and isinstance(b.state, dict)]
        signatures = {s.get('callId'): s.get('signature') for s in states if s.get('origin') == _ORIGIN}
        parts: List[Part] = []
        first_call = True
        for block in blocks:
            if isinstance(block, TextBlock):
                parts.append(Part.from_text(text=sanitize_prompt(block.text)))
            elif isinstance(block, MediaBlock):
                parts.append(Part.from_bytes(data=base64.b64decode(block.data), mime_type=block.mimeType))
            elif isinstance(block, ToolCallBlock):
                name = called[block.id] = provider_tool_name(block.name)
                # Arguments that were not a JSON object go back as none, as the shared codec sends them
                args = block.args if isinstance(block.args, dict) else {}
                part = Part(function_call={'id': block.id, 'name': name, 'args': args})
                if signatures.get(block.id):
                    part.thought_signature = base64.b64decode(signatures[block.id])
                elif first_call:
                    # Of a reply's calls Gemini signs the first alone, and refuses that one unsigned
                    part.thought_signature = _NO_SIGNATURE
                first_call = False
                parts.append(part)
            elif isinstance(block, ToolResultBlock):
                result = {'error' if block.isError else 'output': sanitize_prompt(block.content)}
                answer = {'id': block.callId, 'name': called.get(block.callId), 'response': result}
                parts.append(Part(function_response=answer))
        if signatures.get(None) and parts and parts[-1].text:
            parts[-1].thought_signature = base64.b64decode(signatures[None])
        if parts:
            contents.append(Content(role=role, parts=parts))
    return contents


def _reply_items(response: Any, names: ToolNames) -> List[Item]:
    """
    Read a ``generate_content`` response's parts as items, in their order.

    Gemini signs a part with its encrypted reasoning and asks for the signature back on
    that same part. It is kept as the state of a reasoning item ahead of the part's own
    item, naming the call it belongs to (none for text).

    Args:
        response: The SDK's response.
        names: The caller's tool names (``ToolNames``).

    Returns:
        The text, tool call and reasoning items; empty for a reply with none.
    """
    candidates = getattr(response, 'candidates', None) or []
    content = candidates[0].content if candidates else None
    items: List[Item] = []
    for part in (content.parts if content else None) or []:
        call = part.function_call
        call_id = (call.id or f'call_{uuid.uuid4().hex}') if call else None
        if part.thought_signature:
            signature = base64.b64encode(part.thought_signature).decode('ascii')
            state = {'origin': _ORIGIN, 'callId': call_id, 'signature': signature}
            items.append(ReasoningItem(value=ReasoningValue(state=state)))
        if call and call.name:
            value = ToolCallValue(id=call_id, name=names.caller(call.name), args=call.args or {})
            items.append(ToolCallItem(value=value))
        elif part.text and not part.thought:
            items.append(TextItem(value=part.text))
    return items


class Chat(ChatBase):
    """
    Google GenAI chat on the Gemini Developer API.

    This class provides a standardized interface for interacting with Google's Gemini
    models through the genai library. It inherits from ChatBase and implements
    the necessary methods for chat functionality.

    Attributes:
        _client (genai.Client): The Google GenAI client instance for API communication
    """

    # Tools reach Gemini as function declarations (reply_items)
    SUPPORTS_NATIVE_TOOLS = True

    _client: genai.Client

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """
        Initialize the Gemini chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag (read-only; the chat lives on the IGlobal).
            apikey: The Gemini API key of the node's Google connection (API key mode), fetched by the IGlobal.
        """
        super().__init__(provider, connConfig, bag)

        self._client = genai.Client(api_key=apikey, vertexai=False, http_options=http_options())

    def close(self) -> None:
        """Close the google-genai client the chat opened: its sync HTTP client, then its async one."""
        self._client.close()
        close_async_client(self._client.aio)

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

    def _request_config(self) -> Dict[str, Any]:
        """Return the request values of this call: its output limit, and its thinking level when one is set."""
        config: Dict[str, Any] = {'max_output_tokens': self.call.output_tokens}
        level = self.call.settings.get('thinking_level')
        # The 2.x models take a thinking budget and refuse a level
        if level and 'gemini-2' not in self.call.model:
            config['thinking_config'] = {'thinking_level': level}
        return config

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
        response = self._client.models.generate_content(model=model, contents=prompt, config=self._request_config())

        # Before the text check, deliberately: a response that carried no text
        # still burned tokens, and a safety block is exactly the run somebody
        # will be asking about when they look at the bill.
        _report_gemini_usage(response, model, self.usage_provider)

        # The answer's stop reason is the provider's (ChatBase.chat reads it)
        note_finish(_finish_name(response))
        return _reply_text(response)

    def media_request_limit(self) -> int:
        """
        Return the most bytes of media one request may carry: what fits Google's 20 MB request once base64-encoded.

        Google's limit is on the whole request, for images, audio and video alike; it
        states none of one medium, so each item keeps the shared limit
        (``media_input_limit``) and this total is the one that binds.

        Returns:
            ``INLINE_MAX_BYTES``.
        """
        return INLINE_MAX_BYTES

    def reply_items(
        self,
        question: Question,
        system: str,
        messages: List[ConversationMessage],
        on_chunk: Optional[Callable[[str], None]],
        on_reasoning_chunk: Optional[Callable[[str], None]],
    ) -> Tuple[List[Item], StopReason]:
        """
        Send a structured conversation (a question with tools or media) to Gemini and return the reply as items.

        Gemini is called through google-genai, so the conversation is encoded here
        (``_gemini_contents``) in place of the shared LangChain codec: the system prompt as
        ``system_instruction``, each message as a ``Content``, each tool as a function
        declaration. Not streamed, as the text path is not; the shared retry loop retries it
        and words its failure, as ``_chat``.

        Args:
            question: The question: its tools.
            system: The system prompt to send.
            messages: Its conversation (``conversation``), media already read.
            on_chunk: Unused: the reply is not streamed.
            on_reasoning_chunk: Unused: a thinking model's thoughts are not the answer.

        Returns:
            The reply's items in Gemini's order (``_reply_items``), and its stop reason.

        Raises:
            GeminiNoTextError: The reply carried neither text nor a tool call.
            InvalidTurn: Two tool names become one provider name.
        """
        call = self.call
        names = ToolNames.build(question.tools, messages)
        config = self._request_config()
        if question.tools:
            declarations = [
                {**{k: v for k, v in spec.items() if k != 'parameters'}, 'parameters_json_schema': spec['parameters']}
                for spec in tool_specs(question.tools)
            ]
            config['tools'] = [{'function_declarations': declarations}]
        if system.strip():
            config['system_instruction'] = sanitize_prompt(system)
        contents = _gemini_contents(messages)

        response = self._with_retries(
            lambda: self._client.models.generate_content(model=call.model, contents=contents, config=config)
        )
        _report_gemini_usage(response, call.model, self.usage_provider)

        items = _reply_items(response, names)
        has_calls = any(isinstance(item, ToolCallItem) for item in items)
        if not has_calls:
            # Refuses a reply with nothing in it, naming the API's reason
            _reply_text(response)
        if not question.tools:
            # Signatures serve a tool loop; an answer about media stays its text alone
            items = [item for item in items if not isinstance(item, ReasoningItem)]
        return items, stop_reason(_finish_name(response), has_calls)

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
