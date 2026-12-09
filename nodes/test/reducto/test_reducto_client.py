# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Reducto node reaches Reducto with the key of its connection, fetched when the pipeline starts.

The node's service declares a ``reducto`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` fetches ``self.server.credentials('reducto')``
once and builds one httpx client, and each parse builds ``Reducto(api_key=<the
connection's key>, base_url=<its custom endpoint, or Reducto's public API>,
timeout=<the SDK's one hour>, http_client=<that client>)``.

Each test that builds the client runs twice: over a stand-in SDK, and over the
installed reductoai 0.27.0 (skipped where the engine has none). The stand-in
has 0.27.0's signatures (``Reducto.__init__``'s keywords, ``upload(*,
extension, file, ...)``, ``parse.run(*, input, enhance, ...)``) and sends each
call as the SDK does: on its ``http_client``, under its ``base_url``, with
``Authorization: Bearer <api_key>`` and its own timeout on the request
(reducto/_base_client.py ``_build_request``). Both run against a stand-in
upstream on a local port, with the same checks of what reached it.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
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

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'reducto'

#: The path of the connection's custom endpoint on the stand-in.
_BASE = '/reducto'
#: The key of the node's Reducto connection.
_KEY = 'reducto-test-key'

_NOT_GIVEN = object()

#: What the stand-in answers a parse with: one chunk, a title, a paragraph and a table.
_PARSED = {
    'response_type': 'parse',
    'result': {
        'type': 'full',
        'chunks': [
            {
                'content': '',
                'blocks': [
                    {'type': 'Title', 'content': 'Report'},
                    {'type': 'Text', 'content': 'Revenue grew.'},
                    {'type': 'Table', 'content': '| a | b |'},
                ],
            }
        ],
    },
}


def _namespace(value: Any) -> Any:
    """A JSON value as attributes, as the SDK's models read."""
    if isinstance(value, dict):
        return SimpleNamespace(**{key: _namespace(item) for key, item in value.items()})
    if isinstance(value, list):
        return [_namespace(item) for item in value]
    return value


class _Reducto:
    """Stands in for reductoai 0.27.0's ``Reducto``: its constructor's keywords and the node's two calls."""

    def __init__(
        self,
        *,
        api_key=None,
        workload_identity=None,
        environment=_NOT_GIVEN,
        base_url=_NOT_GIVEN,
        timeout=_NOT_GIVEN,
        max_retries=2,
        default_headers=None,
        default_query=None,
        http_client=None,
        _strict_response_validation=False,
    ):
        self._key, self._base, self._timeout, self._http = api_key, str(base_url).rstrip('/'), timeout, http_client
        self.parse = SimpleNamespace(run=self._run)

    def _send(self, path: str, **kwargs: Any) -> Any:
        """One request as the SDK sends it: its client, its base URL, its key's header, its timeout."""
        headers = {'Authorization': f'Bearer {self._key}'}
        response = self._http.post(f'{self._base}{path}', headers=headers, timeout=self._timeout, **kwargs)
        response.raise_for_status()
        return response.json()

    def upload(
        self,
        *,
        extension=_NOT_GIVEN,
        file=_NOT_GIVEN,
        extra_headers=None,
        extra_query=None,
        extra_body=None,
        timeout=_NOT_GIVEN,
    ):
        return _namespace(self._send('/upload', files={'file': file}))

    def _run(
        self,
        *,
        input,
        enhance=_NOT_GIVEN,
        formatting=_NOT_GIVEN,
        retrieval=_NOT_GIVEN,
        settings=_NOT_GIVEN,
        spreadsheet=_NOT_GIVEN,
        async_=_NOT_GIVEN,
        queue_priority=_NOT_GIVEN,
        extra_headers=None,
        extra_query=None,
        extra_body=None,
        timeout=_NOT_GIVEN,
    ):  # noqa: A002 (the SDK's name)
        body = {'input': input, **({} if enhance is _NOT_GIVEN else {'enhance': enhance})}
        return _namespace(self._send('/parse', json=body))


class _Upstream:
    """A local HTTP server standing in for Reducto: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        # Answers in place of Reducto's, by the path's last segment: (status, headers, JSON body)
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
                reply = {'file_id': 'reducto://f1'} if self.path.endswith('/upload') else _PARSED
                status, extra = 200, {}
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


def _installed_sdk(request, monkeypatch, name: str, version: str) -> ModuleType:
    """
    The installed SDK ``name`` at ``version``, never the node package of the same name; skips the test without it.

    The SDK's modules are imported afresh and dropped again when the test ends,
    so no other test sees them.
    """
    for key in [key for key in sys.modules if key == name or key.startswith(f'{name}.')]:
        monkeypatch.delitem(sys.modules, key)
    nodes_src = os.path.normcase(str(NODE.parent))
    monkeypatch.setattr(
        sys, 'path', [path for path in sys.path if os.path.normcase(os.path.abspath(path)) != nodes_src]
    )

    def _drop() -> None:
        for key in [key for key in sys.modules if key == name or key.startswith(f'{name}.')]:
            sys.modules.pop(key, None)

    request.addfinalizer(_drop)
    try:
        sdk = importlib.import_module(name)
    except ImportError:
        pytest.skip(f'{name} {version} is not installed in this engine')
    if getattr(sdk, '__version__', None) != version:
        pytest.skip(f'{name} {version} is not installed in this engine (found {getattr(sdk, "__version__", None)})')
    return sdk


@pytest.fixture(params=['stand-in', 'reductoai-0.27.0'])
def node(request, monkeypatch):
    """
    The node's IGlobal over the stand-in SDK, then over the installed reductoai 0.27.0; ``depends`` a no-op.

    Either SDK's ``Reducto`` is wrapped to record the arguments of each client the node builds.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    if request.param == 'stand-in':
        sdk = ModuleType('reducto')
        sdk.Reducto = _Reducto
    else:
        sdk = _installed_sdk(request, monkeypatch, 'reducto', '0.27.0')
    built: List[Dict[str, Any]] = []

    class _Recording(sdk.Reducto):
        def __init__(self, **kwargs: Any) -> None:
            built.append({key: kwargs.get(key) for key in ('api_key', 'base_url', 'timeout', 'http_client')})
            super().__init__(**kwargs)

    monkeypatch.setattr(sdk, 'Reducto', _Recording)
    monkeypatch.setitem(sys.modules, 'reducto', sdk)
    return SimpleNamespace(IGlobal=importlib.import_module('nodes.reducto.IGlobal').IGlobal, built=built)


def _iglobal(node, monkeypatch, fields=None):
    """A control's IGlobal; ``self.server`` serves it a Reducto connection with ``fields`` (none: no connection)."""
    iglobal = node.IGlobal()
    iglobal._config_restricted = control_config('reducto')
    iglobal.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    iglobal.stand_in = StandInServer({} if fields is None else {'reducto': fields})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(node.IGlobal, 'server', iglobal.stand_in)
    return iglobal


def _started(node, monkeypatch, upstream: _Upstream):
    """An IGlobal past ``beginGlobal`` on a connection whose custom endpoint is the stand-in's, recording timeouts."""
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': upstream.url(_BASE)})
    iglobal.beginGlobal()
    iglobal.timeouts = []
    iglobal._http_client.event_hooks['request'].append(
        lambda request: iglobal.timeouts.append(request.extensions['timeout'])
    )
    return iglobal


def _direct(request: Dict[str, Any], path: str) -> None:
    """One request reached the connection's custom endpoint with the connection's key."""
    assert request['path'] == f'{_BASE}{path}'
    assert request['headers']['authorization'] == f'Bearer {_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_reducto_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'reducto',
        'properties': ['reducto.apikey', 'reducto.customEndpoint', 'reducto.caCertificate'],
    }
    assert 'api_key' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # The old-format section is gone: no pipeline is converted any more
    assert 'legacy' not in service


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('reducto')
    assert schema is not None, 'reducto is not registered with the engine'
    with pytest.raises(ConfigError, match='api_key'):
        resolveConfig(schema, {'api_key': 'REAL-reducto-key'})


def test_the_sdk_is_pinned_to_the_verified_version():
    assert (NODE / 'requirements.txt').read_text(encoding='utf-8').split() == ['reductoai==0.27.0']


def test_the_validator_sends_nothing_to_reducto():
    """Save-time validation checks the option syntax only: no client, no probe, no key."""
    tree = ast.parse((NODE / 'IValidator.py').read_text(encoding='utf-8'))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert 'reducto' not in imported and 'depends' not in imported
    assert 'probe_connection' not in {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}

    check = importlib.import_module('nodes.reducto.IValidator').check_option_dicts
    with pytest.raises(ValueError, match='must be a Python dictionary'):
        check({'parse_mode': True, 'options': '[1]', 'advanced_options': '', 'experimental_options': ''})


# =============================================================================
# The parse, on a stand-in Reducto
# =============================================================================


def test_each_parse_builds_its_client_from_the_connections_key_with_the_sdks_one_hour(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        iglobal.parser.parse(b'%PDF-1.7 a', {'parse_mode': False}, 'a.pdf')
        iglobal.parser.parse(b'%PDF-1.7 b', {'parse_mode': False}, 'b.pdf')

    assert iglobal.stand_in.fetches == [('reducto', ())], 'one fetch, in beginGlobal'
    # A client per parse, every one on the control's one httpx client
    first, second = node.built
    assert (
        first
        == second
        == {
            'api_key': _KEY,
            'base_url': upstream.url(_BASE),
            'timeout': httpx.Timeout(timeout=3600, connect=5.0),
            'http_client': iglobal._http_client,
        }
    )


def test_an_upload_and_its_parse_reach_the_connections_endpoint_with_its_key(node, monkeypatch):
    document = b'%PDF-1.7 ' + b'x' * 300_000
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text, tables = iglobal.parser.parse(document, {'parse_mode': False, 'Summarize_Text': True}, 'report.pdf')

    assert text == '# Report\nRevenue grew.\n\n| a | b |' and tables == ['| a | b |']
    upload, parse = upstream.requests
    _direct(upload, '/upload')
    _direct(parse, '/parse')

    # The document went up whole, as a multipart file part named as the node named it
    content_type = upload['headers']['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + upload['raw'])
    (part,) = message.get_payload()
    assert part.get_param('name', header='content-disposition') == 'file'
    assert part.get_filename() == 'report.pdf'
    assert part.get_payload(decode=True) == document
    assert json.loads(parse['raw']) == {
        'input': 'reducto://f1',
        'enhance': {'summarize_figures': True, 'summarize_tables': False},
    }
    # Each request carries the SDK's one hour (five seconds to connect), not httpx's 5 s default
    hour = {'connect': 5.0, 'read': 3600, 'write': 3600, 'pool': 3600}
    assert iglobal.timeouts == [hour, hour]


# =============================================================================
# A failed parse fails, naming why (R344 L3: it used to come back as empty text)
# =============================================================================


def test_a_refusal_by_reducto_fails_naming_its_status(node, monkeypatch):
    with _Upstream() as upstream:
        upstream.answers['upload'] = (401, {}, {'detail': 'Invalid API key'})
        iglobal = _started(node, monkeypatch, upstream)
        with pytest.raises(RuntimeError, match=r'^Reducto could not parse a\.pdf: Reducto answered HTTP 401$'):
            iglobal.parser.parse(b'%PDF-1.7 a', {'parse_mode': False}, 'a.pdf')


def test_the_document_fails_with_the_reason_instead_of_writing_nothing(node, monkeypatch):
    # The instance's end-of-stream handler marks the object with the parse's failure
    instance_module = importlib.import_module('nodes.reducto.IInstance')
    failed, written = [], []
    with _Upstream() as upstream:
        upstream.answers['parse'] = (403, {}, {'detail': 'Forbidden'})
        iglobal = _started(node, monkeypatch, upstream)
        instance = instance_module.IInstance.__new__(instance_module.IInstance)
        instance.IGlobal = iglobal
        instance.current_object = SimpleNamespace(fileName='a.pdf', completionCode=failed.append)
        instance.instance = SimpleNamespace(
            hasListener=lambda lane: True, writeText=written.append, writeTable=written.append
        )
        monkeypatch.setattr(instance_module.IInstance, 'settings', {'parse_mode': False}, raising=False)
        instance.document_data = b'%PDF-1.7 a'
        with pytest.raises(RuntimeError):
            instance._process_document(instance.document_data)

    assert written == []


def test_the_node_ignores_reducto_base_url_and_parses_on_its_connection(node, monkeypatch):
    # The node reads its connection, never the environment: refusing a pipe while the
    # variable is set is the server's pre-launch check now (R344 L7, R427)
    monkeypatch.setenv('REDUCTO_BASE_URL', 'https://eu.platform.reducto.ai')
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        iglobal.parser.parse(b'%PDF-1.7 a', {'parse_mode': False}, 'a.pdf')

    (built,) = node.built
    assert built['base_url'] == upstream.url(_BASE)
    upload, parse = upstream.requests
    _direct(upload, '/upload')
    _direct(parse, '/parse')


# =============================================================================
# The control's life
# =============================================================================


def test_a_connection_without_a_custom_endpoint_parses_on_reductos_public_api(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY})
    iglobal.beginGlobal()
    iglobal.parser._client()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] == 'https://platform.reducto.ai'


def test_a_custom_endpoints_ca_is_trusted_beside_the_usual_roots_and_reductos_public_api_uses_none(node, monkeypatch):
    """The client trusts a custom endpoint's CA beside certifi's roots; on the public API, or with no CA, as before."""
    from .._operator_ca import common_names, no_operator_ca, private_ca

    # No operator CA, so a client with no connection CA is built with httpx's own roots, as before
    no_operator_ca(monkeypatch)
    built = []
    real = httpx.Client

    def recording(**kwargs):
        if 'cookies' in kwargs:
            built.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'Client', recording)
    ca = private_ca('Reducto connection test CA')
    for fields in (
        {'apikey': _KEY, 'customEndpoint': 'https://reducto.corp.example', 'caCertificate': ca},
        {'apikey': _KEY, 'caCertificate': ca},
        {'apikey': _KEY, 'customEndpoint': 'https://reducto.corp.example'},
    ):
        iglobal = _iglobal(node, monkeypatch, fields)
        iglobal.beginGlobal()
        iglobal.endGlobal()

    custom, public, no_ca = built
    trusted = common_names(custom['verify'])
    assert 'Reducto connection test CA' in trusted and len(trusted) > 1
    assert 'verify' not in public and 'verify' not in no_ca


def test_a_refused_fetch_fails_the_start(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY})
    iglobal.stand_in.refuse('reducto', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert iglobal.parser is None and iglobal._http_client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for source in NODE.glob('*.py'):
        text = source.read_text(encoding='utf-8')
        assert 'ai.egress' not in text and 'egress_chat' not in text, source.name


def test_ending_the_control_closes_the_client_its_parses_sent_through(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        client = iglobal._http_client
        iglobal.endGlobal()

    assert client.is_closed and iglobal.parser is None and iglobal._http_client is None


# =============================================================================
# The key goes over plain http:// only to a Reducto on this machine
# =============================================================================

#: A Reducto that is not this machine
_REMOTE_HOST = 'reducto.example.net'


def test_a_key_over_http_to_another_machine_is_refused_before_any_client_is_built(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': f'http://{_REMOTE_HOST}:8080'})

    with pytest.raises(ValueError) as refused:
        iglobal.beginGlobal()

    message = str(refused.value)
    assert 'clear text' in message
    assert 'custom endpoint' in message, 'the sentence names the setting'
    assert _KEY not in message, 'the sentence never carries the key'
    assert _REMOTE_HOST not in message, 'the sentence never carries the address'
    assert iglobal.parser is None and iglobal._http_client is None and node.built == []


@pytest.mark.parametrize('endpoint', ['http://localhost:8080', 'http://127.0.0.1:8080/'])
def test_a_key_over_http_to_this_machine_reaches_the_client(node, monkeypatch, endpoint):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': endpoint})
    iglobal.beginGlobal()
    iglobal.parser._client()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] == endpoint.rstrip('/')


def test_a_key_over_https_to_another_machine_reaches_the_client(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': f'https://{_REMOTE_HOST}'})
    iglobal.beginGlobal()
    iglobal.parser._client()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] == f'https://{_REMOTE_HOST}'
