# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The TwelveLabs node reaches TwelveLabs with the key of its connection, fetched when the pipeline starts.

The node's service declares a ``twelvelabs`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` fetches ``self.server.credentials('twelvelabs')``
once, builds an httpx client (600 s, the SDK's own default) and the SDK's
``BaseClient(api_key=<the connection's key>, base_url=<its custom endpoint
and /v1.3, or the SDK's own>, httpx_client=<that client>)``. It builds the
base client, never the ``TwelveLabs`` wrapper, which puts ``TWELVELABS_BASE_URL``
in place of an explicit base URL (twelvelabs 1.3.8, client.py:38-39): the node
reads no environment variable, and the variable changes nothing it sends (with
the server's pre-launch check, shipping separately, a pipe holding the node is
refused while it is set; that is tested with that check, not here).

The driver uploads the video as an asset (a direct upload), waits for it to be
ready, analyzes it by its asset id and deletes it (R305: the assets API, Rod's
decision 49 option 1). A video above 200 MB is refused in words before anything
is sent, and the SDK's ``multipart_upload`` (presigned URLs on another host)
is never used.

Each test that builds the client runs twice: over a stand-in SDK, and over the
installed twelvelabs 1.3.8 (skipped where the engine has none). The stand-in
has 1.3.8's behaviour on the node's path: the base client's timeout read off an
injected client (``httpx_client.timeout.read``), each call sent as its fern
client sends it (``httpx_client.request`` under the base URL, ``x-api-key``,
that timeout; the video as a multipart file part beside the ``method`` and
``filename`` form fields), the answers' ``_id`` read as ``id``, and
``analyze``'s body with the video as an asset-id context. Both run the node's
driver against a stand-in upstream on a local port, with a video larger than
one upload chunk, with the same checks of what reached it.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin

import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'twelvelabs'
_BASE = '/v1.3'
#: The key of the node's TwelveLabs connection.
_KEY = 'tlk-test-key'
_VIDEO = bytes(range(256)) * 4096
_OMIT = object()

#: The upstream's answers by (method, path under the base): an object's id is "_id", as TwelveLabs sends it.
_ANSWERS = {
    ('POST', '/assets'): {'_id': 'asset-1', 'method': 'direct', 'status': 'processing'},
    ('GET', '/assets/asset-1'): {'_id': 'asset-1', 'method': 'direct', 'status': 'ready'},
    ('POST', '/analyze'): {'id': 'gen-1', 'data': 'A cat plays the piano.', 'finish_reason': 'stop'},
}


class _VideoContextAssetId:
    """Stands in for ``twelvelabs.VideoContext_AssetId``."""

    def __init__(self, *, asset_id: str) -> None:
        self.type, self.asset_id = 'asset_id', asset_id


def _never(*args: Any, **kwargs: Any) -> Any:
    """The presigned-URL upload, which the node does not make: it must never reach it."""
    raise AssertionError('the node used multipart_upload, which uploads to presigned URLs on another host')


class _BaseClient:
    """Stands in for twelvelabs 1.3.8's ``BaseClient`` on the node's path (see the module docstring)."""

    def __init__(self, *, api_key: str, base_url: Optional[str] = None, httpx_client: Any = None, **_: Any) -> None:
        self._key, self._base, self._http = api_key, base_url, httpx_client
        # base_client.py: with an injected client, its read timeout is every request's
        self._timeout = self._http.timeout.read
        self.assets = SimpleNamespace(
            create=self._create_asset, retrieve=self._retrieve_asset, delete=self._delete_asset
        )
        self.multipart_upload = SimpleNamespace(create=_never, get_status=_never, report_chunk_batch=_never)

    def _request(self, method: str, path: str, request_options=None, **kwargs: Any) -> Any:
        # As the SDK does (core/http_client.py): a request's timeout_in_seconds replaces the client's timeout
        timeout = (request_options or {}).get('timeout_in_seconds', self._timeout)
        response = self._http.request(
            method,
            urljoin(f'{self._base}/', path),
            headers={'x-api-key': self._key},
            timeout=timeout,
            **kwargs,
        )
        response.raise_for_status()
        if not response.content:
            return None
        # The models' "id" is the answer's "_id"
        answer = response.json()
        return SimpleNamespace(**{('id' if key == '_id' else key): value for key, value in answer.items()})

    def _create_asset(self, *, method: str, file=_OMIT, url=_OMIT, filename=_OMIT, request_options=None, **_: Any):
        # assets/raw_client.py: the given form fields, the file as the "file" part
        fields = {'method': method, 'url': url, 'filename': filename}
        data = {key: value for key, value in fields.items() if value is not _OMIT}
        return self._request('POST', 'assets', data=data, files={'file': file})

    def _retrieve_asset(self, asset_id: str, *, request_options=None) -> Any:
        return self._request('GET', f'assets/{asset_id}', request_options=request_options)

    def _delete_asset(self, asset_id: str, *, request_options=None) -> None:
        self._request('DELETE', f'assets/{asset_id}')

    def analyze(self, *, model_name=_OMIT, video=_OMIT, prompt=_OMIT, request_options=None, **_: Any) -> Any:
        # raw_base_client.py: the body's given fields, the video context as its fields, and stream off
        fields = {'model_name': model_name, 'video': vars(video) if video is not _OMIT else _OMIT, 'prompt': prompt}
        body = {key: value for key, value in fields.items() if value is not _OMIT}
        answer = vars(self._request('POST', 'analyze', json={**body, 'stream': False}))
        # NonStreamAnalyzeResponse: "data" and "error" are optional; an error is an AnalyzeTaskError (code optional)
        error = answer.pop('error', None)
        if error is not None:
            error = SimpleNamespace(code=error.get('code'), message=error['message'])
        return SimpleNamespace(**{'data': None, **answer, 'error': error})


class _Upstream:
    """A local HTTP server standing in for TwelveLabs: records each request, answers by path."""

    def __init__(self, answers: Optional[Dict[Any, Any]] = None) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.answers = _ANSWERS if answers is None else answers

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                upstream.requests.append({'method': self.command, 'path': self.path, 'headers': headers, 'raw': raw})
                reply = upstream.answers.get((self.command, self.path.removeprefix(_BASE)))
                data = json.dumps(reply).encode() if reply is not None else b''
                self.send_response(200 if reply is not None else 204)
                if data:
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

    def calls(self) -> List[tuple]:
        return [(request['method'], request['path'].removeprefix(_BASE)) for request in self.requests]


def _installed_sdk(request, monkeypatch, name: str, version: str) -> ModuleType:
    """
    The installed SDK ``name`` at ``version``, never the node package of the same name; skips the test without it.

    The SDK's modules are imported afresh and dropped again when the test ends,
    so no other test sees them (test_streaming.py imports the node as ``twelvelabs``).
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


@pytest.fixture(params=['stand-in', 'twelvelabs-1.3.8'])
def node(request, monkeypatch):
    """
    The node's IGlobal and driver over the stand-in SDK, then over the installed twelvelabs 1.3.8.

    ``depends`` is a no-op, the driver polls without waiting, and either SDK's
    ``BaseClient`` is wrapped to record the arguments of the client the node builds.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.delenv('TWELVELABS_BASE_URL', raising=False)
    if request.param == 'stand-in':
        sdk = ModuleType('twelvelabs')
        sdk.VideoContext_AssetId = _VideoContextAssetId
        base_client = ModuleType('twelvelabs.base_client')
        base_client.BaseClient = _BaseClient
        sdk.base_client = base_client
        monkeypatch.setitem(sys.modules, 'twelvelabs.base_client', base_client)
    else:
        sdk = _installed_sdk(request, monkeypatch, 'twelvelabs', '1.3.8')
        base_client = importlib.import_module('twelvelabs.base_client')
    built: List[Dict[str, Any]] = []

    class _Recording(base_client.BaseClient):
        def __init__(self, **kwargs: Any) -> None:
            built.append(dict(kwargs))
            super().__init__(**kwargs)
            # The presigned-URL upload goes to another host: any use of it fails the test
            self.multipart_upload = SimpleNamespace(create=_never, get_status=_never, report_chunk_batch=_never)

    monkeypatch.setattr(base_client, 'BaseClient', _Recording)
    monkeypatch.setitem(sys.modules, 'twelvelabs', sdk)
    driver = importlib.import_module('nodes.twelvelabs.twelvelabs_driver')
    monkeypatch.setattr(driver, 'POLL_SECONDS', 0)
    return SimpleNamespace(IGlobal=importlib.import_module('nodes.twelvelabs.IGlobal'), driver=driver, built=built)


def _iglobal(node, monkeypatch, fields=None):
    """A control's IGlobal; ``self.server`` serves it a TwelveLabs connection with ``fields`` (none: no connection)."""
    iglobal = node.IGlobal.IGlobal()
    iglobal._config_restricted = control_config('twelvelabs')
    iglobal.stand_in = StandInServer({} if fields is None else {'twelvelabs': fields})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(node.IGlobal.IGlobal, 'server', iglobal.stand_in)
    return iglobal


def _started(node, monkeypatch, upstream: _Upstream):
    """An IGlobal past ``beginGlobal`` on a connection whose custom endpoint is the stand-in's, recording timeouts."""
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': upstream.url('')})
    iglobal.beginGlobal()
    iglobal.timeouts = []
    iglobal._http_client.event_hooks['request'].append(
        lambda request: iglobal.timeouts.append(request.extensions['timeout'])
    )
    return iglobal


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_twelvelabs_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'twelvelabs',
        'properties': ['twelvelabs.apikey', 'twelvelabs.customEndpoint', 'twelvelabs.caCertificate'],
    }
    # The node's config holds no key: the key is the connection's form field, a secret
    assert 'apikey' not in json.dumps(service['properties'])
    assert service['propertyDefinitions']['twelvelabs.apikey']['secret'] is True
    # The old-format section is gone: no pipeline is converted any more
    assert 'legacy' not in service


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('twelvelabs')
    assert schema is not None, 'twelvelabs is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'tlk_REAL'})


def test_the_sdk_is_pinned_to_the_verified_version():
    assert (NODE / 'requirements.txt').read_text(encoding='utf-8').split() == ['twelvelabs==1.3.8']


def test_the_node_reads_no_environment_variable():
    """The node's code never reads the environment: TWELVELABS_BASE_URL is for the server's pre-launch check."""
    for source in NODE.glob('*.py'):
        text = source.read_text(encoding='utf-8')
        assert 'os.getenv' not in text and 'os.environ' not in text, source.name


# =============================================================================
# The client
# =============================================================================


def test_the_client_is_built_from_the_connections_key_with_the_sdks_600_seconds(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)

    assert iglobal.stand_in.fetches == [('twelvelabs', ())], 'one fetch, in beginGlobal'
    assert node.built == [{'api_key': _KEY, 'base_url': upstream.url(_BASE), 'httpx_client': iglobal._http_client}]
    assert iglobal._http_client.timeout.read == 600


def test_a_connection_without_a_custom_endpoint_uses_the_sdks_own_api(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY})
    iglobal.beginGlobal()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] is None


def test_a_custom_endpoints_ca_is_trusted_beside_the_usual_roots_and_the_sdks_own_api_uses_none(node, monkeypatch):
    """The client trusts a custom endpoint's CA beside certifi's roots; on the SDK's own API, or with no CA, as before."""
    import httpx

    from test._operator_ca import common_names, no_operator_ca, private_ca

    # No operator CA, so a client with no connection CA is built with httpx's own roots, as before
    no_operator_ca(monkeypatch)
    built = []
    real = httpx.Client

    def recording(**kwargs):
        if 'cookies' in kwargs:
            built.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'Client', recording)
    ca = private_ca('TwelveLabs connection test CA')
    for fields in (
        {'apikey': _KEY, 'customEndpoint': 'https://twelvelabs.corp.example', 'caCertificate': ca},
        {'apikey': _KEY, 'caCertificate': ca},
        {'apikey': _KEY, 'customEndpoint': 'https://twelvelabs.corp.example'},
    ):
        iglobal = _iglobal(node, monkeypatch, fields)
        iglobal.beginGlobal()
        iglobal.endGlobal()

    custom, public, no_ca = built
    trusted = common_names(custom['verify'])
    assert 'TwelveLabs connection test CA' in trusted and len(trusted) > 1
    assert 'verify' not in public and 'verify' not in no_ca


# The connection's key goes over plain http:// only to a server on this machine; the key is required by the
# connection, so there is no keyless case to allow

_REMOTE_HOST = 'twelvelabs.example.com'


@pytest.mark.parametrize('endpoint', [f'http://{_REMOTE_HOST}:8080', 'http://0.0.0.0:8080'])
def test_the_key_over_http_to_another_machine_is_refused_before_a_client_holds_it(node, monkeypatch, endpoint):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': endpoint})
    with pytest.raises(ValueError) as caught:
        iglobal.beginGlobal()

    message = str(caught.value)
    assert 'clear text' in message
    assert 'custom endpoint' in message
    assert _KEY not in message
    assert _REMOTE_HOST not in message and '0.0.0.0' not in message
    assert node.built == []
    assert iglobal.client is None and iglobal._http_client is None


@pytest.mark.parametrize('endpoint', ['http://localhost:8080', 'http://127.0.0.1:8080', 'http://[::1]:8080'])
def test_the_key_over_http_to_this_machine_is_sent(node, monkeypatch, endpoint):
    """A server on this machine (an emulator in development) still gets the key over http://."""
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': endpoint})
    iglobal.beginGlobal()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] == endpoint + _BASE


def test_the_key_over_https_to_another_machine_is_sent(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY, 'customEndpoint': f'https://{_REMOTE_HOST}'})
    iglobal.beginGlobal()
    iglobal.endGlobal()

    assert node.built[0]['api_key'] == _KEY and node.built[0]['base_url'] == f'https://{_REMOTE_HOST}{_BASE}'


def test_twelvelabs_base_url_changes_nothing_the_node_sends(node, monkeypatch, tmp_path):
    """The base client reads no environment: with the variable set, every request still goes to the connection's URL."""
    monkeypatch.setenv('TWELVELABS_BASE_URL', 'http://127.0.0.1:9/elsewhere/v1.3')
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text = node.driver.process_video(iglobal.client, str(video), ['Describe the music.'])

    assert node.built[0]['base_url'] == upstream.url(_BASE)
    assert text == 'A cat plays the piano.'
    assert len(upstream.requests) == 4


def test_a_video_is_analyzed_end_to_end_through_the_connections_url(node, monkeypatch, tmp_path):
    """The driver end to end: upload as an asset, poll it ready, analyze it by its id, then the asset deleted."""
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text = node.driver.process_video(iglobal.client, str(video), ['Describe the music.'])

    assert text == 'A cat plays the piano.'
    assert upstream.calls() == [
        ('POST', '/assets'),
        ('GET', '/assets/asset-1'),
        ('POST', '/analyze'),
        ('DELETE', '/assets/asset-1'),
    ]
    # The analysis names the uploaded asset by its id (no index, no video id) and its model, never TwelveLabs' default
    assert node.driver.MODEL_NAME == 'pegasus1.5'
    assert json.loads(upstream.requests[2]['raw']) == {
        'model_name': 'pegasus1.5',
        'video': {'type': 'asset_id', 'asset_id': 'asset-1'},
        'prompt': 'Describe the music.',
        'stream': False,
    }
    for request in upstream.requests:
        assert request['headers']['x-api-key'] == _KEY
        assert 'authorization' not in request['headers']
    # Every request, the upload included, carries the SDK's 600 s, not httpx's 5 s default: the retrieve's own
    # timeout is the client's 600 s while more than that is left of the 15-minute cap
    assert iglobal.timeouts == [{'connect': 600.0, 'read': 600.0, 'write': 600.0, 'pool': 600.0}] * 4

    # The upload: a direct, multipart body many chunks long, the video in it byte for byte
    upload = upstream.requests[0]
    assert len(upload['raw']) > len(_VIDEO) > 64 * 1024
    content_type = upload['headers']['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + upload['raw'])
    parts = {part.get_param('name', header='content-disposition'): part for part in message.get_payload()}
    assert parts['method'].get_payload(decode=True) == b'direct'
    assert parts['filename'].get_payload(decode=True) == b'clip.mp4'
    assert parts['file'].get_filename() == 'clip.mp4'
    assert parts['file'].get_payload(decode=True) == _VIDEO


def test_a_video_above_the_direct_upload_limit_is_refused_before_anything_is_sent(node, monkeypatch, tmp_path):
    """Above 200 MB TwelveLabs takes only presigned-URL uploads on another host: the node refuses in words."""
    assert node.driver.MAX_UPLOAD_BYTES == 200 * 1000 * 1000
    # A real 200 MB file is not needed: the limit is lowered under this video's size
    monkeypatch.setattr(node.driver, 'MAX_UPLOAD_BYTES', len(_VIDEO) - 1)
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        with pytest.raises(ValueError) as refused:
            node.driver.process_video(iglobal.client, str(video), [], name='holiday.mp4')

    assert str(refused.value) == node.driver.too_large_message('holiday.mp4', len(_VIDEO))
    assert '"holiday.mp4"' in str(refused.value) and '200 MB' in str(refused.value)
    assert upstream.requests == []


def test_the_too_large_message_names_the_video_its_size_and_the_limit(node):
    assert node.driver.too_large_message('a.mp4', 312_400_000) == (
        'TwelveLabs: the video "a.mp4" is 312.4 MB, and the node uploads at most 200 MB per video '
        "(TwelveLabs' limit for a direct upload): shorten or compress it below 200 MB."
    )
    assert node.driver.too_large_message('', 250_000_000).startswith('TwelveLabs: this video is 250.0 MB')


def test_an_asset_twelvelabs_cannot_process_fails_and_is_still_deleted(node, monkeypatch, tmp_path):
    failed = {**_ANSWERS, ('GET', '/assets/asset-1'): {'_id': 'asset-1', 'method': 'direct', 'status': 'failed'}}
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    with _Upstream(failed) as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        with pytest.raises(RuntimeError, match='could not process this video'):
            node.driver.process_video(iglobal.client, str(video), [])

    assert upstream.calls() == [('POST', '/assets'), ('GET', '/assets/asset-1'), ('DELETE', '/assets/asset-1')]


def _analyzed(node, monkeypatch, tmp_path, analysis: Dict[str, Any]):
    """Run the driver against an upstream whose analysis answers ``analysis``; the warnings it logged are recorded."""
    warnings: List[str] = []
    monkeypatch.setattr(node.driver, 'warning', warnings.append)
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    upstream = _Upstream({**_ANSWERS, ('POST', '/analyze'): analysis})
    return upstream, warnings, str(video)


def test_a_truncated_analysis_returns_its_partial_text_with_a_warning(node, monkeypatch, tmp_path):
    """In 1.3.8 a synchronous analysis's error is a warning: finish_reason length, the partial text in data."""
    truncated = {
        'id': 'gen-1',
        'data': 'A cat plays the pi',
        'finish_reason': 'length',
        'error': {'message': 'output truncated: the generation reached the configured max_tokens.'},
    }
    upstream, warnings, video = _analyzed(node, monkeypatch, tmp_path, truncated)
    with upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text = node.driver.process_video(iglobal.client, video, [])

    assert text == 'A cat plays the pi'
    assert warnings == [
        'TwelveLabs: the analysis stopped at the response length limit (finish_reason length): the text is partial'
    ]
    assert upstream.calls()[-1] == ('DELETE', '/assets/asset-1')


def test_an_error_with_text_and_no_length_finish_is_warned_by_its_code_not_as_truncation(node, monkeypatch, tmp_path):
    """Only finish_reason length is truncation (types/analyze_task_error.py); another error with text keeps the
    text and is warned by TwelveLabs' code, never its message.
    """
    answered = {
        'id': 'gen-1',
        'data': 'A cat plays the piano.',
        'finish_reason': 'stop',
        'error': {'code': 'some_code', 'message': 'provider words'},
    }
    upstream, warnings, video = _analyzed(node, monkeypatch, tmp_path, answered)
    with upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text = node.driver.process_video(iglobal.client, video, [])

    assert text == 'A cat plays the piano.'
    assert warnings == [
        'TwelveLabs: the analysis came back with an error (some_code) and with text: the text may be incomplete'
    ]
    assert upstream.calls()[-1] == ('DELETE', '/assets/asset-1')


def test_an_error_with_text_and_no_code_or_finish_reason_says_no_code_was_given(node, monkeypatch, tmp_path):
    answered = {'id': 'gen-1', 'data': 'A cat plays the piano.', 'error': {'message': 'provider words'}}
    upstream, warnings, video = _analyzed(node, monkeypatch, tmp_path, answered)
    with upstream:
        iglobal = _started(node, monkeypatch, upstream)
        assert node.driver.process_video(iglobal.client, video, []) == 'A cat plays the piano.'

    assert warnings == [
        'TwelveLabs: the analysis came back with an error (no code given) and with text: the text may be incomplete'
    ]


def test_a_complete_analysis_logs_no_warning(node, monkeypatch, tmp_path):
    upstream, warnings, video = _analyzed(
        node, monkeypatch, tmp_path, {'id': 'gen-1', 'data': 'A cat plays the piano.', 'finish_reason': 'stop'}
    )
    with upstream:
        iglobal = _started(node, monkeypatch, upstream)
        assert node.driver.process_video(iglobal.client, video, []) == 'A cat plays the piano.'

    assert warnings == []


def test_an_analysis_error_with_no_text_fails_the_video_by_its_code(node, monkeypatch, tmp_path):
    """An error with no data has nothing to keep: it fails, naming TwelveLabs' code only, and the asset is deleted."""
    failed = {'id': 'gen-1', 'finish_reason': 'length', 'error': {'code': 'some_code', 'message': 'provider words'}}
    upstream, warnings, video = _analyzed(node, monkeypatch, tmp_path, failed)
    with upstream:
        iglobal = _started(node, monkeypatch, upstream)
        with pytest.raises(RuntimeError) as refused:
            node.driver.process_video(iglobal.client, video, [])

    assert str(refused.value) == 'TwelveLabs could not analyze this video (some_code)'
    assert warnings == []
    assert upstream.calls()[-1] == ('DELETE', '/assets/asset-1')


def test_the_processing_wait_is_capped_by_the_clock_not_by_counting_sleeps(node, monkeypatch, tmp_path):
    """Each retrieve can take up to the client's timeout: the 15 minutes are measured, so slow polls end it sooner."""
    now = [0.0]
    monkeypatch.setattr(node.driver, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: None))
    retrieved: List[str] = []
    deleted: List[str] = []

    def _retrieve(asset_id: str, *, request_options=None) -> Any:
        # Each poll takes 400 s on the clock: three pass the 900 s cap, where counting 5 s sleeps would allow 180
        now[0] += 400
        retrieved.append(asset_id)
        return SimpleNamespace(id=asset_id, status='processing')

    client = SimpleNamespace(
        assets=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(id='asset-1', status='processing'),
            retrieve=_retrieve,
            delete=deleted.append,
        )
    )
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'video')

    with pytest.raises(RuntimeError, match='did not finish processing this video within 15 minutes'):
        node.driver.process_video(client, str(video), [])

    assert retrieved == ['asset-1'] * 3
    assert deleted == ['asset-1']


def _clocked_client(monkeypatch, node, retrieve_takes: float, status: str):
    """
    A client on a fake clock: sleeps and retrieves advance it, and each sleep, retrieve timeout and analysis is kept.

    The upload answers ``processing`` at 0 s; each retrieve takes ``retrieve_takes`` seconds and answers ``status``.
    """
    now = [0.0]
    seen: Dict[str, List[Any]] = {'sleeps': [], 'timeouts': [], 'analyzed': [], 'deleted': []}

    def _sleep(seconds: float) -> None:
        seen['sleeps'].append(seconds)
        now[0] += seconds

    def _retrieve(asset_id: str, *, request_options=None) -> Any:
        seen['timeouts'].append((request_options or {}).get('timeout_in_seconds'))
        now[0] += retrieve_takes
        return SimpleNamespace(id=asset_id, status=status)

    monkeypatch.setattr(node.driver, 'time', SimpleNamespace(monotonic=lambda: now[0], sleep=_sleep))
    monkeypatch.setattr(node.driver, 'POLL_SECONDS', 5)
    return seen, SimpleNamespace(
        assets=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(id='asset-1', status='processing'),
            retrieve=_retrieve,
            delete=seen['deleted'].append,
        ),
        analyze=lambda **kwargs: seen['analyzed'].append(kwargs),
    )


def test_the_last_sleep_and_retrieve_are_held_to_what_is_left_of_the_cap(node, monkeypatch, tmp_path):
    """A retrieve's timeout is the client's 600 s, or less near the cap; no retrieve starts once the cap has passed."""
    # The first poll sleeps 5 s; its retrieve, 895 s being left, is given the client's 600 s and takes 592 s.
    # The second sleeps 5 s (602 s on the clock); its retrieve is given the 298 s left and takes 592 s: past the cap
    seen, client = _clocked_client(monkeypatch, node, retrieve_takes=592, status='processing')
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'video')

    with pytest.raises(RuntimeError, match='did not finish processing this video within 15 minutes'):
        node.driver.process_video(client, str(video), [])

    assert seen['sleeps'] == [5, 5]
    assert seen['timeouts'] == [600, 298]
    assert seen['analyzed'] == []
    assert seen['deleted'] == ['asset-1']


def test_a_ready_answer_that_comes_after_the_cap_starts_no_analysis(node, monkeypatch, tmp_path):
    """A retrieve that outlasts its timeout (the SDK retries) and then says ready is past the cap: no analysis."""
    seen, client = _clocked_client(monkeypatch, node, retrieve_takes=1000, status='ready')
    video = tmp_path / 'clip.mp4'
    video.write_bytes(b'video')

    with pytest.raises(RuntimeError, match='did not finish processing this video within 15 minutes'):
        node.driver.process_video(client, str(video), [])

    # Given the client's 600 s (895 s were left), the retrieve took 1000
    assert seen['timeouts'] == [600]
    assert seen['analyzed'] == []
    assert seen['deleted'] == ['asset-1']


# =============================================================================
# The control's life
# =============================================================================


def test_a_refused_fetch_fails_the_start(node, monkeypatch):
    iglobal = _iglobal(node, monkeypatch, {'apikey': _KEY})
    iglobal.stand_in.refuse('twelvelabs', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert iglobal.client is None and iglobal._http_client is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for source in NODE.glob('*.py'):
        text = source.read_text(encoding='utf-8')
        assert 'ai.egress' not in text and 'egress_chat' not in text, source.name


def test_ending_the_control_closes_the_client_the_sdk_sends_through(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        http_client = iglobal._http_client
        iglobal.endGlobal()

    assert http_client.is_closed and iglobal.client is None and iglobal._http_client is None
