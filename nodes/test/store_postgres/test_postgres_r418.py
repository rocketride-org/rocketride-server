# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a PostgreSQL (pgvector) node checks its shape and the table's name, and opens nothing.

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and the
table-name check with its words, and no longer logs in through the login lane
when the node's connection is bound (``test_login_lane`` shows that with the
real gateway). The login and the pgvector extension are met when the store
opens (``postgres.Store.__init__``).
"""

import socket
import sys
import types
from pathlib import Path

import pytest
from rocketlib.config import ConfigError

import nodes.store_postgres.IValidator as postgres_validator

_LOGICAL_TYPE = 'rocketride.postgres'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the driver, a socket and depends."""
    monkeypatch.setitem(sys.modules, 'psycopg2', types.SimpleNamespace(connect=_forbid))
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(postgres_validator, 'warning', captured.append)
    return captured


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode."""
    instance = postgres_validator.IValidator()
    instance.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=config, id='db_1', name='db_1')
    return instance


@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, warnings, syntax_only):
    _validator(collection='docs').validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


@pytest.mark.parametrize('config, name', [({'bogus': 1}, 'bogus'), ({'similarity': 'nope'}, 'similarity')])
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(**config).validateConfig()


def test_a_bad_table_name_still_warns_with_its_words(no_network, warnings):
    _validator(collection='bad name').validateConfig()

    assert len(warnings) == 1 and warnings[0].startswith('Table name must be <=63 chars; start with letter/underscore')


def test_the_validator_imports_no_driver_or_probe_helper():
    """The probe's imports and helpers are gone with it; the store still shares the table rule."""
    source = Path(postgres_validator.__file__).read_text(encoding='utf-8')
    for gone in ('psycopg2', 'depends', 'db_connect', 'probe_connection', '_format_error', 'SELECT'):
        assert gone not in source, gone
    assert postgres_validator.VALID_TABLE.fullmatch('docs')
