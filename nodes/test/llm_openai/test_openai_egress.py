# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The OpenAI node reaches OpenAI through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``openai`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and every client the chat builds (the
LangChain object, the raw client of the Responses path, the Responses turn
client) is aimed at the connection's proxy URL with a placeholder key and
the proxy's hooks. These tests run the real SDK clients against a stand-in
proxy on a local port and check what reached it: the provider's path under
the connection's URL, the label and the engine's token the hooks add, and
no key but the placeholder.
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai import openai_client  # noqa: E402

_LOGICAL_TYPE = 'llm_openai'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/openai/v1'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'gpt-4o',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'gpt-4o'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'gpt-4o', **config})


def _chat(proxy: StandInProxy, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view(**config)
    credential = egress_credential(proxy.url(_BASE))
    return openai_client.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


def _assert_through_the_proxy(request, path):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_openai_credential_and_no_key():
    service = _parse_service_json(str(NODES_SRC / 'llm_openai' / 'services.json'))

    assert service['credentials'] == {'type': 'openai'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='sk-REAL-key')


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'gpt-4o'


def test_a_streamed_question_goes_through_the_proxy_with_the_label():
    """The demo streams: the stream's request carries the hooks' headers like any other."""
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True


def test_the_raw_client_of_the_responses_path_goes_through_the_proxy_too():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat._raw_client.chat.completions.create(model='gpt-4o', messages=[{'role': 'user', 'content': 'Hi'}])

    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='gpt-4o').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        url = proxy.url(_BASE)
        # A reasoning model's turn client is the Responses one, built on the same clients
        with chat.calling(chat.resolve_call(view.overlay({'model': 'gpt-5.2'}))):
            turn = chat._turn_llm()

    for llm in (chat._llm, turn):
        assert llm.openai_api_base == url
        assert llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
        assert llm.http_client is chat._http_client
        assert llm.http_async_client is chat._http_async_client
    assert turn is not chat._llm and turn.use_responses_api
    assert str(chat._raw_client.base_url).rstrip('/') == url
    assert chat._raw_client.api_key == PLACEHOLDER_KEY
    # The generic compat stream would build a client without the hooks: OpenAI never takes it
    assert chat.raw_openai_client() is None


def test_closing_the_chat_closes_the_client_every_sdk_client_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed
