# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Chroma connection's token goes over plain http:// only to a server on this machine.

``connect`` refuses a connection that holds a token (its API key or its bearer token) and names an ``http://``
server that is not this machine, in words, before a CA file is written or a client is built. It refuses a token
on a URL that names no ``http://`` or ``https://`` scheme the same way: chromadb sends such a URL over plain http.
A server on this machine, an ``https://`` server, and any server for a connection holding no token are opened as
before. chromadb's
``Client`` is stood in, so nothing is sent.
"""

import pytest

pytest.importorskip('chromadb')

import nodes.store_chroma.client as chroma_client  # noqa: E402

from .._operator_ca import no_operator_ca  # noqa: E402

#: The token a connection holds
_TOKEN = 'chroma-test-cleartext-token'  # gitleaks:allow

#: A Chroma that is not this machine
_REMOTE_HOST = 'chroma.example.net'


class _Creds:
    """A fetched ``chroma`` credential, by its short field names."""

    def __init__(self, **fields):
        self.fields = fields


class _Client:
    """chromadb's Client as ``connect`` builds it: the headers each client was given are kept."""

    built = []

    def __init__(self, tenant, database, settings):
        _Client.built.append({'url': settings.chroma_server_host, 'headers': settings.chroma_server_headers})


@pytest.fixture
def client(monkeypatch):
    """The stand-in Client, fresh for each test, with no outbound CA on the server."""
    no_operator_ca(monkeypatch)
    monkeypatch.setattr(_Client, 'built', [])
    monkeypatch.setattr(chroma_client, 'Client', _Client)
    return _Client


@pytest.mark.parametrize('field', ['apikey', 'bearerToken'])
def test_a_token_over_http_to_another_machine_is_refused_before_a_client_is_built(client, field):
    with pytest.raises(ValueError) as refused:
        chroma_client.connect(_Creds(url=f'http://{_REMOTE_HOST}:8000', **{field: _TOKEN}), 't1', 'db1')

    message = str(refused.value)
    assert 'clear text' in message
    assert 'URL' in message, 'the sentence names the setting'
    assert _TOKEN not in message, 'the sentence never carries the token'
    assert _REMOTE_HOST not in message, 'the sentence never carries the address'
    assert 'Failed to connect' not in message, 'a refusal is not a failure to connect'
    assert client.built == []


@pytest.mark.parametrize('field', ['apikey', 'bearerToken'])
@pytest.mark.parametrize('url', [_REMOTE_HOST, f'{_REMOTE_HOST}:8000', f'//{_REMOTE_HOST}:8000', 'localhost:8000'])
def test_a_token_on_a_url_with_no_scheme_is_refused_before_a_client_is_built(client, field, url):
    """A URL with no scheme goes out over plain http (chromadb's reading): with a token it must say its scheme."""
    with pytest.raises(ValueError) as refused:
        chroma_client.connect(_Creds(url=url, **{field: _TOKEN}), 't1', 'db1')

    message = str(refused.value)
    assert message.startswith('This Chroma connection would send its token in clear text: its URL does not start')
    assert _TOKEN not in message, 'the sentence never carries the token'
    assert _REMOTE_HOST not in message and 'localhost:8000' not in message, 'the sentence never carries the URL'
    assert client.built == []


def test_a_connection_holding_no_token_may_name_a_url_with_no_scheme(client):
    """With no token there is nothing to read on the wire: the URL is chromadb's to interpret, as before."""
    chroma_client.connect(_Creds(url=_REMOTE_HOST), 't1', 'db1')

    [built] = client.built
    assert built['url'] == _REMOTE_HOST
    assert not built['headers']


@pytest.mark.parametrize('url', ['http://localhost:8000', 'http://127.0.0.1:8000'])
def test_a_token_over_http_to_this_machine_reaches_the_client(client, url):
    chroma_client.connect(_Creds(url=url, apikey=_TOKEN), 't1', 'db1')

    [built] = client.built
    assert built['url'] == url
    assert built['headers'] == {'x-chroma-token': _TOKEN}


def test_a_connection_holding_no_token_may_reach_another_machine_over_http(client):
    url = f'http://{_REMOTE_HOST}:8000'
    chroma_client.connect(_Creds(url=url), 't1', 'db1')

    [built] = client.built
    assert built['url'] == url
    assert not built['headers']


def test_a_token_over_https_to_another_machine_reaches_the_client(client):
    url = f'https://{_REMOTE_HOST}'
    chroma_client.connect(_Creds(url=url, bearerToken=_TOKEN), 't1', 'db1')

    [built] = client.built
    assert built['url'] == url
    assert built['headers'] == {'authorization': f'Bearer {_TOKEN}'}
