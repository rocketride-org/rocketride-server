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

"""The Vertex AI Vector Search validator reports a bad service-account key at save time, offline.

The engine imports IValidator alone in CONFIG mode, on the server's event loop.
A key that is missing or does not parse must come back as a warning while the
user is still editing, not at pipeline start. The validator never imports
google-auth or builds credentials, not even in memory: the key becomes
credentials, and Application Default Credentials are looked up, when the
pipeline starts.
"""

import base64
import builtins
import importlib.util
import os
import socket
import sys
import types

import pytest
from rocketlib.config import ConfigError

import nodes.core.gcp_auth as gcp_auth

_PKG = 'tool_vertex_search'
_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', _PKG)
_GOOGLE_AUTH = ('google.auth', 'google.oauth2')


def _load_validator():
    spec = importlib.util.spec_from_file_location(f'_{_PKG}_validator', os.path.join(_NODE_DIR, 'IValidator.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _refuse(what):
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


@pytest.fixture
def validator(monkeypatch, offline):
    """An IValidator whose resolved config is a plain dict and whose warnings are captured."""
    module = _load_validator()
    warnings = []
    monkeypatch.setattr(module, 'warning', warnings.append)
    config = {'authType': 'service_account', 'serviceAccountKey': 'not json', 'projectId': ''}
    monkeypatch.setattr(module.IValidator, 'config', property(lambda self: config), raising=False)
    return module.IValidator(), warnings


def test_validator_is_import_light():
    """Loading the validator pulls in neither the node's IGlobal nor the GCP SDK."""
    before = set(sys.modules)
    _load_validator()
    added = set(sys.modules) - before
    assert not any(name == 'google' or name.startswith(('google.', f'nodes.{_PKG}.IGlobal')) for name in added)


def test_malformed_service_account_key_is_a_warning(validator):
    instance, warnings = validator
    instance.validateConfig()
    assert len(warnings) == 1
    assert warnings[0].startswith('Auth configuration error: Failed to parse Service Account JSON key')


def test_missing_service_account_key_is_a_warning(validator, monkeypatch):
    instance, warnings = validator
    monkeypatch.setattr(
        type(instance), 'config', property(lambda self: {'authType': 'service_account', 'serviceAccountKey': ''})
    )
    instance.validateConfig()
    assert warnings == [
        'Auth configuration error: Service Account JSON key is required when authType is '
        "'service_account', but missing."
    ]


def test_a_service_account_key_is_parsed_and_never_built_into_credentials(validator):
    instance, warnings = validator
    instance.config['serviceAccountKey'] = '{"type": "service_account", "project_id": "proj"}'
    instance.validateConfig(syntaxOnly=False)
    assert warnings == []


def test_adc_is_not_looked_up_at_save_time(validator):
    # R418: with ADC the old check called google.auth.default(), which can reach the metadata server
    instance, warnings = validator
    instance.config.clear()
    instance.config.update({'authType': 'adc', 'projectId': ''})
    instance.validateConfig(syntaxOnly=False)
    assert warnings == []


def test_a_config_that_does_not_fit_the_schema_still_raises(offline):
    module = _load_validator()
    instance = module.IValidator()
    instance.glb = types.SimpleNamespace(logicalType='rocketride.tool_vertex_search', connConfig={'bogus': 1})
    with pytest.raises(ConfigError):
        instance.validateConfig(syntaxOnly=False)


def test_an_unknown_auth_type_is_a_warning(validator):
    instance, warnings = validator
    instance.config['authType'] = 'oauth'
    instance.validateConfig()
    assert warnings == ['Auth configuration error: Unknown authType: oauth']


def test_syntax_only_skips_the_auth_check(validator):
    instance, warnings = validator
    instance.validateConfig(syntaxOnly=True)
    assert warnings == []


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
def test_a_key_that_is_not_a_json_object_is_a_warning(validator, key):
    # Such a key parses, and the start would take it for no key at all (ADC)
    instance, warnings = validator
    instance.config['serviceAccountKey'] = key
    instance.validateConfig(syntaxOnly=False)
    assert warnings == [_NOT_AN_OBJECT]


def test_a_non_object_is_not_checked_for_adc(validator):
    instance, warnings = validator
    instance.config.update({'authType': 'adc', 'serviceAccountKey': 'null'})
    instance.validateConfig(syntaxOnly=False)
    assert warnings == []
