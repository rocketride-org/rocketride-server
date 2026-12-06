# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The OpenAI Vision node reaches OpenAI through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``openai`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``; each attempt builds a fresh ``openai`` client
on egress clients of its own (a timed-out attempt's daemon thread keeps its
connection), aimed at the connection's proxy URL with a placeholder key and
the proxy's hooks, and closes them when its request ends. These tests run
the real ``openai`` SDK against a stand-in proxy on a local port and check
what reached it. The node never streams (one Chat Completions request per
image), so there is no stream to check.
"""

import base64
import importlib.util
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
import rocketlib
from rocketlib import gateway
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.gateway import GatewayError
from rocketlib.process import ProcessApi

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
NODE = NODES_SRC / 'llm_vision_openai'

#: The node's logical type (its protocol), which the engine registers its schema under.
_LOGICAL_TYPE = 'image_vision_openai'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/openai/v1'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'gpt-4o',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'A cat.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


@pytest.fixture
def no_depends(monkeypatch):
    """The node loads its requirements through ``depends``; the engine already has them."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))


def _module():
    """The node's openai_vision.py, loaded standalone (``depends`` stubbed by ``no_depends``)."""
    spec = importlib.util.spec_from_file_location('_llm_vision_openai_egress_test', NODE / 'openai_vision.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'gpt-4o', **config})


def _chat(url: str):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is ``url``: ``(chat, view)``."""
    view = _view()
    chat = _module().Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url), ProcessApi())
    return chat, view


def _recording(chat):
    """Record each attempt's egress client and the timeout each request was sent with: ``(clients, timeouts)``."""
    build = chat._attempt_client
    clients, timeouts = [], []

    def attempt_client():
        client = build()
        client.event_hooks['request'].append(lambda request: timeouts.append(request.extensions['timeout']))
        clients.append(client)
        return client

    chat._attempt_client = attempt_client
    return clients, timeouts


def test_an_attempt_builds_the_sync_client_alone(no_depends, monkeypatch):
    """The node calls the SDK synchronously: no async client is built to be left unclosed."""
    chat, _ = _chat('http://127.0.0.1:7480/h/openai/v1')
    monkeypatch.setattr(chat, '_egress_clients', lambda *_args: pytest.fail('an attempt built both clients'))
    client = chat._attempt_client()
    try:
        assert type(client) is httpx.Client
    finally:
        client.close()


def _png() -> str:
    """A small PNG as the data URL the instance puts in the question's context."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), (120, 80, 40)).save(buffer, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


def _ask(chat, view):
    """Send one image inside the call the view resolves, as the instance does."""
    question = Question()
    question.addContext(_png())
    question.addQuestion('What is in this image?')
    with chat.calling(chat.resolve_call(view)):
        return chat.chat(question)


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
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'openai'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='sk-REAL-key')


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'model': 'gpt-4o', 'apikey': '${ROCKETRIDE_LLM_VISION_OPENAI_APIKEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'V', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'model': 'gpt-4o'}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_an_image_goes_to_the_connections_url_with_the_label_and_no_key(no_depends):
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        answer = _ask(chat, view)

    assert answer.getText() == 'A cat.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'gpt-4o'
    assert request['body']['messages'][-1]['content'][0]['type'] == 'image_url'


def test_each_attempt_sends_on_egress_clients_of_its_own_and_closes_them(no_depends):
    """A timed-out attempt's thread keeps its connection, so no two attempts share a pool."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        clients, _ = _recording(chat)
        _ask(chat, view)
        _ask(chat, view)

    assert len(proxy.requests) == 2
    first, second = clients
    assert first is not second and first.is_closed and second.is_closed


def test_a_request_keeps_the_sdks_own_timeout_not_httpxs_default(no_depends):
    """
    The egress clients set no timeout; the openai SDK sends its own with each request, as before the proxy.

    Given an http_client whose timeout is httpx's default, the SDK keeps its
    own DEFAULT_TIMEOUT (openai/_base_client.py, ``__init__``: a client at
    HTTPX_DEFAULT_TIMEOUT gets DEFAULT_TIMEOUT) and ``_build_request`` passes it
    with every request, so a slow answer is not cut at httpx's 5 s.
    """
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        _, timeouts = _recording(chat)
        _ask(chat, view)

    assert timeouts == [openai.DEFAULT_TIMEOUT.as_dict()]
    assert timeouts[0]['read'] == 600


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
    while str(NODES_SRC) in sys.path:
        sys.path.remove(str(NODES_SRC))
    sys.path.insert(0, str(NODES_SRC))
    from llm_vision_openai.IGlobal import IGlobal

    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='llm_1', name='llm_1')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch, no_depends):
    account = {'provider': 'openai', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({'model': 'gpt-4o', 'credential': account})

    glb.beginGlobal()
    chat = glb._chat
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._credential.url == 'http://127.0.0.1:7480' + _BASE
    assert glb._chat is None


def test_a_node_with_no_connection_is_refused(monkeypatch, no_depends):
    """No connection was chosen, so the control's config carries none: no chat is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({'model': 'gpt-4o'})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None
