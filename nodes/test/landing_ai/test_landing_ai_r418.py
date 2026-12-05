# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Landing.ai Parse and Extract validate without leaving the process (R418).

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no provider (Extract's uploaded schema must decode) and
calls nothing: no ADE client, no dependency install, no socket. A node without a
key is refused when the pipeline starts, before anything is installed or built,
with one sentence that names the field to set, and a key of spaces is warned of
at save in the same words; a key ADE refuses, a host it cannot reach, or any
other ADE answer is one fixed sentence from the first parse or extract (a 4xx
with ADE's own words, sanitized), with the SDK's error kept as the cause, the
error log line naming only the classification and the SDK's text in the debug
log only.
"""

from __future__ import annotations

import base64
import importlib
import socket
import sys
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError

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
    node = _node(_parse_validator, 'landing_ai_parse', {'api_key': 'a-key', 'region': 'eu'})
    node.validateConfig(syntaxOnly=False)
    assert warned == []


def test_extract_validates_without_calling_ade(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    node = _node(_extract_validator, 'landing_ai_extract', {'api_key': 'a-key', 'schema_file': _SCHEMA})
    node.validateConfig(syntaxOnly=False)
    assert warned == []


@pytest.mark.parametrize(
    ('module', 'logical_type', 'extra'),
    [
        (_parse_validator, 'landing_ai_parse', {}),
        (_extract_validator, 'landing_ai_extract', {'schema_file': _SCHEMA}),
    ],
)
def test_a_config_that_does_not_fit_the_schema_still_raises(offline, module, logical_type, extra):
    node = _node(module, logical_type, {'api_key': 'a-key', 'region': 'mars', **extra})
    with pytest.raises(ConfigError):
        node.validateConfig(syntaxOnly=False)


def test_extract_still_warns_of_a_schema_upload_that_does_not_decode(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    bad = 'data:application/json;base64,!!not-base64!!'
    node = _node(_extract_validator, 'landing_ai_extract', {'api_key': 'a-key', 'schema_file': bad})
    node.validateConfig(syntaxOnly=False)
    assert len(warned) == 1
    assert warned[0].startswith('Landing.ai Extract: could not decode the uploaded schema')


def test_extract_still_warns_of_a_schema_that_is_not_an_object(offline, monkeypatch):
    warned = _warnings(monkeypatch, _extract_validator)
    array = 'data:application/json;base64,' + base64.b64encode(b'[1, 2]').decode('ascii')
    node = _node(_extract_validator, 'landing_ai_extract', {'api_key': 'a-key', 'schema_file': array})
    node.validateConfig(syntaxOnly=False)
    assert warned == ['Landing.ai Extract: extraction schema must be a JSON object']


@pytest.mark.parametrize(
    ('module', 'logical_type', 'extra', 'title'),
    [
        (_parse_validator, 'landing_ai_parse', {}, 'Landing.ai Parse'),
        (_extract_validator, 'landing_ai_extract', {'schema_file': _SCHEMA}, 'Landing.ai Extract'),
    ],
)
def test_a_key_of_spaces_is_warned_of_at_save(offline, monkeypatch, module, logical_type, extra, title):
    # The schema refuses an empty key; a key of spaces passes it and is warned of here, in the start's words
    warned = _warnings(monkeypatch, module)
    node = _node(module, logical_type, {'api_key': '   ', **extra})
    node.validateConfig(syntaxOnly=False)
    assert warned == [f"{title}: no API key: set the node's API key."]


# --- a blank key is refused at start ------------------------------------------


@pytest.mark.parametrize(
    ('module', 'logical_type', 'extra', 'title'),
    [
        (_parse_global, 'landing_ai_parse', {}, 'Landing.ai Parse'),
        (_extract_global, 'landing_ai_extract', {'schema_file': _SCHEMA}, 'Landing.ai Extract'),
    ],
)
def test_a_blank_key_is_refused_before_anything_is_installed_or_built(
    offline, monkeypatch, module, logical_type, extra, title
):
    # The schema refuses an empty key; a key of spaces passes it and is caught here
    monkeypatch.setattr(module, 'ensure_dependencies', _refuse('the dependency install'))
    node = _node(module, logical_type, {'api_key': '   ', **extra}, cls='IGlobal')
    with pytest.raises(ValueError) as refused:
        node.beginGlobal()
    assert str(refused.value) == f"{title}: no API key: set the node's API key."
    assert 'ROCKETRIDE' not in str(refused.value)


# --- the first parse or extract names the problem -----------------------------

# The landingai-ade SDK is not installed here and the project mock
# (nodes/test/mocks/landingai_ade) has no error classes, so the SDK's are stood
# in with its names and hierarchy (the timeout is a connection error)


class _APIConnectionError(Exception):
    pass


class _APITimeoutError(_APIConnectionError):
    pass


class _AuthenticationError(Exception):
    pass


class _PermissionDeniedError(Exception):
    pass


class _APIStatusError(Exception):
    """The SDK's status error: its message, parsed body and status (landingai_ade/_exceptions.py:55)."""

    def __init__(self, status_code: int, body: object, message: str = ''):
        super().__init__(message or f'Error code: {status_code} - {body}')
        self.message = str(self)
        self.status_code = status_code
        self.body = body


class _RateLimitError(_APIStatusError):
    pass


_RAW = 'raw SDK text: https://api.va.landing.ai said no'


@pytest.fixture
def sdk_errors(monkeypatch):
    """A landingai_ade module carrying the SDK's error classes by name."""
    ade = types.ModuleType('landingai_ade')
    ade.APIConnectionError = _APIConnectionError
    ade.APITimeoutError = _APITimeoutError
    ade.AuthenticationError = _AuthenticationError
    ade.PermissionDeniedError = _PermissionDeniedError
    ade.APIStatusError = _APIStatusError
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


def _parser(monkeypatch, failure):
    monkeypatch.setattr(_parse_mod, 'build_client', lambda *a, **k: _Failing(failure))
    parser = _parse_mod.Parser.__new__(_parse_mod.Parser)
    parser._api_key, parser._region = 'a-key', 'production'
    return lambda: parser.parse(b'%PDF-1.4', 'dpt-2-latest', 'invoice.pdf')


def _extractor(monkeypatch, failure):
    monkeypatch.setattr(_extract_mod, 'build_client', lambda *a, **k: _Failing(failure))
    extractor = _extract_mod.Extractor.__new__(_extract_mod.Extractor)
    extractor._api_key, extractor._region = 'a-key', 'production'
    extractor._schema, extractor._schema_error = {'type': 'object'}, None
    return lambda: extractor.extract('# Invoice', False)


@pytest.mark.parametrize(
    ('module', 'make', 'title'),
    [(_parse_mod, _parser, 'Landing.ai Parse'), (_extract_mod, _extractor, 'Landing.ai Extract')],
)
@pytest.mark.parametrize(
    ('failure', 'tail'),
    [
        (_AuthenticationError(_RAW), "Landing.ai refused the key: check the node's API key"),
        (_PermissionDeniedError(_RAW), "Landing.ai refused the key: check the node's API key"),
        (_APITimeoutError(_RAW), "could not reach Landing.ai (timed out): check the node's Region"),
        (_APIConnectionError(_RAW), "could not reach Landing.ai (unreachable): check the node's Region"),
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
    # The error line names the classification only; the SDK's text is in the debug log
    assert not any(_RAW in line for line in errors)
    assert any(_RAW in line for line in debugs)


def _logs(monkeypatch, module):
    """Capture a module's error and debug lines."""
    errors: list = []
    debugs: list = []
    monkeypatch.setattr(module, 'error', errors.append)
    monkeypatch.setattr(module, 'debug', debugs.append)
    return errors, debugs


_KEYISH = 'AbCdEfGhIjKlMnOpQrStUvWxYz0123456789'


@pytest.mark.parametrize(
    ('module', 'make', 'title'),
    [(_parse_mod, _parser, 'Landing.ai Parse'), (_extract_mod, _extractor, 'Landing.ai Extract')],
)
@pytest.mark.parametrize(
    ('failure', 'tail', 'classification'),
    [
        (
            _APIStatusError(400, {'detail': f'Unsupported file type, see https://docs.landing.ai/ade for {_KEYISH}'}),
            'Landing.ai answered with an error (HTTP 400): Unsupported file type, see <url> for <redacted>',
            'HTTP 400',
        ),
        (
            _APIStatusError(422, {'detail': [{'msg': 'field required'}, {'msg': 'schema is invalid'}]}),
            'Landing.ai answered with an error (HTTP 422): field required; schema is invalid',
            'HTTP 422',
        ),
        (
            _APIStatusError(402, {'message': 'Insufficient credits\non this account'}),
            'Landing.ai answered with an error (HTTP 402): Insufficient credits on this account',
            'HTTP 402',
        ),
        (
            _APIStatusError(404, None, message='Error code: 404'),
            'Landing.ai answered with an error (HTTP 404): the run log holds its message',
            'HTTP 404',
        ),
        (
            _RateLimitError(429, {'message': 'Monthly page quota reached'}),
            'Landing.ai is limiting requests (rate limit): Monthly page quota reached',
            'rate limit',
        ),
        (
            _RateLimitError(429, None, message='Error code: 429'),
            'Landing.ai is limiting requests (rate limit): try again later',
            'rate limit',
        ),
        (
            # A 5xx shows Landing.ai's words too, sanitized: the URL and the key it echoes are redacted
            _APIStatusError(503, {'message': f'upstream at https://internal.landing.ai failed {_KEYISH}'}),
            'Landing.ai answered with an error (HTTP 503): upstream at <url> failed <redacted>',
            'HTTP 503',
        ),
        (
            _APIStatusError(503, {'message': 'Maintenance ends at 14:00 UTC'}),
            'Landing.ai answered with an error (HTTP 503): Maintenance ends at 14:00 UTC',
            'HTTP 503',
        ),
        (
            _APIStatusError(500, None, message='Error code: 500'),
            'Landing.ai answered with an error (HTTP 500): the run log holds its message',
            'HTTP 500',
        ),
        (
            # A 403 says why, in Landing.ai's words, sanitized: the key it echoes is redacted
            _APIStatusError(403, {'message': f'key {_KEYISH} has no access'}),
            "Landing.ai refused the key: check the node's API key (key <redacted> has no access)",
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
    call = _parser(monkeypatch, _APIStatusError(400, {'detail': 'word ' * 400}))
    with pytest.raises(ValueError) as raised:
        call()
    words = str(raised.value).split('(HTTP 400): ', 1)[1]
    assert len(words) <= 300 and '\n' not in words and words.endswith('\u2026')


@pytest.mark.parametrize(('module', 'make'), [(_parse_mod, _parser), (_extract_mod, _extractor)])
def test_other_sdk_failures_pass_through_unchanged(sdk_errors, monkeypatch, module, make):
    _logs(monkeypatch, module)
    failure = RuntimeError('sdk down')
    call = make(monkeypatch, failure)
    with pytest.raises(RuntimeError) as raised:
        call()
    assert raised.value is failure
