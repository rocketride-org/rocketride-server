# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Landing.ai Parse and Extract reach ADE with the key of their connection, fetched when the pipeline starts.

Both services declare the one ``landing_ai`` credential and hold no key and no
region: the connection holds both. Each node's ``IGlobal.beginGlobal`` fetches
``self.server.credentials('landing_ai')`` once and builds one httpx client,
and each call builds ``LandingAIADE(apikey=<the connection's key>,
environment=None, base_url=<ADE's API base in the connection's region>,
v2_base_url=<the same>, timeout=<the SDK's eight minutes>,
max_retries=2, http_client=<that client>)``, so the SDK reads nothing from the
engine's environment.

Each test that builds the client runs twice: over a stand-in SDK, and over the
installed landingai-ade 1.18.1 (skipped where the engine has none, failed
where it has another version). The stand-in has 1.18.1's signatures
(``LandingAIADE.__init__``'s keywords, ``parse(*, document, model, ...)``,
``extract(*, schema, markdown, strict, ...)``) and sends each call as the SDK does (_client.py ``parse`` and
``extract``): a multipart POST to ``/v1/ade/parse`` or ``/v1/ade/extract``
under its ``base_url``, on its ``http_client``, with ``Authorization: Bearer
<apikey>`` and its timeout on the request; a 401 or 403 raised as the SDK's
status errors. Both run against a stand-in upstream on a local port, with the
same checks of what reached it (the production region's API base is pointed at it).
"""

from __future__ import annotations

import base64
import importlib
import json
import sys
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List

import httpx
import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'landing_ai'

#: The path of the stand-in's API base.
_BASE = '/landing_ai'
#: The key of the node's Landing.ai connection.
_KEY = 'landing-ai-test-key'

#: The SDK's own timeout (landingai_ade/_constants.py DEFAULT_TIMEOUT), as each request carries it.
_EIGHT_MINUTES = {'connect': 5.0, 'read': 480, 'write': 480, 'pool': 480}

_SCHEMA = {'type': 'object', 'properties': {'summary': {'type': 'string'}}}
_SCHEMA_FILE = 'data:application/json;base64,' + base64.b64encode(json.dumps(_SCHEMA).encode()).decode('ascii')

_NOT_GIVEN = object()

#: What the stand-in answers a parse with: the document's Markdown, a text chunk and a table chunk.
_PARSED = {
    'markdown': '# Report\n\nRevenue grew.\n\n| a | b |',
    'chunks': [
        {'id': 'c1', 'type': 'text', 'markdown': 'Revenue grew.', 'grounding': {'page': 0}},
        {'id': 'c2', 'type': 'table', 'markdown': '| a | b |', 'grounding': {'page': 0}},
    ],
    'metadata': {'credit_usage': 1, 'duration_ms': 5, 'filename': 'report.pdf', 'job_id': 'j1', 'failed_pages': []},
    'splits': [],
}

#: What the stand-in answers an extraction with.
_EXTRACTED = {
    'extraction': {'summary': 'Revenue grew.'},
    'extraction_metadata': {},
    'metadata': {'credit_usage': 1, 'duration_ms': 5, 'filename': 'markdown', 'job_id': 'j2'},
}


# =============================================================================
# The stand-in SDK
# =============================================================================


class _APIError(Exception):
    pass


class _APIStatusError(_APIError):
    def __init__(self, message, *, response, body=None):
        super().__init__(message)
        self.response, self.status_code, self.body = response, response.status_code, body


class _APIConnectionError(_APIError):
    pass


class _APITimeoutError(_APIConnectionError):
    pass


class _AuthenticationError(_APIStatusError):
    pass


class _PermissionDeniedError(_APIStatusError):
    pass


class _Response(SimpleNamespace):
    """An SDK response model: the JSON's fields as attributes."""


def _model(value: Any) -> Any:
    """A JSON value as attributes, as the SDK's models read; ``extraction`` stays the JSON it is."""
    if isinstance(value, dict):
        return _Response(**{key: item if key == 'extraction' else _model(item) for key, item in value.items()})
    if isinstance(value, list):
        return [_model(item) for item in value]
    return value


class _LandingAIADE:
    """Stands in for landingai-ade 1.18.1's ``LandingAIADE``: its constructor's keywords and the node's two calls."""

    def __init__(
        self,
        *,
        apikey=None,
        environment=_NOT_GIVEN,
        base_url=_NOT_GIVEN,
        v2_base_url=_NOT_GIVEN,
        timeout=_NOT_GIVEN,
        max_retries=2,
        default_headers=None,
        default_query=None,
        http_client=None,
        _strict_response_validation=False,
    ):
        self._key, self._base, self._timeout, self._http = apikey, str(base_url).rstrip('/'), timeout, http_client

    def _send(self, path: str, data: Dict[str, str], files: Dict[str, Any]) -> Any:
        """One multipart request as the SDK sends it: its client, its base URL, its key's header, its timeout."""
        headers = {'Authorization': f'Bearer {self._key}'}
        response = self._http.post(
            f'{self._base}{path}', headers=headers, data=data, files=files, timeout=self._timeout
        )
        # As the SDK raises them (_base_client.py:517): the answer's parsed JSON kept as the error's body
        try:
            body = response.json() if response.status_code >= 400 else None
        except ValueError:
            body = None
        if response.status_code == 401:
            raise _AuthenticationError('Error code: 401', response=response, body=body)
        if response.status_code == 403:
            raise _PermissionDeniedError('Error code: 403', response=response, body=body)
        if response.status_code >= 400:
            raise _APIStatusError(f'Error code: {response.status_code}', response=response, body=body)
        return _model(response.json())

    def parse(
        self,
        *,
        custom_prompts=_NOT_GIVEN,
        document=_NOT_GIVEN,
        document_url=_NOT_GIVEN,
        model=_NOT_GIVEN,
        password=_NOT_GIVEN,
        split=_NOT_GIVEN,
        save_to=None,
        extra_headers=None,
        extra_query=None,
        extra_body=None,
        timeout=_NOT_GIVEN,
    ):
        return self._send('/v1/ade/parse', {'model': model}, {'document': document})

    def extract(
        self,
        *,
        schema,
        markdown=_NOT_GIVEN,
        markdown_url=_NOT_GIVEN,
        model=_NOT_GIVEN,
        strict=_NOT_GIVEN,
        save_to=None,
        extra_headers=None,
        extra_query=None,
        extra_body=None,
        timeout=_NOT_GIVEN,
    ):
        # The SDK sends a str as a file part of its UTF-8 bytes, and a bool as "true" / "false" (_files.py, _qs.py)
        data = {'schema': schema, 'strict': 'true' if strict else 'false'}
        return self._send('/v1/ade/extract', data, {'markdown': markdown.encode('utf-8')})


def _stand_in_sdk() -> ModuleType:
    """A ``landingai_ade`` module: the stand-in client and 1.18.1's error classes, by their names."""
    sdk = ModuleType('landingai_ade')
    sdk.LandingAIADE = _LandingAIADE
    sdk.APIStatusError = _APIStatusError
    sdk.APIConnectionError = _APIConnectionError
    sdk.APITimeoutError = _APITimeoutError
    sdk.AuthenticationError = _AuthenticationError
    sdk.PermissionDeniedError = _PermissionDeniedError
    return sdk


# =============================================================================
# The stand-in upstream (Landing.ai)
# =============================================================================


class _Upstream:
    """A local HTTP server standing in for Landing.ai: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        # Answers in place of Landing.ai's, by the path's last segment: (status, headers, JSON body)
        self.answers: Dict[str, Any] = {}

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                upstream.requests.append(
                    {
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'raw': raw,
                    }
                )
                status, extra = 200, {}
                reply = _PARSED if self.path.endswith('/parse') else _EXTRACTED
                answer = upstream.answers.get(self.path.rsplit('/', 1)[-1])
                if answer is not None:
                    status, extra, reply = answer
                data = json.dumps(reply).encode()
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def _parts(request: Dict[str, Any]) -> Dict[str, Any]:
    """A multipart request's parts by name: ``(filename, bytes)`` for each."""
    content_type = request['headers']['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + request['raw'])
    return {
        part.get_param('name', header='content-disposition'): (part.get_filename(), part.get_payload(decode=True))
        for part in message.get_payload()
    }


def _direct(request: Dict[str, Any], path: str) -> None:
    """One request reached the connection's region with the connection's key."""
    assert request['path'] == f'{_BASE}{path}'
    assert request['headers']['authorization'] == f'Bearer {_KEY}'


# =============================================================================
# The nodes, over either SDK
# =============================================================================


def _installed_sdk(request, monkeypatch, name: str, version: str) -> ModuleType:
    """
    The installed SDK ``name`` at ``version``; skips the test without it, fails it on another version.

    The engine installs a node's SDK only when the node runs, so an engine
    without it skips, as every node's SDK test does. One of another version
    fails: the node is verified against ``version`` alone, and its
    requirements.txt pins that one.

    The SDK's modules are imported afresh and dropped again when the test ends,
    so no other test sees them (the project mock of this SDK among them).
    """
    for key in [key for key in sys.modules if key == name or key.startswith(f'{name}.')]:
        monkeypatch.delitem(sys.modules, key)

    def _drop() -> None:
        for key in [key for key in sys.modules if key == name or key.startswith(f'{name}.')]:
            sys.modules.pop(key, None)

    request.addfinalizer(_drop)
    try:
        sdk = importlib.import_module(name)
    except ImportError:
        pytest.skip(f'{name} {version} is not installed in this engine')
    if getattr(sdk, '__version__', None) != version:
        found = getattr(sdk, '__version__', None)
        pytest.fail(f'{name} {found} is installed in this engine; the node is verified against {version}')
    return sdk


@pytest.fixture(params=['stand-in', 'landingai-ade-1.18.1'])
def nodes(request, monkeypatch):
    """
    Both nodes' IGlobals over the stand-in SDK, then over the installed landingai-ade 1.18.1; ``depends`` a no-op.

    Either SDK's ``LandingAIADE`` is wrapped to record the arguments of each client the nodes build.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    depends.load_depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    if request.param == 'stand-in':
        sdk = _stand_in_sdk()
    else:
        sdk = _installed_sdk(request, monkeypatch, 'landingai_ade', '1.18.1')
    built: List[Dict[str, Any]] = []
    keys = ('apikey', 'environment', 'base_url', 'v2_base_url', 'timeout', 'max_retries', 'http_client')

    class _Recording(sdk.LandingAIADE):
        def __init__(self, **kwargs: Any) -> None:
            built.append({key: kwargs.get(key, _NOT_GIVEN) for key in keys})
            super().__init__(**kwargs)

    monkeypatch.setattr(sdk, 'LandingAIADE', _Recording)
    monkeypatch.setitem(sys.modules, 'landingai_ade', sdk)
    return SimpleNamespace(
        Parse=importlib.import_module('nodes.landing_ai.parse.IGlobal').IGlobal,
        Extract=importlib.import_module('nodes.landing_ai.extract.IGlobal').IGlobal,
        built=built,
    )


def _iglobal(cls, monkeypatch, logical_type: str, stored=None, fields=None):
    """A control's IGlobal; ``self.server`` serves it a Landing.ai connection with ``fields`` (none: no connection)."""
    iglobal = cls()
    iglobal._config_restricted = control_config(logical_type, stored)
    iglobal.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    iglobal.stand_in = StandInServer({} if fields is None else {'landing_ai': fields})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(cls, 'server', iglobal.stand_in)
    return iglobal


def _started(cls, monkeypatch, logical_type: str, upstream: _Upstream, stored=None):
    """An IGlobal past ``beginGlobal`` on a production connection whose region is the stand-in, recording timeouts."""
    base = importlib.import_module('nodes.landing_ai.landing_ai_base')
    monkeypatch.setitem(base.REGIONS, 'production', upstream.url(_BASE))
    iglobal = _iglobal(cls, monkeypatch, logical_type, stored, {'apikey': _KEY, 'region': 'production'})
    iglobal.beginGlobal()
    iglobal.timeouts = []
    iglobal._http_client.event_hooks['request'].append(
        lambda request: iglobal.timeouts.append(request.extensions['timeout'])
    )
    return iglobal


def _parser(nodes, monkeypatch, upstream):
    return _started(nodes.Parse, monkeypatch, 'landing_ai_parse', upstream)


def _extractor(nodes, monkeypatch, upstream):
    return _started(nodes.Extract, monkeypatch, 'landing_ai_extract', upstream, {'schema_file': _SCHEMA_FILE})


# =============================================================================
# The declaration
# =============================================================================


@pytest.mark.parametrize('services', ['services.parse.json', 'services.extract.json'])
def test_each_service_declares_the_landing_ai_credential_and_no_key_or_region(services):
    service = _parse_service_json(str(NODE / services))

    form = ['landing_ai.apikey', 'landing_ai.region']
    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'landing_ai',
        'properties': form,
    }
    # The node's config holds no key and no region: both are the connection's form fields, the key a secret
    assert not set(form) & set(json.dumps(service['properties']).split('"'))
    assert service['propertyDefinitions']['landing_ai.apikey']['secret'] is True
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert 'api_key' not in declared and '"env"' not in declared
    # A pipe written with a key or a region converts: both are dropped, never refused
    assert {'api_key', 'region'} <= set(service['legacy']['dropped'])
    assert 'refuse' not in service['legacy']
    # Two notices, by key: the key's loss, naming no value ("secret", which an old profile's pipe needs too), and
    # the region a pipe stored, named so a connection of that region is chosen
    warns = {warn['key']: warn for warn in service['legacy']['warn']}
    assert set(warns) == {'api_key', 'region'}
    assert warns['api_key'].get('secret') is True and '{value}' not in warns['api_key']['message']
    assert 'choose a Landing.ai connection of the {value} region' in warns['region']['message']
    assert 'secret' not in warns['region']


@pytest.mark.parametrize(
    ('logical_type', 'stored'), [('landing_ai_parse', {}), ('landing_ai_extract', {'schema_file': _SCHEMA_FILE})]
)
@pytest.mark.parametrize('key', ['api_key', 'region'])
def test_the_config_holds_no_key_and_no_region(logical_type, stored, key):
    schema = rocketlib.getServiceSchema(logical_type)
    assert schema is not None, f'{logical_type} is not registered with the engine'
    # The rest of the config resolves: only the key the node lost is refused
    resolveConfig(schema, dict(stored))
    with pytest.raises(ConfigError, match=key):
        resolveConfig(schema, {**stored, key: 'REAL-landing-ai-value'})


def test_the_sdk_is_pinned_to_the_verified_version():
    assert (NODE / 'requirements.txt').read_text(encoding='utf-8').split() == ['landingai-ade==1.18.1']


# =============================================================================
# Parse and extract, on a stand-in Landing.ai
# =============================================================================


def test_each_call_builds_its_client_from_the_connection_reading_nothing_from_the_environment(nodes, monkeypatch):
    with _Upstream() as upstream:
        parse = _parser(nodes, monkeypatch, upstream)
        extract = _extractor(nodes, monkeypatch, upstream)
        parse._parser.parse(b'%PDF-1.7 a', 'dpt-2-latest', 'a.pdf')
        parse._parser.parse(b'%PDF-1.7 b', 'dpt-2-latest', 'b.pdf')
        extract._extractor.extract('# a', False)

    assert parse.stand_in.fetches == extract.stand_in.fetches == [('landing_ai', ())], 'one fetch, in beginGlobal'
    # A client per call, each on its control's one httpx client; every
    # argument the SDK would read from the environment is given (environment=None skips
    # LANDINGAI_ADE_ENVIRONMENT; the two base URLs beat LANDINGAI_ADE_BASE_URL and _V2_BASE_URL)
    expected = {
        'apikey': _KEY,
        'environment': None,
        'base_url': upstream.url(_BASE),
        'v2_base_url': upstream.url(_BASE),
        'timeout': httpx.Timeout(timeout=480, connect=5.0),
        'max_retries': 2,
    }
    first, second, third = nodes.built
    assert first == second == {**expected, 'http_client': parse._http_client}
    assert third == {**expected, 'http_client': extract._http_client}


def test_a_parse_reaches_the_connections_region_with_its_key(nodes, monkeypatch):
    document = b'%PDF-1.7 ' + b'x' * 300_000
    with _Upstream() as upstream:
        iglobal = _parser(nodes, monkeypatch, upstream)
        text, tables = iglobal._parser.parse(document, 'dpt-2-latest', 'report.pdf')

    assert text == _PARSED['markdown'] and tables == ['| a | b |']
    (request,) = upstream.requests
    _direct(request, '/v1/ade/parse')

    # The document went up whole, as a multipart file part named as the node named it, with the call's model
    parts = _parts(request)
    assert parts['document'] == ('report.pdf', document)
    assert parts['model'] == (None, b'dpt-2-latest')
    # The request carries the SDK's eight minutes (five seconds to connect), not httpx's 5 s default
    assert iglobal.timeouts == [_EIGHT_MINUTES]


def test_an_extraction_reaches_the_connections_region_with_its_key(nodes, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _extractor(nodes, monkeypatch, upstream)
        extraction = iglobal._extractor.extract('# Report\n\nRevenue grew.', True)

    assert extraction == {'summary': 'Revenue grew.'}
    (request,) = upstream.requests
    _direct(request, '/v1/ade/extract')

    # The Markdown as a file part, the schema as a JSON string, and the call's strict
    parts = _parts(request)
    assert parts['markdown'][1] == b'# Report\n\nRevenue grew.'
    assert json.loads(parts['schema'][1]) == _SCHEMA
    assert parts['strict'] == (None, b'true')
    assert iglobal.timeouts == [_EIGHT_MINUTES]


# =============================================================================
# A failed call names why, and where to fix it
# =============================================================================


@pytest.mark.parametrize(
    ('status', 'said'),
    [
        # A 401's words are never shown
        (401, ''),
        # A 403 says why (a plan, a feature, a region), so its words are shown, sanitized
        (403, ' (Invalid API key)'),
    ],
)
def test_a_key_landing_ai_refuses_names_the_connection(nodes, monkeypatch, status, said):
    with _Upstream() as upstream:
        upstream.answers['parse'] = (status, {}, {'detail': 'Invalid API key'})
        iglobal = _parser(nodes, monkeypatch, upstream)
        with pytest.raises(ValueError) as failed:
            iglobal._parser.parse(b'%PDF-1.7 a', 'dpt-2-latest', 'a.pdf')

    assert str(failed.value) == (
        'Landing.ai Parse: Landing.ai refused the key: check the connection chosen for this node in Agent Connections'
        + said
    )


# =============================================================================
# The control's life
# =============================================================================


@pytest.mark.parametrize(
    ('which', 'logical_type', 'stored', 'built'),
    [
        ('Parse', 'landing_ai_parse', None, '_parser'),
        ('Extract', 'landing_ai_extract', {'schema_file': _SCHEMA_FILE}, '_extractor'),
    ],
)
def test_a_refused_fetch_fails_the_start(nodes, monkeypatch, which, logical_type, stored, built):
    iglobal = _iglobal(getattr(nodes, which), monkeypatch, logical_type, stored, {'apikey': _KEY})
    iglobal.stand_in.refuse('landing_ai', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert getattr(iglobal, built) is None and iglobal._http_client is None


@pytest.mark.parametrize(
    ('region', 'base_url'), [('', 'https://api.va.landing.ai'), ('eu', 'https://api.va.eu-west-1.landing.ai')]
)
def test_the_connections_region_picks_ades_api_base(nodes, monkeypatch, region, base_url):
    iglobal = _iglobal(nodes.Parse, monkeypatch, 'landing_ai_parse', None, {'apikey': _KEY, 'region': region})
    iglobal.beginGlobal()
    assert iglobal._parser._base_url == base_url
    iglobal.endGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    for source in NODE.rglob('*.py'):
        assert 'ai.egress' not in source.read_text(encoding='utf-8'), source.name


def test_ending_either_control_closes_the_client_its_calls_sent_through(nodes, monkeypatch):
    with _Upstream() as upstream:
        parse = _parser(nodes, monkeypatch, upstream)
        extract = _extractor(nodes, monkeypatch, upstream)
        clients = parse._http_client, extract._http_client
        parse.endGlobal()
        extract.endGlobal()

    assert all(client.is_closed for client in clients)
    assert parse._parser is None and extract._extractor is None
    assert parse._http_client is None and extract._http_client is None
