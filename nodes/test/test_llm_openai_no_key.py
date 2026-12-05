# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the OpenAI drivers' Chat construction: a node with no key refuses.

Loads nodes/src/nodes/llm_openai/openai_client.py and
nodes/src/nodes/llm_openai_api/openai_client.py with stubbed heavy imports
(ai.common, langchain_openai, openai, rocketlib), the same approach as
test_llm_glm_chat.py, and checks the guard in each Chat.__init__:

- llm_openai with a blank apikey refuses, even when OPENAI_API_KEY is set in the
  environment: the SDK would otherwise fall back to it and bill the engine's key.
- llm_openai_api with neither apikey nor base_url refuses for the same reason.
- llm_openai_api with a base_url of its own and no key still builds (a local
  vLLM or Ollama server takes none).
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

_NODES = Path(__file__).parent.parent / 'src' / 'nodes'

_SETTINGS_ADVICE = (
    'no API key is set. Add your OpenAI key in the node settings. To keep the key out of the pipeline, '
    'save it in RocketRide under Settings > Variables as ROCKETRIDE_OPENAI_KEY and enter '
    "${ROCKETRIDE_OPENAI_KEY} as the node's API key."
)


def _load_driver(monkeypatch, node: str, config: dict):
    """Load ``<node>/openai_client.py`` from source with stubbed dependencies.

    Installs fake ai.common.chat / ai.common.config / langchain_openai / openai /
    rocketlib modules in sys.modules, then imports the driver. ``config`` is what
    Config.getNodeConfig returns.
    """
    ai_module = types.ModuleType('ai')
    common_module = types.ModuleType('ai.common')
    chat_module = types.ModuleType('ai.common.chat')
    config_module = types.ModuleType('ai.common.config')
    langchain_openai_module = types.ModuleType('langchain_openai')
    openai_module = types.ModuleType('openai')
    rocketlib_module = types.ModuleType('rocketlib')

    class ChatBase:
        def __init__(self, _provider, _conn_config, _bag):
            """Set the minimal attributes the drivers' Chat.__init__ reads from its base."""
            self._model = 'gpt-4o'
            self._modelOutputTokens = 4096
            self._is_reasoning = False

    class Config:
        @staticmethod
        def getNodeConfig(_logical_type, _conn_config):
            """Return the test's config."""
            return dict(config)

    class ChatOpenAI:
        def __init__(self, **_kwargs):
            """Accept and ignore the client kwargs the drivers pass."""

    class OpenAI:
        def __init__(self, **_kwargs):
            """Accept and ignore the raw client kwargs."""

    chat_module.ChatBase = ChatBase
    config_module.Config = Config
    langchain_openai_module.ChatOpenAI = ChatOpenAI
    openai_module.OpenAI = OpenAI
    for name in ('APIError', 'APIStatusError', 'AuthenticationError', 'RateLimitError', 'APIConnectionError'):
        setattr(openai_module, name, type(name, (Exception,), {}))
    rocketlib_module.warning = lambda *args, **kwargs: None
    ai_module.common = common_module
    common_module.chat = chat_module
    common_module.config = config_module

    monkeypatch.setitem(sys.modules, 'ai', ai_module)
    monkeypatch.setitem(sys.modules, 'ai.common', common_module)
    monkeypatch.setitem(sys.modules, 'ai.common.chat', chat_module)
    monkeypatch.setitem(sys.modules, 'ai.common.config', config_module)
    monkeypatch.setitem(sys.modules, 'langchain_openai', langchain_openai_module)
    monkeypatch.setitem(sys.modules, 'openai', openai_module)
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib_module)

    module_path = _NODES / node / 'openai_client.py'
    spec = importlib.util.spec_from_file_location(f'{node}_client_under_test', module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_openai_blank_key_refuses_even_with_environment_key(monkeypatch):
    """llm_openai with apikey '' refuses instead of falling back to OPENAI_API_KEY."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    module = _load_driver(monkeypatch, 'llm_openai', {'apikey': '', 'model': 'gpt-4o'})
    with pytest.raises(ValueError) as refused:
        module.Chat('llm_openai', {}, {})
    assert str(refused.value) == f'OpenAI: {_SETTINGS_ADVICE}'


def test_openai_api_without_key_or_base_url_refuses(monkeypatch):
    """llm_openai_api with neither apikey nor base_url would reach OpenAI on the engine's key."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    module = _load_driver(monkeypatch, 'llm_openai_api', {'apikey': '', 'base_url': '', 'model': 'gpt-4o'})
    with pytest.raises(ValueError) as refused:
        module.Chat('llm_openai_api', {}, {})
    assert str(refused.value) == f'OpenAI-Compatible API: {_SETTINGS_ADVICE}'


def test_openai_api_own_base_url_without_key_builds(monkeypatch):
    """A keyless llm_openai_api node with its own endpoint is allowed, as it always was."""
    config = {'apikey': '', 'base_url': 'http://localhost:8000/v1', 'model': 'my-model'}
    module = _load_driver(monkeypatch, 'llm_openai_api', config)
    bag = {}
    chat = module.Chat('llm_openai_api', {}, bag)
    assert bag['chat'] is chat
