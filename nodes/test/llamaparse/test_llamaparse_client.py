# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The LlamaParse node reaches LlamaParse with the key of its connection, fetched when the pipeline starts.

The node's service declares a ``llamaparse`` credential and no key, so its
config holds none. Each parse configuration's client is built with
``base_url=<the connection's API base>`` and ``api_key=<its key>``
(``parser.llama_parse_args``), and each document parses on a copy of it whose
``custom_client`` is an httpx client of that request's own, opened on the
worker's event loop and closed on it.

Each test that parses runs twice: over a stand-in SDK, and over the installed
llama-cloud-services 0.6.94 (skipped where the engine has none). The stand-in
makes the parse's three calls as 0.6.94 makes them (parse/base.py
``JOB_UPLOAD_ROUTE``, ``JOB_STATUS_ROUTE``, ``JOB_RESULT_URL`` and the
``aclient`` property: the client's base URL, ``Authorization: Bearer
<api_key>`` and timeout set from the fields), and swallows a failed request
into an empty result as ``ignore_errors`` (on by default) does. Both run
against a stand-in LlamaParse on a local port.
"""

from __future__ import annotations

import ast
import asyncio
import importlib
import importlib.metadata
import json
import sys
import threading
import time
from collections import OrderedDict
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FunctionType, ModuleType, SimpleNamespace
from typing import Any, Dict, List

import httpx
import pytest
import rocketlib
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.process import ProcessApi
from rocketlib.testing.credentials import CredentialRefused, StandInServer

from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llamaparse'

#: The path of the stand-in's API base (the SDK's routes carry /api/parsing).
_BASE = '/llamaparse'
#: The key of the node's LlamaParse connection.
_KEY = 'llx-test-key'
#: An API base for the tests that build arguments only.
_URL = 'http://127.0.0.1:7480/llamaparse'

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

#: What the stand-in answers each call with, by the path's last segment.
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


class _PollingLlamaParse(_LlamaParse):
    """
    The stand-in, polling the job's status as 0.6.94's ``_get_job_result`` does.

    A status answer that is not 2xx is an ``httpx.HTTPStatusError`` the loop
    catches and polls again after, until ``max_timeout`` has passed.
    """

    async def _aload_data(self, data: bytes, extra_info: Dict[str, Any]) -> Any:
        client = self.custom_client or httpx.AsyncClient()
        client.base_url = self.base_url
        client.headers['Authorization'] = f'Bearer {self.api_key}'
        try:
            files = {'file': (extra_info['file_name'], data, 'application/pdf')}
            upload = await client.post('/api/parsing/upload', files=files)
            upload.raise_for_status()
            job_id = upload.json()['id']
            start = time.monotonic()
            while True:
                await asyncio.sleep(self.kwargs.get('check_interval', 1))
                try:
                    status = await client.get(f'/api/parsing/job/{job_id}')
                    status.raise_for_status()
                    break
                except httpx.HTTPStatusError as err:
                    if time.monotonic() - start > self.max_timeout:
                        raise Exception(f'Timeout while parsing the file: {job_id}') from err
            result = await client.get(f'/api/parsing/job/{job_id}/result/text')
            return [SimpleNamespace(text=result.json()['text'], metadata=dict(extra_info))]
        except Exception:
            if self.ignore_errors:
                return []
            raise


class _SegmentingLlamaParse(_LlamaParse):
    """
    The stand-in, parsing each page of ``target_pages`` as a job of its own and keeping the text of those that answered.

    0.6.94 fails the whole parse when one segment's request raises
    (``_aload_data`` catches it for all of them); an SDK that skipped a failed
    segment instead would hand back the others' text, and this one does.
    """

    async def _aload_data(self, data: bytes, extra_info: Dict[str, Any]) -> Any:
        texts: List[str] = []
        for page in str(self.kwargs['target_pages']).split(','):
            try:
                (document,) = await _LlamaParse._aload_data(self, data, dict(extra_info, page=page))
                texts.append(document.text)
            except Exception:
                # The segment's failure skipped, as ignore_errors skips a failed job
                continue
        return [SimpleNamespace(text='\n'.join(texts), metadata=dict(extra_info))] if texts else []


def _report(error: BaseException) -> None:
    """0.6.94's print of a failed parse (parse/base.py ``_aload_data``), run with the SDK module's globals."""
    print("Error while parsing the file '<bytes/buffer>':", error)


def _printing_sdk(monkeypatch) -> ModuleType:
    """
    The SDK's module that prints a failed parse, installed where the node finds it (``llama_cloud_services.parse.base``).

    Its ``report`` looks ``print`` up in that module first, as the SDK's own
    code does, so the node's ``print`` there is the one it calls.
    """
    base = ModuleType('llama_cloud_services.parse.base')
    base.report = FunctionType(_report.__code__, base.__dict__)
    parse = ModuleType('llama_cloud_services.parse')
    parse.base = base
    package = ModuleType('llama_cloud_services')
    package.parse = parse
    for module in (package, parse, base):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    return base


class _PrintingLlamaParse(_LlamaParse):
    """The stand-in, printing a failed parse from the SDK's module before it swallows it, as 0.6.94 does."""

    async def _aload_data(self, data: bytes, extra_info: Dict[str, Any]) -> Any:
        swallow, self.ignore_errors = self.ignore_errors, False
        try:
            return await super()._aload_data(data, extra_info)
        except Exception as e:
            sys.modules['llama_cloud_services.parse.base'].report(e)
            if swallow:
                return []
            raise
        finally:
            self.ignore_errors = swallow


class _Upstream:
    """A local HTTP server standing in for LlamaParse: records each request, answers by path."""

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
                answer = upstream.answers.get(last)
                # A list answers its calls in turn, its last answer every call after
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                status, extra, reply = answer or (200, {}, _REPLIES.get(last, {}))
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
    """The IGlobal's process API, as the parser uses it: a started thread, a new event loop.

    No node type is named: the parser takes no engine pool, and the name is
    never an argument (R389, a node global's own comes from rocketlib).
    """
    return ProcessApi()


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
    """A parser for ``settings`` on the stand-in, its client built as the IGlobal builds it."""
    settings = dict(settings or {})
    client = sdk_class(**module.llama_parse_args(settings, _KEY, upstream.url(_BASE)))
    return module.Parser('llamaparse', settings, client, _process())


def _direct(request: Dict[str, Any], method: str, path: str) -> None:
    """One request reached the connection's API base with the connection's key."""
    assert (request['method'], request['path']) == (method, f'{_BASE}{path}')
    assert request['headers']['authorization'] == f'Bearer {_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_llamaparse_credential_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert {k: v for k, v in service['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'llamaparse',
        'properties': [
            'llamaparse.apikey',
            'llamaparse.region',
            'llamaparse.customEndpoint',
            'llamaparse.caCertificate',
        ],
    }
    # No field holds a key (the Advanced block's description names api_key, as an option it refuses)
    declared = {
        *service['propertyDefinitions'],
        *(p.get('name', '') for p in service['properties'] if isinstance(p, dict)),
    }
    declared |= {p for p in service['properties'] if isinstance(p, str)}
    assert not [name for name in declared if name.split('.')[-1] == 'api_key']
    # No property reads an account variable any more
    assert all('env' not in definition for definition in service['propertyDefinitions'].values())
    # The old-format section is gone: no pipeline is converted any more
    assert 'legacy' not in service


def test_the_config_holds_no_key():
    schema = rocketlib.getServiceSchema('rocketride.llamaparse')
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


def test_every_client_is_built_on_the_connection_with_its_key(parser_module):
    simple = parser_module.llama_parse_args({'parse_mode': 'cost_effective'}, _KEY, _URL)
    advanced = parser_module.llama_parse_args(
        {'configMode': 'advanced', 'advanced_config': '{"premium_mode": true, "max_pages": 3}'}, _KEY, _URL
    )

    # The base URL and the key are always passed, so the SDK reads neither from the environment, and
    # the update check is off, so nothing calls PyPI
    assert simple == {
        'verbose': False,
        'api_key': _KEY,
        'base_url': _URL,
        'check_for_updates': False,
        'parse_mode': 'parse_page_with_llm',
    }
    assert advanced == {
        'verbose': False,
        'api_key': _KEY,
        'base_url': _URL,
        'check_for_updates': False,
        'premium_mode': True,
        'max_pages': 3,
    }


def test_the_options_llamaparse_itself_acts_on_are_passed_secrets_among_them(parser_module):
    """The keys, endpoint, webhook, proxy and bucket LlamaParse takes for the job stay allowed, each a secret."""
    block = json.dumps(_SECRETS)
    args = parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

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
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

    message = str(refused.value)
    assert message.startswith('LlamaParse: advanced configuration sets ') and option in message
    assert 'remove it' in message
    # No value is ever named, the refused option's or another option's secret: either may be one
    assert 'hunter2' not in message and 'elsewhere' not in message and 'sk-vendor-secret' not in message


def test_an_unknown_option_is_named_against_the_pinned_sdk(parser_module):
    block = json.dumps({'a_newer_option': True})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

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
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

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
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

    message = str(refused.value)
    assert "set that address as the Custom endpoint of the node's LlamaParse connection" in message
    assert 'remove base_url' in message
    assert base_url not in message


def test_every_refused_option_is_named_once_in_one_refusal(parser_module):
    block = json.dumps({'custom_client': 'x', 'max_pages': 2, 'bogus': 1})
    with pytest.raises(RuntimeError) as refused:
        parser_module.llama_parse_args({'configMode': 'advanced', 'advanced_config': block}, _KEY, _URL)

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
# The parse, on a stand-in LlamaParse
# =============================================================================


def test_a_parse_uploads_polls_and_reads_its_result_at_the_connections_url_with_its_key(parser_module, sdk):
    document = b'%PDF-1.7 ' + b'x' * 200_000
    with _Upstream() as upstream:
        parser = _parser(parser_module, sdk, upstream)
        result = parser.parse(document, 'report.pdf')

    assert result['text'] == 'Revenue grew.'
    upload, status, answer = upstream.requests
    _direct(upload, 'POST', '/api/parsing/upload')
    _direct(status, 'GET', '/api/parsing/job/job-1')
    _direct(answer, 'GET', '/api/parsing/job/job-1/result/text')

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


def test_each_request_client_takes_the_operators_outbound_proxy_and_ca(parser_module, monkeypatch):
    """With the server's outbound setting, each request's client sends through its proxy and trusts its CA."""
    from .._operator_ca import common_names, private_ca
    from .._real_utils import real_utils

    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    ca = private_ca('LlamaParse test operator CA')
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(proxy='http://proxy.corp.example:3128', ca_pem=ca))

    # The keywords each request's client is built with; it is then built without the proxy, so the stand-in
    # upstream on this machine still answers
    built = []
    real = httpx.AsyncClient

    def recording(**kwargs):
        if 'cookies' in kwargs:
            built.append(kwargs)
            kwargs = {key: value for key, value in kwargs.items() if key not in ('proxy', 'verify')}
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'AsyncClient', recording)
    with _Upstream() as upstream:
        parser = _parser(parser_module, _LlamaParse, upstream)
        parser.parse(b'%PDF-1.7 a', 'a.pdf')

    [kwargs] = built
    assert kwargs['trust_env'] is False and kwargs['proxy'] == 'http://proxy.corp.example:3128'
    assert 'LlamaParse test operator CA' in common_names(kwargs['verify'])


def test_each_request_client_trusts_a_custom_endpoints_ca_beside_the_usual_roots_and_is_built_as_before_without_one(
    parser_module, monkeypatch
):
    """A custom endpoint's CA reaches each request's client beside certifi's roots; LlamaParse's own region uses none."""
    from .._operator_ca import common_names, no_operator_ca, private_ca

    ca = private_ca('LlamaParse connection test CA')
    # The CA counts only with a custom endpoint: LlamaParse's own regions hold public certificates
    assert parser_module.api_ca({'customEndpoint': 'https://llama.corp.example', 'caCertificate': ca}) == ca.strip()
    assert parser_module.api_ca({'region': 'eu', 'caCertificate': ca}) == ''

    # No operator CA, so a client with no connection CA is built with httpx's own roots, as before
    no_operator_ca(monkeypatch)
    built = []
    real = httpx.AsyncClient

    def recording(**kwargs):
        if 'cookies' in kwargs:
            built.append(kwargs)
            kwargs = {key: value for key, value in kwargs.items() if key != 'verify'}
        return real(**kwargs)

    monkeypatch.setattr(httpx, 'AsyncClient', recording)
    with _Upstream() as upstream:
        client = _LlamaParse(**parser_module.llama_parse_args({}, _KEY, upstream.url(_BASE)))
        parser_module.Parser('llamaparse', {}, client, _process(), ca).parse(b'%PDF-1.7 a', 'a.pdf')
        parser_module.Parser('llamaparse', {}, client, _process()).parse(b'%PDF-1.7 b', 'b.pdf')

    with_ca, without = built
    trusted = common_names(with_ca['verify'])
    assert 'LlamaParse connection test CA' in trusted and len(trusted) > 1
    assert 'verify' not in without and without['trust_env'] is False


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


def test_a_refusal_is_named_when_the_sdk_raises_too(parser_module, sdk):
    """With ignore_errors off the SDK raises its own error; the node names the refusal, the SDK's text in the cause."""
    settings = {'configMode': 'advanced', 'advanced_config': '{"ignore_errors": false}'}
    with _Upstream() as upstream:
        upstream.answers['upload'] = (401, {}, {'detail': 'Invalid API key'})
        parser = _parser(parser_module, sdk, upstream, settings)
        with pytest.raises(parser_module.LlamaParseRefused, match='refused the key') as refused:
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert refused.value.__cause__ is not None


def test_a_failure_that_is_no_refusal_fails_the_parse_and_is_never_an_empty_result(parser_module):
    """A 500 the SDK swallows into no documents, its retry too, fails the parse: it is no blank document."""
    with _Upstream() as upstream:
        upstream.answers['upload'] = (500, {}, {'detail': 'boom'})
        parser = _parser(parser_module, _LlamaParse, upstream)
        with pytest.raises(parser_module.LlamaParseFailed, match='returned no document'):
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    # The upload and the retry's upload, both answered 500
    assert [request['path'].rsplit('/', 1)[-1] for request in upstream.requests] == ['upload', 'upload']


#: LlamaParse's refusal of a request's key.
_REFUSAL = (403, {}, {'detail': 'Forbidden'})


@pytest.mark.full
def test_a_refused_status_poll_stops_the_parse_at_once(parser_module, sdk):
    """
    The upload is accepted and the job's status refused: the parse fails naming the key after one poll.

    The SDK's status loop polls again after a refused poll until
    ``max_timeout``; the node waits 300 seconds for it, so a refusal the loop
    swallowed would come back as the node's timeout, the reason lost.
    """
    sdk_class = _PollingLlamaParse if sdk is _LlamaParse else sdk
    settings = {'configMode': 'advanced', 'advanced_config': json.dumps({'check_interval': 1, 'max_timeout': 30})}
    with _Upstream() as upstream:
        upstream.answers['job-1'] = _REFUSAL
        parser = _parser(parser_module, sdk_class, upstream, settings)
        started = time.monotonic()
        with pytest.raises(parser_module.LlamaParseRefused) as refused:
            parser.parse(b'%PDF-1.7 a', 'a.pdf')
        elapsed = time.monotonic() - started

    assert str(refused.value) == parser_module.KEY_REFUSED
    # One poll, refused, and nothing after it: no second poll, no result read, no retry of the parse
    polls = [request for request in upstream.requests if request['path'].endswith('/job/job-1')]
    assert len(polls) == 1
    assert [request['method'] for request in upstream.requests] == ['POST', 'GET']
    assert elapsed < 10


def test_a_parse_with_one_refused_segment_fails_though_the_others_brought_text(parser_module, sdk):
    """
    With ``partition_pages`` each segment is a job; one refused fails the parse, whatever the others brought back.

    The stand-in keeps the text of the segments that answered, so the
    refusal is all that tells the parse apart from a whole document.
    """
    sdk_class = _SegmentingLlamaParse if sdk is _LlamaParse else sdk
    block = {'partition_pages': 1, 'target_pages': '0,1', 'num_workers': 1}
    settings = {'configMode': 'advanced', 'advanced_config': json.dumps(block)}
    with _Upstream() as upstream:
        upstream.answers['upload'] = [(200, {}, {'id': 'job-1'}), _REFUSAL]
        parser = _parser(parser_module, sdk_class, upstream, settings)
        with pytest.raises(parser_module.LlamaParseRefused, match='refused the key'):
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    # The first segment was parsed through to its text before the second was refused
    assert [request['path'].rsplit('/', 1)[-1] for request in upstream.requests] == [
        'upload',
        'job-1',
        'text',
        'upload',
    ]


def test_the_sdks_print_of_a_failed_parse_goes_to_the_debug_log_sanitized_never_the_output(
    parser_module, sdk, monkeypatch, capsys
):
    """
    0.6.94 prints a failed parse whatever ``verbose`` is, the error carrying LlamaParse's answer, which echoes the block.

    The print reaches the node's debug log with the SDK's own words and the
    error named by its type; the engine's output gets nothing.
    """
    if sdk is _LlamaParse:
        _printing_sdk(monkeypatch)
        sdk = _PrintingLlamaParse
    lines = _logged(monkeypatch, parser_module)
    settings = {'configMode': 'advanced', 'advanced_config': json.dumps(_SECRETS)}
    echo = {'detail': f'webhook_url {_SECRETS["webhook_url"]} and {_SECRETS["output_s3_path_prefix"]} did not answer'}
    with _Upstream() as upstream:
        upstream.answers['upload'] = (422, {}, echo)
        parser = _parser(parser_module, sdk, upstream, settings)
        capsys.readouterr()
        # The SDK swallowed the failure into no documents, so the parse fails
        with pytest.raises(parser_module.LlamaParseFailed):
            parser.parse(b'%PDF-1.7 a', 'a.pdf')

    assert capsys.readouterr().out == ''
    assert "LlamaParse SDK: Error while parsing the file '<bytes/buffer>': Exception" in lines
    for name, value in _SECRETS.items():
        assert all(value not in line for line in lines), name
    assert all('did not answer' not in line for line in lines)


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

    node = SimpleNamespace(provider='rocketride.llamaparse')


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
    and the object fails with the node's sentence and the error's sanitized
    words; no lane receives anything, the error's body least of all.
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
            _apikey=_KEY,
            _base_url=upstream.url(_BASE),
            _ca_pem='',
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
    # The parse failed: the object fails naming it, its secrets removed, and nothing is written
    assert instance.instance.written == []
    assert len(codes) == 1 and codes[0].startswith('LlamaParse: the document could not be parsed (Exception)')
    for name, value in _SECRETS.items():
        assert value not in codes[0], name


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


# =============================================================================
# The connection
# =============================================================================


def _iglobal(monkeypatch, server):
    """The node's IGlobal on ``server`` (``depends`` a no-op, from ``parser_module``)."""
    iglobal_class = importlib.import_module('nodes.llamaparse.IGlobal').IGlobal
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(iglobal_class, 'server', server)
    return iglobal_class()


def test_the_key_is_fetched_once_and_dropped_at_the_end(parser_module, monkeypatch):
    server = StandInServer({'llamaparse': {'apikey': _KEY, 'region': 'eu'}})
    iglobal = _iglobal(monkeypatch, server)
    iglobal.beginGlobal()

    assert server.fetches == [('llamaparse', ())], 'one fetch, in beginGlobal'
    assert (iglobal._apikey, iglobal._base_url) == (_KEY, 'https://api.cloud.eu.llamaindex.ai')
    iglobal.endGlobal()
    assert iglobal._apikey is None and iglobal._parsers is None


def test_a_refused_fetch_fails_the_start(parser_module, monkeypatch):
    server = StandInServer({'llamaparse': {'apikey': _KEY}})
    server.refuse('llamaparse', 'not_chosen', 'No connection is chosen for this node')
    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        _iglobal(monkeypatch, server).beginGlobal()


@pytest.mark.parametrize(
    ('fields', 'base_url'),
    [
        ({}, 'https://api.cloud.llamaindex.ai'),
        ({'region': 'eu'}, 'https://api.cloud.eu.llamaindex.ai'),
        ({'region': 'eu', 'customEndpoint': 'https://llama.example/'}, 'https://llama.example'),
    ],
)
def test_the_api_base_is_the_custom_endpoint_else_the_regions(parser_module, fields, base_url):
    assert parser_module.api_base(fields) == base_url


def test_the_node_imports_nothing_of_the_egress_proxy():
    for source in NODE.glob('*.py'):
        assert 'ai.credentials' not in source.read_text(encoding='utf-8'), source.name


# =============================================================================
# The log holds sizes and shapes, never the caller's document or instructions
# =============================================================================

#: A string placed in the document's text, its metadata, its structured items and the call's instructions.
_SENTINEL = 'CALLER-DOCUMENT-SENTINEL-41d9'


class _Answering:
    """A LlamaParse client that answers every load with one document carrying the sentinel throughout."""

    max_pages = None

    def load_data(self, file_path: Any, extra_info: Any = None) -> Any:
        """One parsed document: the sentinel in its text, a metadata value and a structured item."""
        metadata = {
            'file_name': 'a.pdf',
            'note': _SENTINEL,
            'structured_data': [{'type': 'text', 'value': _SENTINEL}],
        }
        return [SimpleNamespace(text=f'# Report\n\n{_SENTINEL} revenue grew.', metadata=metadata)]


def test_no_log_line_holds_the_documents_text_metadata_or_the_calls_instructions(parser_module, monkeypatch):
    """
    A parse through the instance logs the text's length, the metadata's key names and the prompt's length only.

    The text, the metadata values, the structured items and the prompt
    fragment are the caller's; each holds the sentinel, and no line does.
    """
    instance_module = importlib.import_module('nodes.llamaparse.IInstance')
    lines = _logged(monkeypatch, parser_module, instance_module)
    settings = {'parse_mode': 'parse_page_with_lvm', 'system_prompt_append': f'Read {_SENTINEL} closely'}

    codes: List[str] = []
    instance = instance_module.IInstance()
    instance.IGlobal = SimpleNamespace(_parserLock=threading.Lock())
    instance._call_parser = parser_module.Parser('llamaparse', settings, _Answering(), _process())
    instance.instance = _TextLanes()
    instance.open(SimpleNamespace(fileName='a.pdf', size=10, objectFailed=False, completionCode=codes.append))
    instance._process_document(document_data=b'%PDF-1.7 a', mime_type='application/pdf')

    # The parse went through: its text reached the lane, which is where the document belongs
    text = f'# Report\n\n{_SENTINEL} revenue grew.'
    assert codes == [] and any(_SENTINEL in str(item) for item in instance.instance.written)
    assert [line for line in lines if _SENTINEL in line] == []
    assert f'Extracted text length: {len(text)} characters' in lines
    assert 'Extracted 1 structured items' in lines
    assert f'    system_prompt_append:           {len(settings["system_prompt_append"])} characters' in lines
    assert any(line.startswith('First document metadata keys:') and "'note'" in line for line in lines)


# =============================================================================
# A parse that outlasts the node's wait is stopped, its client closed
# =============================================================================


class _StuckLlamaParse(_LlamaParse):
    """
    The stand-in, polling a job that never finishes and minding no timeout of its own: an SDK that hangs.

    It handles no error either, so whatever the node does to stop it ends the parse.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        #: The SDK wait each load ran with, in order (shared with the request copies, as ``sent_through`` is)
        self.max_timeouts: List[Any] = []

    async def _aload_data(self, data: bytes, extra_info: Dict[str, Any]) -> Any:
        client = self.custom_client
        client.base_url = self.base_url
        client.headers['Authorization'] = f'Bearer {self.api_key}'
        self.sent_through.append(client)
        self.max_timeouts.append(self.max_timeout)
        await client.post('/api/parsing/upload', files={'file': (extra_info['file_name'], data, 'application/pdf')})
        while True:
            await client.get('/api/parsing/job/job-1')
            await asyncio.sleep(0.01)


class _RecordingProcess(ProcessApi):
    """The process API, keeping each thread it starts, so a test can see whether the worker ended."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: List[threading.Thread] = []

    def thread(self, fn: Any, *args: Any, **kwargs: Any) -> threading.Thread:
        started = super().thread(fn, *args, **kwargs)
        self.threads.append(started)
        return started


@pytest.mark.full
def test_a_parse_that_outlasts_the_wait_is_stopped_and_its_client_closed(parser_module, monkeypatch):
    """
    The node stops waiting, then stops the parse: the worker ends within the grace, its client closed.

    The SDK's own wait is held to the node's, the worker ends quietly (no
    unhandled exception on its thread), and nothing is left for the IGlobal.
    """
    monkeypatch.setattr(parser_module, 'PARSE_WAIT_SECONDS', 0.5)
    monkeypatch.setattr(parser_module, 'STOP_GRACE_SECONDS', 5)
    unhandled: List[Any] = []
    monkeypatch.setattr(threading, 'excepthook', unhandled.append)
    process = _RecordingProcess()

    with _Upstream() as upstream:
        client = _StuckLlamaParse(**parser_module.llama_parse_args({}, _KEY, upstream.url(_BASE)))
        parser = parser_module.Parser('llamaparse', {}, client, process)
        started = time.monotonic()
        # The parse fails naming the wait; it is never an empty result
        with pytest.raises(parser_module.LlamaParseFailed, match='did not finish the parse within 0.5 seconds'):
            parser.parse(b'%PDF-1.7 a', 'a.pdf')
        elapsed = time.monotonic() - started
        (worker,) = process.threads

        # The worker ended inside the grace, so no poll goes out after the parse returned
        assert not worker.is_alive()
        polls = len(upstream.requests)
        assert polls >= 2

    assert elapsed < 0.5 + 5
    (http,) = client.sent_through
    assert http.is_closed
    assert client.max_timeouts == [0.5]
    assert unhandled == []
    assert parser._abandoned == []


def test_a_stopped_parse_sends_no_request_after_the_stop(parser_module):
    """Once stopped, the request's client refuses to send: nothing more leaves with the key or the file."""
    stop = parser_module.RequestStop()

    async def send() -> None:
        async with httpx.AsyncClient(trust_env=False, event_hooks={'request': [stop.on_request]}) as http:
            await http.get(upstream.url('/before'))
            stop.stop()
            with pytest.raises(parser_module.RequestStopped):
                await http.get(upstream.url('/after'))

    with _Upstream() as upstream:
        asyncio.run(send())

    assert [request['path'] for request in upstream.requests] == ['/before']
    assert stop.stopped


def test_endglobal_stops_again_a_parse_the_node_gave_up_on(parser_module):
    """A worker that outlived the grace is stopped again when the IGlobal drops its parser; the key goes too."""
    global_module = importlib.import_module('nodes.llamaparse.IGlobal')
    parser = parser_module.Parser('llamaparse', {}, _Answering(), _process())
    stop = parser_module.RequestStop()
    parser._abandoned.append((stop, SimpleNamespace(is_alive=lambda: True)))
    owner = SimpleNamespace(_parsers=OrderedDict(key=parser), _apikey=_KEY, _base_url=_URL)

    global_module.IGlobal.endGlobal(owner)

    assert stop.stopped
    assert parser._abandoned == []
    assert owner._parsers is None and owner._apikey is None


@pytest.mark.parametrize(
    ('size_mb', 'wait'),
    [(1, 300), (51, 600), (101, 600), (501, 900)],
)
def test_the_wait_is_never_shorter_than_a_large_files_raised_sdk_timeouts(parser_module, size_mb, wait):
    """A file over LARGE_FILE_MB waits at least LARGE_FILE_TIMEOUT_SECONDS, so the node never gives up first."""
    assert parser_module.parse_wait_seconds(size_mb) == wait
