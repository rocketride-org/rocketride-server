# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_astra reaches the Data API through the egress proxy, on an ``astra`` connection, holding no token (R121).

The node's service declares an ``astra`` credential whose scope is the
collection, per call: the collection stays a parameter, the node is granted
every collection its connection lists, and the proxy judges each request's.
``IGlobal`` builds one httpx client per control from
``self.server.credential()`` (the proxy's hooks, ``trust_env`` off, a
response hook naming the proxy's refusals), and each store puts it in place
of the client astrapy built for every handle it opens. These run the real
astrapy against a stand-in proxy on a local port and check what reached it:
the Data API's paths under the connection's URL, the placeholder token, the
label and the engine's token, whatever the environment's proxy settings say.
Every request the node made is then judged by the engine's own ``astra``
type, as the proxy judges it: all pass on a listed collection, and the same
requests on another collection are refused.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip('astrapy')

from rocketlib import IJson, getCredentialTypes  # noqa: E402

from ai.egress.client import PLACEHOLDER_KEY  # noqa: E402
from ai.egress.credential_types import CredentialTypes  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER, Refused, check_body, check_request  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

from nodes.store_astra.IGlobal import IGlobal, _name_refusal  # noqa: E402
from nodes.store_astra.astra_db import Store, _through_proxy  # noqa: E402

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_astra'

#: The node's logical type.
_LOGICAL_TYPE = 'astra_db'

#: The connection's path at the proxy: the type's name (the type has no clientBase).
_BASE = '/h/astra'

#: The keyspace's path and the collection's, as astrapy builds them on any endpoint.
_KEYSPACE = '/api/json/v1/default_keyspace'
_COLLECTION = f'{_KEYSPACE}/docs'

#: The call's settings: the collection and the score are parameters.
_SETTINGS = {'collection': 'docs', 'score': 0.5}


# =============================================================================
# The declaration
# =============================================================================


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_astra/services.json does not parse'
    return service


def test_the_service_declares_an_astra_credential_scoped_by_its_collection_per_call():
    assert _service()['credentials'] == {'type': 'astra', 'scopes': [{'field': 'collection', 'perCall': True}]}


def test_the_collection_stays_a_parameter_and_the_node_holds_no_endpoint_or_token():
    service = _service()
    text = json.dumps([service['properties'], service['propertyDefinitions']])

    # A per-call scope's field may be a parameter: the collection is one, as it was
    assert {'base': 'vector.collection', 'param': True, 'tool': False} in service['properties']
    assert {'base': 'vector.score', 'param': True} in service['properties']
    # Where the database is and its token are the connection's; the host type went with them
    for gone in ('api_endpoint', 'application_token', 'profile', 'ROCKETRIDE_ASTRA_DB_APPLICATION_TOKEN'):
        assert gone not in text


def test_an_old_config_loses_its_host_type_endpoint_and_token_and_names_where_it_went():
    legacy = _service()['legacy']

    assert {'profile', 'api_endpoint', 'application_token'} <= set(legacy['dropped'])
    assert set(legacy['profiles']) == {'local', 'cloud'}
    # Where the pipe sent its requests is named; the token never is
    warned = {rule['key'] for rule in legacy['warn']}
    assert {'profile', 'api_endpoint'} <= warned and 'application_token' not in warned


def test_the_test_connection_lists_the_collection_the_test_node_reaches():
    connection = _service()['test']['connection']

    assert connection['fields'] == {'url': 'http://localhost:8080', 'scopes': ['ROCKETRIDE']}
    assert list(connection['secretFields']) == ['applicationToken']


# =============================================================================
# The control's client
# =============================================================================


def _control_client(url: str):
    """The node's own ``IGlobal._connect`` on a credential the server resolved: ``(endpoint, client)``."""
    credential = egress_credential(url)
    return IGlobal._connect(SimpleNamespace(server=SimpleNamespace(credential=lambda: credential)))


def test_the_control_client_is_aimed_at_the_proxy_with_its_hooks_and_no_environment_proxy():
    endpoint, client = _control_client(f'http://127.0.0.1:7480{_BASE}')
    try:
        assert endpoint == f'http://127.0.0.1:7480{_BASE}'
        # trust_env off: the engine's HTTPS_PROXY never carries a request around the proxy
        assert client.trust_env is False
        # The proxy's request hook (strips its headers off any other origin), and the refusal hook
        assert len(client.event_hooks['request']) == 1
        assert client.event_hooks['response'] == [_name_refusal]
    finally:
        client.close()


def test_a_refusal_of_the_proxys_is_named_and_astras_own_answers_go_on():
    request = httpx.Request('POST', f'http://127.0.0.1:7480{_BASE}{_COLLECTION}')
    refused = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused'},
        json={'error': 'request_not_allowed', 'message': 'The astra credential is not used for that collection'},
        request=request,
    )
    with pytest.raises(RuntimeError, match='refused by the egress proxy: The astra credential is not used'):
        _name_refusal(refused)

    # Astra's own 401 (a bad token) is astrapy's to report, as before
    _name_refusal(httpx.Response(401, json={'errors': [{'message': 'bad token'}]}, request=request))


def test_end_global_closes_the_client_and_survives_one_that_will_not_close():
    closed = []

    class _Client:
        def close(self):
            closed.append(True)
            raise RuntimeError('already closed')

    iglobal = object.__new__(IGlobal)
    iglobal._stores = {}
    iglobal.http, iglobal.endpoint = _Client(), 'http://127.0.0.1:7480/h/astra'

    iglobal.endGlobal()

    assert closed == [True] and iglobal.http is None and iglobal.endpoint == ''


# =============================================================================
# The store, through a stand-in proxy
# =============================================================================


def _store(standin: StandInProxy):
    """A Store on a stand-in proxy, its client built by the node's own code: ``(store, client)``."""
    endpoint, client = _control_client(standin.url(_BASE))
    return Store(_LOGICAL_TYPE, _SETTINGS, {}, endpoint, client), client


def _handles(store):
    """The three astrapy handles a store opens: its database, its collection, and the collection's own database."""
    return (store.database, store.collection, store.collection._database)


def test_every_handle_sends_through_the_control_client_and_none_through_astrapys_own():
    with StandInProxy({}) as standin:
        store, client = _store(standin)
        try:
            for handle in _handles(store):
                assert handle._api_commander.client is client
        finally:
            client.close()


def test_a_handle_with_no_commander_is_left_as_it_is():
    """The node tests' astrapy stand-in has none: nothing is replaced and nothing is closed."""
    handle = SimpleNamespace()
    _through_proxy(handle, object())
    _through_proxy(None, object())
    assert vars(handle) == {}


#: Each operation the node makes, the reply that satisfies astrapy, and the command it sends where.
OPERATIONS = [
    ('exists', {'status': {'collections': ['docs']}}, 'findCollections', _KEYSPACE),
    ('create', {'status': {'ok': 1}}, 'createCollection', _KEYSPACE),
    ('get', {'data': {'documents': [], 'nextPageState': None}}, 'find', _COLLECTION),
    ('count', {'status': {'count': 3}}, 'countDocuments', _COLLECTION),
    ('remove', {'status': {'deletedCount': 1}}, 'deleteMany', _COLLECTION),
    ('mark', {'status': {'matchedCount': 1, 'modifiedCount': 1}}, 'updateMany', _COLLECTION),
]


def _run(store, operation):
    """Run one of the node's operations, its collection taken to exist."""
    from ai.common.schema import DocFilter

    store._doesCollectionExist = lambda: True
    if operation == 'exists':
        assert Store._doesCollectionExist(store) is True
    elif operation == 'create':
        assert store._createCollection(4) is True
    elif operation == 'get':
        assert store.get(DocFilter(objectIds=['a']), checkCollection=False) == []
    elif operation == 'count':
        assert store.count_documents() == 3
    elif operation == 'remove':
        store.remove(['a'])
    elif operation == 'mark':
        store.markDeleted(['a'])


def _requests(operation, reply):
    """What reached the stand-in proxy for one operation."""
    with StandInProxy(reply) as standin:
        store, client = _store(standin)
        try:
            _run(store, operation)
        finally:
            client.close()
        return standin.requests


@pytest.mark.parametrize('operation, reply, command, path', OPERATIONS)
def test_each_operation_reaches_the_proxy_with_the_placeholder_token_and_the_hooks_headers(
    operation, reply, command, path
):
    requests = _requests(operation, reply)

    assert requests, operation
    for request in requests:
        assert request['method'] == 'POST'
        assert request['path'] == f'{_BASE}{path}'
        assert command in request['body']
        headers = request['headers']
        # No token of the node's own: the proxy drops the placeholder and writes the connection's
        assert headers['token'] == PLACEHOLDER_KEY
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN


def test_the_environments_proxy_settings_never_carry_a_request_around_the_proxy(monkeypatch):
    # A dead proxy: a client that honoured these would fail to connect
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)

    requests = _requests('get', {'data': {'documents': [], 'nextPageState': None}})

    assert [request['path'] for request in requests] == [f'{_BASE}{_COLLECTION}']


# =============================================================================
# The type, as the proxy judges the node's requests
# =============================================================================


def _astra_type():
    """The engine's astra type, alone: what the proxy serves it with."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'astra' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'astra': engine['astra']}, strict=True).get('astra')


def _judge(ctype, targets, path, body):
    """Judge one request as the relay does: its path and method, then its body where an entry reads one."""
    check_request(ctype, targets, 'POST', path, lambda name: (), '', whole_list=True)
    entries = [entry for entry in ctype.body_targets if entry.matches('POST', path)]
    check_body(ctype, entries, targets, json.dumps(body).encode('utf-8'))


def test_the_type_writes_the_token_header_from_the_connections_application_token_at_its_url():
    ctype = _astra_type()

    assert (ctype.origin, ctype.origin_field) == ('', 'url')
    assert [(p.kind, p.name, p.value.text, p.optional) for p in ctype.auth] == [
        ('header', 'token', '$applicationToken', False)
    ]
    assert ctype.fields == ('url', 'applicationToken', 'scopes')


@pytest.mark.parametrize('operation, reply, command, path', OPERATIONS)
def test_the_type_lets_through_every_request_the_node_makes_on_a_listed_collection(operation, reply, command, path):
    ctype = _astra_type()
    for request in _requests(operation, reply):
        _judge(ctype, ('docs', 'other'), request['path'][len(_BASE) :], request['body'])


@pytest.mark.parametrize('operation, reply, command, path', [row for row in OPERATIONS if row[3] == _COLLECTION])
def test_the_type_refuses_the_same_requests_on_a_collection_the_connection_does_not_list(
    operation, reply, command, path
):
    ctype = _astra_type()
    for request in _requests(operation, reply):
        with pytest.raises(Refused):
            _judge(ctype, ('other',), request['path'][len(_BASE) :], request['body'])


def test_the_type_refuses_creating_a_collection_the_connection_does_not_list():
    ctype = _astra_type()
    (request,) = _requests('create', {'status': {'ok': 1}})

    with pytest.raises(Refused):
        _judge(ctype, ('other',), request['path'][len(_BASE) :], request['body'])


@pytest.mark.parametrize(
    'body',
    [
        {'deleteCollection': {'name': 'payroll'}},
        {'dropCollection': {'name': 'payroll'}},
        {'createTable': {'name': 'payroll', 'definition': {}}},
        {'dropTable': {'name': 'payroll'}},
        # an object written as an array of its fields is refused, never read past
        {'createCollection': [['name', 'payroll']]},
    ],
)
def test_the_type_refuses_a_keyspace_command_naming_a_collection_the_connection_does_not_list(body):
    with pytest.raises(Refused):
        _judge(_astra_type(), ('docs',), _KEYSPACE, body)


def test_the_keyspace_takes_only_the_two_commands_the_node_sends():
    # list_collection_names and create_collection, the node's only keyspace calls before its conversion
    (entry,) = _astra_type().body_targets
    assert entry.members == frozenset({'findCollections', 'createCollection'})
    _judge(_astra_type(), ('docs',), _KEYSPACE, {'findCollections': {'options': {'explain': False}}})
    _judge(_astra_type(), ('docs',), _KEYSPACE, {'createCollection': {'name': 'docs', 'options': {}}})


@pytest.mark.parametrize(
    'body, named',
    [
        # a command naming no collection, which the paths alone let through before
        ({'alterTable': {'name': 'docs', 'operation': {}}}, 'alterTable'),
        ({'createType': {'name': 'point'}}, 'createType'),
        ({'createKeyspace': {'name': 'other'}}, 'createKeyspace'),
        ({'deleteCollection': {'name': 'docs'}}, 'deleteCollection'),
        # a listed command beside one that is not
        ({'findCollections': {}, 'dropTable': {'name': 'docs'}}, 'dropTable'),
    ],
)
def test_the_keyspace_refuses_any_other_command_naming_it_never_its_value(body, named):
    with pytest.raises(Refused, match=f'does not allow a body with the member "{named}"') as refused:
        _judge(_astra_type(), ('docs',), _KEYSPACE, body)
    assert 'docs' not in str(refused.value)


@pytest.mark.parametrize('body', [b'', b'[]', b'"findCollections"', b'null'])
def test_the_keyspace_refuses_a_body_that_is_not_an_object(body):
    ctype = _astra_type()
    entries = [entry for entry in ctype.body_targets if entry.matches('POST', _KEYSPACE)]
    with pytest.raises(Refused, match='JSON object body only'):
        check_body(ctype, entries, ('docs',), body)


@pytest.mark.parametrize(
    'path',
    [
        '/api/json/v1/other_keyspace/docs',
        '/api/json/v1/default_keyspace/docs/',
        '/api/json/v1/default_keyspace/docs/extra',
        '/api/json/v1/default_keyspace/doc%73',
        '/api/v2/admin',
        '/',
    ],
)
def test_the_type_refuses_any_other_path(path):
    with pytest.raises(Refused):
        _judge(_astra_type(), ('docs',), path, {'find': {}})


def test_the_type_refuses_any_other_method():
    with pytest.raises(Refused):
        check_request(_astra_type(), ('docs',), 'GET', _COLLECTION, lambda name: (), '', whole_list=True)
