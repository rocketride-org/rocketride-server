# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A value stored on a ``constant`` is refused unless it is the constant.

The node reads the constant whatever is stored, so another stored value was dropped without a word: an author who
wrote llm_openai ``"gpt-4o": {"modelTotalTokens": 5}`` believed the node was capped at 5 tokens, and it ran with
128000.
"""

from __future__ import annotations

import pytest
from rocketlib.config import ConfigError, resolveConfig


def _leaf(name, **members):
    return {'name': name, 'path': name, **members}


#: Constants where a node declares them: the root type, a selector branch, a list, inside an array's item, as the item.
CONSTANTS = {
    'properties': [
        _leaf('type', type='constant', default='rocketride.llm_openai'),
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'default': 'gpt-4o',
            'enum': {
                'gpt-4o': {
                    'properties': [
                        {
                            'name': 'modelTotalTokens',
                            'path': 'gpt-4o.modelTotalTokens',
                            'type': 'constant',
                            'default': 128000,
                        },
                        {'name': 'reasoning', 'path': 'gpt-4o.reasoning', 'type': 'constant', 'default': True},
                    ]
                },
                'custom': {
                    'properties': [{'name': 'tokens', 'path': 'custom.tokens', 'type': 'integer', 'default': 1}]
                },
            },
        },
        _leaf('topics', type='constant', default=[]),
        _leaf('shape', type='constant', default={'a': 1}),
        _leaf(
            'rows',
            type='array',
            item={'name': 'entry', 'properties': [{'name': 'k', 'type': 'constant', 'default': 'fixed'}]},
        ),
        _leaf('versions', type='array', item={'type': 'constant', 'default': 'v1'}),
    ],
}


class TestStoredConstant:
    """A value stored on a constant is refused unless it is the constant; the node reads the constant either way."""

    @pytest.mark.parametrize(
        'stored',
        [
            {},
            {'gpt-4o': {'modelTotalTokens': None}},
            {'gpt-4o': {'modelTotalTokens': ''}},
            {'gpt-4o': {'modelTotalTokens': 128000}},
            {'gpt-4o': {'modelTotalTokens': 128000.0}},
            {'gpt-4o': {'reasoning': True}},
            {'type': 'rocketride.llm_openai'},
            {'type': None},
            # The root type is the engine's key, judged by the pipeline's own checks (a source's full name)
            {'type': 'webhook'},
            {'topics': []},
            {'shape': {'a': 1.0}},
            {'rows': [{'k': 'fixed'}, {}]},
            {'versions': ['v1', None, 'v1']},
            # Under a branch that is not selected every key is tolerated, a constant's too
            {'model': 'custom', 'gpt-4o': {'modelTotalTokens': 5}},
        ],
    )
    def test_nothing_stored_or_the_constant_itself_passes(self, stored):
        view = resolveConfig(CONSTANTS, stored)
        if view.model == 'gpt-4o':
            assert view.modelTotalTokens == 128000 and view.reasoning is True
        assert view.type == 'rocketride.llm_openai'

    @pytest.mark.parametrize(
        'stored, message',
        [
            ({'gpt-4o': {'modelTotalTokens': 5}}, '"gpt-4o.modelTotalTokens" is fixed by the node at 128000'),
            ({'gpt-4o': {'modelTotalTokens': 'lots'}}, '"gpt-4o.modelTotalTokens" is fixed by the node at 128000'),
            ({'gpt-4o': {'reasoning': False}}, '"gpt-4o.reasoning" is fixed by the node at true'),
            ({'gpt-4o': {'reasoning': 1}}, '"gpt-4o.reasoning" is fixed by the node at true'),
            ({'topics': ['x']}, '"topics" is fixed by the node at []'),
            ({'shape': {'a': 1, 'b': 2}}, '"shape" is fixed by the node at {"a":1}'),
            ({'shape': {}}, '"shape" is fixed by the node at {"a":1}'),
            ({'rows': [{'k': 'lots'}]}, '"rows[0].k" is fixed by the node at "fixed"'),
            ({'versions': ['v1', 'lots']}, '"versions[1]" is fixed by the node at "v1"'),
        ],
    )
    def test_any_other_stored_value_is_refused_naming_the_key_and_the_constant(self, stored, message):
        with pytest.raises(ConfigError) as refused:
            resolveConfig(CONSTANTS, stored)
        problem = str(refused.value)
        assert message in problem and 'cannot be set; remove it' in problem, problem
        # The stored value is never repeated: a secret pasted into the wrong field must not print
        assert 'lots' not in problem
