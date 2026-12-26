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
Network-free unit tests for the db_hydradb node (stub-import pattern).

Stubs rocketlib's logging and tool decorator, ai.common.utils.post_with_retry
and requests, then loads the node package via spec_from_file_location so
relative imports resolve. The global keeps the REAL IGlobalBase so its config
resolves through the real resolver against the engine's schema; its httpx
client is a stand-in that records how the IGlobal built it. Asserts request
building (path / client / body), response parsing, and error paths.
"""

import importlib.util
import json
import os
import sys
import types
from types import SimpleNamespace

import pytest
import rocketlib as _real_rocketlib
from rocketlib.config import ConfigError

from ._real_utils import real_utils

NODE_DIR = os.path.join(os.path.dirname(__file__), '..', 'src', 'nodes', 'graph_hydradb')
NODE_DIR = os.path.abspath(NODE_DIR)

# ---------------------------------------------------------------------------
# Capture-and-replay stub for the shared HTTP helper
# ---------------------------------------------------------------------------
_POST = SimpleNamespace(calls=[], return_body={}, side_effect=None)


def _stub_post_with_retry(url, *, headers=None, json=None, data=None, files=None, timeout=None, client=None, **_kw):
    _POST.calls.append(
        {
            'url': url,
            'headers': headers,
            'json': json,
            'data': data,
            'files': files,
            'timeout': timeout,
            'client': client,
        }
    )
    if _POST.side_effect is not None:
        raise _POST.side_effect
    resp = SimpleNamespace()
    resp.json = lambda: _POST.return_body
    return resp


_GET = SimpleNamespace(calls=[], return_body={}, bodies_by_path=None, side_effect=None)


def _stub_get(url, *, headers=None, params=None, timeout=None, client=None, **_kw):
    _GET.calls.append({'url': url, 'headers': headers, 'params': params, 'timeout': timeout, 'client': client})
    if _GET.side_effect is not None:
        raise _GET.side_effect
    body = _GET.return_body
    if _GET.bodies_by_path:
        for frag, candidate in _GET.bodies_by_path.items():
            if frag in url:
                body = candidate
                break
    resp = SimpleNamespace()
    resp.json = lambda: body
    resp.raise_for_status = lambda: None
    return resp


_WARNINGS = []


class _Http:
    """Stand-in for the httpx client the IGlobal builds on its connection: what it was built with."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


#: The client every test's HydraDBClient sends through.
_HTTP = _Http()

#: The fields of the node's ``hydradb`` connection, as ``self.server.credentials('hydradb')`` hands them.
_FIELDS = {'database': 'acme', 'apikey': 'hydra-test-key'}  # gitleaks:allow


class _StubInstanceBase:
    """Stand-in for IInstanceBase: ``settings`` is the call's view, which a test sets as ``_settings``."""

    @property
    def settings(self):
        """The call's settings, as the real IInstanceBase serves them."""
        return self._settings


def _install_stubs():
    rocketlib = types.ModuleType('rocketlib')
    # Package-shaped: a submodule nobody imported yet (``rocketlib.process``, which
    # IGlobalBase's begin/end hook imports) loads the real one.
    rocketlib.__path__ = list(_real_rocketlib.__path__)
    rocketlib.__package__ = 'rocketlib'
    rocketlib.IInstanceBase = _StubInstanceBase
    # The real base: self.config resolves through the engine's schema.
    rocketlib.IGlobalBase = _real_rocketlib.IGlobalBase
    rocketlib.tool_function = lambda *_a, **_k: lambda fn: fn
    rocketlib.warning = lambda *a, **_k: _WARNINGS.append(' '.join(str(x) for x in a))
    rocketlib.debug = lambda *_a, **_k: None
    rocketlib.error = lambda *_a, **_k: None
    sys.modules['rocketlib'] = rocketlib

    requests_stub = types.ModuleType('requests')
    requests_stub.exceptions = SimpleNamespace(
        Timeout=TimeoutError, ConnectionError=ConnectionError, HTTPError=Exception, RequestException=Exception
    )
    requests_stub.get = _stub_get
    sys.modules['requests'] = requests_stub

    ai = types.ModuleType('ai')
    ai_common = types.ModuleType('ai.common')
    ai_common_utils = types.ModuleType('ai.common.utils')

    ai_common_utils.post_with_retry = _stub_post_with_retry
    ai_common_utils.get_with_retry = _stub_get
    # The node's client keeps no cookies through the engine's own helper: the REAL one, loaded from
    # its file with the module it imports (_real_utils), so the test cannot pass on a policy it invented
    ai_common_utils.no_cookies = real_utils('no_env_http').no_cookies

    ai.common = ai_common
    ai_common.utils = ai_common_utils
    sys.modules['ai'] = ai
    sys.modules['ai.common'] = ai_common
    sys.modules['ai.common.utils'] = ai_common_utils


def _load_package():
    """Load the node package's modules so relative imports resolve."""
    pkg = types.ModuleType('db_hydradb')
    pkg.__path__ = [NODE_DIR]
    sys.modules['db_hydradb'] = pkg

    def _load(name):
        spec = importlib.util.spec_from_file_location(f'db_hydradb.{name}', os.path.join(NODE_DIR, f'{name}.py'))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[f'db_hydradb.{name}'] = mod
        spec.loader.exec_module(mod)
        return mod

    client_mod = _load('hydradb_client')
    iglobal_mod = _load('IGlobal')
    iinstance_mod = _load('IInstance')
    return client_mod, iglobal_mod, iinstance_mod


@pytest.fixture()
def node():
    _POST.calls.clear()
    _POST.return_body = {}
    _POST.side_effect = None
    _GET.calls.clear()
    _GET.return_body = {}
    _GET.bodies_by_path = None
    _GET.side_effect = None
    _WARNINGS.clear()
    # Snapshot the modules we stub so teardown restores the prior state, not just
    # pops it — a real rocketlib/requests already loaded is put back, not deleted.
    _managed = [
        'db_hydradb',
        'db_hydradb.hydradb_client',
        'db_hydradb.IGlobal',
        'db_hydradb.IInstance',
        'rocketlib',
        'ai',
        'ai.common',
        'ai.common.utils',
        'requests',
    ]
    _saved = {name: sys.modules.get(name) for name in _managed}
    try:
        _install_stubs()
        client_mod, iglobal_mod, iinstance_mod = _load_package()
        yield SimpleNamespace(client_mod=client_mod, iglobal_mod=iglobal_mod, iinstance_mod=iinstance_mod)
    finally:
        for name in _managed:
            if _saved[name] is not None:
                sys.modules[name] = _saved[name]
            else:
                sys.modules.pop(name, None)


def _make_instance(iinstance_mod, client, *, iglobal=None, collection='default', **settings):
    """An instance on one control's global; ``settings`` are this call's params over the schema defaults.

    The collection is the control's configuration, held on its global as
    ``beginGlobal`` holds it; ``settings`` hold the call's own params only.
    """
    inst = iinstance_mod.IInstance()
    if iglobal is None:
        iglobal = SimpleNamespace(client=client, database='acme', collection=collection)
    inst.IGlobal = iglobal
    inst._settings = {'max_results': 10, **settings}
    return inst


# ---------------------------------------------------------------------------
# hydradb_client
# ---------------------------------------------------------------------------


def test_store_memory_builds_ingest_request(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP, collection='team')
    _POST.return_body = {'ingested': 1}
    out = client.store_memory('hello world', metadata={'k': 'v'})

    assert out == {'ingested': 1}
    call = _POST.calls[-1]
    # A path under the connection's URL, sent through the connection's client
    assert call['url'] == '/context/ingest' and call['client'] is _HTTP
    # Ingest is multipart/form-data: no JSON body, and no headers at all: no key
    # (the client carries it) and no Content-Type (httpx sets the multipart boundary itself).
    assert call['json'] is None
    assert call['headers'] is None
    form = {k: value for k, (_filename, value) in call['files'].items()}
    assert form['type'] == 'memory'
    assert form['database'] == 'acme'
    assert form['collection'] == 'team'
    assert form['infer'] == 'true' and form['upsert'] == 'true'
    memories = json.loads(form['memories'])
    assert memories == [{'text': 'hello world', 'metadata': {'k': 'v'}}]


def test_query_builds_unified_request(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP, collection='team')
    _POST.return_body = {'chunks': [{'chunk_content': 'x', 'relevancy_score': 0.9}]}
    client.query('who owns billing?', type='all', max_results=7)

    call = _POST.calls[-1]
    assert call['url'] == '/query' and call['client'] is _HTTP
    # JSON, and no key: the client carries the connection's
    assert call['headers'] == {'Content-Type': 'application/json'}
    body = call['json']
    assert body['database'] == 'acme'
    assert body['query'] == 'who owns billing?'
    assert body['type'] == 'all'
    assert body['max_results'] == 7
    assert body['collection'] == 'team'


def test_client_errors_map_to_hydradberror(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    _POST.side_effect = ConnectionError('boom')
    with pytest.raises(node.client_mod.HydraDBError):
        client.query('anything')


def test_extract_results_handles_shapes(node):
    HydraDBClient = node.client_mod.HydraDBClient
    assert HydraDBClient.extract_results({'chunks': [1, 2]}) == [1, 2]
    assert HydraDBClient.extract_results({'results': [3]}) == [3]
    assert HydraDBClient.extract_results({'nope': 1}) == []
    assert HydraDBClient.extract_results('bad') == []


# ---------------------------------------------------------------------------
# IInstance tool surface
# ---------------------------------------------------------------------------


def test_store_memory_tool_happy_path(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client)
    _POST.return_body = {'ingested': 1}
    out = inst.store_memory({'text': 'remember this'})
    assert out['status'] == 'ok'
    assert _POST.calls[-1]['url'].endswith('/context/ingest')


def test_recall_memory_tool_extracts_results(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client)
    _POST.return_body = {'chunks': [{'chunk_content': 'a'}, {'chunk_content': 'b'}]}
    out = inst.recall_memory({'query': 'ping'})
    assert out['results'] == [{'chunk_content': 'a'}, {'chunk_content': 'b'}]
    assert _POST.calls[-1]['json']['type'] == 'all'


def test_store_memory_requires_text(node):
    inst = _make_instance(node.iinstance_mod, node.client_mod.HydraDBClient('acme', _HTTP))
    with pytest.raises(ValueError):
        inst.store_memory({'text': '   '})
    with pytest.raises(ValueError):
        inst.store_memory('not a dict')


def test_recall_memory_requires_query(node):
    inst = _make_instance(node.iinstance_mod, node.client_mod.HydraDBClient('acme', _HTTP))
    with pytest.raises(ValueError):
        inst.recall_memory({})
    with pytest.raises(ValueError):
        inst.recall_memory({'query': 'ok', 'max_results': True})


def _iglobal(node, monkeypatch, conn_config, fields=None):
    """A control's IGlobal on ``conn_config``, served the stand-in connection ``fields`` (``_FIELDS`` when None)."""
    served = dict(_FIELDS if fields is None else fields)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    server = SimpleNamespace(
        credentials=lambda type: SimpleNamespace(fields=dict(served)) if type == 'hydradb' else None
    )
    monkeypatch.setattr(node.iglobal_mod.IGlobal, 'server', server)
    # The node's own httpx client: a stand-in recording how it was built
    monkeypatch.setattr(node.iglobal_mod, 'httpx', SimpleNamespace(Client=_Http))
    g = node.iglobal_mod.IGlobal()
    g.glb = SimpleNamespace(logicalType='rocketride.db_hydradb', connConfig=conn_config)
    return g


@pytest.mark.parametrize('database', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_iglobal_refuses_a_connection_without_database(node, monkeypatch, database):
    """The database is the connection's: a connection without one fails the start before any client is built."""
    fields = {'apikey': _FIELDS['apikey']} if database is None else {**_FIELDS, 'database': database}
    g = _iglobal(node, monkeypatch, {}, fields=fields)
    with pytest.raises(ValueError, match='the connection has no database'):
        g.beginGlobal()
    assert g.client is None and g._http_client is None


@pytest.mark.parametrize('key', ['api_key', 'base_url', 'database'])
def test_iglobal_config_holds_no_key_no_endpoint_and_no_database(node, monkeypatch, key):
    """The key, the endpoint and the database are the connection's: a config naming one is refused."""
    g = _iglobal(node, monkeypatch, {key: 'https://hydradb.example.internal'})
    with pytest.raises(ConfigError, match=key):
        g.beginGlobal()


def test_iglobal_builds_the_client_on_the_connection_and_endglobal_closes_it(node, monkeypatch):
    monkeypatch.delenv('HYDRA_DB_BASE_URL', raising=False)
    g = _iglobal(node, monkeypatch, {}, fields={**_FIELDS, 'database': ' acme '})
    g.beginGlobal()

    # One client per control, on HydraDB's public API with the connection's key; the database trimmed
    assert g._http_client.kwargs['base_url'] == 'https://api.hydradb.com'
    assert g._http_client.kwargs['headers'] == {'Authorization': f'Bearer {_FIELDS["apikey"]}'}
    assert g.client.http is g._http_client and g.client.database == 'acme' == g.database
    assert not hasattr(g.client, 'api_key') and not hasattr(g.client, 'base_url')
    assert _WARNINGS == []

    http = g._http_client
    g.endGlobal()
    assert g.client is None and g._http_client is None and http.closed


@pytest.mark.parametrize('value', ['https://ops:hunter2@hydradb.example.internal/v2/', 'https://api.hydradb.com', ''])
def test_iglobal_reads_no_legacy_endpoint_variable(node, monkeypatch, value):
    """HYDRA_DB_BASE_URL is not read (R427): the node builds its client on the connection whatever it says.

    Refusing a pipe while the variable names a private deployment is the server's pre-launch
    check (task_engine CONST_ENGINE_ENV_REFUSALS); the node reads its connection and config only.
    """
    monkeypatch.setenv('HYDRA_DB_BASE_URL', value)
    g = _iglobal(node, monkeypatch, {})
    g.beginGlobal()
    assert g._http_client.kwargs['base_url'] == 'https://api.hydradb.com' and g.client.http is g._http_client
    assert _WARNINGS == []


# ---------------------------------------------------------------------------
# Phase 2: query_graph + get_schema (GET endpoints)
# ---------------------------------------------------------------------------


def test_query_graph_builds_relations_get(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client, collection='team')
    _GET.return_body = {'data': {'entities': [{'entity_id': 'e1'}], 'relationships': []}}
    out = inst.query_graph({'source_id': 'doc_1'})

    call = _GET.calls[-1]
    assert call['url'] == '/context/relations' and call['client'] is _HTTP
    assert call['headers'] == {'Content-Type': 'application/json'}
    assert call['params']['database'] == 'acme'
    assert call['params']['id'] == 'doc_1'
    assert call['params']['collection'] == 'team'
    assert out['relations'] == {'entities': [{'entity_id': 'e1'}], 'relationships': []}


def test_get_schema_combines_collections_and_status(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client)
    _GET.bodies_by_path = {
        '/databases/collections': {'data': {'collections': ['user_alex', 'workspace_42']}},
        '/databases/status': {'data': {'infra': {'ready_for_ingestion': True}}},
    }
    out = inst.get_schema({})

    assert out['database'] == 'acme'
    assert out['collections'] == ['user_alex', 'workspace_42']
    assert out['infra'] == {'ready_for_ingestion': True}
    urls = [c['url'] for c in _GET.calls]
    assert any(u.endswith('/databases/collections') for u in urls)
    assert any(u.endswith('/databases/status') for u in urls)


def test_get_requests_map_errors(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    _GET.side_effect = ConnectionError('down')
    with pytest.raises(node.client_mod.HydraDBError):
        client.collections()


def test_unwrap_envelope(node):
    HydraDBClient = node.client_mod.HydraDBClient
    assert HydraDBClient.unwrap({'data': {'x': 1}}) == {'x': 1}
    assert HydraDBClient.unwrap({'x': 1}) == {'x': 1}
    assert HydraDBClient.unwrap('bad') == {}


def test_query_graph_rejects_bad_source_id(node):
    inst = _make_instance(node.iinstance_mod, node.client_mod.HydraDBClient('acme', _HTTP))
    with pytest.raises(ValueError):
        inst.query_graph({'source_id': 123})


# ---------------------------------------------------------------------------
# One control, two calls: the collection is the control's, the result count the call's
# ---------------------------------------------------------------------------

#: The tools that name a collection in their request, with arguments that reach HydraDB
_COLLECTION_TOOLS = [
    ('store_memory', {'text': 'x'}),
    ('recall_memory', {'query': 'q'}),
    ('query_graph', {}),
]


def _sent_collection(request):
    """The collection one recorded request named: a form part, a JSON field or a query parameter."""
    if request.get('files'):
        return request['files']['collection'][1]
    if request.get('json'):
        return request['json']['collection']
    return request['params']['collection']


def test_two_calls_on_one_global_share_its_collection_with_their_own_count(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    iglobal = SimpleNamespace(client=client, database='acme', collection='user_alex')
    first = _make_instance(node.iinstance_mod, client, iglobal=iglobal, max_results=3)
    second = _make_instance(node.iinstance_mod, client, iglobal=iglobal, max_results=7)
    _POST.return_body = {'chunks': []}

    first.recall_memory({'query': 'a'})
    first_body = _POST.calls[-1]['json']
    second.recall_memory({'query': 'b'})
    second_body = _POST.calls[-1]['json']

    assert (first_body['collection'], first_body['max_results']) == ('user_alex', 3)
    assert (second_body['collection'], second_body['max_results']) == ('user_alex', 7)
    assert first.IGlobal is second.IGlobal


@pytest.mark.parametrize('tool, args', _COLLECTION_TOOLS)
def test_a_call_that_sends_the_old_collection_parameter_stays_in_the_controls(node, tool, args):
    """A call's settings naming another collection change nothing: every request names the control's."""
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client, collection='team')
    # A call's settings that say otherwise
    inst._settings = {**inst._settings, 'collection': 'other-tenant'}
    _POST.return_body = {'chunks': []}

    getattr(inst, tool)(args)

    (request,) = _POST.calls + _GET.calls
    assert _sent_collection(request) == 'team'


def test_the_result_count_is_a_param_the_global_config_refuses(node):
    g = node.iglobal_mod.IGlobal()
    g.glb = SimpleNamespace(logicalType='rocketride.db_hydradb', connConfig={})
    with pytest.raises(ConfigError):
        g.config['max_results']


def test_the_collection_is_the_controls_config_and_a_call_cannot_send_it(node, monkeypatch):
    """The control's config serves the collection (no longer a param), and the engine refuses it from a call."""
    g = _iglobal(node, monkeypatch, {'collection': '  team  '})
    assert g.config['collection'] == '  team  '
    with pytest.raises(ConfigError):
        g._resolved().overlay({'collection': 'other-tenant'})

    g.beginGlobal()
    assert g.collection == 'team'
    g.endGlobal()


def test_an_absent_collection_is_the_schemas_default(node, monkeypatch):
    g = _iglobal(node, monkeypatch, {})
    g.beginGlobal()
    assert g.collection == 'default'
    g.endGlobal()


@pytest.mark.parametrize('value', ['   ', None, 7])
def test_a_blank_none_or_malformed_collection_fails_the_start(node, monkeypatch, value):
    """A view that gives no usable collection fails the start, naming the setting, before the connection is fetched."""

    class _Scope:
        """The control's view, except that it hands back ``value`` for the collection."""

        def __init__(self, view):
            self._view = view

        def __getattr__(self, name):
            return value if name == 'collection' else getattr(self._view, name)

        def __getitem__(self, key):
            return value if key == 'collection' else self._view[key]

        def get(self, key, default=None):
            return value if key == 'collection' else self._view.get(key, default)

    real = node.iglobal_mod.IGlobal.config
    monkeypatch.setattr(node.iglobal_mod.IGlobal, 'config', property(lambda self: _Scope(real.fget(self))))
    g = _iglobal(node, monkeypatch, {'collection': 'team'})
    with pytest.raises(ValueError, match='Collection setting') as raised:
        g.beginGlobal()
    assert repr(value) not in str(raised.value)
    assert g.client is None and g._http_client is None


@pytest.mark.parametrize('tool, args', _COLLECTION_TOOLS)
def test_a_control_without_a_collection_is_refused_not_replaced_by_default(node, tool, args):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client, collection='')
    calls_before = len(_POST.calls) + len(_GET.calls)
    with pytest.raises(ValueError, match='collection'):
        getattr(inst, tool)(args)
    assert len(_POST.calls) + len(_GET.calls) == calls_before
