# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The DeepSeek node reaches the DeepSeek API through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``deepseek`` credential and no key, and every
model it offers is the DeepSeek API's, so its config holds neither a key nor
a server URL. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and every client the chat builds (the
LangChain object, and the raw ``openai`` client a reasoning model streams
through) is aimed at the connection's proxy URL with a placeholder key and
the proxy's hooks. These tests run the real SDK clients against a stand-in
proxy on a local port and check what reached it: the provider's path under
the connection's URL, the label and the engine's token the hooks add, no key
but the placeholder, and the timeout the SDK sends with each request.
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

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_deepseek import IGlobal as deepseek_global  # noqa: E402
from llm_deepseek import deepseek  # noqa: E402

_LOGICAL_TYPE = 'llm_deepseek'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/deepseek/v1'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'deepseek-chat',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: reasoning, the answer in two pieces, the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'deepseek-chat'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'reasoning_content': 'Add.'}}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)

#: The timeout ChatOpenAI sends with each request: its ``request_timeout``, unset (no limit), as before
#: the proxy. Not httpx's 5 s default, which the egress clients keep as their own.
_NO_LIMIT = {'connect': None, 'read': None, 'write': None, 'pool': None}

#: The timeout the raw ``openai`` client sends with each request: the SDK's own default (600 s, 5 s to
#: connect), as before the proxy, since the egress client's timeout is httpx's default.
_OPENAI_DEFAULT = {'connect': 5.0, 'read': 600.0, 'write': 600.0, 'pool': 600.0}


def _service():
    """This tree's service definition of the node."""
    return _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'deepseek-chat', **config})


def _chat(proxy: StandInProxy, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view(**config)
    credential = egress_credential(proxy.url(_BASE))
    return deepseek.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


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


def _question():
    question = Question()
    question.addQuestion('What is 2+2?')
    return question


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_deepseek_credential_and_no_key_or_server_url():
    service = _service()

    assert service['credentials'] == {'type': 'deepseek'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'apikey' not in declared and 'serverbase' not in declared
    # Every model the node offers is the DeepSeek API's: no Ollama-served one is left
    selector = next(p for p in service['properties'] if isinstance(p, dict) and p.get('name') == 'model')
    assert not [model for model in selector['enum'] if ':' in model or model == 'deepseek-v3']
    # A pipe written with a key or the DeepSeek API's URL converts: both are dropped
    assert {'apikey', 'serverbase'} <= set(service['legacy']['dropped'])
    profiles = service['legacy']['profiles'].values()
    assert all('apikey' not in profile and 'serverbase' not in profile for profile in profiles)


@pytest.mark.parametrize('leaf', [{'apikey': 'sk-REAL-key'}, {'serverbase': 'http://localhost:11434/v1'}])
def test_the_config_holds_no_key_or_server_url(leaf):
    with pytest.raises(ConfigError, match=next(iter(leaf))):
        _view(**leaf)


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    metrics._reset()
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(_question())

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'deepseek-chat'
    # The SDK sends its own timeout with the request, not the egress client's 5 s default
    assert timeouts == [_NO_LIMIT]
    counters = metrics._take_snapshot()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2


def test_a_streamed_question_goes_through_the_proxy_and_reports_its_usage():
    """A stream asks for its usage (the type has no includeUsage: the client asks) and meters it."""
    metrics._reset()
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(_question(), on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}
    counters = metrics._take_snapshot()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2
    assert timeouts == [_NO_LIMIT]


def test_a_reasoning_models_stream_goes_through_the_raw_client_at_the_proxy():
    """A reasoning model streams through the raw openai client: the chat's own, with the proxy's hooks."""
    metrics._reset()
    chunks, reasoning = [], []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        with chat.calling(chat.resolve_call(view.overlay({'model': 'deepseek-v3.2'}))):
            assert chat.native_stream_key() == 'openai_compat_reasoning'
            answer = chat.chat(_question(), on_chunk=chunks.append, on_reasoning_chunk=reasoning.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    assert ''.join(reasoning) == 'Add.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'deepseek-v3.2' and request['body']['stream'] is True
    counters = metrics._take_snapshot()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2
    assert timeouts == [_OPENAI_DEFAULT]


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='deepseek-chat').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        url = proxy.url(_BASE)
        # One client serves every model: a call on another model binds onto the same one
        with chat.calling(chat.resolve_call(view.overlay({'model': 'deepseek-reasoner'}))):
            other = chat._llm_for()
        raw = chat.raw_openai_client()

    llm = chat._llm
    assert other is llm
    assert llm.openai_api_base == url
    assert llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert llm.http_client is chat._http_client
    assert llm.http_async_client is chat._http_async_client
    assert str(raw.base_url).rstrip('/') == url
    assert raw.api_key == PLACEHOLDER_KEY
    assert raw._client is chat._http_client


def test_closing_the_chat_closes_the_client_every_sdk_client_sends_through():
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

    gateway._test_gateway(_Gateway())
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(deepseek, 'Chat', lambda *args: pytest.fail('no chat without a connection'))
    node = deepseek_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'deepseek-chat'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))

    with pytest.raises(GatewayError, match='has no connection'):
        node.beginGlobal()
    assert getattr(node, '_chat', None) is None
