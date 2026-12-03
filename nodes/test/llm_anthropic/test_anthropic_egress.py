# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Anthropic node reaches Anthropic through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``anthropic`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and ChatAnthropic is built on the connection's
proxy URL with a placeholder key and ``httpx2`` clients carrying the proxy's
hooks (the SDK is built on ``httpx2``). The native thinking stream uses the
same SDK client. These tests run the real SDK against a stand-in proxy on a
local port and check what reached it: the provider's path under the
connection's URL, the label and the engine's token the hooks add, and no key
but the placeholder.
"""

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip('langchain_anthropic')

import rocketlib  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402

from ai.common.schema import Question  # noqa: E402
from ai.egress.client import PLACEHOLDER_KEY  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_anthropic'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/anthropic'

#: What the stand-in answers a message with.
_MESSAGE = {
    'id': 'msg_1',
    'type': 'message',
    'role': 'assistant',
    'model': 'claude-sonnet-4-6',
    'content': [{'type': 'text', 'text': 'Four.'}],
    'stop_reason': 'end_turn',
    'stop_sequence': None,
    'usage': {'input_tokens': 10, 'output_tokens': 2},
}


def _sse(events):
    """An Anthropic event stream: an ``event:`` and a ``data:`` line per event."""
    return ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()


#: The stream the stand-in answers a streamed message with: the answer in two pieces.
_STREAM = _sse(
    [
        {'type': 'message_start', 'message': {**_MESSAGE, 'content': [], 'stop_reason': None}},
        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'Fo'}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'ur.'}},
        {'type': 'content_block_stop', 'index': 0},
        {
            'type': 'message_delta',
            'delta': {'stop_reason': 'end_turn', 'stop_sequence': None},
            'usage': {'output_tokens': 2},
        },
        {'type': 'message_stop'},
    ]
)


def _module():
    """The node's anthropic.py, loaded standalone."""
    spec = importlib.util.spec_from_file_location('_llm_anthropic_egress_test', NODE / 'anthropic.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema('llm_anthropic')
    assert schema is not None, 'llm_anthropic is not registered with the engine'
    return resolveConfig(schema, {'model': 'claude-sonnet-4-6', **config})


def _chat(proxy: StandInProxy):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view()
    credential = egress_credential(proxy.url(_BASE))
    return _module().Chat('llm_anthropic', view.restricted(refuse_params=True), {}, credential), view


def _assert_through_the_proxy(request):
    """
    One request reached the connection's URL with the label, the engine's token and the placeholder key only.

    The SDK sends its key as ``authorization: Bearer`` (``anthropic`` 2) or
    ``x-api-key`` (before): the proxy drops both and writes the connection's
    key where the type places it, so either may carry the placeholder.
    """
    headers = request['headers']
    assert request['path'] == f'{_BASE}/v1/messages'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    keys = {name: headers[name] for name in ('authorization', 'x-api-key') if name in headers}
    assert keys and set(keys.values()) <= {PLACEHOLDER_KEY, f'Bearer {PLACEHOLDER_KEY}'}


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_anthropic_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'anthropic'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='sk-ant-REAL-key')


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_MESSAGE) as proxy:
        chat, view = _chat(proxy)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request)
    assert request['body']['model'] == 'claude-sonnet-4-6'


def test_a_streamed_question_goes_through_the_proxy_with_the_label():
    """The demo streams: the stream's request carries the hooks' headers like any other."""
    chunks = []
    with StandInProxy(_MESSAGE, _STREAM) as proxy:
        chat, view = _chat(proxy)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request)
    assert request['body']['stream'] is True


def test_the_native_streams_sdk_client_goes_through_the_proxy_too():
    """The extended-thinking stream sends through ChatAnthropic's own SDK client."""
    with StandInProxy(_MESSAGE) as proxy:
        chat, _ = _chat(proxy)
        chat._llm._client.messages.create(
            model='claude-sonnet-4-6', max_tokens=16, messages=[{'role': 'user', 'content': 'Hi'}]
        )

    (request,) = proxy.requests
    _assert_through_the_proxy(request)


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_MESSAGE) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='claude-sonnet-4-6', max_tokens=16).ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request)


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_MESSAGE) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed
