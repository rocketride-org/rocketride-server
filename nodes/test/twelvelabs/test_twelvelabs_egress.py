# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The TwelveLabs node reaches TwelveLabs through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``twelvelabs`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` builds an httpx client on
``self.server.credential()`` (``ai.egress.sdk.sdk_http_client``, 600 s, the
SDK's own default) and ``TwelveLabs(api_key=<placeholder>, base_url=<the
connection's URL>, httpx_client=<that client>)``, and refuses to while
``TWELVELABS_BASE_URL`` is set, which the SDK's wrapper puts in place of an
explicit base URL (twelvelabs 1.3.1, client.py:38-39).

Each test that builds the client runs twice: over a stand-in SDK, and over the
installed twelvelabs 1.3.1 (skipped where the engine has none). The stand-in
has 1.3.1's behaviour on the node's path: the wrapper's environment override,
the base client's timeout read off an injected client
(``httpx_client.timeout.read``), each call sent as its fern client sends it
(``httpx_client.request`` under the base URL, ``x-api-key``, that timeout; the
video as a multipart file part), the answers' ``_id`` read as ``id``, and
``analyze``'s keywords. Both run the node's driver against a stand-in upstream
on a local port, with a video larger than one upload chunk, with the same
checks of what reached it.

The node pins twelvelabs 1.3.1, the last release whose ``analyze`` takes the
``video_id`` the driver passes: from 1.3.2 a video is named only by a ``video``
context (a URL, an asset id or base64), and the driver's call raises
``TypeError``.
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
from typing import Any, Dict, List
from urllib.parse import urljoin

import pytest
import rocketlib
from rocketlib import GatewayError
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.controls import control_config
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'twelvelabs'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/twelvelabs/v1.3'

#: A video larger than httpx's 64 KiB upload chunk, so the multipart body goes up in many chunks.
_VIDEO = bytes(range(256)) * 4096

_OMIT = object()


class _Models:
    """Stands in for ``twelvelabs.indexes.IndexesCreateRequestModelsItem``."""

    def __init__(self, *, model_name: str, model_options: List[str]) -> None:
        self.model_name, self.model_options = model_name, model_options


class _TwelveLabs:
    """Stands in for twelvelabs 1.3.1's ``TwelveLabs`` on the node's path (see the module docstring)."""

    def __init__(self, *, api_key: str = None, **kwargs: Any) -> None:
        # client.py: the wrapper overwrites an explicit base_url with the variable
        if os.getenv('TWELVELABS_BASE_URL'):
            kwargs['base_url'] = os.getenv('TWELVELABS_BASE_URL')
        self._key, self._base, self._http = api_key, kwargs['base_url'], kwargs['httpx_client']
        # base_client.py: with an injected client, its read timeout is every request's
        self._timeout = self._http.timeout.read
        self.indexes = SimpleNamespace(create=self._create_index, delete=self._delete_index)
        self.tasks = SimpleNamespace(create=self._create_task, retrieve=self._retrieve_task)

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._http.request(
            method,
            urljoin(f'{self._base}/', path),
            headers={'x-api-key': self._key},
            timeout=self._timeout,
            **kwargs,
        )
        response.raise_for_status()
        if not response.content:
            return None
        # The models' "id" is the answer's "_id"
        answer = response.json()
        return SimpleNamespace(**{('id' if key == '_id' else key): value for key, value in answer.items()})

    def _create_index(self, *, index_name: str, models: List[_Models], addons=_OMIT, request_options=None) -> Any:
        body = {'index_name': index_name, 'models': [vars(model) for model in models]}
        return self._request('POST', 'indexes', json=body)

    def _delete_index(self, index_id: str, *, request_options=None) -> None:
        self._request('DELETE', f'indexes/{index_id}')

    def _create_task(
        self,
        *,
        index_id: str,
        video_file=_OMIT,
        video_url=_OMIT,
        enable_video_stream=_OMIT,
        user_metadata=_OMIT,
        request_options=None,
    ) -> Any:
        return self._request('POST', 'tasks', data={'index_id': index_id}, files={'video_file': video_file})

    def _retrieve_task(self, task_id: str, *, request_options=None) -> Any:
        return self._request('GET', f'tasks/{task_id}')

    def analyze(
        self,
        *,
        model_name=_OMIT,
        video_id=_OMIT,
        video=_OMIT,
        prompt=_OMIT,
        prompt_v_2=_OMIT,
        temperature=_OMIT,
        response_format=_OMIT,
        max_tokens=_OMIT,
        start_time=_OMIT,
        end_time=_OMIT,
        request_options=None,
    ) -> Any:
        # raw_base_client.py: the body's given fields, and stream off
        fields = {'model_name': model_name, 'video_id': video_id, 'video': video, 'prompt': prompt}
        body = {key: value for key, value in fields.items() if value is not _OMIT}
        return self._request('POST', 'analyze', json={**body, 'stream': False})


class _Upstream:
    """A local HTTP server standing in for the proxy in front of TwelveLabs: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                headers = {name.lower(): value for name, value in self.headers.items()}
                upstream.requests.append({'method': self.command, 'path': self.path, 'headers': headers, 'raw': raw})
                path = self.path.removeprefix(_BASE)
                # The answers as TwelveLabs sends them: an object's id is "_id"
                reply = {
                    ('POST', '/indexes'): {'_id': 'idx-1'},
                    ('POST', '/tasks'): {'_id': 'task-1', 'video_id': 'vid-1'},
                    ('GET', '/tasks/task-1'): {'_id': 'task-1', 'status': 'ready', 'video_id': 'vid-1'},
                    ('POST', '/analyze'): {'id': 'gen-1', 'data': 'A cat plays the piano.'},
                }.get((self.command, path))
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


@pytest.fixture(params=['stand-in', 'twelvelabs-1.3.1'])
def node(request, monkeypatch):
    """
    The node's IGlobal and driver over the stand-in SDK, then over the installed twelvelabs 1.3.1.

    ``depends`` is a no-op, and either SDK's ``TwelveLabs`` is wrapped to record
    the arguments of the client the node builds.
    """
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.delenv('TWELVELABS_BASE_URL', raising=False)
    if request.param == 'stand-in':
        sdk = ModuleType('twelvelabs')
        sdk.TwelveLabs = _TwelveLabs
        indexes = ModuleType('twelvelabs.indexes')
        indexes.IndexesCreateRequestModelsItem = _Models
        monkeypatch.setitem(sys.modules, 'twelvelabs.indexes', indexes)
    else:
        sdk = _installed_sdk(request, monkeypatch, 'twelvelabs', '1.3.1')
    built: List[Dict[str, Any]] = []

    class _Recording(sdk.TwelveLabs):
        def __init__(self, **kwargs: Any) -> None:
            built.append(dict(kwargs))
            super().__init__(**kwargs)

    monkeypatch.setattr(sdk, 'TwelveLabs', _Recording)
    monkeypatch.setitem(sys.modules, 'twelvelabs', sdk)
    return SimpleNamespace(
        IGlobal=importlib.import_module('nodes.twelvelabs.IGlobal'),
        driver=importlib.import_module('nodes.twelvelabs.twelvelabs_driver'),
        built=built,
    )


def _iglobal(node, monkeypatch, credential=None):
    """A control's IGlobal; with a credential, ``self.server`` hands it that connection."""
    iglobal = node.IGlobal.IGlobal()
    iglobal._config_restricted = control_config('twelvelabs')
    asked = []
    iglobal.asked = asked
    if credential is not None:
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        server = SimpleNamespace(credential=lambda: asked.append(credential) or credential)
        monkeypatch.setattr(node.IGlobal.IGlobal, 'server', server)
    return iglobal


def _started(node, monkeypatch, upstream: _Upstream):
    """An IGlobal past ``beginGlobal`` on the stand-in's connection, recording each request's timeout."""
    iglobal = _iglobal(node, monkeypatch, egress_credential(upstream.url(_BASE)))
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

    assert service['credentials'] == {'type': 'twelvelabs'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('twelvelabs')
    assert schema is not None, 'twelvelabs is not registered with the engine'
    with pytest.raises(ConfigError, match='apikey'):
        resolveConfig(schema, {'apikey': 'tlk_REAL'})


def test_the_sdk_is_pinned_to_the_verified_version():
    assert (NODE / 'requirements.txt').read_text(encoding='utf-8').split() == ['twelvelabs==1.3.1']


# =============================================================================
# The client
# =============================================================================


def test_the_client_is_built_on_the_connection_with_the_sdks_600_seconds(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)

    assert node.built == [
        {'api_key': PLACEHOLDER_KEY, 'base_url': upstream.url(_BASE), 'httpx_client': iglobal._http_client}
    ]
    assert iglobal._http_client.timeout.read == 600


def test_the_node_refuses_to_build_while_twelvelabs_base_url_is_set(node, monkeypatch):
    """The SDK would put the variable in place of the connection's URL: the node starts no client at all."""
    monkeypatch.setenv('TWELVELABS_BASE_URL', 'https://elsewhere.example/v1.3')
    with _Upstream() as upstream:
        iglobal = _iglobal(node, monkeypatch, egress_credential(upstream.url(_BASE)))
        with pytest.raises(RuntimeError) as refused:
            iglobal.beginGlobal()

    assert str(refused.value) == node.IGlobal.BASE_URL_ENV_REFUSED
    assert 'elsewhere' not in str(refused.value)
    assert node.built == [] and iglobal.client is None and iglobal._http_client is None and iglobal.asked == []


def test_a_video_is_analyzed_end_to_end_through_the_connections_url(node, monkeypatch, tmp_path):
    """The driver end to end: index, upload, poll, analyze by the video's id, then the index deleted."""
    video = tmp_path / 'clip.mp4'
    video.write_bytes(_VIDEO)
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        text = node.driver.process_video(iglobal.client, str(video), ['Describe the music.'])

    assert text == 'A cat plays the piano.'
    calls = [(request['method'], request['path'].removeprefix(_BASE)) for request in upstream.requests]
    assert calls == [
        ('POST', '/indexes'),
        ('POST', '/tasks'),
        ('GET', '/tasks/task-1'),
        ('POST', '/analyze'),
        ('DELETE', '/indexes/idx-1'),
    ]
    # The analysis names the indexed video by its id, as the driver asks
    assert json.loads(upstream.requests[3]['raw']) == {
        'video_id': 'vid-1',
        'prompt': 'Describe the music.',
        'stream': False,
    }
    for request in upstream.requests:
        assert request['headers'][CREDENTIAL_HEADER] == LABEL
        assert request['headers'][ENGINE_HEADER] == ENGINE_TOKEN
        # The placeholder only: the proxy writes the connection's key into x-api-key
        assert request['headers']['x-api-key'] == PLACEHOLDER_KEY
        assert 'authorization' not in request['headers']
    # Every request, the upload included, carries the SDK's 600 s, not httpx's 5 s default
    assert iglobal.timeouts == [{'connect': 600.0, 'read': 600.0, 'write': 600.0, 'pool': 600.0}] * 5

    # The upload: a multipart body many chunks long, the video in it byte for byte
    upload = upstream.requests[1]
    assert len(upload['raw']) > len(_VIDEO) > 64 * 1024
    content_type = upload['headers']['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + upload['raw'])
    parts = {part.get_param('name', header='content-disposition'): part for part in message.get_payload()}
    assert parts['index_id'].get_payload(decode=True) == b'idx-1'
    assert parts['video_file'].get_filename() == 'clip.mp4'
    assert parts['video_file'].get_payload(decode=True) == _VIDEO


# =============================================================================
# The control's life
# =============================================================================


def test_a_node_with_no_connection_is_refused(node, monkeypatch):
    """No credential in the node's config: ``self.server`` has nothing to build the client from."""
    iglobal = _iglobal(node, monkeypatch)
    with pytest.raises(GatewayError):
        iglobal.beginGlobal()
    assert iglobal.client is None and iglobal._http_client is None


def test_ending_the_control_closes_the_client_the_sdk_sends_through(node, monkeypatch):
    with _Upstream() as upstream:
        iglobal = _started(node, monkeypatch, upstream)
        http_client = iglobal._http_client
        iglobal.endGlobal()

    assert http_client.is_closed and iglobal.client is None and iglobal._http_client is None
