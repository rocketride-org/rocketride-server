# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Chroma connection's CA certificate reaches the client, and its file is gone once the client is built.

chromadb takes a CA as a file path, which httpx reads while the client is
built. ``connect`` writes the connection's CA to a file, hands chromadb its
path, and removes the file whether the client opened or not. chromadb's
``Client`` is stood in, so nothing is sent.
"""

import os

import pytest

pytest.importorskip('chromadb')

import nodes.store_chroma.client as chroma_client  # noqa: E402

from .._operator_ca import no_operator_ca, operator_ca  # noqa: E402

#: A CA certificate as a connection holds it.
_CA = '-----BEGIN CERTIFICATE-----\nMIIBthe-private-ca\n-----END CERTIFICATE-----'


class _Creds:
    """A fetched ``chroma`` credential, by its short field names."""

    def __init__(self, **fields):
        self.fields = {'url': 'https://chroma.internal:8000', **fields}


class _Client:
    """chromadb's Client as ``connect`` builds it: what the CA file held at that moment is kept."""

    seen = []
    fail = False

    def __init__(self, tenant, database, settings):
        path = settings.chroma_server_ssl_verify
        if path is None:
            _Client.seen.append((None, None))
        else:
            with open(path, encoding='utf-8') as ca:
                _Client.seen.append((path, ca.read()))
        if _Client.fail:
            raise ValueError('the server refused the handshake')


@pytest.fixture
def client(monkeypatch):
    """The stand-in Client, fresh for each test, with no outbound CA on the server unless the test sets one."""
    no_operator_ca(monkeypatch)
    monkeypatch.setattr(_Client, 'seen', [])
    monkeypatch.setattr(_Client, 'fail', False)
    monkeypatch.setattr(chroma_client, 'Client', _Client)
    return _Client


def _usual() -> str:
    """The usual roots (certifi's), as the trust file opens with them."""
    import certifi

    with open(certifi.where(), encoding='ascii') as roots:
        return roots.read().strip()


def test_the_ca_reaches_chromadb_and_its_file_is_removed_once_the_client_is_built(client):
    chroma_client.connect(_Creds(caCertificate=_CA), 't1', 'db1')

    [(path, text)] = client.seen
    # httpx trusts the file INSTEAD of its own roots: a connection naming a CA stays pinned to it, no public root
    assert text == _CA + '\n'
    assert not os.path.exists(path)


def test_a_pinned_connection_trusts_its_ca_and_the_servers_outbound_ca_and_no_public_root(client, monkeypatch):
    operator = operator_ca(monkeypatch, 'Chroma test operator CA')
    chroma_client.connect(_Creds(caCertificate=_CA), 't1', 'db1')

    [(path, text)] = client.seen
    assert text == '\n'.join([operator.strip(), _CA]) + '\n'
    assert not os.path.exists(path)


def test_the_servers_outbound_ca_is_trusted_for_a_connection_naming_none(client, monkeypatch):
    operator = operator_ca(monkeypatch, 'Chroma test operator CA')
    chroma_client.connect(_Creds(), 't1', 'db1')

    [(path, text)] = client.seen
    assert text == _usual() + '\n' + operator.strip() + '\n'
    assert not os.path.exists(path)


def test_no_ca_anywhere_keeps_chromadbs_own_roots(client):
    # No CA on the connection and none on the server: no file, chromadb's default trust, as before
    chroma_client.connect(_Creds(), 't1', 'db1')

    assert client.seen == [(None, None)]


def test_the_ca_file_is_removed_when_the_client_fails_to_open(client):
    client.fail = True

    with pytest.raises(Exception, match='Failed to connect to Chroma'):
        chroma_client.connect(_Creds(caCertificate=_CA), 't1', 'db1')

    [(path, _text)] = client.seen
    assert not os.path.exists(path)


def test_a_connection_with_no_ca_keeps_the_usual_roots():
    settings = chroma_client.settings_for('https://chroma.internal:8000')

    assert settings.chroma_server_ssl_verify is None
