# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_gcs fetches its service account key when the pipeline starts and builds google-cloud-storage from it.

On the stand-in server: one fetch in beginGlobal, the key in the credentials
the client is built with, a refused fetch fails beginGlobal, endGlobal closes
the client, a bucket the connection does not list is refused before anything
is sent, and the node imports nothing of ``ai.egress``.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_gcs'

#: The service account key of the node's connection, as the stand-in server serves it
KEY = {'type': 'service_account', 'project_id': 'acme', 'client_email': 'reader@acme.example'}  # gitleaks:allow

#: The buckets the connection lists: one by name, the rest by pattern
BUCKETS = ('docs', 'team-*')


class _Client:
    """Stand-in for google.cloud.storage.Client: records what it was built with and its close."""

    built: list = []

    def __init__(self, project=None, credentials=None, client_options=None):
        self.project = project
        self.credentials = credentials
        self.client_options = client_options
        self.closed = False
        _Client.built.append(self)

    def bucket(self, name):
        raise AssertionError(f'bucket {name!r} reached the client')

    def close(self):
        self.closed = True


@pytest.fixture
def gcs(monkeypatch):
    """The node's IGlobal and IInstance modules; ``depends`` a no-op; the storage client and the key parse recorded."""
    from google.oauth2 import service_account

    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    for name in [name for name in sys.modules if name.startswith('nodes.tool_gcs')]:
        monkeypatch.delitem(sys.modules, name)
    node = SimpleNamespace(
        IGlobal=importlib.import_module('nodes.tool_gcs.IGlobal'),
        IInstance=importlib.import_module('nodes.tool_gcs.IInstance'),
        keys=[],
    )
    _Client.built = []
    monkeypatch.setattr(node.IGlobal.storage, 'Client', _Client)

    def parse(info, scopes=None):
        node.keys.append((info, scopes))
        return 'service-account-credentials'

    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info', staticmethod(parse))
    return node


def _iglobal(gcs, monkeypatch, server):
    """An IGlobal whose ``self.server`` is ``server`` (the engine's property, shadowed on the class)."""
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'server', server)
    monkeypatch.setattr(gcs.IGlobal.IGlobal, 'config', {'projectId': 'acme-prod'}, raising=False)
    return gcs.IGlobal.IGlobal()


def _server():
    return StandInServer({'google_storage': {'serviceAccountKey': json.dumps(KEY), 'scopes': list(BUCKETS)}})


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(gcs, monkeypatch):
    server = _server()
    iglobal = _iglobal(gcs, monkeypatch, server)

    iglobal.beginGlobal()
    assert server.fetches == [('google_storage', ())], 'one fetch, in beginGlobal'
    # KEY names no token_uri: Google's token endpoint is the one it signs in at
    assert gcs.keys == [
        (
            {**KEY, 'token_uri': 'https://oauth2.googleapis.com/token'},
            ['https://www.googleapis.com/auth/devstorage.read_only'],
        )
    ]
    [client] = _Client.built
    assert (client.project, client.credentials) == ('acme-prod', 'service-account-credentials')
    assert client.client_options.api_endpoint == 'https://storage.googleapis.com'

    iglobal.endGlobal()
    assert client.closed and iglobal.client is None


def test_a_key_saved_without_token_uri_signs_in_at_googles_token_endpoint(gcs, monkeypatch):
    """The real key parse requires token_uri; a key that names its own keeps it."""
    from google.oauth2 import service_account

    def parse(info, scopes=None):
        # As google-auth's own parse: a key without token_uri is refused
        if not info.get('token_uri'):
            raise ValueError('Service account info was not in the expected format, missing fields token_uri.')
        gcs.keys.append(info)
        return 'service-account-credentials'

    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info', staticmethod(parse))
    for key, expected in (
        (KEY, 'https://oauth2.googleapis.com/token'),
        ({**KEY, 'token_uri': 'https://oauth2.example/token'}, 'https://oauth2.example/token'),
    ):
        server = StandInServer({'google_storage': {'serviceAccountKey': json.dumps(key), 'scopes': list(BUCKETS)}})
        iglobal = _iglobal(gcs, monkeypatch, server)
        iglobal.beginGlobal()
        try:
            assert gcs.keys[-1]['token_uri'] == expected
        finally:
            iglobal.endGlobal()


def test_a_refused_fetch_fails_begin_global(gcs, monkeypatch):
    server = _server()
    server.refuse('google_storage', 'not_chosen', 'No connection is chosen for this node')
    iglobal = _iglobal(gcs, monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        iglobal.beginGlobal()
    assert _Client.built == []


def test_the_list_is_read_by_the_one_rule_every_connections_list_is_read_by(gcs, monkeypatch):
    """
    The node admits a bucket exactly where the server would admit it, not by a grammar of its own.

    fnmatch's classes are not the shared grammar's: a cross-kind range and a POSIX-style negation
    are no pattern at all and name nothing, and ``*`` names a bucket rather than any text.
    """
    from rocketlib.testing.credentials import StandInServer

    listed = ['docs', 'logs-*', 'bucket[A-z]', 'bucket[^0-9]']
    server = StandInServer({'google_storage': {'serviceAccountKey': json.dumps(KEY), 'scopes': listed}})
    iglobal = _iglobal(gcs, monkeypatch, server)
    iglobal.beginGlobal()
    try:
        assert iglobal.may_read('docs') is True
        assert iglobal.may_read('logs-2026') is True
        assert iglobal.may_read('bucketx') is False, 'a cross-kind range is not a pattern of this grammar'
        assert iglobal.may_read('bucket1') is False, 'a POSIX negation is not this grammar either'
        assert iglobal.may_read('') is False, 'no bucket is named by no name'
    finally:
        iglobal.endGlobal()


def test_a_name_that_is_not_a_bucket_name_is_refused_before_the_list_is_read(gcs, monkeypatch):
    """
    The SDK writes a bucket name into the request path as it is given, so the name must be one.

    A URL ends at its first "#": with a list holding "*-public", the name "secret#-public" would
    be admitted (it ends in "-public") and the request would read the bucket "secret", which the
    list does not cover. Nothing of the sort is a Cloud Storage name, so it is refused here.
    """
    from rocketlib.testing.credentials import StandInServer

    server = StandInServer({'google_storage': {'serviceAccountKey': json.dumps(KEY), 'scopes': ['*-public', '*']}})
    iglobal = _iglobal(gcs, monkeypatch, server)
    iglobal.beginGlobal()
    try:
        assert iglobal.may_read('docs-public') is True
        for name in ('secret#-public', 'other/../docs-public', 'docs public', 'Docs-Public', 'a', ''):
            assert iglobal.may_read(name) is False, name

        # The lengths are Cloud Storage's own: 63 for a plain name, 222 for a domain-named bucket
        # (one holding dots), whose every dot-separated component is itself at most 63
        dotted = '.'.join(['a' * 24] * 4)  # 99 characters, four components
        assert len(dotted) == 99 and iglobal.may_read(dotted) is True
        assert iglobal.may_read('b' * 63) is True
        assert iglobal.may_read('b' * 64) is False
        assert iglobal.may_read('.'.join(['c' * 64] * 2)) is False, 'a component longer than 63'
        assert iglobal.may_read('.'.join(['d' * 36] * 7)) is False, '258 characters, past 222'
    finally:
        iglobal.endGlobal()


def test_a_bucket_the_connection_does_not_list_is_refused_before_anything_is_sent(gcs, monkeypatch):
    iglobal = _iglobal(gcs, monkeypatch, _server())
    iglobal.beginGlobal()
    try:
        assert [iglobal.may_read(b) for b in ('docs', 'team-a', 'other', 'docsx')] == [True, True, False, False]

        instance = object.__new__(gcs.IInstance.IInstance)
        instance.IGlobal = iglobal
        monkeypatch.setattr(
            gcs.IInstance.IInstance,
            'settings',
            SimpleNamespace(bucketName='other', prefix='', maxDownloadBytes=100),
            raising=False,
        )
        # _Client.bucket raises: a refusal that reached the client would fail the test
        assert instance.list_files({}) == ["Error: Bucket 'other' is not one this connection may read."]
        assert instance.download_file({'file_name': 'a.txt'}) == {
            'error': "Bucket 'other' is not one this connection may read."
        }
    finally:
        iglobal.endGlobal()


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE.glob('*.py'):
        assert 'ai.egress' not in path.read_text(encoding='utf-8'), path.name
