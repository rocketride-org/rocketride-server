# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Chroma client takes its settings from the node's config, never from CHROMA_* or a ./.env (R424).

chromadb's ``Settings`` is a pydantic ``BaseSettings``: by default it reads every
field from the environment and from a ``.env`` file in the working directory,
and the client authenticates with ``chroma_client_auth_provider`` and
``chroma_client_auth_credentials`` when they are set (chromadb/api/fastapi.py).
The node builds its client with settings that read neither, so a keyless cloud
profile (a self-hosted server that takes no token) sends no auth at all. These
tests set the variables both ways and build the real ``chromadb.HttpClient``
settings, stopping before the client connects.
"""

from __future__ import annotations

import pytest

chromadb = pytest.importorskip('chromadb')

import rocketlib  # noqa: E402
from chromadb.config import Settings  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

#: What the environment offers in place of the node's settings.
_VARIABLES = {
    'CHROMA_CLIENT_AUTH_PROVIDER': 'chromadb.auth.token_authn.TokenAuthClientProvider',
    'CHROMA_CLIENT_AUTH_CREDENTIALS': 'token-from-outside-the-node',
    'CHROMA_SERVER_HOST': 'host-from-outside-the-node.example',
}


@pytest.fixture(params=['environment', 'dotenv'])
def outside(request, monkeypatch, tmp_path):
    """The CHROMA_* variables, set in the environment or in a ./.env of the working directory."""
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


def test_the_nodes_settings_take_none_of_them(outside):
    """The node's settings have no auth provider, no credentials and no host of the environment's."""
    from nodes.store_chroma.chroma import _client_settings

    settings = _client_settings()

    assert settings.chroma_client_auth_provider is None
    assert settings.chroma_client_auth_credentials is None
    assert settings.chroma_server_host is None


def test_a_keyless_cloud_client_gets_no_auth(monkeypatch, outside):
    """A cloud profile with no key builds its client with no token header and no auth provider.

    ``ClientCreator`` is stood in so the real ``HttpClient`` hands back the
    settings it built instead of connecting. With chromadb's own settings the
    environment's host would even make ``HttpClient`` refuse the node's host.
    """
    from nodes.store_chroma import chroma

    monkeypatch.setattr(chromadb, 'ClientCreator', lambda tenant, database, settings: settings)
    monkeypatch.setattr(chroma.Store, '_enforceServerVersion', lambda self: None)
    config = resolveConfig(rocketlib.getServiceSchema('chroma'), {'profile': 'cloud', 'cloud': {'host': 'h'}})
    assert config['apikey'] is None

    settings = chroma.Store('chroma', config, {}).client

    assert settings.chroma_server_host == 'h'
    assert settings.chroma_server_headers is None
    assert settings.chroma_client_auth_provider is None
    assert settings.chroma_client_auth_credentials is None


def test_a_cloud_key_travels_in_the_token_header_only(monkeypatch, outside):
    """The happy path: the node's key is the x-chroma-token header, and still no auth provider of the environment's."""
    from nodes.store_chroma import chroma

    monkeypatch.setattr(chromadb, 'ClientCreator', lambda tenant, database, settings: settings)
    monkeypatch.setattr(chroma.Store, '_enforceServerVersion', lambda self: None)
    config = resolveConfig(
        rocketlib.getServiceSchema('chroma'), {'profile': 'cloud', 'cloud': {'host': 'h', 'apikey': 'node-token'}}
    )

    settings = chroma.Store('chroma', config, {}).client

    assert settings.chroma_server_headers == {'x-chroma-token': 'node-token'}
    assert settings.chroma_client_auth_provider is None
    assert settings.chroma_client_auth_credentials is None
