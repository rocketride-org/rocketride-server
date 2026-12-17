"""Unit tests for llm_deepseek's Chat construction: which endpoint each profile uses.

Loads nodes/src/nodes/llm_deepseek/deepseek.py with stubbed heavy imports (ai.common
chat, langchain_openai) and the real ``Config.getNodeConfig`` over the node's real
services.json. A config is resolved twice, as IGlobal and ChatBase do, so the endpoint
a profile ends up with is the one a running node would use.

Pins #2532: the hosted profiles carry no ``serverbase`` and used to get DeepSeek's from
the default profile by resolving twice. They now get it from the driver, and an
endpoint that is present but empty still fails.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import json5
import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SERVICES = json5.load(open(_ROOT / 'nodes' / 'src' / 'nodes' / 'llm_deepseek' / 'services.json'))
_PROFILES = _SERVICES['preconfig']['profiles']
_CLOUD = 'https://api.deepseek.com/v1'
_LOCAL = 'http://localhost:11434/v1'


def _load(monkeypatch):
    """Load deepseek.py with the real Config and stubbed chat/langchain; return (module, Config, built)."""
    built = {}

    rl = types.ModuleType('rocketlib')

    class IJson:
        @staticmethod
        def toDict(obj):
            """Return native dict/list copies."""
            if isinstance(obj, dict):
                return {k: IJson.toDict(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [IJson.toDict(v) for v in obj]
            return obj

    rl.IJson = IJson
    rl.warning = lambda *a, **k: None
    rl.getServiceDefinition = lambda logical_type: _SERVICES
    monkeypatch.setitem(sys.modules, 'rocketlib', rl)

    spec = importlib.util.spec_from_file_location(
        'ds_real_config', _ROOT / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'config.py'
    )
    config_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config_mod)

    ai_module = types.ModuleType('ai')
    common_module = types.ModuleType('ai.common')
    chat_module = types.ModuleType('ai.common.chat')
    lc_module = types.ModuleType('langchain_openai')

    class ChatBase:
        def __init__(self, _provider, conn_config, _bag):
            """Read the model and output limit from the resolved config, as the real base does."""
            cfg = config_mod.Config.getNodeConfig(_provider, conn_config)
            self._model = cfg.get('model')
            self._modelOutputTokens = cfg.get('modelOutputTokens', 4096)

    class ChatOpenAI:
        def __init__(self, **kwargs):
            """Record how the client was built."""
            built.update(kwargs)

    chat_module.ChatBase = ChatBase
    lc_module.ChatOpenAI = ChatOpenAI
    ai_module.common = common_module
    common_module.chat = chat_module
    common_module.config = config_mod
    monkeypatch.setitem(sys.modules, 'ai', ai_module)
    monkeypatch.setitem(sys.modules, 'ai.common', common_module)
    monkeypatch.setitem(sys.modules, 'ai.common.chat', chat_module)
    monkeypatch.setitem(sys.modules, 'ai.common.config', config_mod)
    monkeypatch.setitem(sys.modules, 'langchain_openai', lc_module)

    path = _ROOT / 'nodes' / 'src' / 'nodes' / 'llm_deepseek' / 'deepseek.py'
    spec = importlib.util.spec_from_file_location('deepseek_under_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, config_mod.Config, built


def _expected(profile: dict) -> str:
    """The endpoint a profile should use: its own, or DeepSeek's when it has none."""
    return profile.get('serverbase', _CLOUD)


@pytest.mark.parametrize('name', sorted(_PROFILES))
def test_every_profile_builds_against_its_own_endpoint(monkeypatch, name):
    """Each profile, resolved twice, builds a client against the endpoint it declares or DeepSeek's."""
    module, Config, built = _load(monkeypatch)
    resolved = Config.getNodeConfig('llm_deepseek', {'profile': name, 'apikey': 'sk-test'})
    module.Chat('llm_deepseek', resolved, {})
    assert built['base_url'] == _expected(_PROFILES[name])


@pytest.mark.parametrize(
    'name', [n for n, p in _PROFILES.items() if p.get('serverbase', '').startswith('http://localhost')]
)
def test_local_profiles_never_point_at_the_cloud(monkeypatch, name):
    """A local profile keeps its local endpoint through both resolves."""
    module, Config, built = _load(monkeypatch)
    module.Chat('llm_deepseek', Config.getNodeConfig('llm_deepseek', {'profile': name}), {})
    assert built['base_url'] == _LOCAL


@pytest.mark.parametrize('name', ['deepseek-r1-7b', 'cloud-chat', 'deepseek-v3-2'])
def test_an_empty_endpoint_still_fails(monkeypatch, name):
    """A cleared serverbase is refused, so a key and prompt are never sent to a different host."""
    module, Config, built = _load(monkeypatch)
    resolved = Config.getNodeConfig('llm_deepseek', {'profile': name, 'serverbase': '', 'apikey': 'sk-test'})
    with pytest.raises(ValueError, match='serverbase is required'):
        module.Chat('llm_deepseek', resolved, {})
    assert built == {}
