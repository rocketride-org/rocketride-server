# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
aparavi_aql in both of its modes: on its own fields, as always, and on an Aparavi connection.

A node with a URL runs on its own fields exactly as before the connection
existed: it asks for no connection, and Aparavi receives the request it always
did (the URL's query path, the user and password as HTTP Basic, the same body
and the same error text). A node with neither a URL nor a password holds no key:
its service's ``aparavi`` credential applies (``when`` url and password are
empty), and its client is built on the egress session
(``ai.egress.sdk.sdk_requests_session``) at the connection's URL. Against a
stand-in (a local HTTP server that answers as Aparavi does and records each
request, standing in for the proxy in connection mode): an AQL query goes to
the proxy with no Authorization of its own, carrying the connection's label
and the engine's token, and comes back as before; a validation goes there too;
a refusal by the proxy is named in its own words and never retried, while
Aparavi's own errors are retried as before; a redirect off the proxy is never
followed. The ``aparavi`` type is the engine's own answer, read from this
tree's ``services.credentials.json``: every call the node makes is one its rules
let through, and the calls it never makes are refused.
"""

import base64
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit

import pytest
from rocketlib import IJson, NoConnectionError, getCredentialTypes

from ai.egress.client import REFUSAL_REASON_HEADER, REFUSED_HEADER, EgressRequestsAuth
from ai.egress.credential_types import CredentialTypes
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.egress.rules import query_pairs

from nodes.aparavi_aql.IGlobal import IGlobal
from nodes.aparavi_aql.IInstance import IInstance

from .._egress import ENGINE_TOKEN, LABEL, egress_credential

#: The repository root (this file is nodes/test/aparavi_aql/).
REPO = Path(__file__).resolve().parents[3]

#: The prefix the proxy serves the aparavi type under; the rest of a path is what goes upstream.
PREFIX = '/h/aparavi'

#: The AQL query endpoint, as the node's client sends to it.
QUERY_PATH = '/server/api/v3/database/query'

#: The proxy's refusal sentence, as http_relay.refusal writes it.
REFUSAL = 'the aparavi connection does not allow this request'

#: The AQL the stand-in LLM writes.
AQL = "SELECT name, modifyTime FROM STORE WHERE extension = 'pdf' LIMIT 250"

#: The node's own fields in its own-fields mode.
USER = 'ada'
PASSWORD = 'open sesame'

#: The rows as the node returns them: the millisecond timestamp normalized to seconds.
ROWS = [{'name': 'a.pdf', 'modifyTime': 1_700_000_000.0}]

#: The proxy-related variables a client that trusts its environment would read.
_PROXY_VARIABLES = ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy')


# =============================================================================
# The stand-in
# =============================================================================


class _StandIn:
    """
    A local HTTP server standing in for Aparavi (own-fields mode) or for the proxy and Aparavi behind it.

    It answers a query run (POST) with one row whose ``modifyTime`` is in
    milliseconds, and a validation (GET) with ``valid: true``. ``refused``
    answers every request with the proxy's refusal (its code ``code``),
    ``status`` with that HTTP status from Aparavi, and ``redirect`` with a
    302 elsewhere. ``requests`` lists ``{method, path, query, headers, body}``,
    the path as it would go upstream (a ``/h/aparavi`` prefix taken off).
    """

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.refused = False
        self.code = 'request_not_allowed'
        self.status: Optional[int] = None
        self.redirect: Optional[str] = None
        self._httpd = None

    def __enter__(self) -> '_StandIn':
        standin = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _serve(self, method: str) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                parts = urlsplit(self.path)
                path = parts.path[len(PREFIX) :] if parts.path.startswith(PREFIX) else parts.path
                standin.requests.append(
                    {
                        'method': method,
                        'path': path,
                        'query': parts.query,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                extra: Dict[str, str] = {}
                if standin.redirect is not None:
                    status, answer, extra = 302, {}, {'location': standin.redirect}
                elif standin.refused:
                    status, answer = 403, {'error': standin.code, 'message': REFUSAL}
                    extra = {REFUSED_HEADER: 'refused', REFUSAL_REASON_HEADER: f'{standin.code}: {REFUSAL}'}
                elif standin.status is not None:
                    status, answer = standin.status, {'status': 'ERROR', 'message': 'boom'}
                elif method == 'POST':
                    status = 200
                    answer = {
                        'status': 'OK',
                        'data': {
                            'objects': [{'name': 'a.pdf', 'modifyTime': 1_700_000_000_000}],
                            'objectCount': 1,
                            'columns': ['name', 'modifyTime'],
                        },
                    }
                else:
                    status, answer = 200, {'status': 'OK', 'data': {'valid': True}}
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._serve('GET')

            def do_POST(self) -> None:
                self._serve('POST')

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    @property
    def origin(self) -> str:
        """The stand-in's own address: the Aparavi server's URL in own-fields mode."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}'

    @property
    def url(self) -> str:
        """The proxy's URL for the connection, as ``self.server.credential().url`` gives it."""
        return f'{self.origin}{PREFIX}'


@pytest.fixture
def aparavi(monkeypatch):
    """A stand-in reached directly, as the own-fields mode reaches its server (no proxy from the environment)."""
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('NO_PROXY', '127.0.0.1,localhost')
    with _StandIn() as server:
        yield server


@pytest.fixture
def standin(monkeypatch):
    """A stand-in for the proxy, with an environment that would send a client trusting it elsewhere."""
    # A proxy that does not answer: a client that followed it would never reach the stand-in
    for name in _PROXY_VARIABLES:
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    for name in ('NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)
    with _StandIn() as server:
        yield server


# =============================================================================
# The node
# =============================================================================


class _Config(dict):
    """The resolved config as the node reads it: by attribute and by ``get``."""

    def __getattr__(self, name: str) -> Any:
        return self.get(name)


class _Global(IGlobal):
    """The node's IGlobal with ``server`` and ``config`` settable: the engine's base makes them read-only properties."""

    server = None
    config = None


class _Instance(IInstance):
    """The node's IInstance with its settings and its pipe (the LLM it asks) given here."""

    settings = SimpleNamespace(db_description='')
    instance = None


def _no_connection() -> Any:
    raise AssertionError('the node asked for a connection its configuration does not use')


def _begin(config: Dict[str, Any], credential: Any = _no_connection) -> _Global:
    """The node's IGlobal begun on ``config``; ``credential`` is what ``self.server.credential`` does."""
    glb = _Global.__new__(_Global)
    glb.glb = SimpleNamespace(logicalType='aparavi_aql', connConfig=dict(config))
    glb.config = _Config(config)
    glb.server = SimpleNamespace(credential=credential)
    glb.beginGlobal()
    return glb


def _own_fields(aparavi: _StandIn) -> _Global:
    """A node on its own fields: the stand-in's URL, a user and a password."""
    return _begin({'url': aparavi.origin, 'user': USER, 'password': PASSWORD})


def _on_connection(standin: _StandIn) -> _Global:
    """A node with no URL and no password, on a connection at the stand-in."""
    return _begin({'url': '', 'user': ''}, lambda: egress_credential(standin.url))


def _instance(glb: _Global, asked: List[Any]) -> _Instance:
    """The node's IInstance on ``glb``, its LLM answering :data:`AQL` and recording each question."""

    def invoke(question: Any) -> Any:
        asked.append(question)
        return SimpleNamespace(answer=AQL)

    inst = _Instance.__new__(_Instance)
    inst.instance = SimpleNamespace(invoke=invoke)
    inst.IGlobal = glb
    return inst


def _ask(glb: _Global, asked: Optional[List[Any]] = None) -> Dict[str, Any]:
    return _instance(glb, [] if asked is None else asked).get_data({'question': 'Which PDFs are there?'})


# =============================================================================
# Own fields: the node as it always was
# =============================================================================


def test_with_a_url_the_node_asks_for_no_connection_and_aparavi_gets_what_it_always_did(aparavi):
    glb = _own_fields(aparavi)

    assert _ask(glb) == {'rows': ROWS, 'aql': AQL, 'count': 1}

    [request] = aparavi.requests
    assert (request['method'], request['path'], request['query']) == ('POST', QUERY_PATH, '')
    assert request['body'] == {'select': AQL, 'options': {'objectOffset': 0, 'objectLimit': 250}}
    basic = base64.b64encode(f'{USER}:{PASSWORD}'.encode('latin-1')).decode('ascii')
    assert request['headers']['authorization'] == f'Basic {basic}'
    # Nothing of the egress proxy's
    assert CREDENTIAL_HEADER not in request['headers'] and ENGINE_HEADER not in request['headers']
    assert glb._session is None and glb.client._session is None


def test_with_a_url_a_validation_carries_the_nodes_basic_credential(aparavi):
    assert _own_fields(aparavi).client.validate(AQL) is True

    [request] = aparavi.requests
    assert (request['method'], request['path']) == ('GET', QUERY_PATH)
    assert dict(parse_qsl(request['query'])) == {'select': AQL, 'options': '{"validate": true}'}
    assert request['headers']['authorization'].startswith('Basic ')


def test_with_a_url_an_aparavi_error_reads_and_retries_as_before(aparavi):
    aparavi.status = 500
    asked: List[Any] = []

    result = _ask(_own_fields(aparavi), asked)

    # requests' own text, as before the connection existed
    expected = f'500 Server Error: Internal Server Error for url: {aparavi.origin}{QUERY_PATH}'
    assert result == {'error': f'Aparavi API HTTP error: {expected}', 'aql': AQL, 'rows': []}
    assert len(aparavi.requests) == 3 and len(asked) == 3


def test_a_password_without_a_url_is_refused_and_asks_for_no_connection():
    with pytest.raises(ValueError) as raised:
        _begin({'url': '', 'user': USER, 'password': PASSWORD})

    assert 'a password is set but the Aparavi Server URL is empty' in str(raised.value)
    assert PASSWORD not in str(raised.value)


# =============================================================================
# On the connection: no URL and no password
# =============================================================================


def _hooked_and_keyless(request: Dict[str, Any]) -> None:
    """A request reached the proxy with its hooks and no credential of the node's own."""
    headers = request['headers']
    assert headers.get(CREDENTIAL_HEADER) == LABEL
    assert headers.get(ENGINE_HEADER) == ENGINE_TOKEN
    assert 'authorization' not in headers


def test_with_no_url_the_node_builds_on_its_connection_and_holds_no_key(standin):
    glb = _on_connection(standin)
    client = glb.client

    # No key in the node's process: none in its config, none in its client
    assert not glb.config.get('password')
    assert client._auth is None
    assert client._base == standin.url
    assert isinstance(client._session.auth, EgressRequestsAuth)
    assert client._session.trust_env is False

    glb.endGlobal()
    assert glb.client is None and glb._session is None


def test_an_aql_query_goes_to_the_proxy_with_no_authorization_and_comes_back_as_before(standin):
    asked: List[Any] = []

    result = _ask(_on_connection(standin), asked)

    assert result == {'rows': ROWS, 'aql': AQL, 'count': 1}
    assert len(asked) == 1
    [request] = standin.requests
    assert (request['method'], request['path'], request['query']) == ('POST', QUERY_PATH, '')
    assert request['body'] == {'select': AQL, 'options': {'objectOffset': 0, 'objectLimit': 250}}
    _hooked_and_keyless(request)


def test_a_validation_goes_to_the_proxy_with_its_query(standin):
    assert _on_connection(standin).client.validate(AQL) is True

    [request] = standin.requests
    assert (request['method'], request['path']) == ('GET', QUERY_PATH)
    assert dict(parse_qsl(request['query'])) == {'select': AQL, 'options': '{"validate": true}'}
    _hooked_and_keyless(request)


def test_a_proxy_refusal_is_named_in_its_words_and_not_retried(standin):
    standin.refused = True
    asked: List[Any] = []

    result = _ask(_on_connection(standin), asked)

    assert result == {'error': f'Aparavi request refused by the egress proxy: {REFUSAL}', 'aql': AQL, 'rows': []}
    assert '127.0.0.1' not in result['error']
    # One attempt: a refusal is never retried, and the LLM is asked once
    assert len(standin.requests) == 1 and len(asked) == 1


def test_a_refused_validation_is_false(standin):
    standin.refused = True

    assert _on_connection(standin).client.validate(AQL) is False


def test_an_aparavi_error_on_the_connection_is_retried_and_names_no_proxy_address(standin):
    standin.status = 500
    asked: List[Any] = []

    result = _ask(_on_connection(standin), asked)

    assert result == {'error': 'Aparavi API HTTP error: HTTP 500 Internal Server Error', 'aql': AQL, 'rows': []}
    assert len(standin.requests) == 3 and len(asked) == 3


@pytest.mark.parametrize('code', ['upstream_broken', 'upstream_slow'])
def test_a_request_aparavi_broke_off_is_a_connection_error_and_retried(standin, code):
    standin.refused, standin.code = True, code

    result = _ask(_on_connection(standin))

    assert result['error'].startswith('Aparavi API connection error: ')
    assert 'refused by the egress proxy' not in result['error']
    assert len(standin.requests) == 3


def test_a_redirect_off_the_proxy_is_not_followed(standin):
    with _StandIn() as elsewhere:
        standin.redirect = f'{elsewhere.origin}{QUERY_PATH}'

        result = _ask(_on_connection(standin))

        assert result['error'].startswith('Aparavi request not sent: it was redirected away from the egress proxy')
        assert '127.0.0.1' not in result['error']
        assert len(standin.requests) == 1
        assert elsewhere.requests == []


def test_no_url_and_no_connection_names_both_remedies():
    """A URL reference whose variable is empty: the server counted it set and gave no connection."""

    def refused():
        raise NoConnectionError('this node has no connection: its service declares none')

    with pytest.raises(NoConnectionError) as raised:
        _begin({'url': '', 'user': ''}, refused)

    assert str(raised.value).startswith('aparavi_aql: the Aparavi Server URL is empty (or its variable is empty)')


# =============================================================================
# The service and the type
# =============================================================================


def _definition() -> Dict[str, Any]:
    """This tree's services.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_aparavi', REPO / 'scripts' / 'lint-node-code.py')
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'aparavi_aql' / 'services.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


def test_the_service_keeps_its_fields_and_adds_the_connection_when_url_and_password_are_empty():
    definition = _definition()
    fields = definition['propertyDefinitions']

    assert definition['credentials'] == {'type': 'aparavi', 'when': {'url': [None], 'password': [None]}}
    # Every field kept: the URL no longer required (empty, with no password, is the connection)
    assert definition['properties'] == ['aparavi.db_description', 'aparavi.url', 'aparavi.user', 'aparavi.password']
    assert 'required' not in fields['aparavi.url']
    assert fields['aparavi.password']['secret'] is True
    assert fields['aparavi.password']['env'] == 'ROCKETRIDE_APARAVI_PASSWORD'
    # Nothing dropped, nothing warned of
    assert definition['legacy']['dropped'] == [] and 'warn' not in definition['legacy']


def _aparavi_type():
    """The engine's aparavi type, as the proxy serves it."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'aparavi' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'aparavi': engine['aparavi']}, strict=True).get('aparavi')


def _permits(ctype, method, path, query=''):
    return ctype.rules.matcher(()).permits(method, path, lambda name: [], query_pairs(query))


def test_the_engines_aparavi_type_writes_the_user_and_password_as_basic_at_the_connections_url():
    ctype = _aparavi_type()

    assert ctype.origin_field == 'url'
    (placement,) = ctype.auth
    assert (placement.kind, placement.name, placement.basic.names) == ('header', 'authorization', ('user', 'password'))
    assert not placement.optional and not ctype.rules.scoped


#: Every call the node's client makes, as it reaches the proxy: (method, path, query).
NODE_CALLS = [
    ('POST', QUERY_PATH, ''),
    ('GET', QUERY_PATH, 'select=SELECT+name+FROM+STORE&options=%7B%22validate%22%3A+true%7D'),
]


@pytest.mark.parametrize('method, path, query', NODE_CALLS)
def test_the_type_lets_through_every_call_the_node_makes(method, path, query):
    assert _permits(_aparavi_type(), method, path, query)


@pytest.mark.parametrize(
    'method, path, query',
    [
        ('DELETE', QUERY_PATH, ''),
        ('PUT', QUERY_PATH, ''),
        ('POST', QUERY_PATH + '/x', ''),
        ('GET', '/server/api/v3/users', ''),
        ('POST', '/api/v3/database/query', ''),
        ('GET', QUERY_PATH, 'select=x&format=csv'),
    ],
)
def test_the_type_refuses_the_calls_the_node_never_makes(method, path, query):
    assert not _permits(_aparavi_type(), method, path, query)
