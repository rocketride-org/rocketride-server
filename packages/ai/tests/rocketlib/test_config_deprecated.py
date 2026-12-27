# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
A deprecated field or choice, as the resolver reads it.

A choice that is deprecated still resolves where it is stored, and is never a
default: a declared default that is a deprecated choice gives way to the first
choice that is not (the settings form's rule, so the form and a run agree). A
deprecated field is never required. The schemas here are engine-resolved: every
leaf carries its ``path``.
"""

from __future__ import annotations

from typing import Any, Dict

from rocketlib.config import ConfigError, resolveConfig

#: A selector, a list and an array of choices, each with a deprecated choice as its declared default
MODELS: Dict[str, Any] = {
    'properties': [
        {
            'name': 'model',
            'path': 'model',
            'type': 'string',
            'title': 'Model',
            'default': 'opus-4-1',
            'enum': {
                'opus-4-1': {
                    'title': 'Claude Opus 4.1',
                    'deprecated': True,
                    'properties': [{'name': 'tokens', 'path': 'opus-4-1.tokens', 'type': 'constant', 'default': 32}],
                },
                'sonnet-4-6': {
                    'title': 'Claude Sonnet 4.6',
                    'properties': [{'name': 'tokens', 'path': 'sonnet-4-6.tokens', 'type': 'constant', 'default': 64}],
                },
                'haiku-4-5': {
                    'title': 'Claude Haiku 4.5',
                    'properties': [{'name': 'tokens', 'path': 'haiku-4-5.tokens', 'type': 'constant', 'default': 16}],
                },
            },
        },
        {
            'name': 'voice',
            'path': 'voice',
            'type': 'string',
            'title': 'Voice',
            'default': 'echo',
            'enum': [['alloy', 'Alloy'], ['echo', 'Echo', {'deprecated': True}], 'nova'],
        },
        {
            'name': 'tags',
            'path': 'tags',
            'type': 'array',
            'title': 'Tags',
            'default': ['red', 'green'],
            'item': {
                'type': 'string',
                'enum': [['red', 'Red'], ['green', 'Green', {'deprecated': True}], ['blue', 'Blue']],
            },
        },
    ],
    'params': [],
    'capabilities': 0,
}


def _problems(schema: Dict[str, Any], config: Dict[str, Any]) -> str:
    """The resolver's refusal of ``config``, or '' when it resolves."""
    try:
        resolveConfig(schema, config)
    except ConfigError as error:
        return str(error)
    return ''


# ==== Defaults ================================================================


def test_a_selector_whose_default_is_deprecated_takes_its_first_choice_that_is_not():
    view = resolveConfig(MODELS, {})

    # The branch the default selects is the one the node runs with: its constants come along
    assert (view.model, view.tokens) == ('sonnet-4-6', 64)


def test_a_list_whose_default_is_deprecated_takes_its_first_choice_that_is_not():
    assert resolveConfig(MODELS, {}).voice == 'alloy'


def test_an_arrays_default_keeps_only_its_choices_that_are_not_deprecated():
    assert resolveConfig(MODELS, {}).tags == ['red']


def test_a_stored_deprecated_choice_is_kept_as_it_is():
    view = resolveConfig(MODELS, {'model': 'opus-4-1', 'voice': 'echo', 'tags': ['green']})

    assert (view.model, view.tokens, view.voice, view.tags) == ('opus-4-1', 32, 'echo', ['green'])


def test_a_default_is_kept_when_every_choice_is_deprecated():
    schema = {
        'properties': [
            {
                'name': 'voice',
                'path': 'voice',
                'type': 'string',
                'default': 'echo',
                'enum': [['echo', 'Echo', {'deprecated': True}], ['fable', 'Fable', {'deprecated': True}]],
            }
        ]
    }

    assert resolveConfig(schema, {}).voice == 'echo'


def test_a_default_that_is_no_choice_is_left_for_validation_to_report():
    schema = {
        'properties': [
            {
                'name': 'voice',
                'path': 'voice',
                'type': 'string',
                'default': 'onyx',
                'enum': [['alloy', 'Alloy'], ['echo', 'Echo', {'deprecated': True}]],
            }
        ]
    }

    assert '"voice" must be one of' in _problems(schema, {})


def test_a_schema_with_no_deprecated_choice_keeps_its_declared_defaults():
    schema = {
        'properties': [
            {
                'name': 'voice',
                'path': 'voice',
                'type': 'string',
                'default': 'echo',
                'enum': [['alloy', 'Alloy'], 'echo'],
            }
        ]
    }

    assert resolveConfig(schema, {}).voice == 'echo'


#: A list of rows, each with a selector whose declared default is a deprecated branch
ROWS: Dict[str, Any] = {
    'properties': [
        {
            'name': 'rules',
            'path': 'rules',
            'type': 'array',
            'item': {
                'type': 'object',
                'properties': [
                    {
                        'name': 'kind',
                        'type': 'string',
                        'default': 'old',
                        'enum': {
                            'old': {
                                'title': 'Old',
                                'deprecated': True,
                                'properties': [{'name': 'a', 'type': 'string'}],
                            },
                            'new': {'title': 'New', 'properties': [{'name': 'b', 'type': 'string'}]},
                        },
                    }
                ],
            },
        }
    ]
}


def test_a_rows_selector_whose_default_is_deprecated_selects_its_first_choice_that_is_not():
    # A row that sets no kind is of the default kind: the first not deprecated, whose block it may hold
    assert _problems(ROWS, {'rules': [{'new': {'b': 'x'}}]}) == ''


def test_a_rows_block_of_a_deprecated_kind_it_does_not_select_is_still_refused():
    assert 'is the block of a branch "kind" does not select' in _problems(ROWS, {'rules': [{'old': {'a': 'x'}}]})


# ==== Required ================================================================


def test_a_deprecated_field_that_is_empty_is_not_required():
    schema = {
        'properties': [
            {'name': 'legacyMode', 'path': 'legacyMode', 'type': 'string', 'required': True, 'deprecated': True},
            {'name': 'host', 'path': 'host', 'type': 'string', 'required': True},
        ]
    }

    # The field that is not deprecated is still required
    assert _problems(schema, {}) == '"host" is required'
    assert _problems(schema, {'host': 'h'}) == ''


def test_a_rows_deprecated_field_that_is_empty_is_not_required():
    schema = {
        'properties': [
            {
                'name': 'rules',
                'path': 'rules',
                'type': 'array',
                'item': {
                    'type': 'object',
                    'properties': [
                        {'name': 'field', 'type': 'string', 'required': True},
                        {'name': 'legacy', 'type': 'string', 'required': True, 'deprecated': True},
                    ],
                },
            }
        ]
    }

    assert _problems(schema, {'rules': [{'field': 'cpu'}]}) == ''
    assert _problems(schema, {'rules': [{}]}) == '"rules[0].field" is required'


def test_a_deprecated_field_that_holds_a_value_is_still_checked():
    schema = {
        'properties': [
            {'name': 'retries', 'path': 'retries', 'type': 'integer', 'maximum': 3, 'deprecated': True},
        ]
    }

    assert _problems(schema, {'retries': 9}) == '"retries" must be <= 3'
