# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""db_firestore fetches its Google Cloud connection when the pipeline starts and signs in with its key."""

import importlib
import json
import sys
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_firestore'

#: The connection's service account key file, as the stand-in server serves it
KEY = {'type': 'service_account', 'project_id': 'acme', 'private_key': 'test-key'}  # gitleaks:allow

#: Every Firestore client the start built
BUILT: list = []


class NotFound(Exception):
    """Stand-in for Google's NotFound: a missing database fails the start."""


class _Transport:
    """Stand-in for the SDK's gRPC transport: records its close."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _Client:
    """Stand-in for ``firestore.Client``: records its arguments and its close; builds its API on the first call."""

    #: What the start's collection listing raises, or None
    failure = None

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.project = kwargs.get('project')
        self._emulator_host = None
        self._firestore_api_internal = None
        self.closed = False
        BUILT.append(self)

    def collections(self):
        # The SDK builds its API and the transport under it on the first call
        self._firestore_api_internal = types.SimpleNamespace(_transport=_Transport())
        if self.failure is not None:
            raise self.failure
        return iter(())

    def close(self):
        # As the SDK's own close: the HTTP session only, never the gRPC transport
        self.closed = True


class _Parsed:
    """The key as google-auth parses it: the credentials it gives are its info, its scopes and how they sign in."""

    def __init__(self, info, scopes):
        self.signed_in = ('signed-in', info, scopes)

    def with_always_use_jwt_access(self, value):
        return (*self.signed_in, 'self-signed' if value else 'token endpoint')


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


@pytest.fixture
def glb(monkeypatch):
    """The node's IGlobal module, with the installer, the SDK's client and the key's sign-in stood in."""
    depends = types.ModuleType('depends')
    depends.depends = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    module = importlib.import_module('nodes.db_firestore.IGlobal')
    monkeypatch.setattr(module, 'firestore', types.SimpleNamespace(Client=_Client))
    monkeypatch.setattr(module, 'debug', lambda *_a: None)

    # google.oauth2.service_account: the key's info becomes the credentials the client is given, and how they sign in
    oauth2 = types.ModuleType('google.oauth2')
    oauth2.service_account = types.SimpleNamespace(
        Credentials=types.SimpleNamespace(from_service_account_info=lambda info, scopes: _Parsed(info, tuple(scopes)))
    )
    monkeypatch.setitem(sys.modules, 'google.oauth2', oauth2)
    BUILT.clear()
    return module


def _node(glb, monkeypatch, server):
    """The node's IGlobal on the stand-in server, with a project and the default database."""
    monkeypatch.setattr(glb.IGlobal, 'server', server)
    monkeypatch.setattr(
        glb.IGlobal, 'config', property(lambda self: _View(projectId='acme', database='(default)')), raising=False
    )
    return glb.IGlobal()


def test_the_key_is_fetched_once_and_signs_the_client_in_and_end_global_closes_it(glb, monkeypatch):
    server = StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}})
    node = _node(glb, monkeypatch, server)

    node.beginGlobal()

    assert server.fetches == ['google_cloud'], 'one fetch, in beginGlobal'
    [client] = BUILT
    assert client.kwargs == {
        'project': 'acme',
        # The key signs its own tokens: none is fetched (test_firestore_no_environment.py)
        'credentials': ('signed-in', KEY, ('https://www.googleapis.com/auth/datastore',), 'self-signed'),
        'database': '(default)',
    }
    assert node.client is client

    node.endGlobal()
    assert client.closed and node.client is None


def test_end_global_closes_the_transport_the_sdk_built(glb, monkeypatch):
    node = _node(glb, monkeypatch, StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}}))
    node.beginGlobal()
    [client] = BUILT
    transport = client._firestore_api_internal._transport

    node.endGlobal()

    assert client.closed and transport.closed


def test_a_failed_start_closes_the_transport_the_sdk_built(glb, monkeypatch):
    monkeypatch.setattr(_Client, 'failure', NotFound('no such database'))
    node = _node(glb, monkeypatch, StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}}))

    with pytest.raises(RuntimeError):
        node.beginGlobal()

    [client] = BUILT
    assert client.closed and client._firestore_api_internal._transport.closed
    assert node.client is None


def test_a_client_that_made_no_call_has_no_transport_to_close(glb):
    client = _Client(project='acme')
    glb.close_transport(client)
    assert client._firestore_api_internal is None, 'no transport is built just to close it'

    # An SDK version that keeps its API elsewhere is skipped
    del client._firestore_api_internal
    glb.close_transport(client)


def test_a_refused_fetch_fails_the_start_with_its_code(glb, monkeypatch):
    server = StandInServer({'google_cloud': {'serviceAccountKey': json.dumps(KEY)}})
    server.refuse('google_cloud', 'not_chosen', 'No connection is chosen for this node')

    with pytest.raises(CredentialRefused) as refused:
        _node(glb, monkeypatch, server).beginGlobal()

    assert refused.value.code == 'not_chosen'
    assert BUILT == [], 'no client is built'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py', 'IValidator.py'):
        source = (NODE / name).read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'grpc_sdk' not in source, name
