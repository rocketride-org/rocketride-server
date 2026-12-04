# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The v0 tool reaches the v0 Platform API through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``v0`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` builds one httpx client on
``self.server.credential()`` (``ai.egress.client.http_client``), whose URL
ends in ``/v1`` (the type's clientBase), and each call goes through it with
the shared ``post_with_retry`` (``client=``). These tests run the node on the
engine's own base classes against a stand-in proxy on a local port, or a
stand-in upstream on an ``httpx.MockTransport``, and check: ``/v1/chats`` and
``/v1/chats/<id>/messages`` under the connection's URL with the chat id as
one escaped segment, the label and the engine's token, no key at all (the
proxy writes the connection's into ``authorization``), and the node's own
120-second timeout on every attempt of the four.
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.client import http_client
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.controls import bind_call, control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_v0'

_LOGICAL_TYPE = 'tool_v0'

#: The package name the node is loaded under here (the unit tests load it on stubs).
_PACKAGE = '_tool_v0_egress_test'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/v0/v1'

#: What a stand-in answers a chat with.
_CHAT = {
    'id': 'chat-abc',
    'latestVersion': {'demoUrl': 'https://v0.dev/chat/abc', 'files': [{'name': 'App.tsx', 'content': 'code'}]},
}

#: httpx's form of the node's 120-second timeout, as each attempt is sent with it.
_ONE_TWENTY = {'connect': 120, 'read': 120, 'write': 120, 'pool': 120}


@pytest.fixture(scope='module')
def node():
    """The node's IGlobal and IInstance modules, loaded as a package on the engine's own base classes."""
    for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        sys.modules.pop(cached, None)
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    try:
        yield types.SimpleNamespace(
            IGlobal=importlib.import_module(f'{_PACKAGE}.IGlobal'),
            IInstance=importlib.import_module(f'{_PACKAGE}.IInstance'),
        )
    finally:
        for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
            sys.modules.pop(cached, None)


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


def _iglobal(node, monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={})
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(node.IGlobal.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _instance(node, client):
    """An instance bound to a control whose client is ``client``."""
    glb = types.SimpleNamespace(config=control_config(_LOGICAL_TYPE, {}), client=client)
    return bind_call(node.IInstance.IInstance(), glb)


def _upstream_client(replies):
    """The proxy's client on a stand-in upstream answering each attempt with the next reply (the last repeats)."""
    seen = []

    def upstream(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(reply, json=_CHAT)

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    return client, seen


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_v0_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'v0'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'apikey': 'REAL-v0-key'})


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [
            {'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'V', 'config': {'apikey': '${ROCKETRIDE_V0_APIKEY}'}}
        ],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert 'apikey' not in result.pipeline['components'][0]['config']
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def _assert_through_the_proxy(request, path):
    """One request reached ``path`` under the connection's URL with the label, the engine's token and no key."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into authorization
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)


def test_a_generation_goes_to_the_connections_chats_with_the_label_and_no_key(node, monkeypatch):
    with StandInProxy(_CHAT) as proxy:
        iglobal = _iglobal(node, monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        out = _instance(node, iglobal.client).generate_ui({'prompt': 'make a button'})
        iglobal.endGlobal()

    assert out['success'] is True and out['chat_id'] == 'chat-abc' and out['code'] == 'code'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chats')
    assert request['body'] == {'message': 'make a button'}


@pytest.mark.parametrize(
    ('chat_id', 'segment'), [('chat-abc', 'chat-abc'), ('a/b', 'a%2Fb'), ('../../projects', '..%2F..%2Fprojects')]
)
def test_a_refinement_goes_to_its_chats_messages_with_the_id_as_one_segment(node, monkeypatch, chat_id, segment):
    with StandInProxy(_CHAT) as proxy:
        iglobal = _iglobal(node, monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        out = _instance(node, iglobal.client).refine_ui({'prompt': 'make it blue', 'chat_id': chat_id})
        iglobal.endGlobal()

    assert out['success'] is True
    (request,) = proxy.requests
    _assert_through_the_proxy(request, f'/chats/{segment}/messages')
    assert request['body'] == {'message': 'make it blue'}


@pytest.mark.parametrize('chat_id', ['.', '..', ' .. '])
def test_a_dot_segment_chat_id_is_refused_and_nothing_is_sent(node, monkeypatch, chat_id):
    # quote() keeps "." and "..", and httpx would resolve /chats/../messages to /messages
    with StandInProxy(_CHAT) as proxy:
        iglobal = _iglobal(node, monkeypatch, egress_credential(proxy.url(_BASE)))
        iglobal.beginGlobal()
        with pytest.raises(ValueError, match='chat_id is not a chat id'):
            _instance(node, iglobal.client).refine_ui({'prompt': 'make it blue', 'chat_id': chat_id})
        iglobal.endGlobal()

    assert proxy.requests == []


# =============================================================================
# Retries, timeouts and failures
# =============================================================================


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out'), httpx.ConnectError('refused')],
    ids=['429', '503', 'timeout', 'connect'],
)
def test_a_transient_failure_is_retried_with_the_120_second_timeout_on_every_attempt(node, transient, waits):
    client, seen = _upstream_client([transient, transient, transient, 200])
    with client:
        out = _instance(node, client).generate_ui({'prompt': 'p'})

    assert out['success'] is True
    assert [request.extensions['timeout'] for request in seen] == [_ONE_TWENTY] * 4
    assert waits == [2, 4, 8]


def test_four_attempts_at_most_then_the_failure_names_v0_and_its_status(node, waits):
    client, seen = _upstream_client([503])
    with client, pytest.raises(RuntimeError) as raised:
        _instance(node, client).generate_ui({'prompt': 'p'})

    assert len(seen) == 4
    # R344 L2: v0 and its status, never httpx's text naming the egress proxy's address
    assert str(raised.value) == 'v0 request failed (HTTP 503)'


def test_a_refused_key_is_not_retried_and_v0s_message_is_named(node, waits):
    client, seen = _upstream_client([httpx.Response(401, json={'error': {'message': 'Invalid API key'}})])
    with client, pytest.raises(RuntimeError) as raised:
        _instance(node, client).generate_ui({'prompt': 'p'})

    assert len(seen) == 1
    assert str(raised.value) == 'v0 request failed (HTTP 401): Invalid API key'


def test_a_redirect_is_not_followed_and_raises(node, waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client, pytest.raises(RuntimeError, match=r'^v0 request failed \(HTTP 302\)$'):
        _instance(node, client).generate_ui({'prompt': 'p'})

    assert len(seen) == 1


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason_and_never_its_address(node, waits):
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The v0 credential does not allow this request'},
    )
    client, seen = _upstream_client([refusal])
    with client, pytest.raises(RuntimeError) as raised:
        _instance(node, client).refine_ui({'prompt': 'p', 'chat_id': 'abc'})

    assert len(seen) == 1
    assert str(raised.value) == 'v0 request refused by the egress proxy: The v0 credential does not allow this request'
    assert '/h/v0' not in str(raised.value) and '7480' not in str(raised.value)


def test_a_body_that_is_not_json_raises(node):
    client, _ = _upstream_client([httpx.Response(200, text='<html>not json</html>')])
    with client, pytest.raises(RuntimeError, match='non-JSON'):
        _instance(node, client).generate_ui({'prompt': 'p'})


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_ending_the_control_closes_its_client(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
