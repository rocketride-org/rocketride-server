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

"""The Vertex AI Vector Search validator checks the schema only, offline.

The engine imports IValidator alone in CONFIG mode, on the server's event loop.
The node holds no key and no project (its Google connection's key holds both), so the
save-time check is the resolver's: it never imports google-auth or the node's
credential code, builds credentials or reaches the network.
"""

import builtins
import importlib.util
import os
import socket
import sys
import types

import pytest
from rocketlib.config import ConfigError

_PKG = 'tool_vertex_search'
_NODE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', _PKG)
_OFF_LIMITS = ('google', f'nodes.{_PKG}.IGlobal', 'nodes.core.gcp_auth')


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
    """Fail every way out of the process and every import of Google's libraries or the credential code."""
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        wanted = [name] + [f'{name}.{item}' for item in (fromlist or ())]
        if level == 0 and any(w == 'google' or w.startswith(('google.', 'nodes.core.gcp_auth')) for w in wanted):
            raise AssertionError(f'{name} must not be imported at save time')
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, '__import__', guarded_import)
    monkeypatch.setattr(socket.socket, 'connect', _refuse('a socket connect'))
    monkeypatch.setattr(socket, 'create_connection', _refuse('a socket connection'))


def test_validator_is_import_light():
    """Loading the validator pulls in neither the node's IGlobal, the credential code nor the GCP SDK."""
    before = set(sys.modules)
    _load_validator()
    added = set(sys.modules) - before
    assert not any(name.startswith(_OFF_LIMITS) for name in added), sorted(added)


@pytest.mark.parametrize(
    'stored',
    [
        {'location': 'us-central1', 'indexEndpointId': '123', 'deployedIndexId': 'deployed-1'},
        # Each may be left empty: the start takes the one value the connection allows
        {'location': '', 'indexEndpointId': '', 'deployedIndexId': ''},
        {},
    ],
    ids=['named', 'empty', 'absent'],
)
def test_a_config_that_fits_the_schema_is_checked_offline(offline, monkeypatch, stored):
    module = _load_validator()
    warnings = []
    monkeypatch.setattr(module, 'warning', warnings.append, raising=False)
    instance = module.IValidator()
    instance.glb = types.SimpleNamespace(logicalType='rocketride.tool_vertex_search', connConfig=stored)
    instance.validateConfig(syntaxOnly=False)
    assert warnings == []


@pytest.mark.parametrize(
    'stored',
    [
        {'bogus': 1},
        # The authentication type and the project are gone: a config that still stores one is refused
        {'authType': 'service_account', 'indexEndpointId': '123', 'deployedIndexId': 'deployed-1'},
        {'projectId': 'acme', 'indexEndpointId': '123', 'deployedIndexId': 'deployed-1'},
    ],
    ids=['bogus', 'authType', 'projectId'],
)
def test_a_config_that_does_not_fit_the_schema_still_raises(offline, stored):
    module = _load_validator()
    instance = module.IValidator()
    instance.glb = types.SimpleNamespace(logicalType='rocketride.tool_vertex_search', connConfig=stored)
    with pytest.raises(ConfigError):
        instance.validateConfig(syntaxOnly=False)


def test_a_key_left_in_the_removed_setting_is_refused(offline):
    # The key is the connection's: a stored config that still holds one under the old service account choice is
    # refused
    module = _load_validator()
    instance = module.IValidator()
    instance.glb = types.SimpleNamespace(
        logicalType='rocketride.tool_vertex_search',
        connConfig={
            'service_account': {'serviceAccountKey': '{"type": "service_account"}'},
            'indexEndpointId': '123',
            'deployedIndexId': 'deployed-1',
        },
    )
    with pytest.raises(ConfigError, match='service_account'):
        instance.validateConfig(syntaxOnly=False)
