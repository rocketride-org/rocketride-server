# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The xAI node reaches xAI through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``xai`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and the chat's ``ChatXAI`` is aimed at the
connection's proxy URL with a placeholder key and the proxy's hooks. These
tests run the real SDK client against a stand-in proxy on a local port and
check what reached it: the provider's path under the connection's URL, the
label and the engine's token the hooks add, no key but the placeholder, and
the timeout the SDK sends with each request.
"""

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest
import rocketlib
from rocketlib import GatewayError, gateway
from rocketlib.config import ConfigError, resolveConfig

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.web.metrics.metrics import metrics

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

pytest.importorskip('langchain_xai')

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_xai import IGlobal as xai_global  # noqa: E402
from llm_xai import xai  # noqa: E402

_LOGICAL_TYPE = 'llm_xai'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/xai/v1'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'grok-3',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'grok-3'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)

#: The timeout ChatXAI sends with each request: its ``request_timeout``, unset (no limit), as before the
#: proxy. Not httpx's 5 s default, which the egress clients keep as their own.
_NO_LIMIT = {'connect': None, 'read': None, 'write': None, 'pool': None}


def _service():
    """This tree's service definition of the node."""
    return _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'grok-3', **config})


def _chat(proxy: StandInProxy, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view(**config)
    credential = egress_credential(proxy.url(_BASE))
    return xai.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


def _record_timeouts(chat):
    """The timeout each request the chat's sync client sends carries, as the request's ``extensions`` hold it."""
    timeouts = []
    chat._http_client.event_hooks['request'].append(lambda request: timeouts.append(request.extensions['timeout']))
    return timeouts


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


def test_the_service_declares_an_xai_credential_and_no_key():
    service = _service()

    assert service['credentials'] == {'type': 'xai'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='xai-REAL-key')


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'grok-3'
    # The SDK sends its own timeout with the request, not the egress client's 5 s default
    assert timeouts == [_NO_LIMIT]


def test_a_streamed_question_goes_through_the_proxy_and_reports_its_usage():
    """A stream asks for its usage (the type has no includeUsage: the client asks) and meters it."""
    metrics.reset()
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(question, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}
    counters = metrics.report()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2
    assert timeouts == [_NO_LIMIT]


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='grok-3').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_the_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        url = proxy.url(_BASE)

    llm = chat._llm
    assert llm.xai_api_base == url
    assert llm.xai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert llm.http_client is chat._http_client
    assert llm.http_async_client is chat._http_async_client
    # ChatXAI names no OpenAI base URL: no raw client, as before the proxy
    assert chat.raw_openai_client() is None


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed


# =============================================================================
# A node with no connection
# =============================================================================


def test_a_node_with_no_connection_builds_no_chat(monkeypatch):
    """The server names no connection for the node: the start is refused before any client exists."""

    class _Gateway:
        def credential(self, account, scopes=()):
            pytest.fail('a node with no connection never reaches the proxy')

    monkeypatch.setattr(gateway, '_gateway', _Gateway())
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(xai, 'Chat', lambda *args: pytest.fail('no chat without a connection'))
    node = xai_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'grok-3'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))

    with pytest.raises(GatewayError, match='has no connection'):
        node.beginGlobal()
    assert getattr(node, '_chat', None) is None
