# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Ollama's client takes the node's key and server, never OPENAI_* from the environment (R424).

ChatOpenAI given no key reads OPENAI_API_KEY, and the openai SDK under it does
the same; given no base URL they read OPENAI_API_BASE and OPENAI_BASE_URL. An
Ollama server takes any key, so a node with none, or a blank one, sends the
fixed local key, and the server address always goes to the client. These tests
build the real driver and the real langchain-openai and openai clients with
every one of those variables set; no request is sent.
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

#: What the environment offers in place of the node's key and server.
_ENVIRONMENT = {
    'OPENAI_API_KEY': 'sk-from-environment',
    'OPENAI_API_BASE': 'https://api-base-from-environment.example/v1',
    'OPENAI_BASE_URL': 'https://base-url-from-environment.example/v1',
}


class _WithKey(Mapping):
    """The resolved view with an ``apikey`` entry, as a stored key would give it."""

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


def _chat(config=None, apikey=...):
    """The node's driver over the resolved config; ``apikey`` adds a stored key (None included)."""
    schema = rocketlib.getServiceSchema('llm_ollama')
    assert schema is not None, 'llm_ollama is not registered with the engine'
    view = resolveConfig(schema, config or {})
    if apikey is not ...:
        view = _WithKey(view, apikey)
    spec = importlib.util.spec_from_file_location('_llm_ollama_no_environment_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Chat('llm_ollama', view, {})


def _key(llm):
    """The key the LangChain object holds."""
    return llm.openai_api_key.get_secret_value()


def test_a_node_without_a_key_sends_the_local_key_to_its_own_server(environment):
    """The schema has no key: the client gets the fixed local key and the node's server, not OPENAI_*."""
    llm = _chat()._llm

    assert _key(llm) == 'dummy-key'
    assert llm.openai_api_base == 'http://localhost:11434/v1'
    assert llm.root_client.api_key == 'dummy-key'
    assert str(llm.root_client.base_url).startswith('http://localhost:11434/v1')


@pytest.mark.parametrize('apikey', [None, '', '   '])
def test_a_stored_null_or_blank_key_sends_the_local_key(environment, apikey):
    """None would make the SDKs read OPENAI_API_KEY, and '' makes them refuse in their own words."""
    llm = _chat(apikey=apikey)._llm

    assert _key(llm) == 'dummy-key'
    assert llm.root_client.api_key == 'dummy-key'


def test_a_set_key_and_server_are_used_as_given(environment):
    """The happy path: the node's key and server reach the client unchanged, /v1 added to the server."""
    llm = _chat({'serverbase': 'http://ollama.internal:11434'}, apikey='node-key')._llm

    assert _key(llm) == 'node-key'
    assert llm.openai_api_base == 'http://ollama.internal:11434/v1'
    assert llm.root_client.api_key == 'node-key'
