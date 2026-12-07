# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Exa search node reaches Exa through its connection at the egress proxy, never with a key of its own.

The node's service declares an ``exa`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` hands the search backend
``self.server.credential()``, and the backend builds one httpx client on it
(``ai.egress.client.http_client``): its base URL is Exa's API at the proxy and
its hook adds the label and the engine's token to each request. These tests
run the node's real client against a stand-in proxy on a local port and check
what reached it: Exa's search path under the connection's URL, the label and
the engine's token, no key at all (the proxy writes the connection's into
``x-api-key``), and the node's own 30-second timeout on each request.
"""

import importlib
import importlib.util
import json
import socket
import sys
import types
from pathlib import Path

import httpx
import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.common.schema import Question
from ai.egress.client import http_client
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'search_exa'

#: The package name the node is loaded under here.
_PACKAGE = '_search_exa_egress_test'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/exa'

#: What the stand-in answers a search with: no result URLs, so nothing is resolved.
_REPLY = {'requestId': 'r-1', 'results': []}


@pytest.fixture(scope='module')
def node():
    """The node's IGlobal module, loaded as a package on the engine's own base classes."""
    for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        sys.modules.pop(cached, None)
    spec = importlib.util.spec_from_file_location(
        _PACKAGE, NODE / '__init__.py', submodule_search_locations=[str(NODE)]
    )
    package = importlib.util.module_from_spec(spec)
    sys.modules[_PACKAGE] = package
    spec.loader.exec_module(package)
    try:
        yield importlib.import_module(f'{_PACKAGE}.IGlobal')
    finally:
        for cached in [name for name in sys.modules if name.startswith(_PACKAGE)]:
            sys.modules.pop(cached, None)


@pytest.fixture(autouse=True)
def no_install(monkeypatch):
    """``beginGlobal`` declares its requirements to ``depends``: the engine already has httpx."""
    depends = types.ModuleType('depends')
    depends.depends = lambda requirements: None
    monkeypatch.setitem(sys.modules, 'depends', depends)


def _iglobal(node, monkeypatch, credential=None):
    """An IGlobal of the node; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal()
    # A plain namespace, not a Mock: the base reads the node identity off glb for config.node
    iglobal.glb = types.SimpleNamespace(logicalType='search_exa', connConfig={})
    monkeypatch.setattr(node.IGlobal, 'IEndpoint', types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={})))
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(node.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    return iglobal


def _started(node, proxy, monkeypatch):
    """An IGlobal past ``beginGlobal``, on a connection whose proxy URL is the stand-in's."""
    iglobal = _iglobal(node, monkeypatch, egress_credential(proxy.url(_BASE)))
    iglobal.beginGlobal()
    return iglobal


def _search(iglobal, text='rocket engines'):
    """One search through the backend, with the node's default search knobs."""
    question = Question()
    question.addQuestion(text)
    settings = types.SimpleNamespace(type='auto', numResults=5, includeHighlights=True, highlightChars=600)
    return iglobal.search.chat(question, settings)


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_exa_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'exa'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('search_exa')
    assert schema is not None, 'search_exa is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'REAL-exa-key'})


def test_a_pipe_saved_with_a_key_converts_with_one_warning():
    stored = {'type': 'neural', 'numResults': 3, 'apikey': '${ROCKETRIDE_EXA_APIKEY}'}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': 'search_exa', 'name': 'E', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'type': 'neural', 'numResults': 3}
    assert [w['message'] for w in result.warnings] == [
        'removed apikey, which search_exa no longer takes; the rest of its config is kept as written'
    ]


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_search_goes_to_the_connections_url_with_the_label_and_no_key(node, monkeypatch):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _started(node, proxy, monkeypatch)
        answer = _search(iglobal)

    assert json.loads(answer.getText()) == _REPLY
    (request,) = proxy.requests
    headers = request['headers']
    assert request['path'] == f'{_BASE}/search'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # No key of the node's in any slot: the proxy writes the connection's into x-api-key
    assert not {'authorization', 'x-api-key', 'api-key'} & set(headers)
    assert headers['content-type'] == 'application/json'
    assert request['body'] == {
        'query': 'rocket engines',
        'type': 'auto',
        'numResults': 5,
        'contents': {'highlights': {'maxCharacters': 600}},
    }


def test_each_request_is_sent_with_the_nodes_own_30_second_timeout(node, monkeypatch):
    """The request carries the node's 30 s, as it did before the proxy, not the client's default."""
    sent = []
    with StandInProxy(_REPLY) as proxy:
        iglobal = _started(node, proxy, monkeypatch)
        iglobal.search._client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        _search(iglobal)

    assert sent == [{'connect': 30, 'read': 30, 'write': 30, 'pool': 30}]


# =============================================================================
# The result URLs: each host resolved and checked before a result leaves the node
# =============================================================================

#: Each result host's address, as the stubbed resolver answers.
_ADDRESSES = {'public.example': '93.184.216.34', 'internal.example': '10.0.0.5', 'loopback.example': '127.0.0.1'}


def _resolver(monkeypatch, answer):
    """Stand ``socket.getaddrinfo`` in for the engine's resolver; ``answer(host)`` returns an address or raises."""
    # R427: the node reads no environment variable, so the test runner's RR_MOCK no longer skips the check
    monkeypatch.setenv('RR_MOCK', 'nodes/test/mocks')
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        # The client's own connection to the stand-in proxy resolves as always
        if host == '127.0.0.1':
            return real(host, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (answer(host), 0))]

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)


def test_results_come_back_through_the_client_with_unsafe_urls_dropped(node, monkeypatch):
    _resolver(monkeypatch, _ADDRESSES.__getitem__)
    reply = {
        'results': [
            {'title': 'kept', 'url': 'https://public.example/a', 'image': 'http://internal.example/i.png'},
            {'title': 'dropped', 'url': 'http://loopback.example/x'},
            {'title': 'kept too', 'url': 'https://public.example/b', 'favicon': 'ftp://public.example/f.ico'},
        ]
    }
    with StandInProxy(reply) as proxy:
        answer = _search(_started(node, proxy, monkeypatch))

    # A private primary URL drops its result; a private or non-http image or favicon drops only that field
    assert json.loads(answer.getText()) == {
        'results': [
            {'title': 'kept', 'url': 'https://public.example/a'},
            {'title': 'kept too', 'url': 'https://public.example/b'},
        ]
    }


def test_a_host_that_does_not_resolve_drops_its_result(node, monkeypatch):
    def answer(host):
        if host == 'gone.example':
            raise socket.gaierror(socket.EAI_NONAME, 'no such host')
        return _ADDRESSES[host]

    _resolver(monkeypatch, answer)
    reply = {'results': [{'url': 'https://gone.example/a'}, {'url': 'https://public.example/b'}]}
    with StandInProxy(reply) as proxy:
        answer_ = _search(_started(node, proxy, monkeypatch))

    assert json.loads(answer_.getText()) == {'results': [{'url': 'https://public.example/b'}]}


@pytest.mark.parametrize('errno', ['EAI_AGAIN', 'EAI_FAIL'])
def test_an_unavailable_resolver_fails_the_search_instead_of_dropping_results(node, monkeypatch, errno):
    def answer(host):
        raise socket.gaierror(getattr(socket, errno), 'resolver unavailable')

    _resolver(monkeypatch, answer)
    with StandInProxy({'results': [{'url': 'https://public.example/a'}]}) as proxy:
        iglobal = _started(node, proxy, monkeypatch)
        with pytest.raises(RuntimeError, match="the engine's DNS resolver is unavailable") as raised:
            _search(iglobal)

    exa_search = importlib.import_module(f'{_PACKAGE}.exa_search')
    assert isinstance(raised.value, exa_search.ResolverUnavailableError)


# =============================================================================
# Failures: every status but a 2xx, and each transport error, by kind
# =============================================================================


def _on_upstream(node, monkeypatch, reply):
    """A started IGlobal whose client answers every request with ``reply`` (a response) or raises it."""
    credential = egress_credential(f'http://127.0.0.1:7480{_BASE}')
    iglobal = _iglobal(node, monkeypatch, credential)
    iglobal.beginGlobal()

    def upstream(request):
        if isinstance(reply, Exception):
            raise reply
        return reply

    iglobal.search._client.close()
    iglobal.search._client = http_client(credential, transport=httpx.MockTransport(upstream))
    return iglobal


@pytest.mark.parametrize(
    ('reply', 'kind', 'message'),
    [
        (httpx.Response(401, json={'error': 'bad key'}), PermissionError, 'Exa authentication failed: bad key'),
        (httpx.Response(429, json={'message': 'slow down'}), RuntimeError, 'Exa rate limit exceeded: slow down'),
        (httpx.Response(503, text='unavailable'), RuntimeError, r'Exa request failed \(503\): unavailable'),
        (
            httpx.Response(302, headers={'location': 'https://elsewhere.example/'}, json={'results': []}),
            RuntimeError,
            r'Exa request failed \(302\)',
        ),
        (httpx.ReadTimeout('timed out'), TimeoutError, 'Exa request timed out'),
        (httpx.ConnectError('refused'), ConnectionError, 'Unable to connect to Exa'),
        (httpx.RemoteProtocolError('server disconnected'), ConnectionError, 'Unable to connect to Exa'),
        # R344 L2: the proxy's own refusal in its words (its 401 is never Exa's verdict on the key)
        (
            httpx.Response(
                403,
                headers={'x-rr-proxy': 'refused'},
                json={'error': 'request_not_allowed', 'message': 'The exa credential does not allow this request'},
            ),
            RuntimeError,
            r'^Exa request refused by the egress proxy: The exa credential does not allow this request$',
        ),
        (
            httpx.Response(401, headers={'x-rr-proxy': 'refused'}, json={'error': 'unknown_engine', 'message': 'no'}),
            RuntimeError,
            r'^Exa request refused by the egress proxy: no$',
        ),
    ],
    ids=['401', '429', '503', '302', 'timeout', 'connect', 'dropped', 'proxy-403', 'proxy-401'],
)
def test_each_failure_raises_its_own_kind(node, monkeypatch, reply, kind, message):
    iglobal = _on_upstream(node, monkeypatch, reply)
    with pytest.raises(kind, match=message):
        _search(iglobal)
    iglobal.endGlobal()


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.search is None


def test_ending_the_control_closes_its_client(node, monkeypatch):
    with StandInProxy(_REPLY) as proxy:
        iglobal = _started(node, proxy, monkeypatch)
        client = iglobal.search._client
        iglobal.endGlobal()

    assert client.is_closed and iglobal.search is None
