"""
Pins how the patcher builds the branch of a newly added model.

A new model's branch is wired like its siblings: it pins the token limits the
node's model branches pin (a vision node's branches carry only the context
window), and reasoning only on a node some branch of which pins it already: a
sync never adds a constant kind the node carries nowhere. Everything else the
node's form shows (a vision node's prompts, the API key) is a property at the
selector's level, shared by every branch, so a new branch needs nothing of it.

Run: pytest tools/sync_models/test/test_shared_form_properties.py
"""

from __future__ import annotations

import shutil
from pathlib import Path

import json5
import pytest

from core.patcher import get_profiles, patch, read_selector

_REPO_ROOT = Path(__file__).resolve().parents[3]
_NODES = _REPO_ROOT / 'nodes' / 'src' / 'nodes'


def _selector(data):
    """Return the ``model`` property of a parsed services file."""
    for entry in data['properties']:
        if isinstance(entry, dict) and entry.get('name') == 'model':
            return entry
        if entry == 'model':
            return data['propertyDefinitions']['model']
    raise AssertionError('no model selector')


def _constants(branch):
    """Return the names of the constants a branch pins, in order."""
    return [entry['name'] for entry in branch.get('properties') or [] if isinstance(entry, dict)]


class TestSiblingShape:
    """Which constants a node's new branch carries."""

    @pytest.mark.parametrize(
        'node, constants',
        [
            # Both limits, and reasoning, which some of its branches pin
            ('llm_openai', ('modelTotalTokens', 'modelOutputTokens', 'reasoning')),
            # An LLM node none of whose branches pins reasoning gets none
            ('llm_gemini', ('modelTotalTokens', 'modelOutputTokens')),
            # A vision node pins the context window only
            ('llm_vision_ollama', ('modelTotalTokens',)),
            # A vision node pins the context window, and the output window and reasoning of the model that thinks
            ('llm_vision_mistral', ('modelTotalTokens', 'modelOutputTokens', 'reasoning')),
            # A host pins the context window, and the output window and reasoning of the models that think
            ('llm_gmi_cloud', ('modelTotalTokens', 'modelOutputTokens', 'reasoning')),
            # An embedding node's branches pin nothing
            ('embedding_openai', ()),
            # The selector in propertyDefinitions; the models that think pin their output window and reasoning
            ('accessibility_describe', ('modelOutputTokens', 'reasoning')),
        ],
    )
    def test_the_constants_are_the_ones_its_branches_pin(self, node, constants):
        assert read_selector(str(_NODES / node / 'services.json')).constants == constants

    def test_the_custom_branch_is_no_sibling(self, tmp_path):
        """The custom branch lists references to its own inputs; they say nothing about a model branch."""
        target = tmp_path / 'services.json'
        shutil.copyfile(_NODES / 'llm_vision_openai' / 'services.json', target)
        node = read_selector(str(target))
        assert 'custom' in node.branches
        assert node.held_leaves == ()
        assert 'custom' not in node.profiles()


class TestPatchRealVisionNode:
    """End to end on a copy of the real llm_vision_ollama services.json, whose branches pin the window alone."""

    def test_an_added_model_is_wired_like_its_siblings(self, tmp_path):
        """The new branch pins what its siblings pin; siblings, shared properties and default are untouched."""
        source = _NODES / 'llm_vision_ollama' / 'services.json'
        target = tmp_path / 'services.json'
        shutil.copyfile(source, target)
        before = json5.loads(source.read_text(encoding='utf-8'))

        profiles = get_profiles(str(target))
        profiles['pixtral-large-2411'] = {
            'title': 'Pixtral Large 2411',
            'model': 'pixtral-large-2411',
            'modelSource': 'provider',
            'modelTotalTokens': 131072,
            'modelOutputTokens': 4096,
            'capabilities': {'reasoning': True},
            'apikey': '',
        }
        patch(str(target), profiles)

        data = json5.loads(target.read_text(encoding='utf-8'))
        branches = _selector(data)['enum']
        siblings = [key for key in _selector(before)['enum'] if key != 'custom']

        # Wired like every sibling: the context window, nothing else
        assert branches['pixtral-large-2411'] == {
            'title': 'Pixtral Large 2411',
            'properties': [{'name': 'modelTotalTokens', 'type': 'constant', 'default': 131072}],
        }
        assert all(_constants(branches[key]) == ['modelTotalTokens'] for key in siblings)
        # The siblings, the shared properties and the default are as they were
        assert {key: branches[key] for key in siblings} == {key: _selector(before)['enum'][key] for key in siblings}
        assert data['properties'][1:] == before['properties'][1:]
        assert _selector(data)['default'] == _selector(before)['default']
        # Inserted first (the newest model), custom stays last
        assert list(branches)[0] == 'pixtral-large-2411'
        assert list(branches)[-1] == 'custom'
