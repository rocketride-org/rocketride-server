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
The Oura tool with no token of its own reaches the Oura API through its connection at the egress proxy.

The node keeps its token field: a token set there (directly or as a
``${ROCKETRIDE_OURA_TOKEN}`` reference) runs the node exactly as before, with
no connection. With the field empty, its service's ``oura`` credential
applies (``"when": {"token": [null]}``): ``IGlobal.beginGlobal`` builds one
httpx client on ``self.server.credential()`` (``ai.egress.client.http_client``),
whose base URL is the Oura API's /v2 at the proxy, and every call goes
through it. These tests run the tool's real client against a stand-in
upstream on an ``httpx.MockTransport`` and check: Oura's paths under the
connection's URL, the label and the engine's token, no Authorization at all
(the proxy writes the connection's token into it) and no token anywhere in the
node, each tool's result as before, and a refusal by the proxy named in its
own words; and that a token set in the field asks for no connection.
"""

import importlib
import sys
import types
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import resolveConfig

from ai.egress.client import http_client
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_oura'

_LOGICAL_TYPE = 'tool_oura'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/oura/v2'

#: What a stand-in answers a collection listing with.
_PAGE = {'data': [{'id': 'd1', 'day': '2026-07-01', 'score': 81}], 'next_token': None}

#: What a stand-in answers the personal info with.
_PERSON = {'id': 'u1', 'age': 40, 'email': 'owner@example.com'}

#: A token a pipe stores in the field: token mode.
_TOKEN = 'oura-REAL-token'


def _modules():
    """The node's IGlobal and IInstance modules."""
    return (
        importlib.import_module('nodes.tool_oura.IGlobal'),
        importlib.import_module('nodes.tool_oura.IInstance'),
    )


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits, recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


def _iglobal(monkeypatch, credential=None, conn_config=None):
    """An IGlobal of the node on ``conn_config`` (none: no token); with a credential, ``self.server`` hands it that connection."""
    module, _ = _modules()
    iglobal = module.IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=dict(conn_config or {}))
    # The requirements install is the engine's: not run here
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(load_depends=lambda *a, **kw: None))
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(module.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _instance(client):
    """An instance on a connection-mode control (no token) whose client is ``client``."""
    _, module = _modules()
    inst = module.IInstance.__new__(module.IInstance)
    inst.IGlobal = types.SimpleNamespace(token='', client=client)
    return inst


def _upstream_client(answer):
    """The proxy's client on a stand-in upstream: it records each request and answers it with ``answer(request)``."""
    seen = []

    def upstream(request):
        seen.append(request)
        return answer(request)

    client = http_client(egress_credential(f'http://127.0.0.1:7480{_BASE}'), transport=httpx.MockTransport(upstream))
    return client, seen


def _oura(request):
    """Oura's answer: the personal info, else one page of a collection, else one document."""
    rest = request.url.path.removeprefix(f'{_BASE}/usercollection/')
    if rest == 'personal_info':
        return httpx.Response(200, json=_PERSON)
    if '/' in rest:
        return httpx.Response(200, json=_PAGE['data'][0])
    return httpx.Response(200, json=_PAGE)


# =============================================================================
# The declaration: the field stays, the connection applies without it
# =============================================================================


def test_the_service_keeps_the_token_and_declares_an_oura_credential_only_without_one():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'oura', 'when': {'token': [None]}}
    assert service['properties'] == ['type', 'oura.token']
    # The token stays, secret, fed by its variable as before; optional now, so a pipe without one runs
    # on the connection
    token = service['propertyDefinitions']['oura.token']
    assert (token['secret'], token['env'], token.get('optional')) == (True, 'ROCKETRIDE_OURA_TOKEN', True)
    assert 'required' not in token
    # Nothing is dropped: no legacy entry names the token
    assert service['legacy']['dropped'] == []
    assert 'warn' not in service['legacy']


def test_the_config_takes_a_token_or_none():
    """Catalog-dependent: the engine must serve this tree's tool_oura schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert resolveConfig(schema, {'token': _TOKEN})['token'] == _TOKEN
    assert not resolveConfig(schema, {}).get('token')


def _converted(stored):
    pipeline = {
        'name': 'O',
        'project_id': 'o',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'O', 'config': stored}],
    }
    return convert_pipeline(pipeline)


def test_a_pipe_saved_with_a_token_keeps_it_and_hears_nothing():
    """Catalog-dependent (the converter reads the engine's definition). An existing pipe sees no change."""
    result = _converted({'token': '${ROCKETRIDE_OURA_TOKEN}'})

    assert not result.errors
    assert result.pipeline['components'][0]['config']['token'] == '${ROCKETRIDE_OURA_TOKEN}'
    assert not any('token' in w['message'].lower() for w in result.warnings)


# =============================================================================
# Each mode's choice at start
# =============================================================================


def test_a_token_set_asks_for_no_connection_and_runs_as_before(monkeypatch):
    """Token mode: the token is read as before, and ``self.server.credential()`` is never called."""

    def refused():
        raise AssertionError('token mode asked for a connection')

    iglobal = _iglobal(monkeypatch, conn_config={'token': f'  {_TOKEN}  '})
    monkeypatch.setattr(type(iglobal), 'server', types.SimpleNamespace(credential=refused))
    iglobal.beginGlobal()
    try:
        assert iglobal.token == _TOKEN and iglobal.client is None
        # Each call is authorized with the token, as before
        _, module = _modules()
        inst = module.IInstance.__new__(module.IInstance)
        inst.IGlobal = iglobal
        assert inst._auth() == _TOKEN
    finally:
        iglobal.endGlobal()


def test_no_token_takes_the_connection_and_holds_no_token(monkeypatch):
    monkeypatch.setenv('ROCKETRIDE_OURA_TOKEN', 'oura-from-env')
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    try:
        assert iglobal.token == ''
        assert str(iglobal.client.base_url) == f'http://127.0.0.1:7480{_BASE}/'
        # No token in the node: not in its config, its client's headers, or anything it holds
        assert not iglobal.config.get('token')
        assert 'authorization' not in {name.lower() for name in iglobal.client.headers}
        assert 'oura-from-env' not in repr(vars(iglobal)) + repr(dict(iglobal.client.headers))
    finally:
        iglobal.endGlobal()


# =============================================================================
# The tools, through the connection
# =============================================================================


def test_personal_info_goes_to_the_connections_url_with_the_label_and_no_token(monkeypatch):
    """The client beginGlobal builds: Oura's path under the connection, the label and the engine's token, no token."""
    seen = []

    def upstream(request):
        seen.append(request)
        return _oura(request)

    # The client beginGlobal builds, exactly as built, on a stand-in transport
    monkeypatch.setattr(
        'ai.egress.client.http_client',
        lambda credential: http_client(credential, transport=httpx.MockTransport(upstream)),
    )
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    try:
        result = _instance(iglobal.client).personal_info({})
    finally:
        iglobal.endGlobal()

    # The tool's result is Oura's answer, as before
    assert result == _PERSON
    (request,) = seen
    assert request.method == 'GET'
    assert request.url.path == f'{_BASE}/usercollection/personal_info'
    assert request.headers[CREDENTIAL_HEADER] == LABEL
    assert request.headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No token of the node's in any slot: the proxy writes the connection's into authorization
    assert 'authorization' not in request.headers
    assert request.headers['accept'] == 'application/json'


@pytest.mark.parametrize(
    ('tool', 'args', 'path', 'query'),
    [
        ('personal_info', {}, '/usercollection/personal_info', {}),
        (
            'sleep_daily',
            {'start_date': '2026-07-01', 'end_date': '2026-07-08'},
            '/usercollection/daily_sleep',
            {'start_date': '2026-07-01', 'end_date': '2026-07-08'},
        ),
        (
            'heartrate',
            {'start_datetime': '2026-07-01T00:00:00+00:00', 'end_datetime': '2026-07-01T06:00:00+00:00'},
            '/usercollection/heartrate',
            {'start_datetime': '2026-07-01T00:00:00+00:00', 'end_datetime': '2026-07-01T06:00:00+00:00'},
        ),
        ('ring_configuration', {}, '/usercollection/ring_configuration', {}),
        ('vo2_max', {'next_token': 'page-2'}, '/usercollection/vO2_max', {'next_token': 'page-2'}),
        ('document_get', {'collection': 'workout', 'document_id': 'doc-1'}, '/usercollection/workout/doc-1', {}),
    ],
)
def test_each_tool_calls_its_path_under_the_connections_url(tool, args, path, query):
    """Every kind of call the type's allow list names, GET only, under /h/oura/v2, with no token."""
    client, seen = _upstream_client(_oura)
    with client:
        getattr(_instance(client), tool)(args)

    assert [(request.method, request.url.path) for request in seen] == [('GET', f'{_BASE}{path}')]
    assert dict(parse_qsl(seen[0].url.query.decode())) == query
    assert 'authorization' not in seen[0].headers


def test_a_collection_tool_returns_its_result_as_before():
    client, _ = _upstream_client(_oura)
    with client:
        result = _instance(client).sleep_daily({'start_date': '2026-07-01', 'end_date': '2026-07-08'})

    assert result == {
        'data': _PAGE['data'],
        'next_token': None,
        'query': {'collection': 'daily_sleep', 'start_date': '2026-07-01', 'end_date': '2026-07-08'},
    }


def test_daily_summary_reads_its_four_collections_through_the_connection():
    client, seen = _upstream_client(_oura)
    with client:
        result = _instance(client).daily_summary({'start_date': '2026-07-01', 'end_date': '2026-07-08'})

    assert [request.url.path for request in seen] == [
        f'{_BASE}/usercollection/{name}'
        for name in ('daily_sleep', 'daily_readiness', 'daily_activity', 'daily_stress')
    ]
    assert [day['day'] for day in result['days']] == ['2026-07-01']


# =============================================================================
# Failures
# =============================================================================


def test_a_refusal_by_the_egress_proxy_names_the_proxys_reason():
    refusal = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The oura credential does not allow this request'},
    )
    client, seen = _upstream_client(lambda request: refusal)
    with client:
        with pytest.raises(ValueError) as exc_info:
            _instance(client).personal_info({})

    # A 403 is never retried, and the proxy's body is never read as Oura's
    assert len(seen) == 1
    assert (
        str(exc_info.value)
        == 'Oura request refused by the egress proxy: The oura credential does not allow this request'
    )


def test_oura_unreachable_from_the_proxy_is_named_in_the_proxys_words(waits):
    refusal = httpx.Response(
        502,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'upstream_unreachable', 'message': 'oura could not be reached'},
    )
    client, seen = _upstream_client(lambda request: refusal)
    with client:
        with pytest.raises(ValueError, match='refused by the egress proxy: oura could not be reached'):
            _instance(client).ring_configuration({})

    # A read: retried under the shared policy, as Oura's own 5xx is
    assert len(seen) == 4


def test_a_token_oura_refuses_keeps_its_message():
    client, _ = _upstream_client(lambda request: httpx.Response(401, json={'detail': 'Invalid token'}))
    with client:
        with pytest.raises(ValueError) as exc_info:
            _instance(client).personal_info({})

    assert str(exc_info.value) == ('Oura authentication failed (401) — check the access token: Invalid token')


def test_a_transport_failure_names_no_address(waits):
    def upstream(request):
        raise httpx.ConnectError('connection refused by 127.0.0.1:7480')

    client, _ = _upstream_client(upstream)
    with client:
        with pytest.raises(ValueError) as exc_info:
            _instance(client).personal_info({})

    assert str(exc_info.value) == 'Oura request failed (ConnectError)'


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_no_connection_for_a_token_saved_empty_says_what_to_do(monkeypatch):
    """
    An older engine saved ``"token": ""`` encrypted: the server read it as set (token mode) and chose no
    connection, the node decrypts it empty (connection mode). The refusal says what to do, not the bare gateway words.
    """
    no_connection = importlib.import_module('rocketlib.gateway').NoConnectionError

    def refused():
        raise no_connection('this node has no connection: its service declares none')

    iglobal = _iglobal(monkeypatch)
    monkeypatch.setattr(type(iglobal), 'server', types.SimpleNamespace(credential=refused))
    with pytest.raises(no_connection) as raised:
        iglobal.beginGlobal()
    assert str(raised.value) == (
        'tool_oura: token is saved empty (or its variable is empty), so this pipe was given no connection: '
        'clear the variable reference to use an Oura connection or give the variable a token; '
        'a token saved empty is fixed by saving the pipe again'
    )
    assert iglobal.client is None


def test_ending_the_control_closes_its_client(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    client = iglobal.client
    iglobal.endGlobal()

    assert client.is_closed and iglobal.client is None
