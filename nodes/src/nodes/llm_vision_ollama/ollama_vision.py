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

import time
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import Any, Dict

import httpx
from langchain_openai import ChatOpenAI
from openai import DefaultAsyncHttpxClient, DefaultHttpxClient
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import sanitize_provider_message
from ai.common.llm_tools import raw_stop_reason, stop_reason
from ai.common.util import ExplainedError
from ai.common.utils import close_async_client, openai_ignores_the_environment, refuse_login
from ai.common.utils.outbound import httpx_kwargs
from rocketlib import warning

#: What a person does with a login in the Ollama connection's server address: the connection keeps no login
OLLAMA_TAKES_NO_LOGIN = (
    'remove it. The Ollama node signs in to no server; for a server that needs a key, use the OpenAI-Compatible API '
    'node with its connection'
)

#: The Ollama connection's server address, as a person fixes it
OLLAMA_URL_SETTING = "Ollama: the Ollama connection's LLM URL"

#: Seconds the chat waits for one attempt before it gives up on it. The wait
#: ends, not the attempt: its request keeps running on its thread, and the
#: OpenAI SDK may retry it. The HTTP client's read, write and pool timeouts
#: are the same number, but they bound each network operation, not a request.
HARD_TIMEOUT = 30

#: Seconds to wait for a connection to the Ollama server, as the OpenAI SDK's default.
CONNECT_TIMEOUT = 5.0

#: The client's timeouts: the SDK's connect timeout, the attempt's for the rest.
REQUEST_TIMEOUT = httpx.Timeout(HARD_TIMEOUT, connect=CONNECT_TIMEOUT)


class Chat(ChatBase):
    """
    Ollama Vision chat bot using open-source multimodal models.

    The model and its output limit are the call's (``self.call``, which
    ``ChatBase.calling`` publishes for the request): one chat serves every
    call of its control, and each request binds the call's model onto the
    chat's one ``ChatOpenAI`` and its one HTTP client, closed by ``close()``.
    """

    _llm: ChatOpenAI
    _serverbase: str = ''

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], process: Any, serverbase: Any):
        """
        Initialize the Ollama Vision chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The node's resolved config.
            bag: The endpoint's shared bag.
            process: The IGlobal's ``self.process``.
            serverbase: The server's address, the node's Ollama connection's ``serverbase`` field.

        Raises:
            ValueError: The address is empty or holds a login. Names the field, never its value.
        """
        super().__init__(provider, connConfig, bag)

        # The IGlobal's self.process: each request's inference thread is started through it
        self._process = process

        serverbase = str(serverbase or '').strip()
        if not serverbase:
            raise ValueError(f'{OLLAMA_URL_SETTING} is empty')
        # A login in the server address would sit in the connection's plain fields in clear, so it is refused
        refuse_login(serverbase, OLLAMA_URL_SETTING, OLLAMA_TAKES_NO_LOGIN)
        # Normalize serverbase to end with /v1
        if not serverbase.rstrip('/').endswith('/v1'):
            serverbase = serverbase.rstrip('/') + '/v1'
        self._serverbase = serverbase

        # The chat's own HTTP client, closed by close(): one connection pool for every
        # attempt of every call. It reads nothing from the environment (no proxy, no
        # .netrc), trusts the system's store (an Ollama server is the user's own, often
        # behind their own CA), and keeps no cookie from one request for the next. It
        # gives a connection 5 seconds and each read or write HARD_TIMEOUT seconds.
        self._http_client = DefaultHttpxClient(
            **httpx_kwargs(system_store=True),
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            timeout=REQUEST_TIMEOUT,
        )
        # The async client the SDK takes for async calls, built the same way and closed with it
        self._http_async_client = DefaultAsyncHttpxClient(
            **httpx_kwargs(system_store=True),
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            timeout=REQUEST_TIMEOUT,
        )

        # One llm for every call: each request binds its model and max_tokens. The
        # timeout is given here as well, since LangChain would otherwise pass none
        # to the SDK and the SDK would then ignore the client's. A failed build
        # closes the clients: the engine calls no endGlobal after a failed start.
        try:
            self._llm = ChatOpenAI(
                model=UNBOUND_MODEL,
                base_url=self._serverbase,
                api_key='ollama',
                temperature=0,
                timeout=REQUEST_TIMEOUT,
                http_client=self._http_client,
                http_async_client=self._http_async_client,
                openai_proxy=None,
            )
            # No organization, project or extra header from the engine's environment rides on the key
            openai_ignores_the_environment(self._llm)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """Close the chat's own HTTP clients, and nothing another chat shares."""
        self._http_client.close()
        close_async_client(self._http_async_client)

    def _format_user_error(self, error_msg: str) -> str:
        """
        Word a failed call as one of this node's own sentences, chosen by the words of the server's error.

        The server's text only chooses the sentence and is never part of it, and it is in the run log
        (``chat`` writes it there, sanitized). A sentence names at most the call's model and the
        connection's field; never its address, which a caller using a shared connection may not see.
        """
        error_lower = error_msg.lower()
        if any(
            p in error_lower for p in ['connection refused', 'connection error', 'failed to connect', 'cannot connect']
        ):
            return "Cannot connect to the Ollama server: check that Ollama is running, and the LLM URL of the node's Ollama connection."
        if any(p in error_lower for p in ['model not found', 'no such model', '404']):
            return f"Model '{self.call.model}' is not loaded in Ollama. Run: ollama pull {self.call.model}"
        if any(p in error_lower for p in ['rate limit', 'too many requests', '429']):
            return 'Too many requests to Ollama. Please wait a moment and try again.'
        if any(p in error_lower for p in ['internal server error', '500', 'service unavailable']):
            return 'Ollama returned a server error. Please check the Ollama logs.'
        if any(p in error_lower for p in ['timeout', 'timed out']):
            return f"Vision request timed out. The model '{self.call.model}' may need more time — please try again."
        if any(p in error_lower for p in ['image', 'vision', 'multimodal']):
            return (
                'Image processing error. Please check that your image is in a supported format (JPEG, PNG, GIF, WEBP).'
            )
        return 'Ollama Vision error: the run log holds its message.'

    def chat(self, question: Question) -> Answer:
        """Send a vision request to Ollama and get the response.

        Args:
            question: The call's question: its first question is the prompt (the call's
                ``settings.prompt``), its context carries the image.

        Returns:
            The model's answer.
        """
        from langchain_core.messages import HumanMessage, SystemMessage

        # The call's system prompt: every path into this chat (the lanes, ``ask``,
        # ``writeQuestions``) runs under ``calling``, so the call carries it
        system_prompt = self.call.settings.get('systemPrompt') or ''

        # Extract image data URL from context
        image_data = None
        for ctx in question.context:
            if ctx.startswith(('data:image/', 'data:application/')):
                image_data = ctx
                break

        if not image_data:
            raise ValueError('No image data found in question context.')

        # Use configured prompt, or fall back to question text
        prompt_text = question.questions[0].text if question.questions else None
        if not prompt_text:
            prompt_text = 'Describe this image.'

        # Build multimodal messages
        messages = []
        if system_prompt:
            messages.append(SystemMessage(content=system_prompt))
        messages.append(
            HumanMessage(
                content=[
                    {'type': 'text', 'text': prompt_text},
                    {'type': 'image_url', 'image_url': {'url': image_data}},
                ]
            )
        )

        # The call's model and output limit, bound here on the caller's thread (the
        # call is read from it) onto the chat's one llm: a binding, no new client
        llm = self.bound_llm()

        # Retry loop with exponential backoff
        max_retries = 1
        base_delay = 1.0
        last_error = None
        hard_timeout = HARD_TIMEOUT

        for attempt in range(max_retries + 1):
            try:
                result = [None]
                exc = [None]

                def _invoke():
                    try:
                        result[0] = llm.invoke(messages)
                    except Exception as e:
                        exc[0] = e

                t = self._process.thread(_invoke, daemon=True)
                t.join(timeout=hard_timeout)
                if t.is_alive():
                    warning(
                        f'Ollama Vision: inference timed out after {hard_timeout}s (attempt {attempt + 1}/{max_retries + 1}) — daemon thread still running'
                    )
                    raise TimeoutError(f'Vision inference timed out after {hard_timeout}s (attempt {attempt + 1})')
                if exc[0]:
                    raise exc[0]

                response = result[0]
                # One item, stopped for the reason the LangChain message carries
                answer = Answer(expectJson=question.expectJson)
                answer.stopReason = stop_reason(raw_stop_reason(response), False)
                answer.setAnswer(response.content)
                return answer
            except Exception as e:
                last_error = e
                if attempt < max_retries and self.is_retryable_error(e):
                    delay = base_delay * (2**attempt)
                    time.sleep(delay)
                    continue
                break

        # The server's words go to the run log alone, sanitized: the caller is answered the node's sentence
        warning(
            f'Ollama Vision: the call failed ({type(last_error).__name__}): '
            f'{sanitize_provider_message(str(last_error))}'
        )
        # Not chained: the sentence is the whole error, and no traceback shows the client's raw one
        raise ExplainedError(self._format_user_error(str(last_error))) from None
