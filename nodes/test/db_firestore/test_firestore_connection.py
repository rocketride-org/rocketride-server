# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
db_firestore fetches its Google connection when the pipeline starts and signs in with its key.

The project is the connection's: its Project ID when it names one, else the one its key names.
"""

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


def _grant(key=KEY, **fields):
    """The Google connection in its service account mode, as the node reads it: flat fields by short name."""
    return {'google': {'credentialMode': 'serviceAccount', 'serviceAccountKey': json.dumps(key), **fields}}


#: The refusal of a connection Project ID that is not a Google Cloud project ID; it never repeats the value
NOT_A_PROJECT_ID = (
    "Firestore: the Google connection's Project ID (projectId) is not a Google Cloud project ID: give 6 to 30 "
    'lowercase letters, digits and hyphens, starting with a letter and not ending with a hyphen, or leave it empty '
    'to use the project of the key'
)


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
    """The node's IGlobal on the stand-in server, with the default database (the project is the key's)."""
    monkeypatch.setattr(glb.IGlobal, 'server', server)
    monkeypatch.setattr(glb.IGlobal, 'config', property(lambda self: _View(database='(default)')), raising=False)
    return glb.IGlobal()


def test_the_key_is_fetched_once_and_signs_the_client_in_and_end_global_closes_it(glb, monkeypatch):
    server = StandInServer(_grant())
    node = _node(glb, monkeypatch, server)

    node.beginGlobal()

    assert server.fetches == ['google'], 'one fetch, in beginGlobal'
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


def test_the_project_is_the_one_the_connections_key_names(glb, monkeypatch):
    other = {**KEY, 'project_id': '  globex  '}
    node = _node(glb, monkeypatch, StandInServer(_grant(other)))

    node.beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == 'globex', 'the key names the project, trimmed'


@pytest.mark.parametrize(
    'key',
    [
        {'type': 'service_account', 'private_key': 'test-key'},  # gitleaks:allow
        {**KEY, 'project_id': '   '},
    ],
    ids=['no project_id', 'a blank project_id'],
)
def test_a_key_that_names_no_project_fails_the_start_before_any_client(glb, monkeypatch, key):
    node = _node(glb, monkeypatch, StandInServer(_grant(key)))

    with pytest.raises(RuntimeError) as refused:
        node.beginGlobal()

    assert str(refused.value) == (
        'Firestore: the Google connection names no Google Cloud project: set its Project ID, or use the key file '
        'Google Cloud gave for the service account, which names its project (project_id)'
    )
    assert BUILT == [], 'no client is built'


def test_the_connections_project_id_opens_its_project_in_place_of_the_keys(glb, monkeypatch):
    """A key made in project A whose account holds its roles in project B: the connection's Project ID opens B."""
    node = _node(glb, monkeypatch, StandInServer(_grant(projectId='  globex-data  ')))

    node.beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == 'globex-data', "the connection's Project ID, trimmed, not the key's acme"


@pytest.mark.parametrize('empty', ['', '   ', None], ids=['empty', 'blank', 'null'])
def test_an_empty_project_id_opens_the_keys_project(glb, monkeypatch, empty):
    node = _node(glb, monkeypatch, StandInServer(_grant(projectId=empty)))

    node.beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == 'acme'


def test_a_project_id_opens_its_project_when_the_key_names_none(glb, monkeypatch):
    key = {'type': 'service_account', 'private_key': 'test-key'}  # gitleaks:allow
    node = _node(glb, monkeypatch, StandInServer(_grant(key, projectId='globex-data')))

    node.beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == 'globex-data'


@pytest.mark.parametrize(
    'value',
    [
        '..',
        'globex/data',
        'projects/globex-data',
        '../globex-data',
        'Globex-data',
        '1globex',
        'globex-',
        'abcde',
        'a' * 31,
        'globex data',
        'globex\ndata',
        'globex_data',
        'globex.data',
    ],
)
def test_a_project_id_that_is_not_a_google_project_id_is_refused_before_any_client(glb, monkeypatch, value):
    node = _node(glb, monkeypatch, StandInServer(_grant(projectId=value)))

    with pytest.raises(ValueError) as refused:
        node.beginGlobal()

    assert str(refused.value) == NOT_A_PROJECT_ID
    assert BUILT == [], 'no client is built'


@pytest.mark.parametrize('value', ['abcdef', 'a' * 30, 'globex-data-2'])
def test_a_project_id_of_googles_form_is_taken_at_either_length_bound(glb, monkeypatch, value):
    node = _node(glb, monkeypatch, StandInServer(_grant(projectId=value)))

    node.beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == value


def test_a_project_stored_on_the_node_is_not_read(glb, monkeypatch):
    """The node's own Project ID is gone: a value left in its config never picks the project."""
    monkeypatch.setattr(glb.IGlobal, 'server', StandInServer(_grant()))
    monkeypatch.setattr(
        glb.IGlobal, 'config', property(lambda self: _View(projectId='elsewhere', database='(default)')), raising=False
    )
    glb.IGlobal().beginGlobal()

    [client] = BUILT
    assert client.kwargs['project'] == 'acme'


def test_end_global_closes_the_transport_the_sdk_built(glb, monkeypatch):
    node = _node(glb, monkeypatch, StandInServer(_grant()))
    node.beginGlobal()
    [client] = BUILT
    transport = client._firestore_api_internal._transport

    node.endGlobal()

    assert client.closed and transport.closed


def test_a_failed_start_closes_the_transport_the_sdk_built(glb, monkeypatch):
    monkeypatch.setattr(_Client, 'failure', NotFound('no such database'))
    node = _node(glb, monkeypatch, StandInServer(_grant()))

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
    server = StandInServer(_grant())
    server.refuse('google', 'not_chosen', 'No connection is chosen for this node')

    with pytest.raises(CredentialRefused) as refused:
        _node(glb, monkeypatch, server).beginGlobal()

    assert refused.value.code == 'not_chosen'
    assert BUILT == [], 'no client is built'


def test_the_node_imports_nothing_of_the_egress_proxy():
    for name in ('IGlobal.py', 'IInstance.py', 'IValidator.py'):
        source = (NODE / name).read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'grpc_sdk' not in source, name
