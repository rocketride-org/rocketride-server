# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Firestore validator checks the auth configuration without leaving the process (R418).

``validateConfig`` runs on the server's event loop, so it keeps the schema check
and the checks that need no Google service and no Google library: the authType,
the uploaded service-account key (present, parses as a JSON object) and the collection
hint. It never imports google-auth or builds credentials, not even in memory:
the key becomes credentials, and Application Default Credentials are looked up,
when the pipeline starts.
"""

import base64
import builtins
import importlib.util
import json
import os
import socket
import sys
import types

import pytest
from rocketlib.config import ConfigError

import nodes.core.gcp_auth as gcp_auth

_LOGICAL_TYPE = 'db_firestore'
_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', _LOGICAL_TYPE)
_KEY = json.dumps({'type': 'service_account', 'project_id': 'acme'})
_GOOGLE_AUTH = ('google.auth', 'google.oauth2')


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


def _refuse(what: str):
    """A stand-in that fails the test when anything reaches it."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'{what} must not run at save time')

    return refuse


@pytest.fixture
def offline(monkeypatch):
    """Fail every way out of the process and every touch of google-auth, as if it were installed."""
    # google-auth counts as installed, so a check that builds credentials when it is would try here
    monkeypatch.setattr(gcp_auth, 'google_auth_available', lambda: True)
    monkeypatch.setattr(gcp_auth, 'get_gcp_credentials', _refuse('the credential build'))

    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        wanted = [name] + [f'{name}.{item}' for item in (fromlist or ())]
        if level == 0 and any(w.startswith(_GOOGLE_AUTH) for w in wanted):
            raise AssertionError(f'{name} must not be imported at save time')
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', guarded_import)

    # Already imported by an earlier test: its entry points fail too
    if 'google.auth' in sys.modules:
        monkeypatch.setattr(sys.modules['google.auth'], 'default', _refuse('google.auth.default()'))
    account = sys.modules.get('google.oauth2.service_account')
    if account is not None:
        monkeypatch.setattr(
            account.Credentials, 'from_service_account_info', _refuse('the service-account credential build')
        )

    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))


def _validator(monkeypatch, conn_config=None, resolved=None):
    """The node's validator over a stored config (resolved by the engine) or a resolved stand-in."""
    spec = importlib.util.spec_from_file_location(
        f'_{_LOGICAL_TYPE}_validator', os.path.join(_NODE_DIR, 'IValidator.py')
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    warned: list = []
    monkeypatch.setattr(module, 'warning', warned.append)
    validator = module.IValidator()
    if resolved is not None:
        monkeypatch.setattr(module.IValidator, '_resolved', lambda self: _View(resolved))
    else:
        validator.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return validator, warned


def test_adc_is_not_looked_up_at_save_time(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {'authType': 'adc', 'collection': 'orders'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_service_account_key_is_parsed_and_never_built_into_credentials(offline, monkeypatch):
    resolved = {'authType': 'service_account', 'serviceAccountKey': _KEY, 'collection': 'orders'}
    validator, warned = _validator(monkeypatch, resolved=resolved)
    validator.validateConfig(syntaxOnly=False)
    assert warned == []


def test_a_blank_collection_still_warns(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, {'authType': 'adc'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == ['collection is recommended']


def test_a_config_that_does_not_fit_the_schema_still_raises(offline, monkeypatch):
    validator, _warned = _validator(monkeypatch, {'bogus': 1})
    with pytest.raises(ConfigError):
        validator.validateConfig(syntaxOnly=False)


def test_a_malformed_service_account_key_still_warns(offline, monkeypatch):
    resolved = {'authType': 'service_account', 'serviceAccountKey': 'not json', 'collection': 'orders'}
    validator, warned = _validator(monkeypatch, resolved=resolved)
    validator.validateConfig(syntaxOnly=False)
    assert len(warned) == 1
    assert warned[0].startswith('Auth configuration error: Failed to parse Service Account JSON key')


def test_a_missing_service_account_key_still_warns(offline, monkeypatch):
    resolved = {'authType': 'service_account', 'serviceAccountKey': '', 'collection': 'orders'}
    validator, warned = _validator(monkeypatch, resolved=resolved)
    validator.validateConfig(syntaxOnly=False)
    assert warned == [
        "Auth configuration error: Service Account JSON key is required when authType is 'service_account', but missing."
    ]


def test_an_unknown_auth_type_still_warns(offline, monkeypatch):
    validator, warned = _validator(monkeypatch, resolved={'authType': 'oauth', 'collection': 'orders'})
    validator.validateConfig(syntaxOnly=False)
    assert warned == ['Auth configuration error: Unknown authType: oauth']


def test_syntax_only_runs_no_auth_check(offline, monkeypatch):
    resolved = {'authType': 'service_account', 'serviceAccountKey': 'not json', 'collection': ''}
    validator, warned = _validator(monkeypatch, resolved=resolved)
    validator.validateConfig(syntaxOnly=True)
    assert warned == []


_NOT_AN_OBJECT = (
    'Auth configuration error: The Service Account JSON key is not a JSON object: '
    'upload the key file Google Cloud gave for the service account.'
)


@pytest.mark.parametrize(
    'key',
    [
        'null',
        'data:application/json;base64,' + base64.b64encode(b'null').decode('ascii'),
        '[{"type": "service_account"}]',
        '"service_account"',
        '42',
    ],
)
def test_a_key_that_is_not_a_json_object_warns(offline, monkeypatch, key):
    # Such a key parses, and the start would take it for no key at all (ADC)
    resolved = {'authType': 'service_account', 'serviceAccountKey': key, 'collection': 'orders'}
    validator, warned = _validator(monkeypatch, resolved=resolved)
    validator.validateConfig(syntaxOnly=False)
    assert warned == [_NOT_AN_OBJECT]
