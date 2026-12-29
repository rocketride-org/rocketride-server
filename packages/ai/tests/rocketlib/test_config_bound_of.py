# =============================================================================
# MIT License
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

"""``exclusiveMaximumOf``: a number bounded by another setting's value (the chunker's overlap below its size).

Whole-pipeline validate, publish and start judge a node by resolving its config, never by running its code, so a
rule across two settings is only checked there when the resolver reads it. The fixture has the chunker's shape: a
selector whose two branches each hold a size and an overlap bounded by that branch's own size.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest
from rocketlib.config import ConfigError, resolveConfig


def _leaf(name: str, path: str, **members: Any) -> Dict[str, Any]:
    return {'name': name, 'path': path, **members}


def _sizes(branch: str, size: int, overlap: int) -> list:
    return [
        _leaf('chunk_size', f'{branch}.chunk_size', type='integer', default=size, minimum=1),
        _leaf(
            'chunk_overlap',
            f'{branch}.chunk_overlap',
            type='integer',
            default=overlap,
            minimum=0,
            exclusiveMaximumOf='chunk_size',
        ),
    ]


SCHEMA: Dict[str, Any] = {
    'type': 'object',
    'properties': [
        {
            'name': 'strategy',
            'path': 'strategy',
            'type': 'string',
            'default': 'sentence',
            'enum': {
                'sentence': {'properties': _sizes('sentence', 1000, 200)},
                'token': {'properties': _sizes('token', 512, 50)},
            },
        }
    ],
    'params': [
        {'field': path}
        for path in (
            'strategy',
            'sentence.chunk_size',
            'sentence.chunk_overlap',
            'token.chunk_size',
            'token.chunk_overlap',
        )
    ],
}

SENTENCE = '"sentence.chunk_overlap" must be < the value of "sentence.chunk_size"'
TOKEN = '"token.chunk_overlap" must be < the value of "token.chunk_size"'


@pytest.mark.parametrize(
    ('stored', 'refusal'),
    [
        ({}, None),
        ({'sentence': {'chunk_overlap': 999}}, None),
        ({'sentence': {'chunk_overlap': 1000}}, SENTENCE),
        ({'sentence': {'chunk_overlap': 1001}}, SENTENCE),
        ({'sentence': {'chunk_size': 50, 'chunk_overlap': 60}}, SENTENCE),
        ({'sentence': {'chunk_size': 200}}, SENTENCE),  # the default overlap against a stored size
        ({'sentence': {'chunk_size': 1, 'chunk_overlap': 0}}, None),
        (
            {'sentence': {'chunk_overlap': 999.5}},
            '"sentence.chunk_overlap" expects integer, got float',
        ),  # its own check, not this one
        ({'strategy': 'token', 'token': {'chunk_overlap': 511}}, None),
        ({'strategy': 'token', 'token': {'chunk_overlap': 512}}, TOKEN),
        # Each branch is bounded by its own size, and a branch not selected is not judged
        ({'strategy': 'token', 'sentence': {'chunk_overlap': 5000}}, None),
        ({'sentence': {'chunk_overlap': 600}, 'token': {'chunk_overlap': 5000}}, None),
        ({'strategy': 'token', 'token': {'chunk_overlap': 600}, 'sentence': {'chunk_overlap': 5}}, TOKEN),
    ],
)
def test_an_overlap_not_below_its_own_size_is_refused(stored, refusal):
    if refusal is None:
        resolveConfig(SCHEMA, stored)
        return
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, stored)
    assert str(refused.value) == refusal


@pytest.mark.parametrize(
    'stored',
    [
        {'sentence': {'chunk_overlap': 'many'}},
        {'sentence': {'chunk_overlap': True}},
        {'sentence': {'chunk_size': 'big'}},
        {'sentence': {'chunk_size': True}},  # True is not 1 here, as in JSON
        {'sentence': {'chunk_size': '${SIZE}'}},
    ],
)
def test_a_value_that_is_not_a_number_is_left_to_its_own_check(stored):
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, stored)
    assert 'the value of' not in str(refused.value)


def test_a_size_below_its_minimum_is_named_by_both_rules_it_breaks():
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, {'sentence': {'chunk_size': 0, 'chunk_overlap': 0}})
    assert str(refused.value) == '"sentence.chunk_size" must be >= 1; ' + SENTENCE


def test_the_message_names_both_settings_and_never_a_value():
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, {'sentence': {'chunk_size': 4321, 'chunk_overlap': 9876}})
    assert '4321' not in str(refused.value) and '9876' not in str(refused.value)


@pytest.mark.parametrize('other', ['missing', 'chunk_overlap', 7, None])
def test_a_rule_naming_no_other_reachable_setting_judges_nothing(other):
    schema = {
        'type': 'object',
        'properties': [
            _leaf('chunk_size', 'chunk_size', type='integer', default=10),
            _leaf('chunk_overlap', 'chunk_overlap', type='integer', default=50, exclusiveMaximumOf=other),
        ],
    }
    assert resolveConfig(schema, {}).chunk_overlap == 50


@pytest.mark.parametrize(
    ('params', 'refusal'),
    [
        ({'sentence.chunk_overlap': 999}, None),
        ({'sentence.chunk_overlap': 1000}, 'parameters: ' + SENTENCE),
        ({'chunk_size': 200}, 'parameters: ' + SENTENCE),  # the stored overlap against the call's size
        ({'chunk_size': 100, 'chunk_overlap': 99}, None),
        ({'strategy': 'token', 'token.chunk_overlap': 511}, None),  # re-resolved: a selector moved
        ({'strategy': 'token', 'token.chunk_overlap': 600}, 'parameters: ' + TOKEN),
        ({'strategy': 'token', 'token.chunk_size': 40}, 'parameters: ' + TOKEN),
    ],
)
def test_a_call_is_held_to_the_same_bound(params, refusal):
    view = resolveConfig(SCHEMA, {})
    if refusal is None:
        view.overlay(params)
        return
    with pytest.raises(ConfigError) as refused:
        view.overlay(params)
    assert str(refused.value) == refusal


def test_an_integer_too_large_for_a_float_is_compared_exactly():
    """math.isfinite raises OverflowError on such an int; the bound compares it as the int it is."""
    with pytest.raises(ConfigError, match='must be < the value of'):
        resolveConfig(SCHEMA, {'sentence': {'chunk_size': 10**300, 'chunk_overlap': 10**309}})
    view = resolveConfig(SCHEMA, {'sentence': {'chunk_size': 10**400, 'chunk_overlap': 10**309}})
    assert view.chunk_overlap == 10**309
    with pytest.raises(ConfigError, match='must be < the value of'):
        view.overlay({'chunk_overlap': 10**401})
    assert view.overlay({'chunk_overlap': 10**399}).chunk_overlap == 10**399


@pytest.mark.parametrize(
    ('params', 'key'),
    [
        ({'sentence.chunk_overlap': 1000}, 'sentence.chunk_overlap'),
        ({'chunk_overlap': 1000}, 'chunk_overlap'),
        # Only the size was supplied: the problem is the caller's size
        ({'sentence.chunk_size': 200}, 'sentence.chunk_size'),
        ({'chunk_size': 200}, 'chunk_size'),
        # Both: the bounded one
        ({'sentence.chunk_size': 100, 'sentence.chunk_overlap': 100}, 'sentence.chunk_overlap'),
    ],
)
def test_a_calls_bound_problem_is_keyed_by_the_parameter_the_caller_supplied(params, key):
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, {}).overlay(params)
    assert refused.value.problems == {key: SENTENCE}


@pytest.mark.parametrize(
    ('params', 'key'),
    [
        ({'strategy': 'token', 'token.chunk_overlap': 600}, 'token.chunk_overlap'),
        ({'strategy': 'token', 'token.chunk_size': 40}, 'token.chunk_size'),
    ],
)
def test_a_call_that_moves_the_selector_keys_the_bound_to_its_own_parameter(params, key):
    """The selector's branch resolves; the bound then fails on the caller's value, not on the selector."""
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, {}).overlay(params)
    assert refused.value.problems == {key: TOKEN}


@pytest.mark.parametrize(
    ('names', 'reason'),
    [
        # Both settings named: the caller's names for both
        (
            {'sentence.chunk_overlap': 'overlap', 'sentence.chunk_size': 'size'},
            '"overlap" must be < the value of "size"',
        ),
        # The bound is no parameter of the call's pipeline: its path is not told
        ({'sentence.chunk_overlap': 'overlap'}, '"overlap" must be < the value of another setting'),
    ],
    ids=['both-named', 'bound-unnamed'],
)
def test_a_calls_bound_problem_names_the_settings_by_the_names_given(names, reason):
    """A caller who knows the settings by other names (a pipeline's public names) is told those, never a path."""
    with pytest.raises(ConfigError) as refused:
        resolveConfig(SCHEMA, {}).overlay({'sentence.chunk_overlap': 1000}, names)
    assert refused.value.problems == {'sentence.chunk_overlap': reason}
