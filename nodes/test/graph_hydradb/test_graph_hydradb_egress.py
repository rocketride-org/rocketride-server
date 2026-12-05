# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The HydraDB node reaches HydraDB through its connection at the egress proxy, never with a key of its own.

graph_hydradb sends HydraDB's REST calls itself, through the shared
``post_with_retry`` / ``get_with_retry`` helpers, on the control's httpx client
(``ai.egress.client.http_client`` on ``self.server.credential()``). These tests
pin that with the real helpers and the real egress client, its transport a
stand-in for the proxy:

- the declaration: a ``hydradb`` credential, no key or endpoint field, the key
  and the endpoint dropped by the convert;
- the shared ``hydradb`` type, as the engine resolves it and the proxy parses
  it: HydraDB's public origin, a Custom endpoint, the Bearer header, and an
  allow list of the node's four calls;
- each call reaches its path under the connection's URL with the label and
  the engine's token and no key, its body as before (the ingest a multipart
  form whose parts carry no filename, as requests sent them);
- the errors: the proxy's refusal named in its own words, HydraDB's status
  named without the proxy's address, a 4xx never retried, a redirect
  followed through the proxy on the connection's own path (as requests
  followed one) and never off it;
- the convert: a pipe saved with a key and an API URL keeps its database,
  loses both, and is told where its endpoint went, never its key; its notice
  names the account variable ROCKETRIDE_GRAPH_HYDRADB_APIKEY the key may have
  come from (R121 entry 4, option a).
"""

from __future__ import annotations

import importlib
import json
import time
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest
import rocketlib
from rocketlib import IJson
from rocketlib.config import ConfigError, resolveConfig

from ai.common.utils import post_with_retry
from ai.egress.client import http_client
from ai.egress.credential_types import CredentialTypes
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.egress.rules import RuleSet, parse_rules, query_pairs
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.controls import bind_call, control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'graph_hydradb'

#: The shared credential types, the file the engine parses.
SHARED_TYPES = NODE.parent / 'core' / 'services.credentials.json'

#: The node's logical type (its protocol, db_hydradb://).
PROVIDER = 'db_hydradb'

#: The connection's URL at the proxy: the type's path (it has no clientBase).
_PROXY = 'http://127.0.0.1:7480/h/hydradb'

#: A key a saved pipe held, which no warning or error may name.
KEY = 'hdb-SAVED-hydradb-key'  # gitleaks:allow (a fixture: a key a saved pipe held)

_global_mod = importlib.import_module('nodes.graph_hydradb.IGlobal')
_instance_mod = importlib.import_module('nodes.graph_hydradb.IInstance')
_client_mod = importlib.import_module('nodes.graph_hydradb.hydradb_client')


# =============================================================================
# The stand-in proxy
# =============================================================================


class _Proxy:
    """
    The transport of the node's real egress client: records each request, answers by path.

    ``answers`` maps a path under the connection (``/query``) to a list of
    ``(status, headers, body)`` answers, used in turn and the last repeated;
    a path with none is answered 200 with ``reply``.
    """

    def __init__(self, reply: Any = None) -> None:
        self.reply = {'ok': True} if reply is None else reply
        self.answers: Dict[str, List[Any]] = {}
        self.requests: List[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        path = request.url.path[len('/h/hydradb') :]
        queued = self.answers.get(path)
        if not queued:
            return httpx.Response(200, json=self.reply)
        status, headers, body = queued.pop(0) if len(queued) > 1 else queued[0]
        if isinstance(body, (bytes, str)):
            return httpx.Response(status, headers=headers, content=body)
        return httpx.Response(status, headers=headers, json=body)


@pytest.fixture
def sleeps(monkeypatch):
    """Every wait the retries ask for, recorded instead of slept."""
    asked: List[float] = []
    monkeypatch.setattr(time, 'sleep', asked.append)
    return asked


def _iglobal(monkeypatch, proxy: _Proxy, stored: Optional[Dict[str, Any]] = None):
    """A begun control on the stand-in's connection: the real egress client, its transport the stand-in."""
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(_global_mod.IGlobal, 'server', SimpleNamespace(credential=lambda: egress_credential(_PROXY)))
    monkeypatch.setattr(
        _global_mod,
        'http_client',
        lambda credential: http_client(credential, transport=httpx.MockTransport(proxy)),
    )
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config(PROVIDER, stored if stored is not None else {'database': 'acme'})
    iglobal.beginGlobal()
    return iglobal


def _tools(monkeypatch, proxy: _Proxy, **params: Any):
    """One call's instance over a begun control, with this call's params."""
    return bind_call(_instance_mod.IInstance(), _iglobal(monkeypatch, proxy), params)


def _through_the_proxy(request: httpx.Request, method: str, path: str) -> None:
    """One request reached the connection's URL with the label and the engine's token, and no key."""
    assert request.method == method
    assert request.url.host == '127.0.0.1' and request.url.path == f'/h/hydradb{path}'
    assert request.headers[CREDENTIAL_HEADER] == LABEL
    assert request.headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's "Bearer" key in
    assert 'authorization' not in request.headers


def _form(request: httpx.Request) -> Dict[str, Any]:
    """A multipart request's parts: ``{name: (filename, content type, text)}``."""
    content_type = request.headers['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + request.content)
    return {
        part.get_param('name', header='content-disposition'): (
            part.get_filename(),
            part.get('content-type'),
            part.get_payload(decode=True).decode('utf-8'),
        )
        for part in message.get_payload()
    }


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_hydradb_credential_and_no_key_or_endpoint():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'hydradb'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'api_key' not in declared and 'base_url' not in declared
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' not in declared
    # The database stays the node's, with its account variable
    assert service['propertyDefinitions']['hydradb.database']['env'] == 'ROCKETRIDE_GRAPH_HYDRADB_DATABASE'
    # A pipe written with a key or an API URL converts: both are dropped, never refused
    assert {'api_key', 'base_url'} <= set(service['legacy']['dropped'])
    assert 'refuse' not in service['legacy']


@pytest.mark.parametrize('key', ['api_key', 'base_url'])
def test_the_config_holds_no_key_and_no_endpoint(key):
    schema = rocketlib.getServiceSchema(PROVIDER)
    assert schema is not None, f'{PROVIDER} is not registered with the engine'
    with pytest.raises(ConfigError, match=key):
        resolveConfig(schema, {'database': 'acme', key: KEY})


def test_httpx_is_the_one_requirement():
    lines = (NODE / 'requirements.txt').read_text(encoding='utf-8').splitlines()
    assert [line for line in lines if line.strip() and not line.startswith('#')] == ['httpx']


# =============================================================================
# The shared type
# =============================================================================


def _declared_type() -> Dict[str, Any]:
    """The hydradb type as the shared file declares it; its whole-line ``//`` comments dropped."""
    lines = SHARED_TYPES.read_text(encoding='utf-8').splitlines()
    shared = json.loads('\n'.join(line for line in lines if not line.lstrip().startswith('//')))
    return shared['credentials']['hydradb']


def _permits(method: str, path: str, query: str = '') -> bool:
    """Whether the type's own rules let one request through."""
    declared = _declared_type()
    rules = RuleSet(parse_rules(declared['allow'], 'allow', allow=True), parse_rules([], 'deny', allow=False), False)
    return rules.matcher(()).permits(method, path, lambda name: [], query_pairs(query))


def test_the_engine_resolves_the_type_and_the_proxy_serves_it():
    resolved = IJson.toDict(rocketlib.getCredentialTypes([]))['hydradb']
    hydradb = CredentialTypes.from_mapping({'hydradb': resolved}, strict=True).get('hydradb')

    # HydraDB's public API, or the connection's own endpoint (a private deployment)
    assert (hydradb.origin, hydradb.origin_field, hydradb.custom_origin_field) == (
        'https://api.hydradb.com',
        '',
        'customEndpoint',
    )
    assert hydradb.fields == ('apikey', 'customEndpoint', 'caCertificate')
    # A private deployment's own CA, trusted beside the usual roots (REQUESTS_CA_BUNDLE before)
    assert (hydradb.tls.ca, hydradb.tls.verify) == ('caCertificate', '')
    (placement,) = hydradb.auth
    assert (placement.kind, placement.name, placement.value.text, placement.optional) == (
        'header',
        'authorization',
        'Bearer $apikey',
        False,
    )
    # No scopes: the database and the collection are in a form, a body or a query, never the path
    assert not hydradb.scoped and not hydradb.body_targets and hydradb.rules.enforced
    assert hydradb.signing is None and hydradb.token_flow is None and not hydradb.usage


@pytest.mark.parametrize(
    'method, path, query',
    [
        ('POST', '/context/ingest', ''),
        ('POST', '/query', ''),
        ('GET', '/context/relations', 'database=acme&collection=team'),
        ('GET', '/context/relations', 'database=acme&id=doc_1&collection=team'),
        ('GET', '/databases/collections', 'database=acme'),
        ('GET', '/databases/status', 'database=acme'),
        # A trailing slash too: a deployment that redirects to it is followed there, as requests followed it
        ('POST', '/context/ingest/', ''),
        ('POST', '/query/', ''),
        ('GET', '/context/relations/', 'database=acme&collection=team'),
        ('GET', '/databases/status/', 'database=acme'),
    ],
)
def test_the_type_allows_each_call_the_node_makes(method, path, query):
    assert _permits(method, path, query)


@pytest.mark.parametrize(
    'method, path, query',
    [
        ('GET', '/query', ''),
        ('POST', '/context/relations', ''),
        ('DELETE', '/context/ingest', ''),
        ('POST', '/databases/create', ''),
        ('DELETE', '/databases', 'database=acme'),
        ('GET', '/databases/status', 'database=acme&tenant_id=other'),
        ('GET', '/context/relations', 'database=acme&sub_tenant_id=x'),
        ('POST', '/query//', ''),
        ('POST', '/query/x', ''),
    ],
)
def test_the_type_refuses_what_the_node_never_calls(method, path, query):
    assert not _permits(method, path, query)


# =============================================================================
# The calls, through the stand-in proxy
# =============================================================================


def test_a_memory_is_ingested_as_a_multipart_form_through_the_connection(monkeypatch):
    proxy = _Proxy({'data': {'results': [{'id': 'm1'}]}})
    tools = _tools(monkeypatch, proxy, collection='team')
    out = tools.store_memory({'text': ' remember this ', 'metadata': {'k': 'v'}})

    assert out == {'status': 'ok', 'result': {'data': {'results': [{'id': 'm1'}]}}}
    (request,) = proxy.requests
    _through_the_proxy(request, 'POST', '/context/ingest')
    form = _form(request)
    # Every part a plain form field: no filename and no content type, as requests sent (None, value)
    assert {name: (filename, kind) for name, (filename, kind, _) in form.items()} == {
        name: (None, None) for name in ('type', 'database', 'collection', 'memories', 'infer', 'upsert')
    }
    assert {name: text for name, (_, _, text) in form.items() if name != 'memories'} == {
        'type': 'memory',
        'database': 'acme',
        'collection': 'team',
        'infer': 'true',
        'upsert': 'true',
    }
    assert json.loads(form['memories'][2]) == [{'text': 'remember this', 'metadata': {'k': 'v'}}]


def test_a_recall_posts_its_json_query_through_the_connection(monkeypatch):
    proxy = _Proxy({'chunks': [{'chunk_content': 'a'}]})
    tools = _tools(monkeypatch, proxy, collection='team', max_results=7)
    out = tools.recall_memory({'query': 'who owns billing?'})

    assert out['results'] == [{'chunk_content': 'a'}]
    (request,) = proxy.requests
    _through_the_proxy(request, 'POST', '/query')
    assert request.headers['content-type'] == 'application/json'
    assert json.loads(request.content) == {
        'database': 'acme',
        'query': 'who owns billing?',
        'type': 'all',
        'query_by': 'hybrid',
        'mode': 'fast',
        'max_results': 7,
        'graph_context': True,
        'collection': 'team',
    }


def test_the_relations_and_the_schema_are_read_with_their_query_through_the_connection(monkeypatch):
    proxy = _Proxy()
    proxy.answers['/context/relations'] = [(200, {}, {'data': {'entities': [{'entity_id': 'e1'}]}})]
    proxy.answers['/databases/collections'] = [(200, {}, {'data': {'collections': ['team']}})]
    proxy.answers['/databases/status'] = [(200, {}, {'data': {'infra': {'ready_for_ingestion': True}}})]
    tools = _tools(monkeypatch, proxy, collection='team')

    relations = tools.query_graph({'source_id': 'doc_1'})
    schema = tools.get_schema({})

    assert relations['relations'] == {'entities': [{'entity_id': 'e1'}]}
    assert (schema['database'], schema['collections'], schema['infra']) == (
        'acme',
        ['team'],
        {'ready_for_ingestion': True},
    )
    first, second, third = proxy.requests
    _through_the_proxy(first, 'GET', '/context/relations')
    assert dict(first.url.params) == {'database': 'acme', 'id': 'doc_1', 'collection': 'team'}
    _through_the_proxy(second, 'GET', '/databases/collections')
    _through_the_proxy(third, 'GET', '/databases/status')
    assert dict(second.url.params) == dict(third.url.params) == {'database': 'acme'}


def test_each_attempt_waits_thirty_seconds_at_most(monkeypatch):
    seen: List[Any] = []
    proxy = _Proxy({'chunks': []})
    tools = _tools(monkeypatch, proxy)
    tools.IGlobal._http_client.event_hooks['request'].append(lambda request: seen.append(request.extensions['timeout']))
    tools.recall_memory({'query': 'q'})
    assert seen == [{'connect': 30.0, 'read': 30.0, 'write': 30.0, 'pool': 30.0}]


def test_a_body_that_is_not_json_reads_as_empty(monkeypatch):
    proxy = _Proxy()
    proxy.answers['/context/ingest'] = [(202, {}, b'queued')]
    tools = _tools(monkeypatch, proxy)
    assert tools.store_memory({'text': 'x'}) == {'status': 'ok', 'result': {}}


# =============================================================================
# The errors
# =============================================================================


def _fails(monkeypatch, proxy: _Proxy, call: Callable[[Any], Any]) -> str:
    """The message of the HydraDBError a call raises."""
    tools = _tools(monkeypatch, proxy)
    with pytest.raises(_client_mod.HydraDBError) as failed:
        call(tools)
    return str(failed.value)


def test_a_request_the_proxy_refuses_fails_with_the_proxys_reason(monkeypatch, sleeps):
    refusal = {'error': 'request_not_allowed', 'message': 'the hydradb connection does not allow GET /x'}
    proxy = _Proxy()
    proxy.answers['/query'] = [(403, {'x-rr-proxy': 'refused'}, refusal)]
    message = _fails(monkeypatch, proxy, lambda tools: tools.recall_memory({'query': 'q'}))

    assert message == (
        'HydraDB request to /query failed: the egress proxy refused it: the hydradb connection does not allow GET /x'
    )
    # A refusal is a 4xx: sent once, never retried
    assert len(proxy.requests) == 1 and sleeps == []


def test_a_status_hydradb_answers_is_named_without_the_proxys_address(monkeypatch, sleeps):
    proxy = _Proxy()
    proxy.answers['/context/relations'] = [(401, {}, {'detail': 'Invalid API key'})]
    message = _fails(monkeypatch, proxy, lambda tools: tools.query_graph({'source_id': 'doc_1'}))

    assert message == 'HydraDB request to /context/relations failed: HydraDB answered HTTP 401'
    assert '127.0.0.1' not in message and '/h/hydradb' not in message and 'doc_1' not in message
    assert len(proxy.requests) == 1 and sleeps == []


def test_a_5xx_is_tried_four_times_with_the_same_waits_as_before(monkeypatch, sleeps):
    proxy = _Proxy()
    proxy.answers['/query'] = [(503, {}, {'detail': 'busy'})]
    message = _fails(monkeypatch, proxy, lambda tools: tools.recall_memory({'query': 'q'}))

    assert message == 'HydraDB request to /query failed: HydraDB answered HTTP 503'
    assert len(proxy.requests) == 4
    assert sleeps == [2.0, 4.0, 8.0]


def test_a_5xx_then_a_success_returns_the_success(monkeypatch, sleeps):
    proxy = _Proxy()
    proxy.answers['/query'] = [(502, {}, {}), (200, {}, {'results': [{'id': 1}]})]
    tools = _tools(monkeypatch, proxy)
    assert tools.recall_memory({'query': 'q'})['results'] == [{'id': 1}]
    assert len(proxy.requests) == 2 and sleeps == [2.0]


@pytest.mark.parametrize(
    'location',
    [
        # Another origin: the proxy relays a redirect off the connection's origin as it came
        'https://elsewhere.example/query',
        # The proxy, but another connection's path
        '/h/tavily/query',
    ],
)
def test_a_redirect_off_the_connection_is_never_followed(monkeypatch, sleeps, location):
    proxy = _Proxy()
    proxy.answers['/query'] = [(302, {'location': location}, b'')]
    message = _fails(monkeypatch, proxy, lambda tools: tools.recall_memory({'query': 'q'}))

    assert message == 'HydraDB request to /query failed: HydraDB answered HTTP 302'
    assert [request.url.path for request in proxy.requests] == ['/h/hydradb/query']


@pytest.mark.parametrize('status', [307, 308])
def test_a_redirect_on_the_connection_is_followed_through_the_proxy_with_its_method_and_body(
    monkeypatch, sleeps, status
):
    """A private deployment that redirects (a base path, a trailing slash) worked under requests: it still does.

    The proxy rewrites a redirect on the connection's own origin onto the
    connection's ``/h/hydradb/`` path; the node follows it there, through the
    proxy, as requests followed it: a 307 or 308 keeps the POST and its body.
    """
    proxy = _Proxy()
    proxy.answers['/query'] = [(status, {'location': '/h/hydradb/v2/query'}, b'')]
    proxy.answers['/v2/query'] = [(200, {}, {'results': [{'id': 1}]})]
    tools = _tools(monkeypatch, proxy)

    assert tools.recall_memory({'query': 'q'})['results'] == [{'id': 1}]
    first, hop = proxy.requests
    _through_the_proxy(hop, 'POST', '/v2/query')
    assert json.loads(hop.content) == json.loads(first.content)
    assert sleeps == []


def test_a_303_on_the_connection_is_followed_as_a_get_without_the_body(monkeypatch, sleeps):
    proxy = _Proxy()
    proxy.answers['/query'] = [(303, {'location': '/h/hydradb/query/result'}, b'')]
    proxy.answers['/query/result'] = [(200, {}, {'results': [{'id': 2}]})]
    tools = _tools(monkeypatch, proxy)

    assert tools.recall_memory({'query': 'q'})['results'] == [{'id': 2}]
    hop = proxy.requests[1]
    _through_the_proxy(hop, 'GET', '/query/result')
    assert hop.content == b'' and 'content-type' not in hop.headers


@pytest.mark.parametrize('second', [303, 307], ids=['then 303', 'then 307'])
@pytest.mark.parametrize('first', [303, 307], ids=['303', '307'])
def test_each_hop_of_a_redirect_chain_carries_the_body_the_hop_before_it_sent(monkeypatch, sleeps, first, second):
    """As requests: a 307 keeps the body of the request it answers, so a POST a 303 made a GET stays without it."""
    proxy = _Proxy()
    proxy.answers['/query'] = [(first, {'location': '/h/hydradb/query/next'}, b'')]
    proxy.answers['/query/next'] = [(second, {'location': '/h/hydradb/query/result'}, b'')]
    proxy.answers['/query/result'] = [(200, {}, {'results': [{'id': 3}]})]
    tools = _tools(monkeypatch, proxy)

    assert tools.recall_memory({'query': 'q'})['results'] == [{'id': 3}]
    posted, *hops = proxy.requests
    # The body, and the headers that describe it, last as long as every hop keeps the POST
    assert len(hops) == 2
    for hop, path, kept in zip(hops, ('/query/next', '/query/result'), (first == 307, first == second == 307)):
        _through_the_proxy(hop, 'POST' if kept else 'GET', path)
        if kept:
            assert hop.content == posted.content and hop.headers['content-type'] == 'application/json'
        else:
            assert hop.content == b'' and 'content-type' not in hop.headers


@pytest.mark.parametrize('defaults', [{'lang': 'en'}, {'cursor': '1'}], ids=['another key', 'the same key'])
def test_a_followed_redirect_sends_its_locations_query_whatever_the_clients_default_params(sleeps, defaults):
    """The Location's query exactly: a client's default params neither join it nor replace a value it sets."""
    proxy = _Proxy()
    proxy.answers['/query'] = [(303, {'location': '/h/hydradb/query/result?cursor=2'}, b'')]
    proxy.answers['/query/result'] = [(200, {}, {'results': []})]
    with http_client(egress_credential(_PROXY), transport=httpx.MockTransport(proxy)) as client:
        client.params = defaults
        post_with_retry('/query', json={'query': 'q'}, base_delay=0, client=client)

    hop = proxy.requests[1]
    # Still the client's own request: through the proxy with its hooks' label and token
    _through_the_proxy(hop, 'GET', '/query/result')
    assert hop.url.query == b'cursor=2'


def test_a_start_without_a_connection_is_refused(monkeypatch):
    """No connection chosen: ``self.server.credential()`` raises, and the control does not start."""

    def _none():
        raise rocketlib.GatewayError('the node has no connection')

    monkeypatch.setattr(_global_mod.IGlobal, 'server', SimpleNamespace(credential=_none))
    iglobal = _global_mod.IGlobal()
    iglobal._config_restricted = control_config(PROVIDER, {'database': 'acme'})
    with pytest.raises(rocketlib.GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None


# =============================================================================
# The convert
# =============================================================================


def _convert(config: Dict[str, Any]):
    """Convert one component through the engine's schema: ``(result, its config as it stands, its messages)``."""
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'hydradb_1', 'provider': PROVIDER, 'name': 'HydraDB', 'config': config}],
    }
    result = convert_pipeline(pipe)
    messages = [entry['message'] for entry in [*result.warnings, *result.errors]]
    # Neither the converted pipe nor any message ever holds the saved key
    assert KEY not in json.dumps(result.pipeline)
    assert not any(KEY in message for message in messages)
    return result, result.pipeline['components'][0]['config'], messages


def test_a_current_pipe_with_a_key_and_an_api_url_keeps_its_database_and_is_told_where_its_endpoint_went():
    result, kept, messages = _convert(
        {'api_key': KEY, 'database': 'acme', 'base_url': 'https://ops:pw@hydradb.example.internal/v2?x=1'}
    )

    assert not result.errors
    assert kept == {'database': 'acme'}
    assert any('api_key' in m and 'base_url' in m and 'no longer takes' in m for m in messages)
    # The endpoint, without what could be a secret in it, and where it goes now
    (endpoint,) = [m for m in messages if 'reached HydraDB at' in m]
    assert 'reached HydraDB at https://hydradb.example.internal/v2, which graph_hydradb no longer holds' in endpoint
    assert "set that address as the connection's Custom endpoint" in endpoint
    assert 'ops' not in endpoint and 'pw@' not in endpoint and 'x=1' not in endpoint


def test_an_http_endpoint_is_told_to_give_its_https_address():
    # requests followed http -> https; the converted node follows a redirect on its own connection only
    _, _, messages = _convert({'api_key': KEY, 'database': 'acme', 'base_url': 'http://hydradb.lan:8080'})

    (endpoint,) = [m for m in messages if 'reached HydraDB at' in m]
    assert 'reached HydraDB at http://hydradb.lan:8080, which' in endpoint
    assert 'no longer follows a redirect from it to https' in endpoint
    assert "give the deployment's https:// address" in endpoint


def test_an_old_pipe_with_its_profile_converts_the_same():
    result, kept, messages = _convert({'profile': 'default', 'api_key': KEY, 'database': 'acme'})

    assert not result.errors
    assert 'api_key' not in kept and 'profile' not in kept and kept['database'] == 'acme'
    assert not any('reached HydraDB at' in m for m in messages)


def _key_notice(messages: List[str]) -> str:
    """The one notice saying the key is the connection's now (R121 entry 4, option a)."""
    (notice,) = [m for m in messages if 'no longer holds a HydraDB key' in m]
    return notice


def test_a_key_left_as_a_variable_is_dropped_and_the_notice_names_the_variable():
    result, kept, messages = _convert({'api_key': '${ROCKETRIDE_GRAPH_HYDRADB_APIKEY}', 'database': 'acme'})

    assert not result.errors
    assert kept == {'database': 'acme'}
    notice = _key_notice(messages)
    assert 'the key this pipe used, its own or one read from the variable' in notice
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' in notice and 'Create a HydraDB connection with that key' in notice


@pytest.mark.parametrize(
    'config',
    [
        {'api_key': KEY, 'database': 'acme'},
        {'api_key': KEY, 'database': 'acme', 'base_url': 'https://hydradb.example.internal'},
        {'profile': 'default', 'api_key': KEY, 'database': 'acme'},
    ],
)
def test_a_pipe_with_its_own_key_gets_the_same_notice_never_naming_the_key(config):
    result, _, messages = _convert(config)

    assert not result.errors
    # The notice names the variable, never the key (``_convert`` checks every message)
    assert 'ROCKETRIDE_GRAPH_HYDRADB_APIKEY' in _key_notice(messages)


def test_a_current_pipe_is_left_as_it_is():
    result, kept, messages = _convert({'database': 'acme'})

    assert not result.errors and not result.touched
    assert kept == {'database': 'acme'} and messages == []
