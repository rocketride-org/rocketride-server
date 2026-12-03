# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Pins the ``reasoning`` constant that gates llm_anthropic's extended thinking.

The ``extendedThinking`` toggle is a property every branch of llm_anthropic
shares; the node applies it only when the call's model reasons, which is the
branch's ``reasoning`` constant. So the toggle stays right across model syncs
exactly when the sync stamps ``reasoning`` right: on a new reasoning model, never
on a non-reasoning one, never removed from a branch, and never written on a
node that does not read it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import json5
import pytest

from core.patcher import get_profiles, patch

_NODES = Path(__file__).resolve().parents[3] / 'nodes' / 'src' / 'nodes'


@pytest.fixture
def anthropic(tmp_path):
    """A copy of the real llm_anthropic services file."""
    target = tmp_path / 'services.json'
    shutil.copyfile(_NODES / 'llm_anthropic' / 'services.json', target)
    return target


def _branch(path, key):
    """Return one branch of the file's model selector."""
    data = json5.loads(path.read_text(encoding='utf-8'))
    return next(p for p in data['properties'] if isinstance(p, dict) and p.get('name') == 'model')['enum'][key]


def _reasoning(path, key):
    """Return the reasoning constant a branch pins, or None."""
    for entry in _branch(path, key).get('properties') or []:
        if isinstance(entry, dict) and entry.get('name') == 'reasoning':
            return entry['default']
    return None


def _new(model_id, reasoning):
    """A new profile as the merger builds one."""
    profile = {'title': model_id, 'model': model_id, 'modelTotalTokens': 200000, 'modelOutputTokens': 64000}
    if reasoning:
        profile['capabilities'] = {'reasoning': True}
    return profile


def test_the_toggle_is_a_shared_property_of_the_node(anthropic):
    data = json5.loads(anthropic.read_text(encoding='utf-8'))
    assert 'llm_anthropic.extendedThinking' in data['properties']


def test_an_added_reasoning_model_pins_reasoning(anthropic):
    profiles = get_profiles(str(anthropic))
    profiles['claude-test-9'] = _new('claude-test-9', reasoning=True)
    patch(str(anthropic), profiles)
    assert _reasoning(anthropic, 'claude-test-9') is True


def test_an_added_non_reasoning_model_pins_none(anthropic):
    profiles = get_profiles(str(anthropic))
    profiles['claude-test-9'] = _new('claude-test-9', reasoning=False)
    patch(str(anthropic), profiles)
    assert _reasoning(anthropic, 'claude-test-9') is None


def test_a_branch_never_loses_its_mark(anthropic):
    profiles = get_profiles(str(anthropic))
    key = next(k for k, p in profiles.items() if (p.get('capabilities') or {}).get('reasoning'))
    profiles[key]['capabilities'] = {'reasoning': False}
    patch(str(anthropic), profiles)
    assert _reasoning(anthropic, key) is True


def test_a_model_the_sync_finds_reasoning_is_stamped(anthropic):
    profiles = get_profiles(str(anthropic))
    key = next(k for k, p in profiles.items() if not (p.get('capabilities') or {}).get('reasoning'))
    profiles[key]['capabilities'] = {'reasoning': True}
    patch(str(anthropic), profiles)
    assert _reasoning(anthropic, key) is True
    # Inserted after the limits, as every branch lists it
    names = [e['name'] for e in _branch(anthropic, key)['properties'] if isinstance(e, dict)]
    assert names[-3:] == ['modelTotalTokens', 'modelOutputTokens', 'reasoning']


def test_a_node_that_reads_no_reasoning_never_gets_it(tmp_path):
    target = tmp_path / 'services.json'
    shutil.copyfile(_NODES / 'llm_vision_openai' / 'services.json', target)
    profiles = get_profiles(str(target))
    profiles['gpt-9-vision'] = _new('gpt-9-vision', reasoning=True)
    profiles['gpt-4.1']['capabilities'] = {'reasoning': True}
    patch(str(target), profiles)
    assert _reasoning(target, 'gpt-9-vision') is None
    assert _reasoning(target, 'gpt-4.1') is None
