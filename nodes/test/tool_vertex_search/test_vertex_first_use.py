# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Vertex AI Vector Search's start names the problem in one fixed sentence.

Saving no longer contacts Google, so the start says what the old save-time check
said: a key Google refuses, no usable credentials, an index endpoint that does not
exist, a deployed index that is not on it. Each sentence names what to fix (the
node's field, or its connection's key), never a host, key, id or the SDK's text, which goes to the debug log
only and stays on the raised error's cause. The classification itself is tested
in db_firestore/test_firestore_first_use.py (the module is the same file).
"""

import importlib
import sys
import types

import pytest
from rocketlib.testing.credentials import StandInServer

import nodes.core.gcp_auth as gcp_auth

_SECRET = 'raw SDK text: https://us-central1-aiplatform.googleapis.com said projects/acme/indexEndpoints/123'
_KEY = '{"type": "service_account", "project_id": "acme"}'
_CONFIG = {
    'location': 'us-central1',
    'indexEndpointId': '123',
    'deployedIndexId': 'deployed-1',
}


class NotFound(Exception):
    """A stand-in with the name of google.api_core.exceptions.NotFound (exceptions.py:333)."""

    code = 404


class RefreshError(Exception):
    """A stand-in with the name of google.auth.exceptions.RefreshError (exceptions.py:35)."""


class DefaultCredentialsError(Exception):
    """A stand-in with the name of google.auth.exceptions.DefaultCredentialsError (exceptions.py:44)."""


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def node(monkeypatch):
    """The node's IGlobal module with the installer stubbed and the debug log captured."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.tool_vertex_search.IGlobal')
    logged: list = []
    monkeypatch.setattr(module, 'debug', logged.append)
    monkeypatch.setattr(gcp_auth, 'get_gcp_credentials', lambda *a, **k: (object(), 'acme'))
    return module, logged


def _start(monkeypatch, module, config=None, endpoint=None):
    """Run beginGlobal over ``config``, on a connection holding the key, with the index endpoint stood in for."""
    view = _View(config or _CONFIG)
    monkeypatch.setattr(module.IGlobal, 'config', property(lambda self: view), raising=False)
    server = StandInServer(
        {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': _KEY}},
        scopes={'google': {name: [value] for name, value in _CONFIG.items()}},
    )
    monkeypatch.setattr(module.IGlobal, 'server', server, raising=False)
    monkeypatch.setattr(module, 'aiplatform', types.SimpleNamespace(MatchingEngineIndexEndpoint=endpoint))
    glb = module.IGlobal()
    glb.beginGlobal()
    return glb


def _raising(failure):
    def endpoint(**kwargs):
        raise failure

    return endpoint


def test_an_endpoint_that_does_not_exist_names_its_fields(node, monkeypatch):
    module, logged = node
    failure = NotFound(_SECRET)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, module, endpoint=_raising(failure))
    assert str(raised.value) == (
        'Vertex AI Vector Search: the index endpoint does not exist: '
        "check the node's Index Endpoint ID and Location, and the connection's project (its Project ID, else the "
        'one its service account key names)'
    )
    assert raised.value.__cause__ is failure
    assert any(_SECRET in line for line in logged)


def test_a_refused_key_names_the_connection(node, monkeypatch):
    module, _logged = node
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, module, endpoint=_raising(RefreshError(_SECRET)))
    assert str(raised.value) == (
        'Vertex AI Vector Search: Google refused the service account key: check the connection chosen for this '
        'node in Agent Connections'
    )


def test_a_refused_sign_in_names_the_connections_key_and_the_clock(node, monkeypatch):
    module, _logged = node
    # google/oauth2/_client.py:51 words a refused sign-in "<error>: <error_description>"; invalid_grant is also
    # what a server clock out of step gets
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, module, endpoint=_raising(RefreshError('invalid_grant: Invalid JWT Signature.')))
    assert str(raised.value) == (
        "Vertex AI Vector Search: Google refused the service account's sign-in (invalid_grant): "
        "check the key of the connection chosen for this node in Agent Connections, and that this server's clock "
        'is right'
    )


def test_a_deployed_index_not_on_the_endpoint_names_both_ids_fields(node, monkeypatch):
    module, _logged = node
    endpoint = lambda **kwargs: types.SimpleNamespace(deployed_indexes=[types.SimpleNamespace(id='other')])  # noqa: E731
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, module, endpoint=endpoint)
    assert str(raised.value) == (
        'Vertex AI Vector Search: the deployed index is not on the index endpoint: '
        "check the node's Deployed Index ID and Index Endpoint ID"
    )
    assert 'deployed-1' not in str(raised.value) and '123' not in str(raised.value)


def test_no_usable_credentials_points_to_the_connections_key(node, monkeypatch):
    module, logged = node
    failure = gcp_auth.GCPAuthError(f'Invalid Service Account format: {_SECRET}')
    failure.__context__ = DefaultCredentialsError(_SECRET)

    def refuse(*args, **kwargs):
        raise failure

    monkeypatch.setattr(gcp_auth, 'get_gcp_credentials', refuse)
    with pytest.raises(RuntimeError) as raised:
        _start(monkeypatch, module, endpoint=_raising(AssertionError('unused')))
    assert str(raised.value) == (
        'Vertex AI Vector Search: no usable Google credentials: check the service account key of the connection '
        'chosen for this node in Agent Connections'
    )
    assert raised.value.__cause__ is failure
    assert any(_SECRET in line for line in logged)


def test_the_deployed_index_on_the_endpoint_starts(node, monkeypatch):
    module, _logged = node
    endpoint = lambda **kwargs: types.SimpleNamespace(deployed_indexes=[types.SimpleNamespace(id='deployed-1')])  # noqa: E731
    glb = _start(monkeypatch, module, endpoint=endpoint)
    assert glb.index_endpoint is not None and glb.project_id == 'acme'
