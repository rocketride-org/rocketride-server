# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit: resolving a node config twice gives the same result as resolving it once (#2532).

Every LLM node resolves its config in ``IGlobal`` and ``ChatBase.__init__`` resolves
the result again. The resolved dict carries no ``profile`` key, so the second pass
took the *default* profile and filled every key the chosen profile left out. A
Custom profile then inherited the default model's reasoning flag and 128,000 output
tokens, and a profile without a ``serverbase`` inherited the default one.

Loaded by file path with ``rocketlib`` stubbed, so run with ``pytest --noconftest``.
"""

from __future__ import annotations

import copy
import importlib.util
import sys
import types
from pathlib import Path

import pytest

_CONFIG_PATH = Path(__file__).resolve().parents[3] / 'src' / 'ai' / 'common' / 'config.py'

# One default profile that reasons and has a big output window, a non-reasoning
# built-in profile that does not say so, a Custom placeholder, and a local profile.
_SERVICE = {
    'preconfig': {
        'default': 'big-reasoner',
        'profiles': {
            'big-reasoner': {
                'title': 'Big reasoner',
                'model': 'big-reasoner',
                'modelSource': 'provider',
                'modelTotalTokens': 400000,
                'modelOutputTokens': 128000,
                'serverbase': 'https://api.example.com/v1',
                'apikey': '',
                'capabilities': {'reasoning': True},
            },
            'plain-chat': {
                'title': 'Plain chat',
                'model': 'plain-chat',
                'modelTotalTokens': 128000,
                'modelOutputTokens': 16384,
                'apikey': '',
            },
            'small-reasoner': {
                'title': 'Small reasoner',
                'model': 'small-reasoner',
                'modelTotalTokens': 200000,
                'modelOutputTokens': 100000,
                'apikey': '',
                'capabilities': {'reasoning': True},
            },
            'custom': {'model': '', 'modelTotalTokens': 16384, 'apikey': ''},
            'local': {
                'title': 'Local',
                'model': 'local-1',
                'modelTotalTokens': 8192,
                'serverbase': 'http://localhost:11434/v1',
            },
        },
    }
}


class _FakeIJson:
    """Stands in for ``rocketlib.IJson``; only ``toDict`` is used by ``config.py``."""

    @staticmethod
    def toDict(obj):
        """Return native dict/list copies, as the real one does."""
        if isinstance(obj, dict):
            return {key: _FakeIJson.toDict(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [_FakeIJson.toDict(value) for value in obj]
        return obj


def _load_config():
    saved = {k: sys.modules.get(k) for k in ('rocketlib', 'json5')}
    rl = types.ModuleType('rocketlib')
    rl.IJson = _FakeIJson
    rl.warning = lambda *a, **k: None
    rl.getServiceDefinition = lambda logical_type: _SERVICE
    sys.modules['rocketlib'] = rl
    sys.modules['json5'] = types.ModuleType('json5')
    try:
        spec = importlib.util.spec_from_file_location('rr_resolve_once_config', _CONFIG_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.Config
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


Config = _load_config()


@pytest.mark.parametrize('profile', sorted(_SERVICE['preconfig']['profiles']))
def test_resolving_twice_equals_resolving_once(profile):
    """Every profile resolves to the same dict on a second pass."""
    once = Config.getNodeConfig('llm_x', {'profile': profile})
    twice = Config.getNodeConfig('llm_x', once)
    assert twice == once


def test_second_pass_does_not_mutate_its_input():
    """Resolving an already-resolved config must not change the dict it was given."""
    once = Config.getNodeConfig('llm_x', {'profile': 'custom'})
    snapshot = copy.deepcopy(once)
    Config.getNodeConfig('llm_x', once)
    assert once == snapshot


def test_custom_profile_does_not_inherit_the_default_models_values():
    """A Custom profile keeps its own window and gets no reasoning flag or output cap from the default."""
    once = Config.getNodeConfig('llm_x', {'profile': 'custom', 'model': 'my-model'})
    twice = Config.getNodeConfig('llm_x', once)
    assert twice.get('modelOutputTokens') is None
    assert 'capabilities' not in twice
    assert twice['modelTotalTokens'] == 16384
    assert twice['model'] == 'my-model'


def test_non_reasoning_profile_stays_non_reasoning():
    """A profile that does not declare reasoning does not pick it up on the second pass."""
    twice = Config.getNodeConfig('llm_x', Config.getNodeConfig('llm_x', {'profile': 'plain-chat'}))
    assert not twice.get('capabilities', {}).get('reasoning')
    assert twice['modelOutputTokens'] == 16384


def test_profile_without_serverbase_does_not_inherit_the_default_one():
    """A profile with no serverbase of its own gets none from the default profile."""
    twice = Config.getNodeConfig('llm_x', Config.getNodeConfig('llm_x', {'profile': 'plain-chat'}))
    assert 'serverbase' not in twice


def test_user_values_still_win_on_the_first_pass():
    """Resolving once is unchanged: user keys beat the profile defaults."""
    cfg = Config.getNodeConfig('llm_x', {'profile': 'plain-chat', 'modelOutputTokens': 4000, 'apikey': 'k'})
    assert cfg['modelOutputTokens'] == 4000
    assert cfg['apikey'] == 'k'


def test_default_profile_applies_when_no_profile_is_given():
    """A raw config with no profile still resolves against the default profile."""
    cfg = Config.getNodeConfig('llm_x', {'apikey': 'k'})
    assert cfg['model'] == 'big-reasoner'
    assert cfg['capabilities'] == {'reasoning': True}


def test_flat_config_that_happens_to_look_resolved_still_merges_defaults():
    """Only a config this class resolved is left alone; a hand-written one still gets defaults."""
    cfg = Config.getNodeConfig('llm_x', {'model': 'x', 'modelTotalTokens': 1000})
    assert cfg['serverbase'] == 'https://api.example.com/v1'


def test_a_pipeline_cannot_claim_to_be_resolved():
    """Writing a marker-looking key in a pipeline config does not skip profile resolution."""
    for forged in ({'_resolved': True}, {'resolved': True}, {'_resolved': True, 'profile': 'plain-chat'}):
        cfg = Config.getNodeConfig('llm_x', dict(forged))
        assert cfg['model'] in ('big-reasoner', 'plain-chat')
        assert 'modelTotalTokens' in cfg


def test_a_plain_dict_with_the_same_contents_is_resolved_again():
    """Only the object getNodeConfig returned is left alone, never a copy typed as a plain dict."""
    once = Config.getNodeConfig('llm_x', {'profile': 'plain-chat'})
    plain_copy = dict(once)
    assert Config.getNodeConfig('llm_x', plain_copy)['serverbase'] == 'https://api.example.com/v1'


def test_the_resolved_config_has_no_marker_key():
    """Nothing is added to the data itself, so nothing downstream sees an extra key."""
    once = Config.getNodeConfig('llm_x', {'profile': 'custom'})
    assert set(once) == set(_SERVICE['preconfig']['profiles']['custom'])


def test_custom_profile_naming_a_catalogue_reasoning_model_gets_the_reasoning_path():
    """An o-series style id typed into Custom still selects reasoning, and keeps selecting it on the second pass."""
    once = Config.getNodeConfig('llm_x', {'profile': 'custom', 'model': 'small-reasoner'})
    assert once['capabilities'] == {'reasoning': True}
    assert once['modelOutputTokens'] == 100000
    assert once['modelTotalTokens'] == 16384  # the Custom profile's own window is kept
    assert Config.getNodeConfig('llm_x', once) == once


def test_custom_profile_naming_a_non_reasoning_catalogue_model_is_not_reasoning():
    """The default profile reasons, but a Custom plain chat model takes the plain chat model's values."""
    once = Config.getNodeConfig('llm_x', {'profile': 'custom', 'model': 'plain-chat'})
    assert 'capabilities' not in once
    assert once['modelOutputTokens'] == 16384


def test_custom_profile_values_typed_by_the_user_win_over_the_catalogue():
    """The catalogue only fills a key nobody gave."""
    once = Config.getNodeConfig(
        'llm_x',
        {
            'profile': 'custom',
            'model': 'small-reasoner',
            'modelOutputTokens': 2000,
            'capabilities': {'reasoning': False},
        },
    )
    assert once['modelOutputTokens'] == 2000
    assert once['capabilities'] == {'reasoning': False}


def test_catalogue_lookup_does_not_apply_to_other_profiles_or_unknown_models():
    """A built-in profile keeps its own values, and a model the catalogue does not list gets nothing."""
    local = Config.getNodeConfig('llm_x', {'profile': 'local', 'model': 'small-reasoner'})
    assert 'capabilities' not in local
    unknown = Config.getNodeConfig('llm_x', {'profile': 'custom', 'model': 'never-heard-of-it'})
    assert 'capabilities' not in unknown
    assert unknown.get('modelOutputTokens') is None
