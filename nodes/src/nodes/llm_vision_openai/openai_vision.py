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
import threading
import time
from depends import depends  # type: ignore
from typing import Any, Dict
from ai.common.schema import Answer, Question
from ai.common.chat import ChatBase
from ai.common.llm_tools import stop_reason
from ai.common.egress_chat import sanitize_provider_message
from ai.common.util import ExplainedError
from ai.common.utils import no_cookies, openai_ignores_the_environment
from rocketlib import warning

# Load requirements
requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

import httpx
import openai as openai_sdk

#: Seconds one attempt may take. The caller waits this long for the attempt's
#: thread, and the attempt's request carries the same timeout, so a request the
#: caller gave up on ends by itself at the same bound instead of the SDK's 600 s.
HARD_TIMEOUT = 30.0

#: Seconds a connection may take to open: the SDK's own default (``openai.DEFAULT_TIMEOUT``'s
#: connect), kept so an unreachable API fails as fast as it did before the request carried a bound.
CONNECT_TIMEOUT = 5.0

#: Seconds ``close`` waits, in all, for the attempt threads still out once their
#: clients are closed.
CLOSE_JOIN_TIMEOUT = 5.0


def _close_quietly(client: Any) -> None:
    """
    Close an attempt's client; a close that fails is logged by its type alone and never raised.

    A failing close must not skip what follows it (the attempt's removal from the chat) nor
    replace the error that ended the attempt (a timeout, a failed start).

    Args:
        client: The attempt's OpenAI client.
    """
    try:
        client.close()
    except Exception as e:
        warning(f'OpenAI Vision: closing a client failed: {type(e).__name__}')


class Chat(ChatBase):
    """
    OpenAI Vision chat for general-purpose image analysis.

    The model and its context window are the call's (``self.call``, which
    ``ChatBase.calling`` publishes for the request): one chat serves every
    call of its control. Each attempt builds its own OpenAI client from the
    connection's key and runs its request on a thread of its own, which
    closes the client when the request ends. The chat keeps every attempt
    still out: one its caller gave up on has its client closed at once, and
    ``close`` closes the clients of the rest and waits for their threads, so
    no request holding the key and the image runs on past the node.
    """

    _api_key: str = ''

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], apikey: str, process: Any):
        """
        Initialize the OpenAI Vision chat instance.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            apikey: The key of the node's OpenAI connection, fetched by the IGlobal.
            process: The IGlobal's ``self.process``.
        """
        super().__init__(provider, connConfig, bag)

        # The IGlobal's self.process: each request's inference thread is started through it
        self._process = process

        self._api_key = apikey

        # The attempts still out, each thread with the client its request is on; the
        # lock also orders a new attempt against close, so none starts after it
        self._attempts: Dict[Any, Any] = {}
        self._attempts_lock = threading.Lock()
        self._closed = False

    def close(self) -> None:
        """
        Close the client of every attempt still out and wait for their threads.

        Closing a client closes its connections, which ends a request in flight
        on them; the threads are then waited for up to ``CLOSE_JOIN_TIMEOUT`` in
        all. No attempt starts once this has run.
        """
        with self._attempts_lock:
            self._closed = True
            attempts = list(self._attempts.items())

        for _thread, client in attempts:
            try:
                client.close()
            except Exception:
                # One client failing to close must not leave the others' requests running
                pass

        deadline = time.monotonic() + CLOSE_JOIN_TIMEOUT
        for thread, _client in attempts:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        left = sum(1 for thread, _client in attempts if thread.is_alive())
        if left:
            warning(
                f'OpenAI Vision: {left} request(s) still ending after {CLOSE_JOIN_TIMEOUT}s; '
                f'each step of a request ends within its own timeout of {HARD_TIMEOUT}s'
            )

        super().close()

    def getTokens(self, value: str) -> int:
        """Approximate token count (4 chars per token heuristic)."""
        if not value.strip():
            return 0
        return len(value) // 4

    def _format_user_error(self, error_msg: str) -> str:
        """
        Word a failed call as one of this node's own sentences, chosen by the words of the provider's error.

        The provider's text only chooses the sentence and is never part of it: it can hold request
        ids, organization names or an echo of the key, and it is in the run log (``chat`` writes it
        there, sanitized). A sentence names at most the call's model.
        """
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
        return 'OpenAI API error: the run log holds its message.'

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

        # Read once, so the caller's wait and the request's own timeout are the same bound
        hard_timeout = HARD_TIMEOUT

        for attempt in range(max_retries + 1):
            try:
                result = [None]
                exc = [None]

                # Fresh client per attempt, so a request ended late never shares a connection
                # pool with the next one; built here so the chat holds it and can close it
                # while the request is in flight. Its HTTP client reads nothing from the environment
                # deferred: an engine-path import (a test may stand in for ai while the node loads)
                from ai.common.utils.outbound import httpx_kwargs

                client = openai_sdk.OpenAI(
                    api_key=self._api_key,
                    base_url='https://api.openai.com/v1',
                    max_retries=0,
                    http_client=openai_sdk.DefaultHttpxClient(**httpx_kwargs(), cookies=no_cookies()),
                )

                def _invoke(client, result, exc):
                    # The attempt's own client and slots come in as arguments: a closure would
                    # read the loop's names, which a later attempt has rebound by the time a
                    # request the caller gave up on ends
                    try:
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

                        # The request's own timeout is the caller's bound: the SDK's default
                        # (600 s) would keep a request the caller gave up on running long after.
                        # Opening the connection keeps the SDK's own connect bound
                        result[0] = client.chat.completions.create(
                            model=model,
                            messages=messages,
                            max_completion_tokens=max_tokens,
                            timeout=httpx.Timeout(hard_timeout, connect=min(CONNECT_TIMEOUT, hard_timeout)),
                        )
                    except Exception as e:
                        exc[0] = e
                    finally:
                        _close_quietly(client)
                        with self._attempts_lock:
                            self._attempts.pop(threading.current_thread(), None)

                try:
                    # No organization, project or extra header from the engine's environment rides on the key
                    openai_ignores_the_environment(client)
                    # Under the lock, so close either sees this attempt or this attempt sees it closed
                    with self._attempts_lock:
                        if self._closed:
                            raise RuntimeError('the node is ending; no request is sent')
                        t = self._process.thread(_invoke, client, result, exc, daemon=True)
                        self._attempts[t] = client
                except BaseException:
                    # No thread owns the client, so nothing else would close it
                    _close_quietly(client)
                    raise

                t.join(timeout=hard_timeout)
                if t.is_alive():
                    # The caller gives up on this attempt: closing its client ends its request,
                    # so the thread does not run on holding the key and the image
                    _close_quietly(client)
                    warning(
                        f'OpenAI Vision: inference timed out after {hard_timeout}s (attempt {attempt + 1}/{max_retries + 1}); its request was closed'
                    )
                    raise TimeoutError(f'Vision inference timed out after {hard_timeout}s (attempt {attempt + 1})')
                if exc[0]:
                    raise exc[0]

                response = result[0]
                if not response.choices:
                    raise ValueError('OpenAI returned an empty response')
                choice = response.choices[0]
                text = choice.message.content or ''
                # One item, stopped for the reason the reply gives ('length' is max_tokens)
                answer = Answer(expectJson=question.expectJson)
                answer.stopReason = stop_reason(getattr(choice, 'finish_reason', None), False)
                answer.setAnswer(text)
                return answer
            except Exception as e:
                last_error = e
                # A closed chat's node is ending: its request was ended on purpose, not to be retried
                if self._closed:
                    break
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

        # The provider's words go to the run log alone, sanitized: the caller is answered the node's sentence
        warning(
            f'OpenAI Vision: the call failed ({type(last_error).__name__}): {sanitize_provider_message(str(last_error))}'
        )
        # Not chained: the sentence is the whole error, and no traceback shows the SDK's raw one
        raise ExplainedError(self._format_user_error(str(last_error))) from None
