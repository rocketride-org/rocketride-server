# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a Weaviate node checks its shape and the collection name, and calls nothing (R418).

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and the
local collection-name check with its words, and no longer calls ``/v1/meta``,
lists the collections or opens a gRPC channel. A refused key, an unreachable
host or a closed gRPC port is named when the IGlobal opens the caller's client
(``weaviate.open_client``), in one fixed sentence that points at the field of
the node's Weaviate connection to check (its URL, gRPC port or API key) and
carries neither the host, the key nor the client's text. A 403 is not a refused key: it is named
with its status and Weaviate's own words, sanitized (no host, URL or key).
"""

import socket
import sys
import types
from pathlib import Path

import httpx
import pytest
from rocketlib.config import ConfigError

import nodes.store_weaviate.IValidator as weaviate_validator

_LOGICAL_TYPE = 'rocketride.weaviate'
_KEY = 'wv-REAL-secret-key'
_HOST = '10.0.0.5'

#: Where every sentence sends the user: the address, the gRPC port and the key are the connection's.
_CONNECTION = 'the connection chosen for this node in Agent Connections'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the Weaviate client, httpx, gRPC, a socket and depends."""
    monkeypatch.setitem(
        sys.modules, 'weaviate', types.SimpleNamespace(connect_to_local=_forbid, connect_to_weaviate_cloud=_forbid)
    )
    monkeypatch.setitem(
        sys.modules, 'grpc', types.SimpleNamespace(insecure_channel=_forbid, channel_ready_future=_forbid)
    )
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(httpx, 'get', _forbid)
    monkeypatch.setattr(httpx.Client, 'send', _forbid)
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(weaviate_validator, 'warning', captured.append)
    return captured


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = weaviate_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config, id='store_1', name='store_1')
    return instance


# =============================================================================
# The validator
# =============================================================================


@pytest.mark.parametrize(
    'config',
    [{}, {'collection': 'Docs', 'score': 0.6}],
    ids=['defaults', 'set'],
)
@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, warnings, config, syntax_only):
    _validator(**config).validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


# The host type is the connection's now: a stored one is an unknown key like any other
@pytest.mark.parametrize('config, name', [({'bogus': 1}, 'bogus'), ({'profile': 'cloud'}, 'profile')])
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(**config).validateConfig()


def test_a_bad_collection_name_still_warns_with_its_words(no_network, warnings):
    _validator(collection='lower-case').validateConfig()

    assert warnings == [
        'Start with uppercase; only letters/numbers/underscore; no spaces or special characters '
        '(/ , . : ; \' " { } ( ) % ^ & $ # @ - ! ? * + = [ ] | \\ ~ < >).'
    ]


def test_a_list_holding_a_placeholder_is_refused_by_the_schema(no_network, warnings):
    """A value holding ${...} is type-checked as written: the schema refuses a list, naming the field."""
    with pytest.raises(ConfigError, match='"collection" expects string, got list'):
        _validator(collection=['${ROCKETRIDE_COLLECTION}']).validateConfig()

    assert warnings == []


@pytest.mark.parametrize(
    'collection', [['${ROCKETRIDE_COLLECTION}'], {'name': '${ROCKETRIDE_COLLECTION}'}], ids=['list', 'dict']
)
def test_a_collection_that_is_not_text_is_a_warning(warnings, collection):
    weaviate_validator.check_collection({'collection': collection})

    assert warnings == ['Collection name must be text']


def test_the_validator_imports_no_client_or_probe_helper():
    """The probe's imports and helpers are gone with it."""
    source = Path(weaviate_validator.__file__).read_text(encoding='utf-8')
    for gone in ('import weaviate', 'import httpx', 'import grpc', 'import socket', 'depends', 'probe_connection'):
        assert gone not in source, gone


# =============================================================================
# The first use
# =============================================================================


class _WeaviateStartUpError(Exception):
    """Stands in for the client's start-up error, which wraps the real cause."""


class _WeaviateGRPCUnavailableError(Exception):
    """Stands in for the client's gRPC health-check failure."""


class _AuthenticationFailedError(Exception):
    """Stands in for the client's refused key."""


def _refused_connection(**_kwargs):
    """A start-up error over a refused connection, its text naming the host as the client's does."""
    try:
        raise ConnectionRefusedError('[Errno 111] Connection refused')
    except ConnectionRefusedError as cause:
        raise _WeaviateStartUpError(f'Could not connect to Weaviate: http://{_HOST}:8080 failed') from cause


def _raising(error):
    """A connect function that raises ``error``."""

    def connect(**_kwargs):
        raise error

    return connect


def _open(monkeypatch, weaviate_driver, connect, mode='own', logged=None, key=None):
    """
    Open the client whose connect is ``connect``; return what it raised (its debug lines into ``logged``).

    ``weaviate_driver`` is the fixture's driver module. The host type, the address and the key are the
    connection's fields: a key on Weaviate Cloud (``_KEY`` unless ``key`` names one), none on an own server
    unless ``key`` names one.
    """
    driver = vars(weaviate_driver)
    monkeypatch.setitem(
        driver,
        'weaviate',
        types.SimpleNamespace(connect_to_local=connect, connect_to_weaviate_cloud=connect),
    )
    if logged is not None:
        monkeypatch.setitem(driver, 'debug', logged.append)
    fields = {'credentialMode': mode, 'url': f'http://{_HOST}:8080'}
    if mode == 'own':
        fields['grpcPort'] = 50051
    if key is not None or mode == 'cloud':
        fields['apikey'] = key or _KEY
    with pytest.raises(RuntimeError) as raised:
        driver['open_client'](fields)
    return raised.value


def test_an_unreachable_local_server_names_the_connections_url(monkeypatch, weaviate_driver):
    error = _open(monkeypatch, weaviate_driver, _refused_connection)

    assert str(error) == f'Weaviate: could not reach Weaviate (unreachable): check the URL of {_CONNECTION}'
    assert _HOST not in str(error)
    assert isinstance(error.__cause__, _WeaviateStartUpError)


def test_a_closed_grpc_port_names_the_connections_grpc_port(monkeypatch, weaviate_driver):
    error = _open(
        monkeypatch,
        weaviate_driver,
        _raising(_WeaviateGRPCUnavailableError(f'gRPC health check against {_HOST}:50051')),
    )

    assert str(error) == f'Weaviate: could not reach Weaviate (unreachable): check the gRPC port of {_CONNECTION}'


@pytest.mark.parametrize('mode', ['cloud', 'own'])
def test_a_refused_key_names_the_connections_api_key_without_the_key(monkeypatch, weaviate_driver, mode):
    """Weaviate Cloud's key, and an own server's (the connection may now hold one), are the connection's."""
    error = _open(
        monkeypatch, weaviate_driver, _raising(_AuthenticationFailedError(f'401: bad key {_KEY}')), mode=mode, key=_KEY
    )

    assert str(error) == f'Weaviate: Weaviate refused the key: check the API key of {_CONNECTION}'
    assert _KEY not in str(error)


class _InsufficientPermissionsError(Exception):
    """Stands in for weaviate-client 4.25's 403: ``status_code``, ``error`` the parsed body, ``message`` the text."""

    def __init__(self, body, status_code=403):
        self.message = f'forbidden! Unexpected status code: {status_code}, with response body: {body}.'
        super().__init__(self.message)
        self.status_code = status_code
        self.error = body


def _wrapped(cause):
    """A client error raised from ``cause``, as the client wraps the transport's error."""
    try:
        raise cause
    except BaseException as inner:
        error = Exception('Connection to Weaviate failed.')
        error.__cause__ = inner
        return error


@pytest.mark.parametrize('mode', ['own', 'cloud'])
def test_a_403_is_not_a_refused_key_and_shows_weaviate_s_words(monkeypatch, weaviate_driver, mode):
    """A 403 is a key Weaviate knows whose roles do not permit the call: its words say which."""
    body = {'error': [{'message': "authorization, forbidden action: user 'reader' has insufficient permissions"}]}
    forbidden = _InsufficientPermissionsError(body)

    error = _open(monkeypatch, weaviate_driver, _raising(forbidden), mode=mode)

    assert str(error) == (
        "Weaviate: Weaviate answered with an error (HTTP 403): authorization, forbidden action: user 'reader' "
        'has insufficient permissions'
    )
    assert error.__cause__ is forbidden


def test_a_403_s_words_lose_the_host_and_the_key(monkeypatch, weaviate_driver):
    body = {'error': [{'message': f'forbidden: key {_KEY} may not read https://{_HOST}:8080/v1/schema'}]}

    error = _open(monkeypatch, weaviate_driver, _raising(_InsufficientPermissionsError(body)))

    assert str(error).startswith('Weaviate: Weaviate answered with an error (HTTP 403): forbidden: key ')
    assert _KEY not in str(error)
    assert _HOST not in str(error)
    assert 'refused the key' not in str(error)


def test_a_403_with_no_words_points_to_the_run_log(monkeypatch, weaviate_driver):
    forbidden = _InsufficientPermissionsError(None)
    forbidden.message = ''

    error = _open(monkeypatch, weaviate_driver, _raising(forbidden))

    assert str(error) == 'Weaviate: Weaviate answered with an error (HTTP 403): the run log holds its message'


def test_a_401_answer_is_a_refused_key(monkeypatch, weaviate_driver):
    error = _open(
        monkeypatch, weaviate_driver, _raising(_InsufficientPermissionsError({'error': []}, status_code=401)), 'cloud'
    )

    assert str(error) == f'Weaviate: Weaviate refused the key: check the API key of {_CONNECTION}'


def test_a_refused_connection_under_urllib3_is_unreachable_not_timed_out(monkeypatch, weaviate_driver):
    """urllib3 2's NewConnectionError (NameResolutionError under it) subclasses ConnectTimeoutError."""
    from urllib3.exceptions import NameResolutionError, NewConnectionError

    for cause in (NewConnectionError(None, 'Connection refused'), NameResolutionError(_HOST, None, OSError())):
        error = _open(monkeypatch, weaviate_driver, _raising(_wrapped(cause)))

        assert str(error) == f'Weaviate: could not reach Weaviate (unreachable): check the URL of {_CONNECTION}'


def test_an_httpx_connect_timeout_is_still_timed_out(monkeypatch, weaviate_driver):
    """An httpx ConnectTimeout, which 4.25 lets through on a connect that never answers, is a timeout."""
    error = _open(monkeypatch, weaviate_driver, _raising(_wrapped(httpx.ConnectTimeout('timed out'))), mode='cloud')

    assert str(error) == f'Weaviate: could not reach Weaviate (timed out): check the URL of {_CONNECTION}'


def test_an_unreachable_server_s_own_error_reaches_the_engine_log_sanitized(monkeypatch, weaviate_driver):
    """The engine keeps only str() of the raised sentence, not its __cause__: the client's error is logged first."""
    logged = []

    _open(monkeypatch, weaviate_driver, _refused_connection, logged=logged)

    assert len(logged) == 1
    assert logged[0].startswith(
        'Weaviate: the client start raised _WeaviateStartUpError: Could not connect to Weaviate'
    )
    assert _HOST not in logged[0]


def test_a_403_s_own_error_reaches_the_engine_log_sanitized(monkeypatch, weaviate_driver):
    body = {'error': [{'message': f'forbidden: key {_KEY} may not read https://{_HOST}:8080/v1/schema'}]}
    logged = []

    _open(monkeypatch, weaviate_driver, _raising(_InsufficientPermissionsError(body)), logged=logged)

    assert len(logged) == 1
    assert logged[0].startswith('Weaviate: the client start raised _InsufficientPermissionsError: forbidden!')
    assert _KEY not in logged[0]
    assert _HOST not in logged[0]


def test_a_failure_that_is_not_about_reaching_weaviate_is_left_as_it_is(monkeypatch, weaviate_driver):
    driver = vars(weaviate_driver)
    monkeypatch.setitem(
        driver,
        'weaviate',
        types.SimpleNamespace(connect_to_local=_raising(KeyError('host'))),
    )

    with pytest.raises(KeyError):
        driver['open_client']({'credentialMode': 'own', 'url': 'http://h:1', 'grpcPort': 2})
