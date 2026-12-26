# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Ollama's client takes the fixed local key and its connection's server, never OPENAI_* from the environment.

ChatOpenAI given no key reads OPENAI_API_KEY, and the openai SDK under it does
the same; given no base URL they read OPENAI_API_BASE and OPENAI_BASE_URL. An
Ollama server takes any key and neither the node nor its Ollama connection has
a key setting, so it always sends the fixed local key, and the connection's
server address always goes to the client. These tests build the real driver
and the real langchain-openai and openai clients with every one of those
variables set; no request is sent.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Mapping

import pytest

pytest.importorskip('langchain_openai')

import rocketlib  # noqa: E402
from rocketlib.config import resolveConfig  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_ollama', 'ollama.py'
)

#: The server the node's Ollama connection names by default.
_SERVER = 'http://localhost:11434/v1'

#: What the environment offers in place of the node's key and server.
_ENVIRONMENT = {
    'OPENAI_API_KEY': 'sk-from-environment',
    'OPENAI_API_BASE': 'https://api-base-from-environment.example/v1',
    'OPENAI_BASE_URL': 'https://base-url-from-environment.example/v1',
}


class _WithKey(Mapping):
    """The resolved view with an ``apikey`` entry, as a hand-written config holding a key would give it."""

    def __init__(self, view, apikey):
        self._view = view
        self._apikey = apikey

    def __getitem__(self, name):
        return self._apikey if name == 'apikey' else self._view[name]

    def __iter__(self):
        return iter(self._view)

    def __len__(self):
        return len(self._view)

    def __getattr__(self, name):
        return getattr(self._view, name)


@pytest.fixture
def environment(monkeypatch):
    """Every OPENAI_* variable the SDKs would read, set."""
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)


def _chat(config=None, apikey=..., serverbase=_SERVER):
    """The node's driver over the resolved config and its connection's ``serverbase``; ``apikey`` adds a stored key."""
    schema = rocketlib.getServiceSchema('rocketride.llm_ollama')
    assert schema is not None, 'llm_ollama is not registered with the engine'
    view = resolveConfig(schema, config or {})
    if apikey is not ...:
        view = _WithKey(view, apikey)
    spec = importlib.util.spec_from_file_location('_llm_ollama_no_environment_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Chat('llm_ollama', view, {}, serverbase)


def _key(llm):
    """The key the LangChain object holds."""
    return llm.openai_api_key.get_secret_value()


def test_a_node_without_a_key_sends_the_local_key_to_its_connections_server(environment):
    """The schema has no key: the client gets the fixed local key and the connection's server, not OPENAI_*."""
    llm = _chat()._llm

    assert _key(llm) == 'dummy-key'
    assert llm.openai_api_base == 'http://localhost:11434/v1'
    assert llm.root_client.api_key == 'dummy-key'
    assert str(llm.root_client.base_url).startswith('http://localhost:11434/v1')


@pytest.mark.parametrize('apikey', [None, '', '   ', 'node-key'])
def test_the_node_reads_no_key_and_always_sends_the_local_key(environment, apikey):
    """The node has no key setting. Red on the code that read an ``apikey`` from the config and sent it."""
    llm = _chat(apikey=apikey, serverbase='http://ollama.internal:11434')._llm

    assert _key(llm) == 'dummy-key'
    assert llm.root_client.api_key == 'dummy-key'
    assert llm.openai_api_base == 'http://ollama.internal:11434/v1'


@pytest.mark.parametrize(
    'serverbase', ['http://admin:S3cret-typed@ollama.internal:11434', 'http://admin@ollama.internal:11434/v1']
)
def test_a_server_address_that_carries_a_login_is_refused(environment, serverbase):
    """Red on the code that sent the login in the plain LLM URL field to the server as a Basic header."""
    with pytest.raises(ValueError) as refused:
        _chat(serverbase=serverbase)
    said = str(refused.value)
    assert said.startswith("Ollama: the Ollama connection's LLM URL holds a login") and 'OpenAI-Compatible API' in said
    assert 'S3cret-typed' not in said and 'admin' not in said and 'ollama.internal' not in said


@pytest.mark.parametrize('serverbase', [None, '', '   '], ids=['absent', 'empty', 'blank'])
def test_a_connection_with_no_server_address_is_refused_by_name(environment, serverbase):
    """No address is never left to ChatOpenAI, which would read OPENAI_API_BASE in its place."""
    with pytest.raises(ValueError, match="^Ollama: the Ollama connection's LLM URL is empty$"):
        _chat(serverbase=serverbase)


def test_the_server_address_is_no_setting_of_the_node():
    """No conversion: a pipe that still stores the address in the node's config is refused, the key named."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='serverbase'):
        resolveConfig(rocketlib.getServiceSchema('rocketride.llm_ollama'), {'serverbase': _SERVER})


def test_the_global_fetches_the_ollama_connection_and_checks_its_models(environment, monkeypatch):
    """The global builds the chat on the connection's server, and every call's model is the connection's to allow."""
    import sys
    from types import SimpleNamespace

    from rocketlib.testing.credentials import StandInServer

    from nodes.llm_ollama.IGlobal import IGlobal

    from ..framework.controls import control_config

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))
    served = StandInServer(
        {'ollama': {'serverbase': 'http://ollama.internal:11434'}}, scopes={'ollama': {'model': '*'}}
    )

    class _Global(IGlobal):
        """The node's IGlobal with the control's config, endpoint and server the engine would give it."""

        server = served
        config = control_config('rocketride.llm_ollama')
        IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb = _Global()
    glb.beginGlobal()
    try:
        assert served.fetches == ['ollama']
        assert glb._chat._llm.openai_api_base == 'http://ollama.internal:11434/v1'
        assert glb._chat.connection is not None and glb._chat.connection.type == 'ollama'
    finally:
        glb.endGlobal()


def test_the_chat_builds_one_http_client_that_end_global_closes(environment):
    """The client carries no proxy or certificate from the environment, and endGlobal closes it."""
    from nodes.llm_ollama.IGlobal import IGlobal

    chat = _chat()
    http_client = chat._http_client
    assert http_client.trust_env is False
    assert chat._llm.root_client._client is http_client
    # And the async client the SDK holds for async calls is the chat's own, built the same way
    http_async_client = chat._http_async_client
    assert http_async_client.trust_env is False
    assert chat._llm.root_async_client._client is http_async_client

    glb = IGlobal.__new__(IGlobal)
    glb._chat = chat
    glb.endGlobal()

    assert http_client.is_closed and http_async_client.is_closed
    assert glb._chat is None


def test_the_servers_certificate_is_checked_against_the_system_trust_store(environment, monkeypatch):
    """The Ollama server is the user's own: the client's context is the system's default one, checking on."""
    import ssl

    made = []
    default_context = ssl.create_default_context

    def recording(*args, **kwargs):
        context = default_context(*args, **kwargs)
        if not args and not kwargs:
            made.append(context)
        return context

    monkeypatch.setattr(ssl, 'create_default_context', recording)
    chat = _chat()
    try:
        for client in (chat._http_client, chat._http_async_client):
            context = client._transport._pool._ssl_context

            assert any(context is system for system in made)
            assert context.verify_mode == ssl.CERT_REQUIRED
            assert context.check_hostname is True
    finally:
        chat.close()


def test_a_reasoning_stream_sends_through_the_chats_own_client(environment):
    """The raw openai client of the reasoning stream sends through the chat's client, so endGlobal closes it too."""
    chat = _chat()

    raw = chat.raw_openai_client()

    assert raw._client is chat._http_client
    assert chat._raw_http_client is None


def test_a_chat_that_fails_to_build_closes_its_client(environment, monkeypatch):
    """No endGlobal follows a failed start, so the half-built chat closes the client it opened."""
    import httpx
    import openai

    opened = []

    def opening(original):
        def build(*args, **kwargs):
            client = original(*args, **kwargs)
            opened.append(client)
            return client

        return build

    def refusing(*_args, **_kwargs):
        raise ValueError('refused')

    monkeypatch.setattr(openai, 'DefaultHttpxClient', opening(openai.DefaultHttpxClient))
    monkeypatch.setattr(openai, 'DefaultAsyncHttpxClient', opening(openai.DefaultAsyncHttpxClient))
    spec = importlib.util.spec_from_file_location('_llm_ollama_half_built_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'ChatOpenAI', refusing)
    view = resolveConfig(rocketlib.getServiceSchema('rocketride.llm_ollama'), {})

    with pytest.raises(ValueError, match='refused'):
        module.Chat('llm_ollama', view, {}, _SERVER)

    assert len(opened) == 2 and isinstance(opened[0], httpx.Client) and isinstance(opened[1], httpx.AsyncClient)
    assert opened[0].is_closed and opened[1].is_closed


def test_a_chat_whose_async_client_fails_to_build_closes_its_sync_client(environment, monkeypatch):
    """The async client fails after the sync one exists: no endGlobal follows, so the chat closes the sync client."""
    import httpx
    import openai

    opened = []
    real = openai.DefaultHttpxClient

    def opening(*args, **kwargs):
        client = real(*args, **kwargs)
        opened.append(client)
        return client

    def refusing(*_args, **_kwargs):
        raise ValueError('the async client could not be built')

    monkeypatch.setattr(openai, 'DefaultHttpxClient', opening)
    monkeypatch.setattr(openai, 'DefaultAsyncHttpxClient', refusing)
    spec = importlib.util.spec_from_file_location('_llm_ollama_half_built_async_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    view = resolveConfig(rocketlib.getServiceSchema('rocketride.llm_ollama'), {})

    with pytest.raises(ValueError, match='async client could not be built'):
        module.Chat('llm_ollama', view, {}, _SERVER)

    assert len(opened) == 1 and isinstance(opened[0], httpx.Client)
    assert opened[0].is_closed, 'the failed start left its client open'
