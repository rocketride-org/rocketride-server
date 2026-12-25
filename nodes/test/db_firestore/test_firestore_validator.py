# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Firestore validator checks the config without leaving the process.

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no Google service: a collection is recommended. The
node holds no key and no project (its Google connection's service account key
holds both), so nothing here parses a key, imports a Google library or gRPC,
builds a client or opens a socket.
"""

import builtins
import importlib.util
import os
import socket
import types

import pytest
from rocketlib.config import ConfigError

_LOGICAL_TYPE = 'rocketride.db_firestore'
_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'db_firestore')

#: Nothing a save may import: Google's libraries, gRPC, the egress helpers, the old auth helper.
_OFF_LIMITS = ('google', 'grpc', 'ai.credentials', 'nodes.core.gcp_auth')


def _refuse(what: str):
    """A stand-in that fails the test when anything reaches it."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'{what} must not run at save time')

    return refuse


@pytest.fixture
def offline(monkeypatch):
    """Fail every way out of the process, and every import of a client library."""
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        wanted = [name] + [f'{name}.{item}' for item in (fromlist or ())]
        if level == 0 and any(w == root or w.startswith(root + '.') for w in wanted for root in _OFF_LIMITS):
            raise AssertionError(f'{name} must not be imported at save time')
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))


def _validator(monkeypatch, conn_config):
    """The node's validator over a stored config, resolved by the engine's schema of this tree's node."""
    spec = importlib.util.spec_from_file_location('_db_firestore_validator', os.path.join(_NODE_DIR, 'IValidator.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator, warned


def test_a_full_config_saves_with_no_word_and_nothing_leaves_the_process(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {'database': 'orders-db', 'collection': 'orders'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_config_naming_only_the_collection_saves_with_no_word(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {'collection': 'orders'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_blank_collection_still_warns(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {'database': '(default)'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == ['collection is recommended']


def test_syntax_only_runs_the_schema_check_alone(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {})
    validator.validateConfig(syntaxOnly=True)
    assert warned == []


@pytest.mark.parametrize(
    'stored',
    [
        {'bogus': 1},
        # The node holds no authentication mode, no key and no project: a stored one does not fit
        {'authType': 'adc', 'collection': 'orders'},
        {'serviceAccountKey': '{"type": "service_account"}', 'collection': 'orders'},
        {'projectId': 'acme-prod', 'collection': 'orders'},
    ],
)
def test_a_config_that_does_not_fit_the_schema_still_raises(offline, monkeypatch, stored):
    validator, warned = _validator(monkeypatch, stored)
    with pytest.raises(ConfigError):
        validator.validateConfig(syntaxOnly=True)
    assert warned == []
