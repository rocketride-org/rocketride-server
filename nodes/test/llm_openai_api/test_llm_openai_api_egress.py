# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The OpenAI-compatible node and its Nebius preset reach their servers through a connection at the egress proxy.

llm_openai_api declares an ``openai_compatible`` credential (the connection
holds the server's URL and its key) and llm_nebius a ``nebius`` one (the
type fixes Nebius's URL); neither config holds a key or a base URL any more.
``IGlobal.beginGlobal`` hands the chat ``self.server.credential()``, and the
LangChain client is aimed at the connection's proxy URL with a placeholder
key and the proxy's hooks. These tests run the real SDK clients against a
stand-in proxy on a local port and check what reached it.
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib import gateway
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.gateway import GatewayError

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai_api import openai_client  # noqa: E402
from llm_openai_api.IGlobal import IGlobal  # noqa: E402

NODE = NODES_SRC / 'llm_openai_api'

#: logical type -> (its service file, the credential type it declares, its connection's path at the proxy,
#: a config that resolves)
SERVICES = {
    'llm_openai_api': ('services.json', 'openai_compatible', '/h/openai_compatible', {'model': 'my-model'}),
    'llm_nebius': ('services.nebius.json', 'nebius', '/h/nebius/v1', {'model': 'meta-llama/Llama-3.3-70B-Instruct'}),
}

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'my-model',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'my-model'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)


def _view(logical_type, **config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(logical_type)
    assert schema is not None, f'{logical_type} is not registered with the engine'
    return resolveConfig(schema, {**SERVICES[logical_type][3], **config})


def _chat(proxy: StandInProxy, logical_type: str = 'llm_openai_api'):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view(logical_type)
    credential = egress_credential(proxy.url(SERVICES[logical_type][2]))
    return openai_client.Chat(logical_type, view.restricted(refuse_params=True), {}, credential), view


def _ask(chat, view, **kwargs):
    """Ask one question inside the call the view resolves, as LLMBase does."""
    question = Question()
    question.addQuestion('What is 2+2?')
    with chat.calling(chat.resolve_call(view)):
        return chat.chat(question, **kwargs)


def _assert_through_the_proxy(request, base, path):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{base}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declarations
# =============================================================================


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
def test_the_service_declares_its_credential_and_no_key_or_url(logical_type):
    file, kind, _base, _config = SERVICES[logical_type]
    service = _parse_service_json(str(NODE / file))

    assert service['credentials'] == {'type': kind}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'llm_openai_api.apikey' not in declared and 'llm_openai_api.base_url' not in declared
    # A pipe written with a key or a base URL converts: both are dropped, never refused
    assert {'apikey', 'base_url'} <= set(service['legacy']['dropped'])
    assert all('apikey' not in p and 'base_url' not in p for p in service['legacy']['profiles'].values())


def test_the_generic_nodes_test_connection_names_a_server():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['test']['connection']['fields'] == {'url': 'https://llm.example.com/v1'}
    assert service['test']['config'] == {'model': 'mock-model'}


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
@pytest.mark.parametrize('key, value', [('apikey', 'sk-REAL-key'), ('base_url', 'https://my.server/v1')])
def test_the_config_holds_no_key_and_no_url(logical_type, key, value):
    with pytest.raises(ConfigError, match=key):
        _view(logical_type, **{key: value})


@pytest.mark.parametrize(
    'logical_type, stored',
    [
        ('llm_openai_api', {'model': 'my-model', 'base_url': 'https://api.featherless.ai/v1', 'apikey': 'k'}),
        (
            'llm_nebius',
            {
                'model': 'meta-llama/Llama-3.3-70B-Instruct',
                'base_url': 'https://api.tokenfactory.nebius.com/v1/',
                'apikey': '${ROCKETRIDE_NEBIUS_KEY}',
            },
        ),
    ],
    ids=['openai_api', 'nebius'],
)
def test_a_pipe_saved_with_a_key_and_a_url_converts_with_its_warnings(logical_type, stored):
    """The URL and the key are the connection's now; the model stays as written, and an OpenAI-compatible server is named."""
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': logical_type, 'name': 'L', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'model': stored['model']}
    named = (
        [
            f'this pipe used the server {stored["base_url"]}: choose an OpenAI-compatible connection to that server '
            'in Settings > Agent Connections'
        ]
        if logical_type == 'llm_openai_api'
        else []
    )
    assert [w['message'] for w in result.warnings] == [
        f'removed base_url, apikey, which {logical_type} no longer takes; the rest of its config is kept as written',
        *named,
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


@pytest.mark.parametrize('logical_type', sorted(SERVICES))
def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key(logical_type):
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy, logical_type)
        answer = _ask(chat, view)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, SERVICES[logical_type][2], '/chat/completions')
    assert request['body']['model'] == SERVICES[logical_type][3]['model']
    assert request['body']['temperature'] == 0


def test_a_streamed_question_goes_through_the_proxy_and_asks_for_its_usage():
    """The type does not ask a stream for its usage (no includeUsage), so the chat's request does."""
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        answer = _ask(chat, view, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/h/openai_compatible', '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='my-model').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/h/openai_compatible', '/chat/completions')


def test_a_request_keeps_the_sdks_own_timeout_not_httpxs_default():
    """
    The egress clients set no timeout; ChatOpenAI sends its own with each request, as before the proxy.

    LangChain builds its openai client with ``timeout=request_timeout`` (None
    unless set) and openai's ``_build_request`` passes that timeout on every
    request, so no request falls back to httpx's 5 s default.
    """
    sent = []
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        chat._http_client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        _ask(chat, view)

    assert sent == [{'connect': None, 'read': None, 'write': None, 'pool': None}]


def test_the_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)

    assert chat._llm.openai_api_base == proxy.url('/h/openai_compatible')
    assert chat._llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert chat._llm.http_client is chat._http_client
    assert chat._llm.http_async_client is chat._http_async_client


def test_closing_the_chat_closes_the_client_every_sdk_client_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed


# =============================================================================
# The IGlobal: a chat on the node's connection, or none
# =============================================================================


class _Gateway:
    """The engine's installed gateway, as far as the IGlobal reads it: a connection's proxy URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.accounts = []

    def credential(self, account, scopes=()):
        self.accounts.append(account)
        return egress_credential(self.url)


def _iglobal(conn_config):
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag."""
    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType='llm_openai_api', connConfig=conn_config, id='llm_1', name='llm_1')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'openai_compatible', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480/h/openai_compatible'))
    glb = _iglobal({'model': 'my-model', 'credential': account})

    glb.beginGlobal()
    chat = glb._chat
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._llm.openai_api_base == 'http://127.0.0.1:7480/h/openai_compatible'
    assert chat._http_client.is_closed and glb._chat is None


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection was chosen, so the control's config carries none: no chat is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480/h/openai_compatible'))
    glb = _iglobal({'model': 'my-model'})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None
