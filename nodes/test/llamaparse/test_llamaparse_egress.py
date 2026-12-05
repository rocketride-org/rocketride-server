# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The LlamaParse node reaches LlamaParse through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``llamaparse`` credential and no key, so its
config holds none. Each parse configuration's client is built with
``base_url=<the connection's URL>`` and ``api_key=<placeholder>``
(``parser.llama_parse_args``), and each document parses on a copy of it whose
``custom_client`` is an httpx client of that request's own, on the connection
(``ai.egress.client.async_http_client``), opened on the worker's event loop
and closed on it.

Each test that parses runs twice: over a stand-in SDK, and over the installed
llama-cloud-services 0.6.94 (skipped where the engine has none). The stand-in
makes the parse's three calls as 0.6.94 makes them (parse/base.py
``JOB_UPLOAD_ROUTE``, ``JOB_STATUS_ROUTE``, ``JOB_RESULT_URL`` and the
``aclient`` property: the client's base URL, ``Authorization: Bearer
<api_key>`` and timeout set from the fields), and swallows a failed request
into an empty result as ``ignore_errors`` (on by default) does. Both run
against a stand-in proxy on a local port.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.metadata
import json
import sys
import threading
from collections import OrderedDict
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Dict, List

import httpx
import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.process import ProcessApi

from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llamaparse'

#: The connection's path at the proxy: the type's name (it has no clientBase; the SDK's routes carry /api/parsing).
_BASE = '/h/llamaparse'

#: The SDK version whose calls and fields the node was converted against.
_SDK_VERSION = '0.6.94'

#: Every package the node pins (requirements.txt), at the version the conversion was verified on.
_PINNED = {'llama-parse': _SDK_VERSION, 'llama-cloud-services': _SDK_VERSION, 'llama-cloud': '0.1.46'}

#: A value for every option of the advanced block that is or may hold a secret (options.SECRET_OPTIONS).
_SECRETS = {
    'vendor_multimodal_api_key': 'sk-vendor-0123456789abcdef',  # gitleaks:allow
    'gpt4o_api_key': 'sk-gpt4o-0123456789abcdef',  # gitleaks:allow
    'azure_openai_key': 'azure0123456789abcdef0123456789',
    'azure_openai_endpoint': 'https://mine.openai.azure.com',
    'webhook_url': 'https://hook.example/done?token=hook0123456789',
    'http_proxy': 'http://user:proxy0123@proxy.example:3128',
    'output_s3_path_prefix': 's3://bucket-name/out/',
}

#: What the stand-in proxy answers each call with, by the path's last segment.
_REPLIES = {
    'upload': {'id': 'job-1'},
    'job-1': {'id': 'job-1', 'status': 'SUCCESS'},
    'text': {'text': 'Revenue grew.'},
}


# =============================================================================
# Stand-ins
# =============================================================================


class _LlamaParse:
    """Stands in for llama-cloud-services 0.6.94's ``LlamaParse``: the fields the node sets, and the parse's calls."""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.api_key = kwargs['api_key']
        self.base_url = kwargs['base_url']
        self.custom_client = kwargs.get('custom_client')
        self.ignore_errors = kwargs.get('ignore_errors', True)
        self.max_timeout = kwargs.get('max_timeout', 2000)
        self.job_timeout_in_seconds = kwargs.get('job_timeout_in_seconds')
        self.max_pages = kwargs.get('max_pages')
        #: The httpx client each load sent through, in order
        self.sent_through: List[Any] = []

    def load_data(self, file_path: Any, extra_info: Any = None) -> Any:
        """The SDK's ``load_data``: the async parse run on the thread's current event loop."""
        return asyncio.get_event_loop().run_until_complete(self._aload_data(file_path, extra_info))

    async def _aload_data(self, data: bytes, extra_info: Dict[str, Any]) -> Any:
        # The aclient property: the custom client (or a new one) aimed and keyed from the fields
        client = self.custom_client or httpx.AsyncClient()
        client.base_url = self.base_url
        client.headers['Authorization'] = f'Bearer {self.api_key}'
        client.timeout = self.max_timeout
        self.sent_through.append(client)
        try:
            files = {'file': (extra_info['file_name'], data, 'application/pdf')}
            upload = await client.post('/api/parsing/upload', files=files, data={'from_python_package': True})
            # The SDK's own error for a refused upload carries LlamaParse's answer whole
            if not upload.is_success:
                raise Exception(f'Failed to parse the file: {upload.text}')
            job_id = upload.json()['id']
            status = await client.get(f'/api/parsing/job/{job_id}')
            status.raise_for_status()
            result = await client.get(f'/api/parsing/job/{job_id}/result/text')
            return [SimpleNamespace(text=result.json()['text'], metadata=dict(extra_info))]
        except Exception:
            # ignore_errors: the SDK prints the failure and hands back no documents
            if self.ignore_errors:
                return []
            raise


class _Upstream:
    """A local HTTP server standing in for the proxy in front of LlamaParse: records each request, answers by path."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        # Answers in place of the defaults, by the path's last segment: (status, headers, JSON body)
        self.answers: Dict[str, Any] = {}

    def __enter__(self) -> '_Upstream':
        upstream = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self, method: str) -> None:
                length = int(self.headers.get('content-length') or 0)
                upstream.requests.append(
                    {
                        'method': method,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'raw': self.rfile.read(length) if length else b'',
                    }
                )
                last = self.path.split('?', 1)[0].rsplit('/', 1)[-1]
                status, extra, reply = upstream.answers.get(last) or (200, {}, _REPLIES.get(last, {}))
                data = json.dumps(reply).encode()
                self.send_response(status)
                for name, value in extra.items():
                    self.send_header(name, value)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                self._answer('GET')

            def do_POST(self) -> None:  # noqa: N802 (http.server's name)
                self._answer('POST')

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        _process().thread(self._httpd.serve_forever, daemon=True)
        return self

    def __exit__(self, *exc: Any) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def _process() -> ProcessApi:
    """The IGlobal's process API, as the parser uses it: a started thread, a new event loop."""
    return ProcessApi('nodes.llamaparse')


def _installed_llama_parse() -> Any:
    """
    The installed SDK's ``LlamaParse`` at the verified version.

    A pinned package that is absent skips the test, as every node test does
    for a package the node installs itself. One installed at another version
    fails it: the node's calls and allow list were read from the pinned
    version, so a mismatch is a pin to raise or an engine to fix, never a
    reason to stop checking.
    """
    for package, pinned in _PINNED.items():
        try:
            version = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            pytest.skip(f'{package} {pinned} is not installed in this engine')
        if version != pinned:
            pytest.fail(f'{package} {version} is installed in this engine; the node pins and was verified on {pinned}')
    return importlib.import_module('llama_parse').LlamaParse


@pytest.fixture
def parser_module(monkeypatch):
    """The node's parser module, imported afresh with ``depends`` a no-op (no package is fetched)."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in ('nodes.llamaparse.parser', 'nodes.llamaparse.options'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return importlib.import_module('nodes.llamaparse.parser')


@pytest.fixture(params=['stand-in', f'llama-cloud-services-{_SDK_VERSION}'])
def sdk(request):
    """The ``LlamaParse`` class a parse runs on: the stand-in, then the installed SDK."""
    if request.param == 'stand-in':
        return _LlamaParse
    return _installed_llama_parse()


def _parser(module, sdk_class, upstream: _Upstream, settings=None):
    """A parser for ``settings`` on the stand-in proxy's connection, its client built as the IGlobal builds it."""
    settings = dict(settings or {})
    credential = egress_credential(upstream.url(_BASE))
    client = sdk_class(**module.llama_parse_args(settings, credential))
    return module.Parser('llamaparse', settings, client, _process(), credential)


def _through_the_proxy(request: Dict[str, Any], method: str, path: str) -> None:
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert (request['method'], request['path']) == (method, f'{_BASE}{path}')
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_llamaparse_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'llamaparse'}
    # No field holds a key (the Advanced block's description names api_key, as an option it refuses)
    declared = {
        *service['propertyDefinitions'],
        *(p.get('name', '') for p in service['properties'] if isinstance(p, dict)),
    }
    declared |= {p for p in service['properties'] if isinstance(p, str)}
    assert not [name for name in declared if name.split('.')[-1] == 'api_key']
    # No property reads an account variable any more
    assert all('env' not in definition for definition in service['propertyDefinitions'].values())
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'api_key' in service['legacy']['dropped']


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('llamaparse')
    assert schema is not None, 'llamaparse is not registered with the engine'
    with pytest.raises(ConfigError, match='api_key'):
        resolveConfig(schema, {'api_key': 'llx-REAL-llamaparse-key'})


def test_the_sdk_is_pinned_to_the_verified_version():
    pins = (NODE / 'requirements.txt').read_text(encoding='utf-8').split()
    # llama-parse re-exports llama-cloud-services' LlamaParse, which pins llama-cloud exactly
    assert pins[:3] == [f'llama-parse=={_SDK_VERSION}', f'llama-cloud-services=={_SDK_VERSION}', 'llama-cloud==0.1.46']


def test_no_node_module_reads_the_environment():
    """The SDK's own defaults (LLAMA_CLOUD_API_KEY, LLAMA_CLOUD_BASE_URL) are never reached, and the node reads none."""
    for name in ('IGlobal.py', 'IInstance.py', 'IValidator.py', 'options.py', 'parser.py'):
        source = (NODE / name).read_text(encoding='utf-8')
        assert 'os.environ' not in source and 'getenv' not in source and 'dotenv' not in source, name


# =============================================================================
# The client's arguments
# =============================================================================


def test_every_client_is_built_on_the_connection_with_the_placeholder_key(parser_module):
    credential = egress_credential('http://127.0.0.1:7480/h/llamaparse')

    simple = parser_module.llama_parse_args({'parse_mode': 'cost_effective'}, credential)
    advanced = parser_module.llama_parse_args(
        {'configMode': 'advanced', 'advanced_config': '{"premium_mode": true, "max_pages": 3}'}, credential
    )

    # The base URL and the key are always passed, so the SDK reads neither from the environment, and
    # the update check is off, so nothing calls PyPI
    assert simple == {
        'verbose': False,
        'api_key': PLACEHOLDER_KEY,
        'base_url': 'http://127.0.0.1:7480/h/llamaparse',
        'check_for_updates': False,
        'parse_mode': 'parse_page_with_llm',
    }
    assert advanced == {
        'verbose': False,
        'api_key': PLACEHOLDER_KEY,
        'base_url': 'http://127.0.0.1:7480/h/llamaparse',
        'check_for_updates': False,
        'premium_mode': True,
        'max_pages': 3,
    }


def test_the_options_llamaparse_itself_acts_on_are_passed_secrets_among_them(parser_module):
    """The keys, endpoint, webhook, proxy and bucket LlamaParse takes for the job stay allowed, each a secret."""
    block = json.dumps(_SECRETS)
    args = parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    assert {name: args[name] for name in _SECRETS} == _SECRETS
    # Every one of them is in the set the node never logs or quotes a value of
    options = importlib.import_module('nodes.llamaparse.options')
    assert set(_SECRETS) == set(options.SECRET_OPTIONS)


@pytest.mark.parametrize('option', ['api_key', 'custom_client', 'check_for_updates', 'not_a_llamaparse_option'])
def test_an_advanced_block_that_sets_the_key_a_client_option_or_an_unknown_name_is_refused(parser_module, option):
    block = json.dumps(
        {
            'parse_mode': 'parse_page_with_llm',
            'vendor_multimodal_api_key': 'sk-vendor-secret',
            option: 'https://user:hunter2@elsewhere.example/x',
        }
    )
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    message = str(refused.value)
    assert message.startswith('LlamaParse: advanced configuration sets ') and option in message
    assert 'remove it' in message
    # No value is ever named, the refused option's or another option's secret: either may be one
    assert 'hunter2' not in message and 'elsewhere' not in message and 'sk-vendor-secret' not in message


def test_an_unknown_option_is_named_against_the_pinned_sdk(parser_module):
    block = json.dumps({'a_newer_option': True})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    assert str(refused.value) == (
        'LlamaParse: advanced configuration sets a_newer_option, which is not a LlamaParse option in '
        'llama-cloud-services 0.6.94 (the version this node pins); remove it'
    )


def test_a_value_the_client_refuses_is_named_by_its_option_never_its_value(parser_module):
    """The SDK's validation error quotes the value; the node's sentence names the option alone."""

    class _ValidationError(ValueError):
        def errors(self):
            return [{'loc': ('vendor_multimodal_api_key',), 'input': ['sk-vendor-secret']}, {'loc': ('max_pages',)}]

        def __str__(self):
            return "input_value=['sk-vendor-secret']"

    sentence = parser_module.refused_values(_ValidationError())

    assert sentence == (
        'the advanced configuration gives vendor_multimodal_api_key, max_pages a value LlamaParse does not take; '
        'correct it'
    )
    assert parser_module.refused_values(TypeError('sk-vendor-secret')) == (
        'the LlamaParse client could not be built (TypeError)'
    )


@pytest.mark.parametrize(
    'base_url, region',
    [
        ('https://api.cloud.eu.llamaindex.ai', 'Europe (EU)'),
        ('https://API.cloud.eu.llamaindex.ai/', 'Europe (EU)'),
        ('https://api.cloud.llamaindex.ai', 'North America'),
    ],
)
def test_a_base_url_on_llamaparses_own_host_names_the_region_to_choose(parser_module, base_url, region):
    block = json.dumps({'base_url': base_url})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    message = str(refused.value)
    assert f'choose a LlamaParse connection for the {region} region' in message
    assert 'remove base_url' in message and 'llamaindex.ai' not in message.lower()


@pytest.mark.parametrize(
    'base_url',
    [
        'https://parse.example.com',
        'http://localhost:8080',
        'https://user:hunter2@llamacloud.internal',
        'not a url',
        'https://api.cloud.llamaindex.ai.evil',
    ],
)
def test_a_base_url_anywhere_else_names_the_connections_custom_endpoint_without_naming_it(parser_module, base_url):
    """A self-hosted or BYOC LlamaCloud is the connection's Custom endpoint, never the node's config."""
    block = json.dumps({'base_url': base_url})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    message = str(refused.value)
    assert "set that address as the Custom endpoint of the node's LlamaParse connection" in message
    assert 'remove base_url' in message
    assert base_url not in message


def test_every_refused_option_is_named_once_in_one_refusal(parser_module):
    block = json.dumps({'custom_client': 'x', 'max_pages': 2, 'bogus': 1})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, egress_credential())

    message = str(refused.value)
    assert message.count('custom_client') == 1 and message.count('bogus') == 1 and 'max_pages' not in message


def test_the_allow_list_is_the_installed_sdks_own_fields_less_the_refused_ones():
    """Every option allowed is a field of 0.6.94's LlamaParse, and every field of it is allowed or refused."""
    llama_parse = _installed_llama_parse()
    options = importlib.import_module('nodes.llamaparse.options')
    fields = set(llama_parse.model_fields)
    # Its own fields, less the reader base class's (llama-index-core's, not read for this conversion)
    base = next(cls for cls in llama_parse.__mro__[1:] if hasattr(cls, 'model_fields'))
    own = fields - set(base.model_fields)

    # The deprecated spelling is mapped by the SDK's own validator, not a field
    assert options.ALLOWED_OPTIONS - {'guess_xlsx_sheet_names'} <= fields
    assert own <= options.ALLOWED_OPTIONS | set(options.REFUSED_OPTIONS) | {options.BASE_URL}
    assert not options.ALLOWED_OPTIONS & (set(options.REFUSED_OPTIONS) | {options.BASE_URL})


# =============================================================================
# The parse, through a stand-in proxy
# =============================================================================


def test_a_parse_uploads_polls_and_reads_its_result_at_the_connections_url_with_no_key(parser_module, sdk):
    document = b'%PDF-1.7 ' + b'x' * 200_000
    with _Upstream() as upstream:
        parser = _parser(parser_module, sdk, upstream)
        result = parser.parse(document, 'report.pdf')

    assert result['text'] == 'Revenue grew.'
    upload, status, answer = upstream.requests
    _through_the_proxy(upload, 'POST', '/api/parsing/upload')
    _through_the_proxy(status, 'GET', '/api/parsing/job/job-1')
    _through_the_proxy(answer, 'GET', '/api/parsing/job/job-1/result/text')

    # The document went up whole, as a multipart file part named as the node named it
    content_type = upload['headers']['content-type']
    assert content_type.startswith('multipart/form-data; boundary=')
    message = BytesParser().parsebytes(f'Content-Type: {content_type}\r\n\r\n'.encode() + upload['raw'])
    (part,) = [part for part in message.get_payload() if part.get_param('name', header='content-disposition') == 'file']
    assert part.get_filename() == 'report.pdf'
    assert part.get_payload(decode=True) == document


def test_each_request_sends_through_its_own_client_and_closes_it(parser_module):
    with _Upstream() as upstream:
        parser = _parser(parser_module, _LlamaParse, upstream)
        parser.parse(b'%PDF-1.7 a', 'a.pdf')
        parser.parse(b'%PDF-1.7 b', 'b.pdf')

    # Each request's copy sent through a client of its own, closed when its worker ended (the copies
    # share the stand-in's record); the cached client was never given one
    cached = parser._llama_parse
    first, second = cached.sent_through
    assert first is not second and first.is_closed and second.is_closed
    assert cached.custom_client is None
    assert len(upstream.requests) == 6


def test_a_key_llamaparse_refuses_fails_the_parse_naming_the_connection(parser_module, sdk):
    with _Upstream() as upstream:
        upstream.answers['upload'] = (401, {}, {'detail': 'Invalid API key llx-...'})
        parser = _parser(parser_module, sdk, upstream)
        with pytest.raises(parser_module.LlamaParseRefused) as refused:
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert str(refused.value) == (
        'LlamaParse: LlamaParse refused the key: check the connection chosen for this node in Agent Connections'
    )
    # Not retried: the retry of an empty result would only be refused again
    assert len(upstream.requests) == 1


def test_a_parse_the_egress_proxy_refuses_fails_with_the_proxys_reason(parser_module, sdk):
    refusal = {'error': 'request_not_allowed', 'message': 'the llamaparse connection does not allow this request'}
    with _Upstream() as upstream:
        upstream.answers['upload'] = (403, {'x-rr-proxy': 'refused'}, refusal)
        parser = _parser(parser_module, sdk, upstream)
        with pytest.raises(parser_module.LlamaParseRefused) as refused:
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert str(refused.value) == (
        'LlamaParse request refused by the egress proxy: the llamaparse connection does not allow this request'
    )
    # The proxy's own address never reaches the message
    assert '127.0.0.1' not in str(refused.value) and _BASE not in str(refused.value)


def test_a_refusal_is_named_when_the_sdk_raises_too(parser_module, sdk):
    """With ignore_errors off the SDK raises its own error; the node names the refusal, the SDK's text in the cause."""
    settings = {'configMode': 'advanced', 'advanced_config': '{"ignore_errors": false}'}
    with _Upstream() as upstream:
        upstream.answers['upload'] = (401, {}, {'detail': 'Invalid API key'})
        parser = _parser(parser_module, sdk, upstream, settings)
        with pytest.raises(parser_module.LlamaParseRefused, match='refused the key') as refused:
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert refused.value.__cause__ is not None


def test_a_failure_that_is_no_refusal_is_still_an_empty_result(parser_module):
    with _Upstream() as upstream:
        upstream.answers['upload'] = (500, {}, {'detail': 'boom'})
        parser = _parser(parser_module, _LlamaParse, upstream)
        result = parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert result['text'] == ''


# =============================================================================
# The instance fails the object with the refusal, and writes nothing for it
# =============================================================================


class _Lanes:
    """Every lane listened to; records what is written."""

    def __init__(self) -> None:
        self.written: List[Any] = []

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        return True

    def writeText(self, text):  # noqa: N802 (engine method name)
        self.written.append(text)

    def writeDocuments(self, documents):  # noqa: N802 (engine method name)
        self.written.append(documents)

    def writeTable(self, table):  # noqa: N802 (engine method name)
        self.written.append(table)


@pytest.mark.parametrize('path', ['tag lane', 'close'])
def test_a_refused_parse_fails_the_object_and_writes_nothing(parser_module, path):
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    codes: List[str] = []
    with _Upstream() as upstream:
        upstream.answers['upload'] = (401, {}, {'detail': 'Invalid API key'})
        instance = instance_module.IInstance()
        instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
        instance._call_parser = _parser(parser_module, _LlamaParse, upstream)
        instance.instance = _Lanes()
        instance.open(SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False, completionCode=codes.append))
        if path == 'tag lane':
            instance._process_document(document_data=b'%PDF-1.7 a', mime_type='application/pdf')
        else:
            instance._document_data = b'%PDF-1.7 a'
            instance.close()

    assert codes == [parser_module.KEY_REFUSED]
    assert instance.instance.written == []


class _TextLanes(_Lanes):
    """The text and table lanes listened to (a document needs the engine's object to build its metadata)."""

    def hasListener(self, lane):  # noqa: N802 (engine method name)
        return lane in ('text', 'table')


class _Settings(dict):
    """A call's resolved settings as the IGlobal reads them: the values, and the node's provider."""

    node = SimpleNamespace(provider='llamaparse')


def _logged(monkeypatch, *modules) -> List[str]:
    """Every debug line the given node modules write, from here on."""
    lines: List[str] = []
    for module in modules:
        monkeypatch.setattr(module, 'debug', lambda text: lines.append(str(text)))
    return lines


def test_no_log_line_or_lane_holds_a_value_of_the_blocks_secrets(parser_module, monkeypatch):
    """
    A job LlamaParse refuses with a 422 echoing the submitted webhook URL and key, the SDK raising its answer.

    The client's arguments are logged by name, the SDK's error only sanitized,
    and the text lane carries the empty-result note, never the error's body.
    """
    # The SDK the IGlobal imports is the stand-in, so the IGlobal's own log line of the arguments runs too
    sdk_module = ModuleType('llama_parse')
    sdk_module.LlamaParse = _LlamaParse
    monkeypatch.setitem(sys.modules, 'llama_parse', sdk_module)
    global_module = importlib.import_module('nodes.llamaparse.IGlobal')
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    lines = _logged(monkeypatch, parser_module, global_module, instance_module)

    block = dict(_SECRETS, ignore_errors=False)
    settings = _Settings(configMode='advanced', advanced_config=json.dumps(block))
    echo = {
        'detail': f'webhook_url {_SECRETS["webhook_url"]} did not answer; '
        f'vendor_multimodal_api_key {_SECRETS["vendor_multimodal_api_key"]} was refused'
    }
    codes: List[str] = []
    with _Upstream() as upstream:
        upstream.answers['upload'] = (422, {}, echo)
        owner = SimpleNamespace(
            _credential=egress_credential(upstream.url(_BASE)),
            _cacheLock=threading.Lock(),
            _parsers=OrderedDict(),
            process=_process(),
        )
        instance = instance_module.IInstance()
        instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
        instance._call_parser = global_module.IGlobal.parser_for(owner, settings)
        instance.instance = _TextLanes()
        instance.open(SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False, completionCode=codes.append))
        instance._process_document(document_data=b'%PDF-1.7 a', mime_type='application/pdf')

    # The SDK's error reached the log, sanitized: its words are there, its URL and key are not
    assert any('Failed to parse the file' in line and '<url>' in line for line in lines)
    written = json.dumps([str(item) for item in instance.instance.written])
    for name, value in _SECRETS.items():
        assert all(value not in line for line in lines), name
        assert value not in written, name
    assert 'hook0123456789' not in ''.join(lines) and 'proxy0123' not in ''.join(lines)
    # The text lane holds the empty-result note, never the error's body
    assert 'Failed to parse' not in written and 'did not answer' not in written
    assert codes == []


def test_an_error_while_handling_a_document_fails_it_with_a_fixed_sentence_and_writes_nothing(
    parser_module, monkeypatch
):
    """An error raised past the parse fails the object; its body, which may echo a submitted value, is no content."""
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    lines = _logged(monkeypatch, instance_module)
    body = '{"detail": "webhook_url https://hook.example/done?token=hook0123456789 is not reachable"}'

    class _Failing:
        """A parser whose parse raises the SDK's error, its answer in it."""

        def parse(self, file_data, file_name=None):
            """Raise as the SDK raises a refused job."""
            raise RuntimeError(f'Failed to parse the file: {body}')

    codes: List[str] = []
    instance = instance_module.IInstance()
    instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
    instance._call_parser = _Failing()
    instance.instance = _Lanes()
    instance.open(SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False, completionCode=codes.append))
    instance._process_document(document_data=b'%PDF-1.7 a', mime_type='application/pdf')

    (code,) = codes
    assert code.startswith('LlamaParse: the document could not be parsed (RuntimeError): Failed to parse the file: ')
    assert 'webhook_url <url> is not reachable' in code
    assert instance.instance.written == []
    for text in [code, *lines]:
        assert 'hook.example' not in text and 'hook0123456789' not in text
    # The traceback is still logged, as its frames: the error's own line, the provider's text, is not in it
    (frames,) = [line for line in lines if 'Full traceback' in line]
    assert '_process_document' in frames and 'RuntimeError:' not in frames


# =============================================================================
# Saving the node checks the block locally and leaves the process for nothing (R418)
# =============================================================================


def test_the_validator_imports_no_sdk_and_installs_nothing():
    for name in ('IValidator.py', 'options.py'):
        tree = ast.parse((NODE / name).read_text(encoding='utf-8'))
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not imported & {'llama_parse', 'llama_cloud_services', 'depends', 'httpx', 'requests'}, name
