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
tool_gcs through the egress proxy: its connection, its convert, and the installed google-cloud-storage on the proxy's address.

The node holds no key. It declares a Google Cloud Storage connection
(``google_storage``) whose buckets are granted per call, and builds the
installed google-cloud-storage SDK on its JSON API, aimed at the proxy, on a
session that sends nowhere else. A stand-in proxy here records each request
and answers as Cloud Storage would; nothing reaches Google.

The parity table is ``C:\\tmp\\tool-gcs-parity-table.md``: every operation
keeps its request, an object name is sent byte for byte (an escaped ``/``
included), the size check and the read name one generation, the reloaded
absolute ``mediaLink`` is never followed, a refusal names the proxy's
reason, ADC is refused at convert (Rod's ruling) and the emulator variables
are named at start, never honoured.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List
from urllib.parse import unquote, urlsplit

import pytest
from rocketlib import IJson, getServiceDefinitions

from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline
from ai.modules.task.task_credentials import credential_decl

from test._egress import ENGINE_TOKEN, LABEL, egress_credential

#: The repository root (this file is nodes/test/tool_gcs/).
REPO = Path(__file__).resolve().parents[3]

#: The protocol this tree's definition is resolved under, beside the engine's own tool_gcs.
_TEST_TYPE = 'tool_gcs_convert_test'

#: The stand-in's objects, by bucket then full name. One name holds a "/" and one a "%".
OBJECTS = {'docs': {'data/a/b.txt': b'hello', 'data/100%.csv': b'1,2,3', 'data/big.bin': b'x' * 64}}

#: The generation every stand-in object is at.
GENERATION = 7

#: Rod's ruling, as the convert refuses a pipe that stored ADC.
ADC_REFUSED = (
    "this node used the engine host's own Google credentials (ADC), which a node no longer holds; "
    'create a Google Cloud Storage connection with a service account key and choose it (Settings > Agent Connections)'
)


# ==== The definition and its convert ===============================================


def _definition() -> Dict[str, Any]:
    """This tree's services.json, as the engine reads it (the node lint's JSONC reader)."""
    spec = importlib.util.spec_from_file_location(
        '_lint_node_code_for_tool_gcs', REPO / 'scripts' / 'lint-node-code.py'
    )
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    path = REPO / 'nodes' / 'src' / 'nodes' / 'tool_gcs' / 'services.json'
    return json.loads(lint.strip_jsonc(path.read_text(encoding='utf-8')))


@pytest.fixture(scope='module')
def definition():
    """``(resolved schema, definition)`` of this tree's tool_gcs, resolved by the engine."""
    raw = _definition()
    custom = {**raw, 'protocol': f'{_TEST_TYPE}://'}
    custom.pop('icon', None)  # a custom service's icon must be inline
    try:
        listed = IJson.toDict(getServiceDefinitions([custom], True))
    except Exception as error:  # registered by an earlier module in this process
        if 'already registered' not in str(error):
            raise
        listed = IJson.toDict(getServiceDefinitions([], True))
    entry = listed['services'][_TEST_TYPE]
    schema = {key: entry[key] for key in ('properties', 'params', 'capabilities') if key in entry}
    return schema, raw


def _convert(definition, config):
    """Convert one tool_gcs component: ``(result, its config as it stands)``."""
    schema, raw = definition
    pipe = {
        'name': 'Test',
        'project_id': 'test',
        'components': [{'id': 'gcs_1', 'provider': 'tool_gcs', 'name': 'GCS', 'config': config}],
    }
    result = convert_pipeline(pipe, lambda provider: (schema, raw) if provider == 'tool_gcs' else (None, None))
    return result, result.pipeline['components'][0]['config']


def test_the_node_declares_a_google_storage_connection_whose_bucket_is_chosen_per_call(definition):
    schema, raw = definition
    decl = credential_decl(raw, schema)
    assert decl.type == 'google_storage'
    assert [(scope.field, scope.per_call) for scope in decl.scopes] == [('bucketName', True)]
    # The bucket stays a parameter the caller names, as before
    assert 'bucketName' in json.dumps(schema.get('params'))


def test_a_pipe_that_stored_adc_is_refused_with_rods_sentence(definition):
    result, _ = _convert(definition, {'authType': 'adc', 'bucketName': 'docs'})
    assert [entry['message'] for entry in result.errors] == [ADC_REFUSED]


def test_an_old_pipe_that_relied_on_the_adc_default_is_refused_as_loudly(definition):
    # gcp.authType defaults to adc: an old pipe (its profile marks it old) that stored no authType signed in
    # with ADC too, and is refused ONCE in the same words (the authType rule's absent value), never converted
    # to fail later with "no connection chosen"
    result, _ = _convert(definition, {'profile': 'default', 'bucketName': 'docs'})
    assert [entry['message'] for entry in result.errors] == [ADC_REFUSED]


def test_a_current_pipe_with_no_auth_type_is_not_refused(definition):
    # A converted pipe holds no authType either: only a pipe saved before the conversion is judged by the default
    result, kept = _convert(definition, {'bucketName': 'docs'})
    assert result.errors == [] and kept == {'bucketName': 'docs'}


def test_a_pipe_saved_before_the_conversion_with_no_auth_type_ran_on_adc_and_is_refused(definition):
    """ADC was authType's default, never written: a key file stored with no authType was ignored for ADC."""
    saved = {'serviceAccountKey': '{"private_key": "k"}', 'projectId': 'acme-prod', 'bucketName': 'docs'}
    result, kept = _convert(definition, saved)

    assert [entry['message'] for entry in result.errors] == [ADC_REFUSED]
    # Refused, the pipe is left as saved
    assert kept == saved


def test_a_current_pipe_with_no_auth_type_is_not_judged_by_the_old_default(definition):
    """No sign of a pipe saved before the conversion: it cannot be told from a new one (refused at start)."""
    result, _ = _convert(definition, {'projectId': 'acme-prod', 'bucketName': 'docs'})

    assert result.errors == []


def test_a_service_account_pipe_drops_its_key_says_what_to_do_and_keeps_its_project(definition):
    saved = {'authType': 'service_account', 'serviceAccountKey': '{"private_key": "k"}', 'projectId': 'acme-prod'}
    result, kept = _convert(definition, {**saved, 'bucketName': 'docs', 'prefix': 'data'})

    assert result.errors == []
    messages = [entry['message'] for entry in result.warnings]
    notice = [message for message in messages if 'service_account' in message]
    assert len(notice) == 1
    # The person is told where the key goes, and that an emulator is now the connection's origin
    assert 'Google Cloud Storage connection' in notice[0] and 'STORAGE_EMULATOR_HOST' in notice[0]
    # The key and the mode leave the node; the project, the bucket and the prefix stay
    assert 'serviceAccountKey' not in kept and 'authType' not in kept
    assert (kept.get('projectId'), kept.get('bucketName'), kept.get('prefix')) == ('acme-prod', 'docs', 'data')
    # The key's text is never quoted in a message
    assert all('private_key' not in message for message in messages)


# ==== The stand-in proxy ============================================================


class _CloudStorage:
    """A local HTTP server answering as Cloud Storage's JSON API would, recording each request."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                return None

            def do_GET(self) -> None:  # noqa: N802 - the http.server hook's name
                owner.requests.append({'path': self.path, 'headers': {k.lower(): v for k, v in self.headers.items()}})
                status, headers, body = owner.answer(self.path)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> '_CloudStorage':
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        """The connection's URL at the stand-in (the proxy's ``/h/google_storage``)."""
        return f'http://127.0.0.1:{self._server.server_address[1]}/h/google_storage'

    @staticmethod
    def _json(status: int, value: Any, **headers: str):
        return status, {'Content-Type': 'application/json', **headers}, json.dumps(value).encode()

    def answer(self, raw: str):
        """The answer to one request path: a listing, an object's metadata, its media, or the proxy's refusal."""
        parts = urlsplit(raw)
        path = parts.path.removeprefix('/h/google_storage')
        media = path.startswith('/download')
        segments = path.removeprefix('/download').split('/')
        # /storage/v1/b/<bucket>/o[/<object>]
        bucket = unquote(segments[4]) if len(segments) > 4 else ''
        if bucket not in OBJECTS:
            # The proxy's refusal of a bucket the connection does not list
            sentence = (
                f'The google_storage connection does not list "{bucket}": name one it lists, or ask its owner to add it'
            )
            return self._json(403, {'error': 'scope_refused', 'message': sentence}, **{'x-rr-proxy': 'refused'})
        objects = OBJECTS[bucket]
        if len(segments) == 6:
            query = dict(pair.split('=', 1) for pair in parts.query.split('&') if '=' in pair)
            prefix = unquote(query.get('prefix', ''))
            items = [
                {'kind': 'storage#object', 'name': name, 'bucket': bucket}
                for name in sorted(objects)
                if name.startswith(prefix)
            ]
            return self._json(200, {'kind': 'storage#objects', 'items': items})
        name = unquote(segments[6])
        if name not in objects:
            return self._json(404, {'error': {'code': 404, 'message': 'No such object'}})
        if media:
            return 200, {'Content-Type': 'application/octet-stream'}, objects[name]
        return self._json(
            200,
            {
                'kind': 'storage#object',
                'name': name,
                'bucket': bucket,
                'generation': str(GENERATION),
                'size': str(len(objects[name])),
                # Cloud Storage's own absolute link: the node must never follow it
                'mediaLink': f'https://storage.googleapis.com/download/storage/v1/b/{bucket}/o/x?generation={GENERATION}&alt=media',
            },
        )


# ==== The node on the installed SDK ==================================================


class _Files:
    """The caller's ``.node-storage``: a dict."""

    def __init__(self) -> None:
        self.data: Dict[str, bytes] = {}

    def write(self, path: str, data: bytes) -> None:
        self.data[path] = data

    def delete(self, path: str) -> None:
        self.data.pop(path, None)


class _State:
    """The caller's state pool, its lock a no-op."""

    def __init__(self) -> None:
        self.values: Dict[str, Any] = {}

    def lock(self, key: str):
        import contextlib

        return contextlib.nullcontext()

    def get(self, key: str) -> Any:
        return self.values.get(key)

    def put(self, key: str, value: Any) -> None:
        self.values[key] = value


@pytest.fixture
def gcs(monkeypatch):
    """The node's modules on the installed google-cloud-storage; ``depends`` a no-op; the emulator variables unset."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in ('STORAGE_EMULATOR_HOST', 'API_ENDPOINT_OVERRIDE'):
        monkeypatch.delenv(name, raising=False)
    for name in [name for name in sys.modules if name.startswith('nodes.tool_gcs')]:
        monkeypatch.delitem(sys.modules, name)
    return SimpleNamespace(
        IGlobal=importlib.import_module('nodes.tool_gcs.IGlobal'),
        IInstance=importlib.import_module('nodes.tool_gcs.IInstance'),
    )


def _begun(gcs, monkeypatch, url: str, project: str = ''):
    """An IGlobal past ``beginGlobal`` on the stand-in's connection, its warnings recorded."""
    warned: List[str] = []
    monkeypatch.setattr(gcs.IGlobal, 'warning', warned.append)
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'server', SimpleNamespace(credential=lambda: egress_credential(url)))
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'config', {'projectId': project}, raising=False)
    iglobal = gcs.IGlobal.IGlobal()
    iglobal.beginGlobal()
    iglobal.warned = warned
    return iglobal


def _instance(gcs, iglobal, **settings: Any):
    """One call's instance: its settings, the caller's files and state."""

    class _Call(gcs.IInstance.IInstance):
        # The engine's base reads these through properties; one call's plain values here
        settings = None
        files = None
        state = None

    instance = object.__new__(_Call)
    instance.IGlobal = iglobal
    defaults = {'bucketName': 'docs', 'prefix': 'data', 'maxDownloadBytes': 100}
    instance.settings = SimpleNamespace(**{**defaults, **settings})
    instance.files = _Files()
    instance.state = _State()
    return instance


def test_the_client_is_aimed_at_the_proxy_and_holds_no_key(gcs, monkeypatch):
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url, project='acme-prod')
        try:
            client = iglobal.gcs_client()
            # API_BASE_URL: where every google-cloud-storage from 2.13.0 (the floor) keeps the endpoint
            assert client._connection.API_BASE_URL == upstream.url
            assert client.project == 'acme-prod'
            # Anonymous: the SDK holds no key and mints no token
            assert type(client._credentials).__name__ == 'AnonymousCredentials'
            # The background bucket-metadata fetch is off: the connection allows objects only
            assert client._bucket_metadata_cache is None
            assert iglobal.warned == []
        finally:
            iglobal.endGlobal()


def test_listing_sends_the_sdks_request_with_the_label_and_the_engines_token(gcs, monkeypatch):
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            names = _instance(gcs, iglobal).list_files({'prefix': 'a/'})
        finally:
            iglobal.endGlobal()

    assert names == ['data/a/b.txt']
    [sent] = upstream.requests
    parts = urlsplit(sent['path'])
    assert parts.path == '/h/google_storage/storage/v1/b/docs/o'
    assert 'prefix=data%2Fa%2F' in parts.query and 'maxResults=10' in parts.query
    assert (sent['headers'][CREDENTIAL_HEADER], sent['headers'][ENGINE_HEADER]) == (LABEL, ENGINE_TOKEN)
    # No key and no token of Google's: the proxy writes the connection's own
    assert 'authorization' not in sent['headers']


@pytest.mark.parametrize(
    'name, escaped, body',
    [('a/b.txt', 'data%2Fa%2Fb.txt', b'hello'), ('100%.csv', 'data%2F100%25.csv', b'1,2,3')],
)
def test_a_download_names_one_generation_and_never_follows_the_absolute_media_link(
    gcs, monkeypatch, name, escaped, body
):
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            instance = _instance(gcs, iglobal)
            answer = instance.download_file({'file_name': name})
        finally:
            iglobal.endGlobal()

    assert answer['success'] is True and answer['size'] == len(body)
    assert instance.files.data[answer['path']] == body
    metadata, media = upstream.requests
    # The object's name is one segment, its "/" and "%" escaped, as the SDK always sent it
    assert urlsplit(metadata['path']).path == f'/h/google_storage/storage/v1/b/docs/o/{escaped}'
    parts = urlsplit(media['path'])
    assert parts.path == f'/h/google_storage/download/storage/v1/b/docs/o/{escaped}'
    assert 'alt=media' in parts.query and f'generation={GENERATION}' in parts.query
    assert media['headers'][CREDENTIAL_HEADER] == LABEL


def test_an_object_over_the_cap_is_refused_before_its_bytes_are_asked_for(gcs, monkeypatch):
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            answer = _instance(gcs, iglobal, maxDownloadBytes=10).download_file({'file_name': 'big.bin'})
        finally:
            iglobal.endGlobal()

    assert 'exceeds maxDownloadBytes (10)' in answer['error']
    assert len(upstream.requests) == 1


def test_a_bucket_the_connection_does_not_list_names_the_proxys_reason(gcs, monkeypatch):
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            listed = _instance(gcs, iglobal, bucketName='other').list_files({})
            downloaded = _instance(gcs, iglobal, bucketName='other').download_file({'file_name': 'a.txt'})
        finally:
            iglobal.endGlobal()

    sentence = 'The google_storage connection does not list "other": name one it lists, or ask its owner to add it'
    assert listed == [f'Failed to list files: {sentence}']
    assert downloaded == {'error': f'Failed to download file: {sentence}'}
    # Refused once each: a refusal is never retried
    assert len(upstream.requests) == 2


def test_a_request_off_the_proxy_is_never_sent(gcs, monkeypatch):
    from ai.egress.sdk import OffProxyRequest

    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            with pytest.raises(OffProxyRequest, match='storage.googleapis.com'):
                iglobal.session.get('https://storage.googleapis.com/download/storage/v1/b/docs/o/x?alt=media')
        finally:
            iglobal.endGlobal()
    assert upstream.requests == []


@pytest.mark.parametrize('variable', ['STORAGE_EMULATOR_HOST', 'API_ENDPOINT_OVERRIDE'])
def test_an_emulator_variable_is_named_at_start_and_never_reroutes_the_node(gcs, monkeypatch, variable):
    monkeypatch.setenv(variable, 'http://127.0.0.1:4443')
    with _CloudStorage() as upstream:
        iglobal = _begun(gcs, monkeypatch, upstream.url)
        try:
            assert iglobal.gcs_client()._connection.API_BASE_URL == upstream.url
            assert _instance(gcs, iglobal).list_files({'prefix': 'a/'}) == ['data/a/b.txt']
        finally:
            iglobal.endGlobal()

    assert len(iglobal.warned) == 1
    assert variable in iglobal.warned[0] and 'http://127.0.0.1:4443' in iglobal.warned[0]
    assert 'Agent Connections' in iglobal.warned[0]
    assert len(upstream.requests) == 1
