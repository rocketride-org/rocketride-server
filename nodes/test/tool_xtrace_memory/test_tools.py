# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the xtrace_memory node.

No server, no live xTrace. ``IGlobal.beginGlobal`` fetches the node's
``xtrace`` connection and builds one httpx client from its key, org id and
endpoint, and every request goes through it. The tool tests patch the module's
``_request_with_retry``; the request layer itself is run for real against a
stand-in upstream on an ``httpx.MockTransport``.

Covers:
* ``_split_group_ids`` — comma-string / list / empty parsing.
* ``_coerce_messages`` — messages array, ``content`` fallback, role default.
* ``remember`` — payload shape, scope/conv defaults, terminal vs a call with no caller.
* ``recall`` — payload shape, scope requirement, response shaping.
* the memory scope — the user is each call's caller (two callers of one control
  keep two memories), never the node's config nor a tool argument; the group,
  agent and app ids are the node's settings.
* the request layer — the paths under the connection's URL, the key and the
  org id on each request, the retry policy (ingest retries a 429 only), and each failure as one
  sentence that names no key, org id, host or xTrace text.
* the declaration, the control's life and the conversion of a pipe saved
  with a key, an org id and an endpoint.
"""

from __future__ import annotations

import importlib
import json
import ssl
import types
from pathlib import Path

import httpx
import pytest
from rocketlib.config import ConfigError

from rocketlib.testing.credentials import CredentialRefused, StandInServer


from test.framework.discovery import _parse_service_json

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_xtrace_memory'

_LOGICAL_TYPE = 'rocketride.tool_xtrace_memory'

#: xTrace's production API, the default region's
_ORIGIN = 'https://api.production.xtrace.ai'

#: The key and org id of the node's xTrace connection, as the stand-in server serves them
_KEY = 'xtk_test_connection_key'  # gitleaks:allow
_ORG = 'org_test'

#: The sentence for a key (or org id) xTrace refuses.
_KEY_REFUSED = 'xTrace Memory: xTrace refused the key: check the connection chosen for this node in Agent Connections'

IGlobalMod = importlib.import_module('nodes.tool_xtrace_memory.IGlobal')
IInstanceMod = importlib.import_module('nodes.tool_xtrace_memory.IInstance')
IGlobal = IGlobalMod.IGlobal
IInstance = IInstanceMod.IInstance
_coerce_messages = IInstanceMod._coerce_messages
_split_group_ids = IInstanceMod.split_group_ids


def _passthrough(args, tool_name=None):
    return args if isinstance(args, dict) else {}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _pin_normalizer(monkeypatch):
    """Pin the input normalizer to a passthrough per test (scoped + auto-restored)."""
    monkeypatch.setattr(IInstanceMod, 'normalize_tool_input', _passthrough)


@pytest.fixture
def waits(monkeypatch):
    """The retry policy's waits (and the ingest poll's), recorded instead of slept."""
    slept = []
    monkeypatch.setattr('time.sleep', slept.append)
    return slept


#: The stand-in for a control's client in the tool tests (the request layer is patched, it is never used).
_CLIENT = object()


#: The ingest and recall options a call binds when a test names none
_CALL_SETTINGS = {
    'wait': True,
    'ingest_timeout': 30,
    'extract_artifacts': False,
    'search_mode': 'compose',
    'search_limit': 10,
}


def _make_global(**overrides):
    """An IGlobal holding a stand-in client and the node's shared scope, carrying the options its calls bind."""
    glb = IGlobal()
    glb.client = overrides.pop('client', _CLIENT)
    # The group ids and the agent and app ids are the node's setting, held by the control; the user is each
    # call's caller (``_instance``), never the control's
    glb.group_ids = tuple(overrides.pop('group_ids', ()))
    glb.agent_id = overrides.pop('agent_id', '')
    glb.app_id = overrides.pop('app_id', '')
    glb.call_settings = {**_CALL_SETTINGS, **overrides}
    return glb


@pytest.fixture
def captured(monkeypatch):
    """Patch the HTTP layer; record the last call and return a canned body."""
    state = {'calls': [], 'response': {}}

    def fake_request(method, path, client, *, payload=None, params=None, **kw):
        state['calls'].append(
            {
                'method': method,
                'path': path,
                'client': client,
                'payload': payload,
                'params': params,
                'idempotent': kw.get('idempotent', True),
            }
        )
        return state['response']

    monkeypatch.setattr(IInstanceMod, '_request_with_retry', fake_request)
    return state


def _instance(glb, user='alice'):
    """
    One call on ``glb``, by the caller ``user``.

    Args:
        glb: The control's IGlobal; one made by ``_make_global`` lends its call settings, any other the defaults.
        user: The caller's user id, bound as the engine binds it; None binds no caller (``NO_CALLER``).

    Returns:
        The instance.
    """
    inst = IInstance()
    inst.IGlobal = glb
    # The ingest/recall options are the call's settings
    inst._settings = types.SimpleNamespace(**getattr(glb, 'call_settings', _CALL_SETTINGS))
    # The user is the call's caller, bound once as the engine binds it; with none bound the call has NO_CALLER
    if user is not None:
        inst._caller = {'userId': user, 'orgId': _ORG}
    inst._conv_id = 'conv_fixed'
    return inst


def _upstream_client(replies):
    """
    The node's client on a stand-in upstream answering each attempt with the next reply (the last repeats).

    A reply is an int status (answered with an empty JSON object), an
    ``httpx.Response`` (answered as a fresh copy each time), an exception to
    raise, or a JSON body answered with 200.
    """
    seen = []

    def upstream(request):
        seen.append(request)
        reply = replies[min(len(seen), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json={})
        if isinstance(reply, httpx.Response):
            return httpx.Response(reply.status_code, headers=reply.headers, content=reply.content)
        return httpx.Response(200, json=reply)

    client = httpx.Client(
        base_url=_ORIGIN,
        headers={'x-api-key': _KEY, 'X-Org-Id': _ORG},
        transport=httpx.MockTransport(upstream),
    )
    return client, seen


#: The httpx form of the 35-second timeout each request is sent with.
_THIRTY_FIVE = {'connect': 35, 'read': 35, 'write': 35, 'pool': 35}


def _search(client):
    """One idempotent request (a recall's search) through ``client``."""
    return IInstanceMod._request_with_retry('POST', '/v1/memories/search', client, payload={'query': 'q'})


def _ingest(client):
    """One non-idempotent request (a remember's ingest) through ``client``."""
    return IInstanceMod._request_with_retry(
        'POST', '/v1/memories', client, payload={'messages': []}, params={'wait': 'true'}, idempotent=False
    )


# ---------------------------------------------------------------------------
# The declaration and the conversion
# ---------------------------------------------------------------------------


def test_the_service_declares_an_xtrace_credential_and_no_key_org_or_endpoint():
    service = _parse_service_json(str(_NODE_DIR / 'services.json'))

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'xtrace',
        'properties': [
            'xtrace_memory.apikey',
            'xtrace_memory.region',
            'xtrace_memory.orgId',
            'xtrace_memory.customEndpoint',
            'xtrace_memory.caCertificate',
        ],
    }
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    for gone in ('api_key', 'org_id', 'base_url'):
        assert gone not in declared
    # No environment variable feeds the node any more
    assert 'ROCKETRIDE_XTRACE_APIKEY' not in declared
    assert not any('env' in definition for definition in service['propertyDefinitions'].values())
    # The old-format section is gone: no pipeline is converted any more
    assert 'legacy' not in service
    # The tile named the org id, which is the connection's now
    assert service['tile'] == []
    assert set(service['test']['connection']) == {'fields', 'secretFields'}
    assert service['test']['connection']['fields']['region'] == 'production'
    assert set(service['test']['connection']['fields']) == {'region', 'orgId'}
    assert set(service['test']['connection']['secretFields']) == {'apikey'}


def _configured_global(conn_config=None):
    """Create an IGlobal on a stored config; ``self.config`` resolves it through the engine's schema.

    The config holds no user: the user is each call's caller (``_instance``).
    """
    config = dict(conn_config or {})
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config)
    return glb


@pytest.mark.parametrize('name', ['api_key', 'org_id', 'base_url'])
def test_the_config_holds_no_key_org_or_endpoint(name):
    with pytest.raises(ConfigError, match=name):
        _configured_global({name: 'value'}).beginGlobal()


# ---------------------------------------------------------------------------
# IGlobal: the control's life
# ---------------------------------------------------------------------------


def _serve(monkeypatch, **fields):
    """``self.server`` is a stand-in serving the node's xtrace connection with ``fields`` over the key and org id."""
    server = StandInServer({'xtrace': {'apikey': _KEY, 'orgId': _ORG, **fields}})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(IGlobal, 'server', server)
    return server


@pytest.fixture
def connection(monkeypatch):
    """``self.server`` hands the node its connection: the key and org id, no region (production)."""
    return _serve(monkeypatch)


def test_begin_global_builds_the_client_on_the_connection_and_the_call_reads_its_options(connection):
    """Starting the node builds the client from the connection's key and reads the scope; the options are each call's."""
    glb = _configured_global({'group_ids': 'grp_a, grp_b', 'wait': False, 'search_limit': 5})
    glb.beginGlobal()
    assert connection.fetches == ['xtrace'], 'one fetch, in beginGlobal'
    assert isinstance(glb.client, httpx.Client)
    assert str(glb.client.base_url).rstrip('/') == _ORIGIN
    assert (glb.client.headers['x-api-key'], glb.client.headers['x-org-id']) == (_KEY, _ORG)

    # The group ids are the node's; the user is the caller's (no caller is bound here, so none); the options
    # are a call's
    inst = IInstance()
    inst.IGlobal = glb
    inst._settings = types.SimpleNamespace(
        agent_id='',
        app_id='',
        wait=False,
        ingest_timeout=45,
        extract_artifacts=True,
        search_mode='retrieve',
        search_limit=5,
    )
    call = inst._call_options()
    assert call.user_id == ''
    assert call.group_ids == ['grp_a', 'grp_b']
    assert (call.wait, call.extract_artifacts) == (False, True)
    assert (call.ingest_timeout, call.search_mode, call.search_limit) == (45, 'retrieve', 5)
    glb.endGlobal()


@pytest.mark.parametrize(
    ('fields', 'origin'),
    [
        ({'region': 'staging'}, 'https://api.staging.xtrace.ai'),
        (
            {'region': 'staging', 'customEndpoint': 'https://xtrace.internal.example/'},
            'https://xtrace.internal.example',
        ),
    ],
    ids=['staging', 'custom-endpoint'],
)
def test_the_client_goes_to_the_connections_region_or_its_custom_endpoint(monkeypatch, fields, origin):
    _serve(monkeypatch, **fields)
    glb = _configured_global({})
    glb.beginGlobal()
    assert str(glb.client.base_url).rstrip('/') == origin
    glb.endGlobal()


def test_a_custom_endpoints_ca_is_trusted_beside_the_usual_roots_and_a_region_uses_none(monkeypatch):
    """The client trusts a custom endpoint's CA beside certifi's roots; on a region, or with no CA, as before."""
    from .._operator_ca import common_names, no_operator_ca, private_ca

    # No operator CA, so a client with no connection CA is built with httpx's own roots, as before
    no_operator_ca(monkeypatch)
    built = []
    real = httpx.Client

    def recording(**kwargs):
        built.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'Client', recording)
    ca = private_ca('xTrace connection test CA')
    for fields in (
        {'customEndpoint': 'https://xtrace.internal.example', 'caCertificate': ca},
        {'region': 'staging', 'caCertificate': ca},
        {'customEndpoint': 'https://xtrace.internal.example'},
    ):
        _serve(monkeypatch, **fields)
        glb = _configured_global({})
        glb.beginGlobal()
        glb.endGlobal()

    custom, region, no_ca = built
    trusted = common_names(custom['verify'])
    assert 'xTrace connection test CA' in trusted and len(trusted) > 1
    assert 'verify' not in region and 'verify' not in no_ca


def test_a_refused_fetch_fails_begin_global(connection):
    connection.refuse('xtrace', 'not_chosen', 'No connection is chosen for this node')
    glb = _configured_global({})
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert glb.client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in _NODE_DIR.glob('*.py'):
        assert 'ai.credentials' not in path.read_text(encoding='utf-8'), path.name


def test_a_stored_value_off_the_schema_stops_the_node_before_its_connection_is_read():
    with pytest.raises(ConfigError, match='search_limit'):
        _configured_global({'search_limit': 500}).beginGlobal()


def test_ending_the_control_closes_its_client(connection):
    glb = _configured_global({})
    glb.beginGlobal()
    http = glb.client
    glb.endGlobal()

    assert http.is_closed and glb.client is None


# ---------------------------------------------------------------------------
# The request layer, through a stand-in upstream
# ---------------------------------------------------------------------------


def test_an_ingest_goes_to_the_connections_url_with_the_key_and_org():
    client, seen = _upstream_client([{'id': 'job_1', 'status': 'succeeded'}])
    with client:
        assert _ingest(client) == {'id': 'job_1', 'status': 'succeeded'}

    (request,) = seen
    assert request.method == 'POST'
    assert str(request.url) == f'{_ORIGIN}/v1/memories?wait=true'
    assert (request.headers['x-api-key'], request.headers['x-org-id']) == (_KEY, _ORG)
    assert request.headers['accept'] == 'application/json'
    assert request.headers['content-type'] == 'application/json'
    assert request.extensions['timeout'] == _THIRTY_FIVE
    assert json.loads(request.content) == {'messages': []}


def test_a_job_poll_is_a_get_of_the_job_and_an_empty_body_reads_as_none():
    client, seen = _upstream_client([httpx.Response(200, content=b'')])
    with client:
        assert IInstanceMod._request_with_retry('GET', '/v1/memories/jobs/job_1', client) == {}

    (request,) = seen
    assert request.method == 'GET'
    assert request.url.path == '/v1/memories/jobs/job_1'
    assert request.content == b''


@pytest.mark.parametrize(
    'transient',
    [429, 503, httpx.ReadTimeout('timed out')],
    ids=['429', '503', 'timeout'],
)
def test_an_idempotent_request_retries_a_429_a_5xx_and_a_timeout(transient, waits):
    client, seen = _upstream_client([transient, transient, transient, {'data': []}])
    with client:
        assert _search(client) == {'data': []}

    assert len(seen) == 4
    assert waits == [2, 4, 8]


def test_an_ingest_retries_a_429_only(waits):
    client, seen = _upstream_client([429, {'id': 'job_1'}])
    with client:
        assert _ingest(client) == {'id': 'job_1'}
    assert len(seen) == 2

    for ambiguous in (503, httpx.ReadTimeout('timed out')):
        client, seen = _upstream_client([ambiguous])
        with client, pytest.raises(RuntimeError):
            _ingest(client)
        assert len(seen) == 1


def test_a_connection_failure_is_not_retried(waits):
    client, seen = _upstream_client([httpx.ConnectError('sentinel-secret refused')])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert len(seen) == 1
    assert str(error.value) == (
        'xTrace Memory: could not reach xTrace (unreachable): check the connection chosen for this node in '
        'Agent Connections'
    )


def test_four_attempts_at_most_then_the_failure_names_the_status_only(waits):
    client, seen = _upstream_client([httpx.Response(503, text='sentinel-secret')])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert len(seen) == 4
    assert str(error.value) == 'xtrace_memory: request failed (HTTP 503): HTTPError'


def test_timeouts_on_every_attempt_name_the_classification(waits):
    client, seen = _upstream_client([httpx.ReadTimeout('sentinel-secret')])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert len(seen) == 4
    assert str(error.value) == (
        'xTrace Memory: could not reach xTrace (timed out): check the connection chosen for this node in '
        'Agent Connections'
    )


@pytest.mark.parametrize('status', [401, 403])
def test_a_refused_key_names_the_connection_and_is_not_retried(status, waits):
    client, seen = _upstream_client([httpx.Response(status, json={'detail': 'sentinel-secret'})])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert len(seen) == 1
    assert str(error.value) == _KEY_REFUSED


def test_a_tls_failure_on_the_hop_is_named_as_such():
    failure = httpx.ConnectError('handshake failed')
    failure.__cause__ = ssl.SSLError('sentinel-secret')
    client, _ = _upstream_client([failure])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert str(error.value) == (
        'xTrace Memory: could not reach xTrace (TLS refused): check the connection chosen for this node in '
        'Agent Connections'
    )


def test_a_redirect_is_not_followed(waits):
    client, seen = _upstream_client([httpx.Response(302, headers={'location': 'https://elsewhere.example/'})])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert len(seen) == 1
    assert str(error.value) == 'xtrace_memory: request failed (HTTP 302): HTTPError'


def test_the_log_names_the_failures_type_and_its_sanitized_text(monkeypatch, waits):
    logged = []
    monkeypatch.setattr(IInstanceMod, 'debug', logged.append)
    client, _ = _upstream_client([httpx.Response(400, json={})])
    with client, pytest.raises(RuntimeError):
        _search(client)

    (line,) = logged
    assert line.startswith('xtrace_memory: POST /v1/memories/search failed: HTTPStatusError: ')
    # httpx's text names xTrace's URL: the log carries it sanitized
    assert '<url>' in line and 'api.production.xtrace.ai' not in line


def test_a_body_that_is_not_json_fails_as_before():
    client, _ = _upstream_client([httpx.Response(200, text='<html>not json</html>')])
    with client, pytest.raises(RuntimeError) as error:
        _search(client)

    assert str(error.value) == 'xtrace_memory: request failed: JSONDecodeError'


def test_a_control_with_no_client_fails_the_tools_without_raising():
    inst = _instance(_make_global(client=None))

    remembered = inst.remember({'content': 'hello'})
    recalled = inst.recall({'query': 'q'})

    assert remembered == {
        'success': False,
        'status': 'failed',
        'error': 'xtrace_memory: the xTrace client is not initialized',
    }
    assert recalled == {
        'success': False,
        'context': '',
        'results': [],
        'count': 0,
        'error': 'xtrace_memory: the xTrace client is not initialized',
    }


def test_a_failed_recall_carries_the_sentence_in_its_error_field(waits):
    client, _ = _upstream_client([httpx.Response(401, json={})])
    with client:
        out = _instance(_make_global(client=client)).recall({'query': 'q'})

    assert out == {'success': False, 'context': '', 'results': [], 'count': 0, 'error': _KEY_REFUSED}


def test_a_remember_polls_its_job_through_the_same_client(waits):
    client, seen = _upstream_client(
        [
            {'id': 'job_1', 'status': 'running'},
            {'id': 'job_1', 'status': 'succeeded', 'result': {'memories_created': [{'id': 'm1'}]}},
        ]
    )
    with client:
        out = _instance(_make_global(client=client)).remember({'content': 'I am vegetarian'})

    assert out == {
        'success': True,
        'status': 'succeeded',
        'job_id': 'job_1',
        'memories_created': [{'id': 'm1'}],
        'error': '',
    }
    assert [(request.method, request.url.path) for request in seen] == [
        ('POST', '/v1/memories'),
        ('GET', '/v1/memories/jobs/job_1'),
    ]


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_split_group_ids_variants():
    assert _split_group_ids('grp_a, grp_b ,grp_c') == ['grp_a', 'grp_b', 'grp_c']
    assert _split_group_ids(['grp_a', ' grp_b ']) == ['grp_a', 'grp_b']
    assert _split_group_ids('') == []
    assert _split_group_ids(None) == []


def test_coerce_messages_variants():
    assert _coerce_messages([{'role': 'user', 'content': 'hi'}], None, None) == [{'role': 'user', 'content': 'hi'}]
    # content fallback with default role
    assert _coerce_messages(None, 'I am vegetarian', None) == [{'role': 'user', 'content': 'I am vegetarian'}]
    # explicit role honored
    assert _coerce_messages(None, 'noted', 'assistant') == [{'role': 'assistant', 'content': 'noted'}]
    # blank / empty drops
    assert _coerce_messages(None, '   ', None) == []
    assert _coerce_messages([{'role': 'user', 'content': ''}], None, None) == []


# ---------------------------------------------------------------------------
# remember
# ---------------------------------------------------------------------------


def test_remember_builds_payload_and_returns_terminal(captured):
    captured['response'] = {
        'id': 'job_1',
        'status': 'succeeded',
        'result': {'memories_created': [{'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian'}]},
    }
    inst = _instance(_make_global(extract_artifacts=True, group_ids=['grp_x']))

    out = inst.remember({'content': 'I am vegetarian'})

    assert out['success'] is True
    assert out['status'] == 'succeeded'
    assert out['job_id'] == 'job_1'
    assert out['memories_created'] == [{'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian'}]

    call = captured['calls'][-1]
    assert call['method'] == 'POST'
    assert call['path'] == '/v1/memories'
    assert call['client'] is _CLIENT
    assert call['params'] == {'wait': 'true'}
    p = call['payload']
    assert p['messages'] == [{'role': 'user', 'content': 'I am vegetarian'}]
    assert p['user_id'] == 'alice'
    assert p['conv_id'] == 'conv_fixed'
    assert p['extract_artifacts'] is True
    assert p['group_ids'] == ['grp_x']
    # ingest is a non-idempotent write — must not auto-retry on 5xx/timeout
    assert call['idempotent'] is False


def test_a_failed_ingest_job_shows_its_reason_sanitized(captured):
    # xTrace's own text for a failed job loses any URL, host and key before it reaches the agent
    captured['response'] = {
        'id': 'job_9',
        'status': 'failed',
        'error': {'message': 'extraction failed calling https://llm.internal.example/v1 with api_key=sk-SENTINEL'},
    }

    out = _instance(_make_global()).remember({'content': 'I am vegetarian'})

    assert out['success'] is False
    assert out['status'] == 'failed'
    assert out['error'].startswith('extraction failed calling ')
    assert 'llm.internal.example' not in out['error']
    assert 'sk-SENTINEL' not in out['error']


def test_remember_requires_user_id(captured):
    """A call with no caller has no user id to store under: refused, in words, and nothing is sent."""
    inst = _instance(_make_global(group_ids=['grp_x']), user=None)
    out = inst.remember({'content': 'hello'})
    assert out['success'] is False
    assert out['error'] == (
        'a user id is required to store memory: this call has no caller (a run started by no person)'
    )
    assert captured['calls'] == []  # never hit the network


def test_remember_requires_content(captured):
    inst = _instance(_make_global())
    out = inst.remember({})
    assert out['success'] is False
    assert captured['calls'] == []


# ---------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------


def test_recall_builds_payload_and_shapes_results(captured):
    captured['response'] = {
        'mode': 'compose',
        'context': '## What we know\n- User is vegetarian',
        'data': [
            {'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian', 'score': 0.91},
            {'id': 'm2', 'type': 'episode', 'text': 'Tokyo trip', 'score': 0.62},
        ],
    }
    inst = _instance(_make_global())

    out = inst.recall({'query': 'what does the user eat?'})

    assert out['success'] is True
    assert out['context'].startswith('## What we know')
    assert out['count'] == 2
    assert out['results'][0] == {'id': 'm1', 'type': 'fact', 'text': 'User is vegetarian', 'score': 0.91}

    call = captured['calls'][-1]
    assert call['path'] == '/v1/memories/search'
    assert call['client'] is _CLIENT
    p = call['payload']
    assert p['query'] == 'what does the user eat?'
    assert p['mode'] == 'compose'
    assert p['limit'] == 10
    assert p['user_id'] == 'alice'


def test_recall_requires_query(captured):
    inst = _instance(_make_global())
    out = inst.recall({'query': '   '})
    assert out['success'] is False
    assert captured['calls'] == []


def test_recall_requires_scope(captured):
    inst = _instance(_make_global(group_ids=[], agent_id='', app_id=''), user=None)
    out = inst.recall({'query': 'anything'})
    assert out['success'] is False
    assert 'scope' in out['error']
    assert captured['calls'] == []


@pytest.mark.parametrize('narrowing', [{'agent_id': 'agent_1'}, {'app_id': 'app_1'}, {'agent_id': 'a', 'app_id': 'b'}])
def test_an_agent_or_app_id_alone_is_never_a_recall_scope(captured, narrowing):
    """With no caller and no group ids, an agent or app id does not make a scope: recall sends nothing."""
    inst = _instance(_make_global(group_ids=[], **narrowing), user=None)
    out = inst.recall({'query': 'anything'})
    assert out['success'] is False
    assert 'this call has no caller' in out['error'] and 'Group ids' in out['error']
    assert captured['calls'] == []


def test_an_agent_and_app_id_narrow_the_users_scope_on_both_tools(captured):
    """The node's agent and app ids ride beside the caller's user id on what is stored and on every recall."""
    captured['response'] = {'id': 'job_1', 'status': 'succeeded', 'result': {}}
    inst = _instance(_make_global(agent_id='agent_1', app_id='app_1'))
    inst.remember({'content': 'note'})
    captured['response'] = {'mode': 'compose', 'context': '', 'data': []}
    inst.recall({'query': 'q'})

    bodies = [call['payload'] for call in captured['calls']]
    assert [(p['user_id'], p['agent_id'], p['app_id']) for p in bodies] == [('alice', 'agent_1', 'app_1')] * 2


@pytest.mark.parametrize('narrowing', [{}, {'agent_id': 'agent_1'}, {'app_id': 'app_1'}])
def test_a_node_with_no_user_or_group_starts_and_its_recall_sends_nothing(connection, captured, narrowing):
    """A node naming no group ids starts; a call with no caller recalls nothing, says why, and sends nothing."""
    glb = _configured_global(narrowing)
    glb.beginGlobal()
    try:
        assert glb.group_ids == ()
        out = _instance(glb, user=None).recall({'query': 'anything'})
    finally:
        glb.endGlobal()
    assert out['success'] is False
    assert out['error'] == (
        'recall needs a scope: this call has no caller (a run started by no person) and the node sets no Group ids; '
        'an Agent id or App id narrows a scope and is not one by itself'
    )
    assert captured['calls'] == []


def test_the_agent_and_app_ids_are_the_controls_config_and_a_call_cannot_send_them(connection):
    """The control's config holds agent_id and app_id (no longer params); a call's params cannot set them."""
    from test.framework.controls import control_config, resolved_config

    config = control_config(_LOGICAL_TYPE, {'agent_id': 'agent_1', 'app_id': 'app_1'})
    assert (config.agent_id, config.app_id) == ('agent_1', 'app_1')
    for key in ('agent_id', 'app_id'):
        with pytest.raises(ConfigError):
            resolved_config(_LOGICAL_TYPE).overlay({key: 'other'})

    glb = _configured_global({'agent_id': ' agent_1 ', 'app_id': 'app_1'})
    glb.beginGlobal()
    try:
        assert (glb.agent_id, glb.app_id) == ('agent_1', 'app_1')
    finally:
        glb.endGlobal()


def test_recall_group_scope_from_the_node(captured):
    captured['response'] = {'mode': 'retrieve', 'context': None, 'data': []}
    inst = _instance(_make_global(group_ids=['grp_tokyo']), user=None)
    out = inst.recall({'query': 'trip', 'mode': 'retrieve'})
    assert out['success'] is True
    assert out['context'] == ''
    p = captured['calls'][-1]['payload']
    assert p['group_ids'] == ['grp_tokyo']
    assert p['mode'] == 'retrieve'
    assert 'user_id' not in p


def test_one_control_serves_two_calls_with_their_own_mode_in_the_nodes_scope(captured):
    """The search options are each call's: one control, two calls by one caller, two bodies, one user."""
    captured['response'] = {'mode': 'compose', 'context': '', 'data': []}
    glb = _make_global()
    first = _instance(glb)
    second = _instance(glb)
    second._settings = types.SimpleNamespace(**{**glb.call_settings, 'search_mode': 'retrieve', 'search_limit': 4})

    first.recall({'query': 'q'})
    second.recall({'query': 'q'})

    bodies = [call['payload'] for call in captured['calls']]
    assert [(p['user_id'], p['mode'], p['limit']) for p in bodies] == [
        ('alice', 'compose', 10),
        ('alice', 'retrieve', 4),
    ]


@pytest.fixture
def memory_pool(monkeypatch):
    """
    A stand-in xTrace memory pool behind the request layer.

    An ingest stores one memory per call under the user id and group ids it
    carries; a search returns the memories matching EVERY filter it names (a
    user id, and any one of its group ids), as xTrace ANDs them, each scored
    from ``scores`` by its text (0.5 when unset), up to the search's limit.

    Returns:
        The pool's state: ``memories``, ``scores`` and the ``searches`` sent.
    """
    state = {'memories': [], 'scores': {}, 'searches': []}

    def fake_request(method, path, client, *, payload=None, params=None, **kw):
        memories = state['memories']
        if path == '/v1/memories':
            memories.append(
                {
                    'id': f'mem_{len(memories) + 1}',
                    'text': payload['messages'][0]['content'],
                    'user_id': payload['user_id'],
                    'group_ids': payload.get('group_ids', []),
                }
            )
            return {'id': f'job_{len(memories)}', 'status': 'succeeded', 'result': {}}
        state['searches'].append(payload)

        def matches(memory):
            if 'user_id' in payload and memory['user_id'] != payload['user_id']:
                return False
            return 'group_ids' not in payload or bool(set(memory['group_ids']) & set(payload['group_ids']))

        rows = [
            {'id': m['id'], 'type': 'fact', 'text': m['text'], 'score': state['scores'].get(m['text'], 0.5)}
            for m in memories
            if matches(m)
        ]
        rows.sort(key=lambda row: -row['score'])
        return {'mode': payload['mode'], 'context': '', 'data': rows[: payload['limit']]}

    monkeypatch.setattr(IInstanceMod, '_request_with_retry', fake_request)
    return state


def test_a_caller_recalls_another_callers_group_memory_and_not_their_personal_memory(memory_pool):
    """Group memory is everyone's who calls the node: bob recalls alice's group note, never her private one."""
    private_node = _make_global()
    group_node = _make_global(group_ids=['grp_team'])
    assert _instance(private_node, user='alice').remember({'content': 'alice private note'})['success']
    assert _instance(group_node, user='alice').remember({'content': 'alice team note'})['success']

    out = _instance(group_node, user='bob').recall({'query': 'note'})

    assert out['success'] is True
    assert [row['text'] for row in out['results']] == ['alice team note']
    # bob's own memory is searched under his id, the groups' with no user filter
    assert [(p.get('user_id'), p.get('group_ids')) for p in memory_pool['searches']] == [
        ('bob', None),
        (None, ['grp_team']),
    ]


def test_a_recall_over_both_scopes_is_one_ranking_each_memory_once_up_to_the_limit(memory_pool):
    """A note both searches find is returned once; the two searches are one ranking by score, within the limit."""
    memory_pool['scores'].update({'alice private note': 0.4, 'alice team note': 0.8, 'bob team note': 0.6})
    group_node = _make_global(group_ids=['grp_team'])
    _instance(_make_global(), user='alice').remember({'content': 'alice private note'})
    _instance(group_node, user='alice').remember({'content': 'alice team note'})
    _instance(group_node, user='bob').remember({'content': 'bob team note'})

    out = _instance(group_node, user='alice').recall({'query': 'note'})
    assert [row['text'] for row in out['results']] == ['alice team note', 'bob team note', 'alice private note']
    assert out['count'] == 3

    capped = _instance(group_node, user='alice').recall({'query': 'note', 'limit': 2})
    assert [row['text'] for row in capped['results']] == ['alice team note', 'bob team note']


# ---------------------------------------------------------------------------
# The memory scope: the user is the caller's, the groups the node's; neither a
# call nor the model names either
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('tool', 'args'),
    [
        ('remember', {'content': 'note', 'user_id': 'bob'}),
        ('remember', {'content': 'note', 'group_ids': ['grp_other']}),
        ('recall', {'query': 'q', 'user_id': 'bob'}),
        ('recall', {'query': 'q', 'group_ids': ['grp_other']}),
        ('recall', {'query': 'q', 'user_id': 'alice'}),
        ('remember', {'content': 'note', 'user_id': 'alice'}),
        ('recall', {'query': 'q', 'group_ids': ['grp_mine']}),
    ],
)
def test_a_tool_call_that_names_the_scope_is_refused_and_sends_nothing(captured, tool, args):
    """A user id or group ids in a tool call are refused, even the caller's or the node's own: nothing is sent."""
    inst = _instance(_make_global(group_ids=['grp_mine']), user='alice')

    out = getattr(inst, tool)(args)

    assert out['success'] is False
    assert out['error'] == (
        'user_id and group_ids are not set by a call: leave them out; '
        'the user is the caller of this call and the group ids are set on the node'
    )
    assert captured['calls'] == []


def test_neither_tool_offers_the_scope_and_neither_takes_other_arguments():
    """The tool schemas list no user id or group ids, and allow no argument they do not list."""
    for name in ('remember', 'recall'):
        schema = getattr(IInstance, name).__tool_meta__['input_schema']
        assert not {'user_id', 'group_ids'} & set(schema['properties']), name
        assert schema['additionalProperties'] is False, name


def test_the_groups_are_the_controls_config_and_neither_a_config_nor_a_call_names_the_user():
    """The control's config holds group_ids; a call's params can set neither it nor a user_id.

    The retired user_id is still declared (hidden) so a saved empty one resolves; a set one is refused at start
    (``test_a_stored_config_that_sets_a_user_id_is_refused_at_start``).
    """
    from test.framework.controls import control_config, resolved_config

    config = control_config(_LOGICAL_TYPE, {'group_ids': 'grp_a, grp_b'})
    assert config.group_ids == 'grp_a, grp_b'
    for key, value in (('user_id', 'bob'), ('group_ids', 'grp_other')):
        with pytest.raises(ConfigError):
            resolved_config(_LOGICAL_TYPE).overlay({key: value})


def test_a_stored_config_that_sets_a_user_id_is_refused_at_start(connection):
    """A pipeline saved with a User id on the node fails at validate, publish and start, in fixed words that quote no id.

    Validate and publish resolve each component's config against its schema, so the refusal is the schema's: the
    same sentence they give is the one the start gives.
    """
    from test.framework.controls import control_config

    refusal = (
        '"user_id" must be empty: xTrace Memory no longer takes a User id, since each caller\'s memory is kept under '
        'their own user; remove the setting'
    )
    with pytest.raises(ConfigError) as resolved:
        control_config(_LOGICAL_TYPE, {'user_id': 'alice'})
    assert str(resolved.value) == refusal
    glb = _configured_global({'user_id': 'alice', 'group_ids': 'grp_a'})
    try:
        with pytest.raises(ConfigError) as refused:
            glb.beginGlobal()
        assert str(refused.value) == refusal
        assert glb.client is None
        assert connection.fetches == [], 'refused before the connection is fetched'
    finally:
        glb.endGlobal()


@pytest.mark.parametrize('stored', [{'user_id': ''}, {'user_id': '  '}, {'user_id': None}, {}])
def test_a_stored_empty_or_absent_user_id_starts(connection, stored):
    """A pipeline saved with the old empty User id (or none) starts, and its calls are still the caller's."""
    glb = _configured_global({**stored, 'group_ids': 'grp_a'})
    glb.beginGlobal()
    try:
        assert isinstance(glb.client, httpx.Client)
        assert glb.group_ids == ('grp_a',)
        assert _instance(glb, user='alice')._call_options().user_id == 'alice'
    finally:
        glb.endGlobal()


def test_each_caller_stores_and_recalls_under_their_own_user_id(connection, captured):
    """One started control, two callers: alice's calls send alice, bob's send bob, both in the node's groups."""
    glb = _configured_global({'group_ids': 'grp_a, grp_b'})
    glb.beginGlobal()
    try:
        assert glb.group_ids == ('grp_a', 'grp_b')
        for user in ('alice', 'bob'):
            inst = _instance(glb, user=user)
            captured['response'] = {'id': 'job_1', 'status': 'succeeded', 'result': {}}
            remembered = inst.remember({'content': f'note from {user}'})
            captured['response'] = {'mode': 'compose', 'context': '', 'data': []}
            recalled = inst.recall({'query': 'q'})
            assert (remembered['success'], recalled['success']) == (True, True), user
    finally:
        glb.endGlobal()

    # Each recall searches the caller's own memory under their id and the groups' with no user filter
    sent = [
        (call['path'], call['payload'].get('user_id'), call['payload'].get('group_ids')) for call in captured['calls']
    ]
    assert sent == [
        ('/v1/memories', 'alice', ['grp_a', 'grp_b']),
        ('/v1/memories/search', 'alice', None),
        ('/v1/memories/search', None, ['grp_a', 'grp_b']),
        ('/v1/memories', 'bob', ['grp_a', 'grp_b']),
        ('/v1/memories/search', 'bob', None),
        ('/v1/memories/search', None, ['grp_a', 'grp_b']),
    ]


def test_a_call_with_no_caller_stores_nothing_and_recalls_from_the_nodes_groups(connection, captured):
    """With no caller, remember is refused in words and sends nothing; recall still runs in the node's groups."""
    glb = _configured_global({'group_ids': 'grp_a'})
    glb.beginGlobal()
    try:
        inst = _instance(glb, user=None)
        remembered = inst.remember({'content': 'note'})
        assert captured['calls'] == []
        captured['response'] = {'mode': 'compose', 'context': 'ctx', 'data': []}
        recalled = inst.recall({'query': 'q'})
    finally:
        glb.endGlobal()

    assert remembered == {
        'success': False,
        'status': 'failed',
        'error': 'a user id is required to store memory: this call has no caller (a run started by no person)',
    }
    assert recalled['success'] is True and recalled['context'] == 'ctx'
    (call,) = captured['calls']
    assert call['path'] == '/v1/memories/search'
    assert call['payload']['group_ids'] == ['grp_a']
    assert 'user_id' not in call['payload']


@pytest.mark.parametrize('tool', ['remember', 'recall'])
def test_a_tool_call_naming_a_user_id_is_refused_on_a_started_control(connection, captured, tool):
    """On a started control, a call naming a user id (another's or its own caller's) is refused and sends nothing."""
    glb = _configured_global({'group_ids': 'grp_a'})
    glb.beginGlobal()
    try:
        inst = _instance(glb, user='alice')
        args = {'content': 'note'} if tool == 'remember' else {'query': 'q'}
        outs = [getattr(inst, tool)({**args, 'user_id': named}) for named in ('bob', 'alice')]
    finally:
        glb.endGlobal()

    for out in outs:
        assert out['success'] is False
        assert out['error'].startswith('user_id and group_ids are not set by a call')
    assert captured['calls'] == []
