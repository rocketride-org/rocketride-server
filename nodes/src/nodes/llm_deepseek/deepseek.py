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
Deepseek binding for the ChatLLM.

The node's IGlobal fetches its ``deepseek`` connection when the pipeline
starts and hands the key to this chat, which talks to the DeepSeek API.
"""

from typing import Any, Dict, Optional, Type
from ai.common.chat import ChatBase, UNBOUND_MODEL
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment
from langchain_openai import ChatOpenAI
from openai import DefaultHttpxClient
from openai import DefaultAsyncHttpxClient

#: The DeepSeek API (OpenAI-compatible).
DEEPSEEK_URL = 'https://api.deepseek.com/v1'


def _keep_reasoning(message: Any, reasoning: Optional[str]) -> None:
    """Put a reply's (or a chunk's) reasoning ahead of its text, as a thinking block of its content.

    The index joins a stream's pieces into one block. The empty piece a stream opens with is
    kept: an empty string there would become an empty text ahead of the reasoning.
    """
    text = message.content
    if reasoning or (reasoning == '' and not text):
        block = {'type': 'thinking', 'thinking': reasoning, 'index': 0}
        message.content = [block, *([{'type': 'text', 'text': text}] if text else [])]


class _TurnChatOpenAI(ChatOpenAI):
    """ChatOpenAI for turns, which keeps DeepSeek's ``reasoning_content`` and output limit.

    LangChain drops the field both ways, and DeepSeek asks for it back on every later request
    with tools. A reply's reasoning becomes a thinking block of its content, which the
    conversation keeps, and a sent message's thinking block becomes the field again.
    """

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        out = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        choices = chunk.get('choices') or []
        if out is not None and choices:
            _keep_reasoning(out.message, (choices[0].get('delta') or {}).get('reasoning_content'))
        return out

    def _create_chat_result(self, response, generation_info=None):
        result = super()._create_chat_result(response, generation_info)
        choices = (response if isinstance(response, dict) else response.model_dump(warnings=False))['choices']
        for generation, choice in zip(result.generations, choices):
            _keep_reasoning(generation.message, choice['message'].get('reasoning_content'))
        return result

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        # LangChain renames the output limit to a field DeepSeek ignores, which cuts a reply at 8,192 tokens
        if 'max_completion_tokens' in payload:
            payload['max_tokens'] = payload.pop('max_completion_tokens')
        # At 0 an agent repeats the same reads, so only a request without tools is sent at 0, as a text call is
        if not payload.get('tools'):
            payload['temperature'] = 0
        for message, sent in zip(self._convert_input(input_).to_messages(), payload['messages']):
            if sent['role'] == 'assistant':
                # DeepSeek takes an assistant's words as one string, not a list of parts
                if isinstance(sent.get('content'), list):
                    sent['content'] = ''.join(p.get('text', '') for p in sent['content'] if isinstance(p, dict))
                blocks = message.content if isinstance(message.content, list) else []
                # Empty for a turn that has none (thinking off, another model's turn): left out,
                # DeepSeek refuses the request
                sent['reasoning_content'] = ''.join(
                    b['thinking'] for b in blocks if isinstance(b, dict) and b.get('type') == 'thinking'
                )
        return payload


class Chat(ChatBase):
    """
    Creates an Deepseek chat bot.

    One ``ChatOpenAI`` on the DeepSeek API, built from the connection's key;
    the model and its output window are the call's (``call_kwargs``), so one
    client serves every model. Turns run on a second one (``_turn_llm``).
    """

    SUPPORTS_NATIVE_TOOLS = True

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str):
        """Initialize the Deepseek chat bot.

        Args:
            provider (str): Provider name
            connConfig (Dict[str, Any]): Node configuration
            bag (Dict[str, Any]): The endpoint bag (read-only; the chat lives on the IGlobal)
            apikey (str): The key of the node's DeepSeek connection, fetched by the IGlobal.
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

            # Get the llm: one for every call, each request binds its model and max_tokens;
            # a stream asks for its usage, so its tokens are counted
            # A text call is sent at 0; the turn client decides per request (see _turn_llm)
            self._llm = self._client(ChatOpenAI, apikey, temperature=0)
        except Exception:
            self.close()
            raise

    def _client(self, kind: Type[ChatOpenAI], apikey: Any, **settings: Any) -> ChatOpenAI:
        """Build a LangChain client of the given class on the chat's own HTTP clients."""
        llm = kind(
            model=UNBOUND_MODEL,
            base_url=DEEPSEEK_URL,
            api_key=apikey,
            stream_usage=True,
            http_client=self._http_client,
            http_async_client=self._http_async_client,
            openai_proxy=None,
            **settings,
        )
        # No organization, project or extra header from the engine's environment rides on the key
        return openai_ignores_the_environment(llm)

    def call_kwargs(self) -> Dict[str, Any]:
        """Return this call's request values, its reasoning effort included (unset: DeepSeek's own default)."""
        kwargs = super().call_kwargs()
        effort = self.call.settings.get('reasoning_effort')
        if effort == 'none':
            kwargs['extra_body'] = {'thinking': {'type': 'disabled'}}
        elif effort:
            kwargs['reasoning_effort'] = effort
        return kwargs

    def _turn_llm(self) -> ChatOpenAI:
        """Return the client a turn runs on: it keeps the model's reasoning between tool calls.

        A request with tools carries no temperature, so DeepSeek's default applies; any other is sent at 0.
        """
        return self._keyed_handle('turn', lambda: self._client(_TurnChatOpenAI, self._llm.openai_api_key))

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
