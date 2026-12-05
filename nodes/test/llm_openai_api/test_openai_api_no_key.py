# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A keyless OpenAI-compatible node with its own base URL builds real clients.

At the pinned openai SDK an empty key makes ``openai.OpenAI`` raise "Missing
credentials" when the client is built, and a missing one (None) makes it read
OPENAI_API_KEY from the environment. So the node sends the placeholder key
``sk-local-dummy-key`` to its own endpoint instead. These tests build the real node
driver with the real langchain-openai and openai clients (construction only: no
request is sent, no network is used) and check the key each client holds, with an
engine key in the environment that must not be picked up.

nodes/test/test_llm_openai_no_key.py covers the same driver with stubbed clients.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

pytest.importorskip('langchain_openai')
pytest.importorskip('openai')

from ai.common.config import Config  # noqa: E402

_MOD_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'src', 'nodes', 'llm_openai_api', 'openai_client.py'
)
_BASE_URL = 'http://127.0.0.1:9/v1'
_PLACEHOLDER = 'sk-local-dummy-key'


def _build(monkeypatch, apikey):
    """Build the node's Chat over its own base URL with ``apikey``; return the LangChain client."""
    config = {
        'model': 'any-model',
        'base_url': _BASE_URL,
        'apikey': apikey,
        'modelTotalTokens': 200000,
        'modelOutputTokens': 4096,
    }
    # Both the node and ChatBase read their config through this one call.
    monkeypatch.setattr(Config, 'getNodeConfig', staticmethod(lambda *a, **k: dict(config)))
    spec = importlib.util.spec_from_file_location('_llm_openai_api_no_key_test', _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Chat('llm_openai_api', {}, {})._llm


@pytest.mark.parametrize(
    'apikey', [pytest.param('', id='empty'), pytest.param(None, id='none'), pytest.param('  ', id='whitespace')]
)
def test_keyless_node_with_own_base_url_builds_on_the_placeholder(monkeypatch, apikey):
    """Both real SDK clients hold the placeholder, not the engine's OPENAI_API_KEY."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    llm = _build(monkeypatch, apikey)
    assert llm.openai_api_key.get_secret_value() == _PLACEHOLDER
    assert llm.root_client.api_key == _PLACEHOLDER
    assert llm.root_async_client.api_key == _PLACEHOLDER
    assert str(llm.root_client.base_url).rstrip('/') == _BASE_URL


def test_node_key_is_sent_as_is(monkeypatch):
    """A node's own key reaches the real client unchanged."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    llm = _build(monkeypatch, 'sk-node-key')
    assert llm.root_client.api_key == 'sk-node-key'
