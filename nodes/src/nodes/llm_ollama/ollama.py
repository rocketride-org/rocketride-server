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
Ollame binding for the ChatLLM.
"""

from typing import Any, Dict
from ai.common.chat import KEYLESS_API_KEY, ChatBase, UNBOUND_MODEL
from rocketlib import warning
from ai.common.utils import close_async_client, openai_ignores_the_environment, refuse_login
from langchain_openai import ChatOpenAI
from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

#: What a person does with a login in the Ollama connection's server address: the connection keeps no login
OLLAMA_TAKES_NO_LOGIN = (
    'remove it. The Ollama node signs in to no server; for a server that needs a key, use the OpenAI-Compatible API '
    'node with its connection'
)

#: The Ollama connection's server address, as a person fixes it
OLLAMA_URL_SETTING = "Ollama: the Ollama connection's LLM URL"


class Chat(ChatBase):
    """
    Create an ollama chat bot.
    """

    _llm: ChatOpenAI

    # Ollama reasoning models (gpt-oss, deepseek-r1, qwen3, qwen4, qwq, ...) detected by name,
    # so a tag pulled under its own name (a Custom model) is caught too.
    # They need a non-zero temperature so they emit a final answer instead of empty content.
    REASONING_HINTS = ('gpt-oss', 'deepseek-r1', 'qwen3', 'qwen4', 'qwq', 'magistral', '-thinking')

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], serverbase: Any):
        """
        Initialize the ollama chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The node's resolved config.
            bag: The endpoint's shared bag.
            serverbase: The server's address, the node's Ollama connection's ``serverbase`` field.

        Raises:
            ValueError: The address is empty or holds a login. Names the field, never its value.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # Get the server address, always passed to ChatOpenAI: left out, it would
        # read OPENAI_API_BASE or OPENAI_BASE_URL. A login in it would sit in the
        # connection's plain fields in clear, so it is refused
        serverbase = str(serverbase or '').strip()
        if not serverbase:
            raise ValueError(f'{OLLAMA_URL_SETTING} is empty')
        refuse_login(serverbase, OLLAMA_URL_SETTING, OLLAMA_TAKES_NO_LOGIN)

        if not serverbase.rstrip('/').endswith('/v1'):
            serverbase = serverbase.rstrip('/') + '/v1'

        # The chat's own HTTP client, closed by close(): without one LangChain hands every
        # chat on the same URL one shared client. The server is the user's own, so its
        # certificate is checked against the system's trust store, not a bundled one. The
        # async client the SDK takes for async calls is built the same way, and closed with it
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        # Every client is built inside the try: a chat that fails to build closes the
        # clients it built, as the engine calls no endGlobal after a failed start
        self._http_client = None
        self._http_async_client = None
        try:
            self._http_client = DefaultHttpxClient(**httpx_kwargs(system_store=True), cookies=no_cookies())
            self._http_async_client = DefaultAsyncHttpxClient(**httpx_kwargs(system_store=True), cookies=no_cookies())

            # Get the llm: one for every call, each request binds its model,
            # max_tokens, temperature and reasoning effort
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                base_url=serverbase,
                # Ollama takes any key; given none, ChatOpenAI and the openai SDK would read OPENAI_API_KEY
                api_key=KEYLESS_API_KEY,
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
        """
        Return this call's request values, its temperature and reasoning effort included.

        Reasoning models (gpt-oss, deepseek-r1, qwen3, qwq, ...) loop at temperature 0 and
        spend the whole output budget on hidden reasoning, returning empty content — which
        breaks expectJson agent steps. Detect them via the stamped reasoning capability or
        the model name, then default to a non-zero temperature + low reasoning_effort so they
        emit the final answer. Both are the call's to override; non-reasoning models
        (llama/qwen2.5/mistral) keep temperature 0 and send no reasoning_effort.
        """
        call = self.call
        kwargs = super().call_kwargs()
        model_name = (call.model or '').lower()
        is_reasoning = call.reasoning or any(hint in model_name for hint in self.REASONING_HINTS)

        # Both leaves have no schema default on purpose: unset means model-dependent.
        temperature = call.settings.get('temperature')
        kwargs['temperature'] = (1.0 if is_reasoning else 0) if temperature is None else temperature
        reasoning_effort = call.settings.get('reasoning_effort') or ('low' if is_reasoning else None)
        if reasoning_effort:
            kwargs['reasoning_effort'] = reasoning_effort
        return kwargs
