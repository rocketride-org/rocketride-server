# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A value is judged as the JSON it is, the way JSON Schema and the node panel judge it.

Two places where Python's reading of a value differed from JSON Schema's, so one pipeline file got two verdicts:

* a whole-number float (``5.0``, ``1e1``, ``-0.0``) on an integer setting: JSON Schema counts it an integer, the
  TypeScript clients send it as one, and the resolver refused it;
* a pattern's ``$``: the end of the value in JSON Schema and in the panel, and before a final newline in Python.
"""

from __future__ import annotations

import pytest
from rocketlib.config import ConfigError, _schema_pattern, resolveConfig


def _leaf(name, **members):
    return {'name': name, 'path': name, **members}


#: Integer leaves in every place one is checked: a setting, a parameter, an array's item, a field of an array's item.
INTEGERS = {
    'properties': [
        _leaf('waves', type='integer', default=5, minimum=1, maximum=50),
        _leaf('ratio', type='number', default=0.5),
        _leaf('counts', type='array', item={'name': 'count', 'type': 'integer', 'minimum': 0}),
        _leaf(
            'rows',
            type='array',
            item={
                'name': 'entry',
                'properties': [{'name': 'n', 'type': 'integer'}, {'name': 'label', 'type': 'string'}],
            },
        ),
        _leaf('limit', type='integer', default=10),
    ],
    'params': [{'field': 'limit', 'type': 'integer'}],
}


class TestWholeNumberIntegers:
    """A float with no fraction is an integer, and the node reads it as an int."""

    @pytest.mark.parametrize('value, expected', [(5, 5), (5.0, 5), (1e1, 10), (50.0, 50)])
    def test_a_whole_number_float_is_accepted_and_read_as_an_int(self, value, expected):
        view = resolveConfig(INTEGERS, {'waves': value})
        assert view.waves == expected
        assert type(view.waves) is int

    @pytest.mark.parametrize(
        'value, message',
        [
            (5.5, '"waves" expects integer, got float'),
            (float('inf'), '"waves" expects integer, got float'),
            (float('nan'), '"waves" expects integer, got float'),
            (True, '"waves" expects integer, got bool'),
            ('5', '"waves" expects integer, got str'),
            (-0.0, '"waves" must be >= 1'),
            (60.0, '"waves" must be <= 50'),
        ],
    )
    def test_a_fraction_or_another_type_is_still_refused_and_bounds_judge_the_number(self, value, message):
        with pytest.raises(ConfigError) as refused:
            resolveConfig(INTEGERS, {'waves': value})
        assert message in str(refused.value)

    def test_negative_zero_is_zero_where_zero_is_allowed(self):
        view = resolveConfig(INTEGERS, {'counts': [-0.0]})
        assert view.counts == [0] and type(view.counts[0]) is int

    def test_inside_an_array_the_items_and_the_fields_are_ints(self):
        view = resolveConfig(INTEGERS, {'counts': [1.0, 2], 'rows': [{'n': 3.0, 'label': 'x'}, {'label': 'y'}]})
        assert view.counts == [1, 2] and all(type(count) is int for count in view.counts)
        assert view.rows == [{'n': 3, 'label': 'x'}, {'label': 'y'}] and type(view.rows[0]['n']) is int

    def test_in_a_row_the_selected_branch_block_is_ints_too(self):
        bounded = {'name': 'max', 'type': 'integer', 'minimum': 0}
        mode = {
            'name': 'mode',
            'type': 'string',
            'enum': {'open': {'properties': []}, 'bounded': {'properties': [bounded]}},
        }
        window = {'name': 'window', 'properties': [mode]}
        schema = {
            'properties': [
                _leaf('rules', type='array', default=[], item={'name': 'rule', 'properties': [mode, window]})
            ],
            'params': [{'field': 'rules', 'type': 'array'}],
        }
        rows = [
            {'mode': 'bounded', 'bounded': {'max': 3.0}},
            {'mode': 'open', 'window': {'mode': 'bounded', 'bounded': {'max': 4.0}}},
            {'mode': 'open', 'bounded': None},
        ]
        expected = [
            {'mode': 'bounded', 'bounded': {'max': 3}},
            {'mode': 'open', 'window': {'mode': 'bounded', 'bounded': {'max': 4}}},
            {'mode': 'open', 'bounded': None},
        ]
        for view in (resolveConfig(schema, {'rules': rows}), resolveConfig(schema, {}).overlay({'rules': rows})):
            assert view.rules == expected
            assert type(view.rules[0]['bounded']['max']) is int
            assert type(view.rules[1]['window']['bounded']['max']) is int

    def test_a_number_leaf_keeps_its_float(self):
        view = resolveConfig(INTEGERS, {'ratio': 5.0})
        assert view.ratio == 5.0 and type(view.ratio) is float

    def test_a_parameter_is_read_as_an_int_too(self):
        settings = resolveConfig(INTEGERS, {}).overlay({'limit': 7.0})
        assert settings.limit == 7 and type(settings.limit) is int
        with pytest.raises(ConfigError, match='expects integer, got float'):
            resolveConfig(INTEGERS, {}).overlay({'limit': 7.5})

    def test_the_stored_config_is_not_rewritten(self):
        stored = {'waves': 5.0}
        resolveConfig(INTEGERS, stored)
        assert type(stored['waves']) is float


#: Patterns anchored with `$` in each way a schema can write one.
PATTERNS = {
    'properties': [
        _leaf('prefix', type='string', pattern='^[A-Za-z0-9:_-]{0,127}:$'),
        _leaf('event', type='string', pattern='^[A-Za-z0-9_.:-]{1,64}$'),
        _leaf('dollar', type='string', pattern='^a\\$'),
        _leaf('inclass', type='string', pattern='^[$]x$'),
        _leaf('closebracket', type='string', pattern='^[]$]+$'),
        _leaf('lookahead', type='string', pattern='^a(?=/|$)'),
        _leaf('newlines', type='string', pattern='^a[\n]*$'),
        _leaf('loose', type='string', pattern='abc'),
    ],
}


class TestPatternEnd:
    """A pattern's `$` is the end of the value, as in JSON Schema (ECMA-262) and the node panel."""

    @pytest.mark.parametrize(
        'key, value',
        [('prefix', 'rr:\n'), ('event', 'evt\n'), ('lookahead', 'a\n'), ('inclass', '$x\n'), ('closebracket', ']$\n')],
    )
    def test_a_value_that_fits_only_without_a_final_newline_is_refused(self, key, value):
        with pytest.raises(ConfigError, match=f'"{key}" must have the form'):
            resolveConfig(PATTERNS, {key: value})

    @pytest.mark.parametrize(
        'key, value',
        [
            ('prefix', 'rr:'),
            ('event', 'evt'),
            ('dollar', 'a$'),
            ('dollar', 'a$\n'),
            ('inclass', '$x'),
            ('closebracket', ']$]'),
            ('lookahead', 'a/b'),
            ('lookahead', 'a'),
            ('newlines', 'a\n'),
            ('loose', 'xabcx\n'),
        ],
    )
    def test_everything_else_the_pattern_takes_it_still_takes(self, key, value):
        assert resolveConfig(PATTERNS, {key: value})[key] == value

    def test_only_an_unescaped_dollar_outside_a_class_changes(self):
        assert _schema_pattern('^a$').pattern == '^a\\Z'
        assert _schema_pattern('^a\\$').pattern == '^a\\$'
        assert _schema_pattern('^[$]x$').pattern == '^[$]x\\Z'
        assert _schema_pattern('^[^]$]$').pattern == '^[^]$]\\Z'
        assert _schema_pattern('^(?:a|$)$').pattern == '^(?:a|\\Z)\\Z'
