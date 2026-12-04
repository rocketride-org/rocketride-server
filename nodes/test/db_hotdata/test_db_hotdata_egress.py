# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Hotdata node reaches Hotdata through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``hotdata`` credential and no key, workspace or
endpoint, so its config holds none. ``IGlobal.beginGlobal`` builds the API
client on ``self.server.credential()`` (``ai.egress.client.http_client``): its
base URL is the Hotdata API at the proxy, and its hook adds the label and the
engine's token to each request; the proxy writes the connection's key and
workspace. An upload's bytes go through the open-egress listener, labelled.

These tests run the node's real client against a stand-in proxy on a local
port and check what reached it: Hotdata's path under the connection's URL,
the label and the engine's token, and neither a key nor a workspace. Each
call the node makes is then judged by the proxy's own rule check against the
``hotdata`` type the engine resolves, so the allow list is exactly the calls
the node makes: every one of them passes, and nothing else does.
"""

from __future__ import annotations

import importlib
import inspect
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import rocketlib
from rocketlib import GatewayError, IJson, getCredentialTypes
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.credential_types import parse_type
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER, Refused, check_request, header_values_in
from ai.egress.label import parse_label

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_hotdata'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/hotdata'

_global_mod = importlib.import_module('nodes.db_hotdata.IGlobal')


class _Upstream:
    """A local HTTP server standing in for the proxy: records each request and answers ``{}``."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                path, _, query = self.path.partition('?')
                upstream.requests.append(
                    {
                        'method': self.command,
                        'path': path,
                        'query': query,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                data = b'{}'
                self.send_response(200)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _answer
            do_POST = _answer
            do_DELETE = _answer

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


class _Uploads:
    """The open-egress client ``self.server.http(None, label=...)`` returns: records what it was built with."""

    def __init__(self, kwargs: Dict[str, Any]) -> None:
        self.kwargs = kwargs
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _iglobal(monkeypatch, credential=None):
    """A control's IGlobal; with a credential, ``self.server`` hands it that connection."""
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config('db_hotdata')
    if credential is not None:
        server = SimpleNamespace(
            credential=lambda: credential,
            http=lambda account=None, scopes=(), **kwargs: _Uploads({'account': account, **kwargs}),
        )
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(_global_mod.IGlobal, 'server', server)
    return iglobal


def _hotdata_type():
    """The engine's hotdata type, parsed by the proxy's own parser."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'hotdata' in engine, 'the engine reads another services.credentials.json'
    return engine['hotdata'], parse_type('hotdata', engine['hotdata'])


def _judged(ctype, method: str, path: str, query: str = '') -> None:
    """The proxy's own rule check of one request, as the relay sends it upstream (no engine headers)."""
    check_request(ctype, (), method, path, header_values_in([]), query)


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_hotdata_credential_and_no_key_workspace_or_endpoint():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'hotdata'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    for gone in ('apikey', 'workspace_id', 'api_url'):
        assert gone not in declared
    # The database id stays the node's: a scratch database is made at run time, so no connection could list it
    assert 'hotdata.database_id' in service['properties']
    # A pipe written with them converts: dropped, never refused; the workspace and an endpoint are named
    assert set(service['legacy']['dropped']) >= {'apikey', 'workspace_id', 'api_url'}
    assert 'refuse' not in service['legacy']
    warned = {rule['key'] for rule in service['legacy']['warn']}
    assert {'workspace_id', 'api_url'} <= warned and 'apikey' not in warned
    # The test adds a Hotdata connection from the same two variables the node's test always read
    assert service['test']['connection'] == {
        'fields': {'workspace': '${ROCKETRIDE_DB_HOTDATA_WORKSPACE_ID}'},
        'secretFields': {'apikey': '${ROCKETRIDE_DB_HOTDATA_KEY}'},
    }
    assert service['test']['requires'] == ['ROCKETRIDE_DB_HOTDATA_KEY', 'ROCKETRIDE_DB_HOTDATA_WORKSPACE_ID']


def test_the_config_holds_no_key_workspace_or_endpoint():
    schema = rocketlib.getServiceSchema('db_hotdata')
    assert schema is not None, 'db_hotdata is not registered with the engine'
    for key, value in (('apikey', 'REAL-hotdata-key'), ('workspace_id', 'ws-1'), ('api_url', 'https://alt.example')):
        with pytest.raises(ConfigError, match=key):
            resolveConfig(schema, {key: value})


def test_the_engines_hotdata_type_writes_the_key_and_the_workspace_and_takes_a_custom_endpoint_and_ca():
    raw, ctype = _hotdata_type()

    assert (ctype.origin, ctype.origin_field, ctype.client_base) == ('https://api.hotdata.dev', '', '')
    assert ctype.fields == ('apikey', 'workspace', 'customEndpoint', 'caCertificate')
    fields = {field['name']: field for field in raw['properties']}
    assert fields['apikey']['secret'] is True and fields['apikey']['required'] is True
    # The workspace is plain and required; the endpoint and the CA are plain and optional
    assert fields['workspace'].get('secret') is not True and fields['workspace']['required'] is True
    for name in ('customEndpoint', 'caCertificate'):
        assert fields[name].get('secret') is not True and fields[name].get('required') is not True
    assert [(p.kind, p.name, p.value.text, p.optional) for p in ctype.auth] == [
        ('header', 'authorization', 'Bearer $apikey', False),
        ('header', 'x-workspace-id', '$workspace', False),
    ]
    assert ctype.custom_origin_field == 'customEndpoint'
    # A private CA beside the usual roots; never the check off, which would hand the key to whoever answers
    assert (ctype.tls.ca, ctype.tls.verify) == ('caCertificate', '')
    # No scopes: every SQL statement can name any table, so a scope would bound nothing
    assert not ctype.scoped and not ctype.usage and ctype.signing is None and ctype.token_flow is None
    assert ctype.rules.enforced and ctype.rules.deny == () and len(ctype.rules.allow) == 13


# =============================================================================
# The calls, through a stand-in proxy, judged by the proxy's rules
# =============================================================================


def _every_call(client) -> None:
    """Every call the node's client makes to Hotdata's API (the upload's PUT goes elsewhere)."""
    client.create_database(name='rocketride-0123456789ab', expires_at='24h')
    client.delete_database('db-1')
    client.query('SELECT 1', 'db-1', async_after_ms=5000)
    client.get_query_run('run-1', 'db-1')
    client.get_result('res-1', 0, 250, database_id='db-1')
    client.information_schema('conn-1', schema='main', table='orders', include_columns=True, limit=100)
    client.create_upload(filename='t.ndjson', content_type='application/x-ndjson', declared_size_bytes=9)
    client.get_part_urls('up-1', 'tok-1', [1, 2])
    client.finalize_upload('up-1', 'tok-1')
    client.create_table(database_id='db-1', schema='main', name='orders')
    client.load_table(database_id='db-1', schema='main', table='orders', upload_id='up-1')
    client.create_index(connection_id='conn-1', schema='main', table='orders', index_name='i', columns=['c'])
    client.get_job('job-1')


def test_every_call_reaches_the_connections_url_with_the_label_and_no_key_and_the_type_allows_it(monkeypatch):
    with _Upstream() as upstream:
        iglobal = _iglobal(monkeypatch, egress_credential(upstream.url(_BASE)))
        iglobal.beginGlobal()
        try:
            _every_call(iglobal.client)
        finally:
            iglobal.endGlobal()

    _, ctype = _hotdata_type()
    assert len(upstream.requests) == 13
    for request in upstream.requests:
        headers = request['headers']
        assert request['path'].startswith(f'{_BASE}/v1/')
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN
        # Neither the key nor the workspace: the proxy writes both, from the connection
        assert not {'authorization', 'x-workspace-id', 'x-api-key', 'api-key'} & set(headers)
        # The proxy's own check passes it, as the relay sends it on (the /h/<type> prefix gone)
        _judged(ctype, request['method'], request['path'][len(_BASE) :], request['query'])
    # The finalize token and the database id ride as plain headers, which the proxy passes on
    finalize = next(r for r in upstream.requests if r['path'].endswith('/finalize'))
    assert finalize['headers']['x-upload-finalize-token'] == 'tok-1'
    run = next(r for r in upstream.requests if '/query-runs/' in r['path'])
    assert run['headers']['x-database-id'] == 'db-1'


def test_the_client_defines_no_call_the_node_never_makes():
    """Every public method of the client that sends to Hotdata's API is one ``_every_call`` makes, so the type is judged on it.

    A call defined and never made is a request nobody checks against the type:
    ``create_schema`` was one, and its path was not even one the type allows.
    """
    client_cls = importlib.import_module('nodes.db_hotdata.hotdata_client').HotdataClient
    made = set(re.findall(r'client\.(\w+)\(', inspect.getsource(_every_call)))
    sends = {
        name
        for name, member in inspect.getmembers(client_cls, inspect.isfunction)
        if not name.startswith('_') and 'self._request(' in inspect.getsource(member)
    }

    assert sends and sends <= made, sorted(sends - made)
    assert not hasattr(client_cls, 'create_schema')


@pytest.mark.parametrize(
    'method, path, query',
    [
        # A schema created: the node never makes one (its client no longer defines the call)
        ('POST', '/v1/databases/db-1/schemas', ''),
        # Calls the node never makes
        ('GET', '/v1/databases', ''),
        ('GET', '/v1/databases/db-1', ''),
        ('DELETE', '/v1/databases/db-1/schemas/main/tables/orders', ''),
        ('POST', '/v1/query-runs/run-1', ''),
        ('GET', '/v1/workspaces', ''),
        # An allowed path with a query its rule does not name
        ('GET', '/v1/results/res-1', 'offset=0&format=csv'),
        ('GET', '/v1/information_schema', 'connection_id=c&catalog=other'),
    ],
)
def test_anything_else_is_refused_before_it_leaves_the_server(method, path, query):
    _, ctype = _hotdata_type()
    with pytest.raises(Refused) as refused:
        _judged(ctype, method, path, query)
    assert refused.value.status == 403 and refused.value.code == 'request_not_allowed'


# =============================================================================
# The control's life
# =============================================================================


def test_the_upload_client_is_open_egress_under_the_controls_label(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    try:
        uploads = iglobal.client.uploads
        # No account: the CONNECT listener, with the control's label so the org's open-egress policy applies
        assert uploads.kwargs == {'account': None, 'label': parse_label(LABEL)}
    finally:
        iglobal.endGlobal()


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


def test_ending_the_control_closes_both_clients(monkeypatch):
    iglobal = _iglobal(monkeypatch, egress_credential(f'http://127.0.0.1:7480{_BASE}'))
    iglobal.beginGlobal()
    api, uploads = iglobal.client.http, iglobal.client.uploads
    iglobal.endGlobal()

    assert api.is_closed and uploads.closed and iglobal.client is None
