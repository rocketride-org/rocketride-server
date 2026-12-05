# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the OpenAI drivers with no key: the run refuses and the editor warns.

Loads nodes/src/nodes/llm_openai/ and nodes/src/nodes/llm_openai_api/ (openai_client.py
and IGlobal.py) with stubbed heavy imports (ai.common, depends, langchain_openai, openai,
rocketlib), the same approach as test_llm_glm_chat.py and
test_llm_glm_global_validation.py, and checks:

- llm_openai with a blank apikey ('', None or whitespace) refuses, even when
  OPENAI_API_KEY is set in the environment, and validateConfig warns with the same
  sentence without probing.
- llm_openai_api with neither apikey nor base_url refuses for the same reason, and
  validateConfig warns the same way.
- llm_openai_api with a base_url of its own and no key builds its client, and probes in
  validateConfig, with the placeholder key: the SDK refuses an empty key and reads
  OPENAI_API_KEY from the environment on a missing one, which would hand the engine's
  key to that endpoint.

nodes/test/llm_openai_api/test_openai_api_no_key.py builds the real clients for the
base_url case.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

_NODES = Path(__file__).parent.parent / 'src' / 'nodes'

_OPENAI_REFUSAL = "OpenAI: no API key is set. Enter your OpenAI API key in the node's settings."
_OPENAI_API_REFUSAL = (
    "OpenAI-Compatible API: no API key is set. Enter your API key in the node's settings, or a "
    'base URL alone for a self-hosted endpoint that takes no key.'
)
_PLACEHOLDER = 'sk-local-dummy-key'

# Each way a key can be blank: empty, missing, whitespace only.
_BLANK_KEYS = [pytest.param('', id='empty'), pytest.param(None, id='none'), pytest.param(' \t ', id='whitespace')]


def _exec_module(monkeypatch, name: str, path: Path):
    """Import ``path`` as module ``name``, registered in sys.modules for this test only."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_node(monkeypatch, node: str, config: dict):
    """Load ``<node>/openai_client.py`` and ``<node>/IGlobal.py`` from source with stubbed dependencies.

    Installs fake ai.common.chat / ai.common.config / depends / langchain_openai / openai /
    rocketlib modules in sys.modules, then imports both files as submodules of a synthetic
    package, so IGlobal's ``from .openai_client import ...`` resolves. ``config`` is what
    Config.getNodeConfig returns.

    Returns:
        A namespace with ``client`` and ``iglobal`` (the two modules), ``node`` (an IGlobal
        instance), and the lists ``built`` (``(class name, kwargs)`` of every client built),
        ``probes`` (kwargs of every validation request) and ``warnings``.
    """
    built: list = []
    probes: list = []
    warnings: list = []

    ai_module = types.ModuleType('ai')
    common_module = types.ModuleType('ai.common')
    chat_module = types.ModuleType('ai.common.chat')
    config_module = types.ModuleType('ai.common.config')
    depends_module = types.ModuleType('depends')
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
        def __init__(self, **kwargs):
            """Record the client kwargs the drivers pass."""
            built.append(('ChatOpenAI', kwargs))

    class _Completions:
        def create(self, **kwargs):
            """Record a validation request; it succeeds."""
            probes.append(kwargs)

    class OpenAI:
        def __init__(self, **kwargs):
            """Record the raw client kwargs and expose a fake chat endpoint."""
            built.append(('OpenAI', kwargs))
            self.chat = types.SimpleNamespace(completions=_Completions())

    class OpenAIError(Exception):
        """Stub root of the openai exception hierarchy."""

    chat_module.ChatBase = ChatBase
    config_module.Config = Config
    config_module.warn_if_credential_unresolved = lambda *args, **kwargs: False
    depends_module.depends = lambda _requirements: None
    langchain_openai_module.ChatOpenAI = ChatOpenAI
    openai_module.OpenAI = OpenAI
    openai_module.OpenAIError = OpenAIError
    for name in ('APIError', 'APIStatusError', 'AuthenticationError', 'RateLimitError', 'APIConnectionError'):
        setattr(openai_module, name, type(name, (OpenAIError,), {}))
    rocketlib_module.IGlobalBase = type('IGlobalBase', (), {})
    rocketlib_module.OPEN_MODE = types.SimpleNamespace(CONFIG='config')
    rocketlib_module.warning = warnings.append
    rocketlib_module.debug = lambda *args, **kwargs: None
    ai_module.common = common_module
    common_module.chat = chat_module
    common_module.config = config_module

    monkeypatch.setitem(sys.modules, 'ai', ai_module)
    monkeypatch.setitem(sys.modules, 'ai.common', common_module)
    monkeypatch.setitem(sys.modules, 'ai.common.chat', chat_module)
    monkeypatch.setitem(sys.modules, 'ai.common.config', config_module)
    monkeypatch.setitem(sys.modules, 'depends', depends_module)
    monkeypatch.setitem(sys.modules, 'langchain_openai', langchain_openai_module)
    monkeypatch.setitem(sys.modules, 'openai', openai_module)
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib_module)

    package_name = f'_{node}_no_key_under_test'
    package = types.ModuleType(package_name)
    package.__path__ = [str(_NODES / node)]
    monkeypatch.setitem(sys.modules, package_name, package)
    client = _exec_module(monkeypatch, f'{package_name}.openai_client', _NODES / node / 'openai_client.py')
    iglobal = _exec_module(monkeypatch, f'{package_name}.IGlobal', _NODES / node / 'IGlobal.py')

    instance = iglobal.IGlobal()
    instance.glb = types.SimpleNamespace(logicalType=node, connConfig={})
    return types.SimpleNamespace(
        client=client, iglobal=iglobal, node=instance, built=built, probes=probes, warnings=warnings
    )


# --- llm_openai ---


@pytest.mark.parametrize('apikey', _BLANK_KEYS)
def test_openai_blank_key_refuses_even_with_environment_key(monkeypatch, apikey):
    """llm_openai with a blank apikey refuses instead of reaching for OPENAI_API_KEY."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    loaded = _load_node(monkeypatch, 'llm_openai', {'apikey': apikey, 'model': 'gpt-4o'})
    with pytest.raises(ValueError) as refused:
        loaded.client.Chat('llm_openai', {}, {})
    assert str(refused.value) == _OPENAI_REFUSAL
    assert loaded.client.NO_KEY_MESSAGE == _OPENAI_REFUSAL
    assert loaded.built == []


@pytest.mark.parametrize('apikey', _BLANK_KEYS)
def test_openai_validate_config_warns_without_probing(monkeypatch, apikey):
    """llm_openai's validateConfig warns with the refusal and sends no request."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    loaded = _load_node(monkeypatch, 'llm_openai', {'apikey': apikey, 'model': 'gpt-4o'})
    loaded.node.validateConfig()
    assert loaded.warnings == [_OPENAI_REFUSAL]
    assert loaded.built == []
    assert loaded.probes == []


# --- llm_openai_api ---


@pytest.mark.parametrize(
    ('apikey', 'base_url'),
    [
        pytest.param('', '', id='empty'),
        pytest.param(None, None, id='none'),
        pytest.param(' \t ', '  ', id='whitespace'),
    ],
)
def test_openai_api_without_key_or_base_url_refuses(monkeypatch, apikey, base_url):
    """llm_openai_api with neither apikey nor base_url has only OpenAI to call and nothing to pay with."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    config = {'apikey': apikey, 'base_url': base_url, 'model': 'gpt-4o'}
    loaded = _load_node(monkeypatch, 'llm_openai_api', config)
    with pytest.raises(ValueError) as refused:
        loaded.client.Chat('llm_openai_api', {}, {})
    assert str(refused.value) == _OPENAI_API_REFUSAL
    assert loaded.client.NO_KEY_MESSAGE == _OPENAI_API_REFUSAL
    assert loaded.built == []


@pytest.mark.parametrize('apikey', _BLANK_KEYS)
def test_openai_api_validate_config_warns_without_probing(monkeypatch, apikey):
    """llm_openai_api's validateConfig warns with the refusal and sends no request."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    loaded = _load_node(monkeypatch, 'llm_openai_api', {'apikey': apikey, 'base_url': '', 'model': 'gpt-4o'})
    loaded.node.validateConfig()
    assert loaded.warnings == [_OPENAI_API_REFUSAL]
    assert loaded.built == []
    assert loaded.probes == []


@pytest.mark.parametrize('apikey', _BLANK_KEYS)
def test_openai_api_own_base_url_without_key_builds(monkeypatch, apikey):
    """A keyless llm_openai_api node with its own endpoint builds its client on the placeholder key."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    config = {'apikey': apikey, 'base_url': 'http://localhost:8000/v1', 'model': 'my-model'}
    loaded = _load_node(monkeypatch, 'llm_openai_api', config)
    bag = {}
    chat = loaded.client.Chat('llm_openai_api', {}, bag)
    assert bag['chat'] is chat
    assert [(kind, kwargs['api_key'], kwargs['base_url']) for kind, kwargs in loaded.built] == [
        ('ChatOpenAI', _PLACEHOLDER, 'http://localhost:8000/v1')
    ]


@pytest.mark.parametrize('apikey', _BLANK_KEYS)
def test_openai_api_own_base_url_without_key_probes_with_placeholder(monkeypatch, apikey):
    """The editor's probe of a keyless node's own endpoint uses the placeholder, never the engine's key."""
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-engine-key')
    config = {'apikey': apikey, 'base_url': 'http://localhost:8000/v1', 'model': 'my-model'}
    loaded = _load_node(monkeypatch, 'llm_openai_api', config)
    loaded.node.validateConfig()
    assert loaded.warnings == []
    assert [(kind, kwargs['api_key'], kwargs['base_url']) for kind, kwargs in loaded.built] == [
        ('OpenAI', _PLACEHOLDER, 'http://localhost:8000/v1')
    ]
    assert len(loaded.probes) == 1


def test_openai_api_own_key_is_sent_as_is(monkeypatch):
    """The placeholder stands in only for a blank key: a node's own key is sent unchanged."""
    config = {'apikey': 'sk-node-key', 'base_url': 'http://localhost:8000/v1', 'model': 'my-model'}
    loaded = _load_node(monkeypatch, 'llm_openai_api', config)
    loaded.client.Chat('llm_openai_api', {}, {})
    assert [kwargs['api_key'] for _kind, kwargs in loaded.built] == ['sk-node-key']
