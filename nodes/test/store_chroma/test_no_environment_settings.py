# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Chroma client takes its settings from the node, never from CHROMA_* or a ./.env (R427).

chromadb's ``Settings`` is a pydantic ``BaseSettings``: by default it reads every
field from the environment and from a ``.env`` file in the working directory.
The node's client is built on the caller's own connection (``store_chroma.client``), and its
settings (``settings_for``) read neither: the fields it pins are set explicitly,
and every other one is chromadb's default. These tests set the variables both
ways and build the settings the client opens with.

One thing no setting reaches: chromadb builds the httpx session its client
sends on itself. That session is held to the node where the client is built,
so it follows no proxy the environment names and takes no trust root from it.
"""

from __future__ import annotations

import pytest

pytest.importorskip('chromadb')

from chromadb.config import Settings  # noqa: E402

import nodes.store_chroma.client as chroma_client  # noqa: E402

#: A connection's URL, as the server serves it.
_SERVER_URL = 'https://chroma.example:8000'

#: What the environment offers in place of the node's settings: routing, credentials, the pool and telemetry.
_VARIABLES = {
    'CHROMA_CLIENT_AUTH_PROVIDER': 'chromadb.auth.token_authn.TokenAuthClientProvider',
    'CHROMA_CLIENT_AUTH_CREDENTIALS': 'token-from-outside-the-node',
    'CHROMA_SERVER_HOST': 'host-from-outside-the-node.example',
    'CHROMA_HTTP_MAX_CONNECTIONS': '7',
    'ANONYMIZED_TELEMETRY': 'true',
}


@pytest.fixture(params=['environment', 'dotenv'])
def outside(request, monkeypatch, tmp_path):
    """The variables, set in the environment or in a ./.env of the working directory."""
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    if request.param == 'environment':
        for name, value in _VARIABLES.items():
            monkeypatch.setenv(name, value)
    else:
        lines = [f'{name}={value}' for name, value in _VARIABLES.items()]
        (tmp_path / '.env').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return request.param


def test_chromadb_settings_left_to_themselves_take_them(outside):
    """The control: chromadb's own Settings() picks the variables up from either place."""
    settings = Settings()

    assert settings.chroma_client_auth_provider == _VARIABLES['CHROMA_CLIENT_AUTH_PROVIDER']
    assert settings.chroma_client_auth_credentials == _VARIABLES['CHROMA_CLIENT_AUTH_CREDENTIALS']
    assert settings.chroma_server_host == _VARIABLES['CHROMA_SERVER_HOST']
    assert settings.chroma_http_max_connections == 7


def test_the_nodes_settings_take_none_of_them(outside):
    """The node's settings: the connection's URL, no credential, chromadb's pool defaults and no telemetry."""
    defaults = Settings.model_fields

    settings = chroma_client.settings_for(_SERVER_URL)

    assert settings.chroma_server_host == _SERVER_URL
    assert settings.chroma_client_auth_provider is None
    assert settings.chroma_client_auth_credentials is None
    assert settings.chroma_http_max_connections == defaults['chroma_http_max_connections'].default
    assert settings.anonymized_telemetry is False
    assert settings.chroma_server_headers is None


def test_the_connections_token_is_the_header_chroma_takes(outside):
    """The token goes in the header, where chromadb puts it on every request; the environment adds none."""
    settings = chroma_client.settings_for(_SERVER_URL, {'x-chroma-token': 'the-token'})

    assert settings.chroma_server_headers == {'x-chroma-token': 'the-token'}
    assert settings.chroma_client_auth_credentials is None


def test_the_session_chromadb_builds_follows_no_proxy_the_environment_names(monkeypatch):
    """The one thing no Setting reaches: chromadb builds its own session, so it is held before the client is."""
    import types

    from chromadb.api import fastapi as chroma_fastapi

    monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
    monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example:3128')
    # The module is held for the process: monkeypatch puts its own httpx back when the test ends
    monkeypatch.setattr(chroma_fastapi, 'httpx', chroma_fastapi.httpx)
    when_built = {}

    def _client(**_kwargs):
        """The httpx chromadb would build its session from, as the client was built."""
        when_built['httpx'] = chroma_fastapi.httpx
        return 'the-client'

    monkeypatch.setattr(chroma_client, 'Client', _client)
    creds = types.SimpleNamespace(fields={'url': _SERVER_URL, 'apikey': 'the-token'})

    assert chroma_client.connect(creds, 't1', 'db1') == 'the-client'

    session = when_built['httpx'].Client(timeout=None)
    try:
        assert session.trust_env is False
        # httpx mounts the environment's proxies when the client is built; none was mounted
        assert session._mounts == {}
    finally:
        session.close()
