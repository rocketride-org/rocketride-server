# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving an ArangoDB node checks its shape and calls nothing.

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and no
longer connects to run ``RETURN 1``. The node had no local check beside the
schema. A wrong password, an unreachable host or a bad database name is met
when the node starts (``IGlobal.beginGlobal``, which opens the database with
``verify=True``). ``open_database`` stays in the validator module because
``IGlobal`` opens the database through it.
"""

import socket
import sys
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError

import nodes.graph_arango.IValidator as arango_validator

_LOGICAL_TYPE = 'rocketride.db_arango'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the client, a socket and depends."""
    monkeypatch.setitem(sys.modules, 'arango', types.SimpleNamespace(ArangoClient=_forbid))
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = arango_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config, id='db_1', name='db_1')
    return instance


@pytest.mark.parametrize(
    'config',
    [{}, {'connection': 'ArangoDB', 'database': 'app'}],
    ids=['nothing-stored', 'connection'],
)
@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, config, syntax_only):
    _validator(**config).validateConfig(syntaxOnly=syntax_only)


@pytest.mark.parametrize(
    'config, name',
    [
        ({'bogus': 1}, 'bogus'),
        ({'auth_method': 'token'}, 'auth_method'),
        ({'endpoint': 'http://127.0.0.1:8529'}, 'endpoint'),
    ],
    ids=['unknown', 'auth-method', 'endpoint'],
)
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(**config).validateConfig()


def test_the_validator_imports_no_client_or_probe_helper():
    """The probe's imports and helpers are gone with it; the database opener the global uses stays."""
    source = Path(arango_validator.__file__).read_text(encoding='utf-8')
    for gone in ('from arango', 'depends', 'probe_connection', 'RETURN 1', 'warning'):
        assert gone not in source, gone
    assert callable(arango_validator.open_database)
