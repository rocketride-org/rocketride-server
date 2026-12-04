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

Stubs rocketlib's logging and tool decorator, ai.common.utils.post_with_retry,
the egress client (``ai.egress.client``) and requests, then loads the node
package via spec_from_file_location so relative imports resolve. The global
keeps the REAL IGlobalBase so its config resolves through the real resolver
against the engine's schema. Asserts request building (path / client / body),
response parsing, and error paths. What reaches the wire through the real
helpers and the real egress client is ``graph_hydradb/test_graph_hydradb_egress.py``'s.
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
    """Stand-in for the httpx client ``ai.egress.client.http_client`` builds on a connection."""

    def __init__(self, credential=None):
        self.credential = credential
        self.closed = False

    def close(self):
        self.closed = True


#: The client every test's HydraDBClient sends through.
_HTTP = _Http()

#: What ``self.server.credential()`` hands the node: the connection at the proxy (a stand-in).
_CREDENTIAL = SimpleNamespace(url='http://127.0.0.1:7480/h/hydradb', key='label')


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

    ai_egress = types.ModuleType('ai.egress')
    ai_egress_client = types.ModuleType('ai.egress.client')
    ai_egress_client.http_client = lambda credential, **_kw: _Http(credential)
    ai_egress_client.proxy_refusal = lambda _response: None

    ai.common = ai_common
    ai_common.utils = ai_common_utils
    ai.egress = ai_egress
    ai_egress.client = ai_egress_client
    sys.modules['ai'] = ai
    sys.modules['ai.common'] = ai_common
    sys.modules['ai.common.utils'] = ai_common_utils
    sys.modules['ai.egress'] = ai_egress
    sys.modules['ai.egress.client'] = ai_egress_client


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
        'ai.egress',
        'ai.egress.client',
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


def _make_instance(iinstance_mod, client, *, iglobal=None, **settings):
    """An instance on one control's global; ``settings`` are this call's params over the schema defaults."""
    inst = iinstance_mod.IInstance()
    inst.IGlobal = iglobal if iglobal is not None else SimpleNamespace(client=client, database='acme')
    inst._settings = {'collection': 'default', 'max_results': 10, **settings}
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
    # A path under the connection's URL at the proxy, sent through the connection's client
    assert call['url'] == '/context/ingest' and call['client'] is _HTTP
    # Ingest is multipart/form-data: no JSON body, and no headers at all: no key
    # (the proxy writes it) and no Content-Type (httpx sets the multipart boundary itself).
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
    # JSON, and no key: the proxy writes the connection's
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


def _iglobal(node, monkeypatch, conn_config):
    """A control's IGlobal on ``conn_config``, whose ``self.server`` hands it the stand-in connection."""
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(node.iglobal_mod.IGlobal, 'server', SimpleNamespace(credential=lambda: _CREDENTIAL))
    g = node.iglobal_mod.IGlobal()
    g.glb = SimpleNamespace(logicalType='db_hydradb', connConfig=conn_config)
    return g


def test_iglobal_refuses_a_config_without_database(node, monkeypatch):
    """The schema marks the database required, so the resolver refuses the start."""
    g = _iglobal(node, monkeypatch, {})
    with pytest.raises(ConfigError, match='database'):
        g.beginGlobal()


@pytest.mark.parametrize('key', ['api_key', 'base_url'])
def test_iglobal_config_holds_no_key_and_no_endpoint(node, monkeypatch, key):
    """The key and the endpoint are the connection's: a config naming either is refused (the convert drops them)."""
    g = _iglobal(node, monkeypatch, {'database': 'acme', key: 'https://hydradb.example.internal'})
    with pytest.raises(ConfigError, match=key):
        g.beginGlobal()


def test_iglobal_builds_the_client_on_the_connection_and_endglobal_closes_it(node, monkeypatch):
    monkeypatch.delenv('HYDRA_DB_BASE_URL', raising=False)
    g = _iglobal(node, monkeypatch, {'database': ' acme '})
    g.beginGlobal()

    # One client per control, on the connection the server resolved; the database trimmed
    assert g._http_client.credential is _CREDENTIAL
    assert g.client.http is g._http_client and g.client.database == 'acme' == g.database
    assert not hasattr(g.client, 'api_key') and not hasattr(g.client, 'base_url')
    assert _WARNINGS == []

    http = g._http_client
    g.endGlobal()
    assert g.client is None and g._http_client is None and http.closed


def test_iglobal_refuses_to_start_when_the_legacy_variable_names_another_endpoint(node, monkeypatch):
    """HYDRA_DB_BASE_URL naming a private deployment refuses the start, as the node did before (fail closed).

    The node cannot see which endpoint its connection names, so a connection at
    the public default would send the key's memories to the public API: it
    refuses, naming where the variable pointed and where that address goes now,
    and builds no client.
    """
    monkeypatch.setenv('HYDRA_DB_BASE_URL', 'https://ops:hunter2@hydradb.example.internal/v2/?token=x')
    g = _iglobal(node, monkeypatch, {'database': 'acme'})
    with pytest.raises(ValueError) as refused:
        g.beginGlobal()

    message = str(refused.value)
    assert message.startswith(
        'HYDRA_DB_BASE_URL is set on this engine (https://hydradb.example.internal/v2/), '
        'but the node no longer reads it'
    )
    assert "the Custom endpoint of the node's HydraDB connection" in message
    assert 'unset it to use the public HydraDB API' in message
    # What could be a secret in the variable is never echoed
    assert 'hunter2' not in message and 'token' not in message
    # Nothing was built: no call can reach the public default
    assert g.client is None and g._http_client is None
    assert _WARNINGS == []


@pytest.mark.parametrize('value', ['https://api.hydradb.com', 'https://api.hydradb.com/', '   '])
def test_iglobal_says_nothing_of_a_legacy_variable_naming_the_public_api_or_nothing(node, monkeypatch, value):
    """A leftover variable that names the public endpoint itself, or a blank one, changes nothing."""
    monkeypatch.setenv('HYDRA_DB_BASE_URL', value)
    g = _iglobal(node, monkeypatch, {'database': 'acme'})
    g.beginGlobal()
    assert g.client is not None and _WARNINGS == []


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
# One control, two calls: the collection and the result count are the call's
# ---------------------------------------------------------------------------


def test_two_calls_on_one_global_use_their_own_collection_and_count(node):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    iglobal = SimpleNamespace(client=client, database='acme')
    first = _make_instance(node.iinstance_mod, client, iglobal=iglobal, collection='user_alex', max_results=3)
    second = _make_instance(node.iinstance_mod, client, iglobal=iglobal, collection='workspace_42', max_results=7)
    _POST.return_body = {'chunks': []}

    first.recall_memory({'query': 'a'})
    first_body = _POST.calls[-1]['json']
    second.recall_memory({'query': 'b'})
    second_body = _POST.calls[-1]['json']

    assert (first_body['collection'], first_body['max_results']) == ('user_alex', 3)
    assert (second_body['collection'], second_body['max_results']) == ('workspace_42', 7)
    assert first.IGlobal is second.IGlobal


@pytest.mark.parametrize('key', ['collection', 'max_results'])
def test_a_param_read_through_the_global_config_raises(node, key):
    g = node.iglobal_mod.IGlobal()
    g.glb = SimpleNamespace(logicalType='db_hydradb', connConfig={'database': 'acme'})
    with pytest.raises(ConfigError):
        g.config[key]


@pytest.mark.parametrize(
    'tool, args',
    [
        ('store_memory', {'text': 'x'}),
        ('recall_memory', {'query': 'q'}),
        ('query_graph', {}),
    ],
)
def test_a_blank_collection_is_refused_not_replaced_by_default(node, tool, args):
    client = node.client_mod.HydraDBClient('acme', _HTTP)
    inst = _make_instance(node.iinstance_mod, client, collection='   ')
    calls_before = len(_POST.calls) + len(_GET.calls)
    with pytest.raises(ValueError, match='collection'):
        getattr(inst, tool)(args)
    assert len(_POST.calls) + len(_GET.calls) == calls_before
