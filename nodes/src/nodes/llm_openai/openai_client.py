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
OpenAI binding for the ChatLLM.

The node reaches OpenAI through the egress proxy, on the connection its
caller's levels chose (its service declares an ``openai`` credential): every
client is aimed at the connection's proxy URL with a placeholder key, and the
proxy writes the connection's own key into each request.
"""

from typing import Any, Dict

from ai.common.chat import ChatBase, UNBOUND_MODEL
from ai.common.egress_chat import EgressChat
from ai.egress.client import PLACEHOLDER_KEY, Credential
from langchain_openai import ChatOpenAI
from openai import OpenAI, APIError, AuthenticationError, RateLimitError, APIConnectionError


class _ResponsesChatOpenAI(ChatOpenAI):
    """ChatOpenAI on the Responses API, for turns on reasoning models.

    LangChain forwards a stream_usage kwarg into Responses.create, which rejects it; the
    Responses stream reports usage on its own.
    """

    def _stream(self, *args, **kwargs):
        kwargs.pop('stream_usage', None)
        return super()._stream(*args, **kwargs)


class Chat(EgressChat, ChatBase):
    """
    Create an OpenAI chat bot.

    One ``ChatOpenAI`` and one raw ``OpenAI`` client, both aimed at the egress
    proxy for the node's connection; the model, its output window and the
    temperature are the call's (``call_kwargs``), so one control serves every
    model. The chat holds no key: the proxy writes the connection's own in.
    """

    # Reasoning-capable models route through the OpenAI Responses API so we can
    # stream the reasoning summary as well as the answer.
    SUPPORTS_REASONING_STREAMING = True
    SUPPORTS_NATIVE_TOOLS = True

    _llm: ChatOpenAI

    def __init__(self, provider: str, connConfig: Dict[str, Any], bag: Dict[str, Any], credential: Credential):
        """
        Initialize the OpenAI chat bot.

        Args:
            provider: The node's logical type.
            connConfig: The control's resolved configuration.
            bag: The endpoint bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal); its ``url``
                already ends in the type's ``/v1``.
        """
        # Init the base
        super().__init__(provider, connConfig, bag)

        # Every client sends to the proxy's URL for the connection, through
        # the same two httpx clients (EgressChat); the SDK requires a key, so
        # each gets a placeholder, which the proxy replaces with the
        # connection's own
        self._egress_begin(credential)

        # Raw client for the Responses API path (reasoning models), and the
        # LangChain object every other request binds its values onto
        self._raw_client = OpenAI(base_url=credential.url, api_key=PLACEHOLDER_KEY, http_client=self._http_client)
        self._llm = ChatOpenAI(model=UNBOUND_MODEL, **self._chat_openai_kwargs())

    def raw_openai_client(self) -> Any:
        """
        Return None: a reasoning model streams through the Responses API (``_raw_client``).

        The base would build a client of its own from the LangChain object's
        base URL, now the proxy's, without the proxy's hooks. OpenAI never
        took that path (its LangChain object had no base URL) and still does not.
        """
        return None

    def call_kwargs(self) -> Dict[str, Any]:
        """
        Return this call's request values.

        A reasoning model (the branch's ``reasoning`` constant) takes
        ``max_completion_tokens`` and no temperature; any other model takes
        ``max_tokens`` and the call's temperature.
        """
        call = self.call
        if call.reasoning:
            return {'model': call.model, 'max_completion_tokens': call.output_tokens}
        return {'model': call.model, 'max_tokens': call.output_tokens, 'temperature': call.settings['temperature']}

    def _turn_llm(self) -> ChatOpenAI:
        """
        Return the client a turn runs on: the Responses API for a reasoning model.

        Reasoning models take turns on the Responses API, stateless
        (store=False), so their encrypted reasoning rides back in the
        conversation between tool calls. One client serves every reasoning
        model: it is aimed at the proxy like the others and kept in the keyed
        cache, and the turn binds the call's model and output window
        (``call_kwargs``; the Responses payload takes ``max_completion_tokens``
        as its ``max_output_tokens``).
        """
        if not self.call.reasoning:
            return self._llm

        def build() -> ChatOpenAI:
            return _ResponsesChatOpenAI(
                model=UNBOUND_MODEL,
                **self._chat_openai_kwargs(),
                use_responses_api=True,
                reasoning={'summary': 'auto'},
                include=['reasoning.encrypted_content'],
                store=False,
            )

        return self._keyed_handle('responses_turn', build)

    def is_retryable_error(self, error):
        """
        Determine if the error is retryable.
        """
        if isinstance(error, AuthenticationError):
            return False
        elif isinstance(error, APIError):
            return False
        elif isinstance(error, RateLimitError):
            return True
        elif isinstance(error, APIConnectionError):
            return True
        else:
            return False

    def map_exception(self, error):
        """
        Convert unfriendly openai exceptions to friendlier ones.
        """
        if isinstance(error, AuthenticationError):
            return ValueError('Invalid API key.')
        elif isinstance(error, APIError):
            return ValueError('An error occurred with the OpenAI API.')
        elif isinstance(error, RateLimitError):
            return ValueError('Rate limit exceeded. Please try again later.')
        elif isinstance(error, APIConnectionError):
            return ValueError('Failed to connect to the OpenAI API.')
        else:
            return super().map_exception(error)
