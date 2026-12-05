# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Landing.ai Parse and Extract validate without leaving the process (R418).

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no provider (Extract's uploaded schema must decode) and
calls nothing: no ADE client, no dependency install, no socket. The key and the
region are the node's ``landing_ai`` connection's, so a node with no connection
is refused when the pipeline starts, before anything is installed; the egress
proxy's refusal, a key ADE refuses, a Landing.ai it cannot reach, or any other
ADE answer is one fixed sentence from the first parse or extract (a refused key
or an unreachable Landing.ai names the connection; a 403 or another 4xx adds
ADE's own words, sanitized), with the SDK's error kept as the cause, the error
log line naming only the classification and the SDK's text in the debug log
only.
"""

from __future__ import annotations

import base64
import importlib
import socket
import ssl
import sys
import types
from pathlib import Path

import httpx
import pytest
from rocketlib import GatewayError
from rocketlib.config import ConfigError

from ai.common.egress_chat import sanitize_provider_message

_PKG_ROOT = Path(__file__).resolve().parents[2] / 'src' / 'nodes'  # nodes/src/nodes


def _import(name: str):
    """Import a landing_ai module from source without leaving nodes/src/nodes on sys.path."""
    saved = sys.path[:]
    sys.path.insert(0, str(_PKG_ROOT))
    try:
        return importlib.import_module(name)
    finally:
        sys.path[:] = saved


_parse_validator = _import('landing_ai.parse.IValidator')
_extract_validator = _import('landing_ai.extract.IValidator')
_parse_global = _import('landing_ai.parse.IGlobal')
_extract_global = _import('landing_ai.extract.IGlobal')
_parse_mod = _import('landing_ai.parse.parse')
_extract_mod = _import('landing_ai.extract.extract')

_SCHEMA = 'data:application/json;base64,' + base64.b64encode(b'{"type": "object"}').decode('ascii')

#: Where every sentence sends the person: the key and the region are the connection's.
_FIX = 'check the connection chosen for this node in Agent Connections'


def _refuse(what: str):
    """A stand-in that fails the test when anything reaches it."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'{what} must not run at save time')

    return refuse


@pytest.fixture
def offline(monkeypatch):
    """Make every way out of the process fail: the ADE client, the installer and sockets."""
    ade = types.ModuleType('landingai_ade')
    ade.LandingAIADE = _refuse('the ADE client')
    depends = types.ModuleType('depends')
    depends.depends = _refuse('depends()')
    depends.load_depends = _refuse('load_depends()')
    monkeypatch.setitem(sys.modules, 'landingai_ade', ade)
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))


def _node(module, logical_type: str, conn_config: dict, cls: str = 'IValidator'):
    """The node class over a stored config, resolved through the engine's schema."""
    node = getattr(module, cls)()
    node.glb = types.SimpleNamespace(logicalType=logical_type, connConfig=conn_config)
    return node


def _warnings(monkeypatch, module) -> list:
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append, raising=False)
    return warned


# --- validate is syntax-only ------------------------------------------------


def test_parse_validates_without_calling_ade(offline, monkeypatch):
    warned = _warnings(monkeypatch, _parse_validator)
    node = _node(_parse_validator, 'landing_ai_parse', {'model': 'dpt-2-latest'})
    node.validateConfig(syntaxOnly=False)
    assert warned == []


def test_extract_validates_without_calling_ade(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    node = _node(_extract_validator, 'landing_ai_extract', {'schema_file': _SCHEMA})
    node.validateConfig(syntaxOnly=False)
    assert warned == []


@pytest.mark.parametrize(
    ('module', 'logical_type', 'config'),
    [
        (_parse_validator, 'landing_ai_parse', {'model': 'mars'}),
        # The key and the region are the connection's: the node's schema no longer takes them
        (_parse_validator, 'landing_ai_parse', {'api_key': 'a-key'}),
        (_parse_validator, 'landing_ai_parse', {'region': 'eu'}),
        (_extract_validator, 'landing_ai_extract', {'schema_file': _SCHEMA, 'api_key': 'a-key'}),
        (_extract_validator, 'landing_ai_extract', {'schema_file': _SCHEMA, 'region': 'eu'}),
    ],
)
def test_a_config_that_does_not_fit_the_schema_still_raises(offline, module, logical_type, config):
    node = _node(module, logical_type, config)
    with pytest.raises(ConfigError):
        node.validateConfig(syntaxOnly=False)


def test_extract_still_warns_of_a_schema_upload_that_does_not_decode(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    bad = 'data:application/json;base64,!!not-base64!!'
    node = _node(_extract_validator, 'landing_ai_extract', {'schema_file': bad})
    node.validateConfig(syntaxOnly=False)
    assert len(warned) == 1
    assert warned[0].startswith('Landing.ai Extract: could not decode the uploaded schema')


def test_extract_still_warns_of_a_schema_that_is_not_an_object(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    array = 'data:application/json;base64,' + base64.b64encode(b'[1, 2]').decode('ascii')
    node = _node(_extract_validator, 'landing_ai_extract', {'schema_file': array})
    node.validateConfig(syntaxOnly=False)
    assert warned == ['Landing.ai Extract: extraction schema must be a JSON object']


# --- a node with no connection is refused at start ----------------------------


@pytest.mark.parametrize(
    ('module', 'logical_type', 'extra', 'built'),
    [
        (_parse_global, 'landing_ai_parse', {}, '_parser'),
        (_extract_global, 'landing_ai_extract', {'schema_file': _SCHEMA}, '_extractor'),
    ],
)
def test_a_node_with_no_connection_is_refused_before_anything_is_installed(
    offline, monkeypatch, module, logical_type, extra, built
):
    def no_connection():
        raise GatewayError('no connection is chosen for this node')

    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(module.IGlobal, 'server', types.SimpleNamespace(credential=no_connection))
    monkeypatch.setattr(module, 'ensure_dependencies', _refuse('the dependency install'))
    node = _node(module, logical_type, extra, cls='IGlobal')
    with pytest.raises(GatewayError):
        node.beginGlobal()
    assert getattr(node, built) is None and node._http_client is None


# --- the first parse or extract names the problem -----------------------------

# The landingai-ade SDK is not installed here, so its error classes are stood in
# with 1.18.1's names, hierarchy and attributes (_exceptions.py: the timeout is
# a connection error; a status error carries its message, the answer and the
# answer's parsed body; the 401, 403 and 429 classes are status errors)


class _APIError(Exception):
    pass


class _APIStatusError(_APIError):
    """The SDK's status error: its message, the answer, its status and parsed body (landingai_ade/_exceptions.py:55)."""

    def __init__(self, message, *, response, body=None):
        super().__init__(message)
        self.message = message
        self.response = response
        self.status_code = response.status_code
        self.body = body


class _APIConnectionError(_APIError):
    pass


class _APITimeoutError(_APIConnectionError):
    pass


class _AuthenticationError(_APIStatusError):
    pass


class _PermissionDeniedError(_APIStatusError):
    pass


class _RateLimitError(_APIStatusError):
    pass


_RAW = 'raw SDK text: https://api.va.landing.ai said no'


def _answer(status: int, headers=None, body=None) -> httpx.Response:
    """An answer as the SDK's status error carries it, its body read."""
    request = httpx.Request('POST', 'http://127.0.0.1:7480/h/landing_ai/v1/ade/parse')
    return httpx.Response(status, headers=headers or {}, json=body or {'detail': _RAW}, request=request)


def _status(cls, status: int, body: object, message: str = ''):
    """A status error as the SDK raises it: ``Error code: NNN - <body>`` unless a message is given."""
    return cls(message or f'Error code: {status} - {body}', response=_answer(status), body=body)


def _tls_failure() -> _APIConnectionError:
    """A connection error a TLS handshake caused, as the SDK chains it."""
    try:
        try:
            raise ssl.SSLError('certificate verify failed')
        except ssl.SSLError as cause:
            raise _APIConnectionError(_RAW) from cause
    except _APIConnectionError as failure:
        return failure


@pytest.fixture
def sdk_errors(monkeypatch):
    """A landingai_ade module carrying the SDK's error classes by their names."""
    ade = types.ModuleType('landingai_ade')
    ade.APIStatusError = _APIStatusError
    ade.APIConnectionError = _APIConnectionError
    ade.APITimeoutError = _APITimeoutError
    ade.AuthenticationError = _AuthenticationError
    ade.PermissionDeniedError = _PermissionDeniedError
    ade.RateLimitError = _RateLimitError
    monkeypatch.setitem(sys.modules, 'landingai_ade', ade)


class _Failing:
    """An ADE client whose every call raises the given error."""

    def __init__(self, failure: Exception):
        self._failure = failure

    def parse(self, **kwargs):
        raise self._failure

    def extract(self, **kwargs):
        raise self._failure


_CONNECTION = types.SimpleNamespace(url='http://127.0.0.1:7480/h/landing_ai')


def _parser(monkeypatch, failure):
    monkeypatch.setattr(_parse_mod, 'build_client', lambda *a, **k: _Failing(failure))
    parser = _parse_mod.Parser.__new__(_parse_mod.Parser)
    parser._credential, parser._http_client = _CONNECTION, None
    return lambda: parser.parse(b'%PDF-1.4', 'dpt-2-latest', 'invoice.pdf')


def _extractor(monkeypatch, failure):
    monkeypatch.setattr(_extract_mod, 'build_client', lambda *a, **k: _Failing(failure))
    extractor = _extract_mod.Extractor.__new__(_extract_mod.Extractor)
    extractor._credential, extractor._http_client = _CONNECTION, None
    extractor._schema, extractor._schema_error = {'type': 'object'}, None
    return lambda: extractor.extract('# Invoice', False)


def _logs(monkeypatch, module):
    """Capture a module's error and debug lines."""
    errors: list = []
    debugs: list = []
    monkeypatch.setattr(module, 'error', errors.append)
    monkeypatch.setattr(module, 'debug', debugs.append)
    return errors, debugs


@pytest.mark.parametrize(
    ('module', 'make', 'title'),
    [(_parse_mod, _parser, 'Landing.ai Parse'), (_extract_mod, _extractor, 'Landing.ai Extract')],
)
@pytest.mark.parametrize(
    ('failure', 'tail'),
    [
        # A 401's words are never shown, whatever its body says
        (_status(_AuthenticationError, 401, {'detail': _RAW}, _RAW), f'Landing.ai refused the key: {_FIX}'),
        (_status(_PermissionDeniedError, 403, None, 'Error code: 403'), f'Landing.ai refused the key: {_FIX}'),
        (_APITimeoutError(_RAW), f'could not reach Landing.ai (timed out): {_FIX}'),
        (_APIConnectionError(_RAW), f'could not reach Landing.ai (unreachable): {_FIX}'),
        (_tls_failure(), f'could not reach Landing.ai (TLS refused): {_FIX}'),
        # The proxy's own refusal is said in the proxy's words, never as a refused key
        (
            _PermissionDeniedError(
                _RAW,
                response=_answer(
                    403,
                    {'x-rr-proxy': 'refused'},
                    {'error': 'not_allowed', 'message': 'the landing_ai connection does not allow this call'},
                ),
            ),
            'the landing_ai connection does not allow this call',
        ),
    ],
)
def test_the_first_call_names_the_problem_and_logs_the_sdk_text(
    sdk_errors, monkeypatch, module, make, title, failure, tail
):
    errors, debugs = _logs(monkeypatch, module)
    call = make(monkeypatch, failure)
    with pytest.raises(ValueError) as raised:
        call()
    assert str(raised.value) == f'{title}: {tail}'
    assert raised.value.__cause__ is failure
    assert 'landing.ai said' not in str(raised.value) and 'https://' not in str(raised.value)
    assert "the node's API key" not in str(raised.value) and "the node's Region" not in str(raised.value)
    # The error line names the classification only; the SDK's text is in the debug log, sanitized
    assert len(errors) == 1 and not any(str(failure) in line for line in errors)
    assert any(sanitize_provider_message(str(failure)) in line for line in debugs)


_KEYISH = 'AbCdEfGhIjKlMnOpQrStUvWxYz0123456789'


@pytest.mark.parametrize(
    ('module', 'make', 'title'),
    [(_parse_mod, _parser, 'Landing.ai Parse'), (_extract_mod, _extractor, 'Landing.ai Extract')],
)
@pytest.mark.parametrize(
    ('failure', 'tail', 'classification'),
    [
        (
            _status(
                _APIStatusError,
                400,
                {'detail': f'Unsupported file type, see https://docs.landing.ai/ade for {_KEYISH}'},
            ),
            'Landing.ai answered with an error (HTTP 400): Unsupported file type, see <url> for <redacted>',
            'HTTP 400',
        ),
        (
            _status(_APIStatusError, 422, {'detail': [{'msg': 'field required'}, {'msg': 'schema is invalid'}]}),
            'Landing.ai answered with an error (HTTP 422): field required; schema is invalid',
            'HTTP 422',
        ),
        (
            _status(_APIStatusError, 402, {'message': 'Insufficient credits\non this account'}),
            'Landing.ai answered with an error (HTTP 402): Insufficient credits on this account',
            'HTTP 402',
        ),
        (
            _status(_APIStatusError, 404, None, 'Error code: 404'),
            'Landing.ai answered with an error (HTTP 404): the run log holds its message',
            'HTTP 404',
        ),
        (
            _status(_RateLimitError, 429, {'message': 'Monthly page quota reached'}),
            'Landing.ai is limiting requests (rate limit): Monthly page quota reached',
            'rate limit',
        ),
        (
            _status(_RateLimitError, 429, None, 'Error code: 429'),
            'Landing.ai is limiting requests (rate limit): try again later',
            'rate limit',
        ),
        (
            # A 5xx shows Landing.ai's words too, sanitized: the URL and the key it echoes are redacted
            _status(_APIStatusError, 503, {'message': f'upstream at https://internal.landing.ai failed {_KEYISH}'}),
            'Landing.ai answered with an error (HTTP 503): upstream at <url> failed <redacted>',
            'HTTP 503',
        ),
        (
            _status(_APIStatusError, 503, {'message': 'Maintenance ends at 14:00 UTC'}),
            'Landing.ai answered with an error (HTTP 503): Maintenance ends at 14:00 UTC',
            'HTTP 503',
        ),
        (
            _status(_APIStatusError, 500, None, 'Error code: 500'),
            'Landing.ai answered with an error (HTTP 500): the run log holds its message',
            'HTTP 500',
        ),
        (
            # A 403 says why, in Landing.ai's words, sanitized: the key it echoes is redacted
            _status(_PermissionDeniedError, 403, {'message': f'key {_KEYISH} has no access'}),
            f'Landing.ai refused the key: {_FIX} (key <redacted> has no access)',
            'key refused',
        ),
    ],
)
def test_every_ade_answer_is_one_sentence_with_only_sanitized_words(
    sdk_errors, monkeypatch, module, make, title, failure, tail, classification
):
    errors, _debugs = _logs(monkeypatch, module)
    call = make(monkeypatch, failure)
    with pytest.raises(ValueError) as raised:
        call()
    assert str(raised.value) == f'{title}: {tail}'
    assert raised.value.__cause__ is failure
    assert _KEYISH not in str(raised.value) and 'https://' not in str(raised.value)
    assert len(errors) == 1 and errors[0].endswith(f'({classification})')


def test_a_long_message_is_one_line_of_at_most_300_characters(sdk_errors, monkeypatch):
    _logs(monkeypatch, _parse_mod)
    call = _parser(monkeypatch, _status(_APIStatusError, 400, {'detail': 'word ' * 400}))
    with pytest.raises(ValueError) as raised:
        call()
    words = str(raised.value).split('(HTTP 400): ', 1)[1]
    assert len(words) <= 300 and '\n' not in words and words.endswith('…')


@pytest.mark.parametrize(('module', 'make'), [(_parse_mod, _parser), (_extract_mod, _extractor)])
def test_other_sdk_failures_pass_through_unchanged(sdk_errors, monkeypatch, module, make):
    _logs(monkeypatch, module)
    failure = RuntimeError('sdk down')
    call = make(monkeypatch, failure)
    with pytest.raises(RuntimeError) as raised:
        call()
    assert raised.value is failure
