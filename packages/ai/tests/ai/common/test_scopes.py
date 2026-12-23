# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""Unit tests for ai.common.scopes: what a text value may be, the pattern grammar, the one comparison and the map."""

from __future__ import annotations

import re

import pytest

from ai.common import scopes as rules_module
from ai.common.scopes import (
    is_scope_pattern,
    pattern_matches,
    scope_pattern_problem,
    target_refusal,
    usable_target,
)

GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS = 'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'


# ==== Allow, deny, scopes ===============================================================


@pytest.mark.parametrize('name', ['docs', 'My Collection', 'gmail.send', 'a.b', '...', 'Ünïcode'])
def test_a_name_that_is_one_path_segment_is_a_usable_target(name):
    assert usable_target(name)


def test_the_refusal_of_a_target_names_the_field_never_the_value():
    for field in ('scopes', 'fields.scopes', '"collection"'):
        refusal = target_refusal(field)
        assert refusal.startswith(f'{field} holds a name no connection can reach')
    # Every kind of name refused as a target is named in it, so a person knows what to change: what
    # usable_target refuses, and the pattern characters no target holds
    parts = ('/', '\\', '%', '#', ';', '.', '..', '*', '?', '[', ']')
    assert all(f'"{part}"' in target_refusal('scopes') for part in parts)


@pytest.mark.parametrize('name', ['secret#-prod', 'a;b', '#', ';x'])
def test_a_name_that_could_end_a_url_path_is_no_usable_target(name):
    # A client that formats its path unquoted would send only what comes before it: "/collections/secret"
    assert not usable_target(name)


def test_a_pattern_never_admits_a_name_that_could_end_a_url_path():
    from ai.common.scopes import allows

    assert allows(['*-prod'], 'docs-prod') and not allows(['*-prod'], 'secret#-prod')
    assert not allows(['*'], 'a;b') and not allows(['*'], 'a?b')


def test_a_range_of_a_number_that_is_not_one_is_refused():
    from ai.common.scopes import map_problem

    for bad in (float('nan'), float('inf'), float('-inf')):
        assert map_problem({'maxTokens': {'min': bad, 'max': 10}}) is not None, bad
        assert map_problem({'maxTokens': {'min': 1, 'max': bad}}) is not None, bad
    assert map_problem({'maxTokens': {'min': 1, 'max': 10}}) is None


def test_an_integer_too_large_for_a_float_is_a_number_of_a_range():
    from ai.common.scopes import allows, map_problem

    answers = []
    for check in (
        lambda: map_problem({'maxTokens': {'min': 1, 'max': 10**309}}),
        lambda: allows({'min': 0, 'max': 10**309}, 5),
        lambda: allows({'min': 0, 'max': 10}, 10**309),
    ):
        try:
            answers.append(check())
        except OverflowError as error:
            answers.append(error)

    assert answers == [None, True, False]


# ==== The third nodes delivery's types ==================================================

PATCH = 'PATCH'


# ==== Scope patterns: a connection's bucket as a pattern ==============================

#: Patterns, the names each names and those it does not (decoded, as the object path reads a bucket).
SCOPE_PATTERNS = [
    ('logs-*', ['logs-a', 'logs-', 'logs-2026.01'], ['log', 'xlogs-a', 'logsa']),
    ('*', ['a', '$web', 'my-bucket'], []),
    ('[ab]*', ['a', 'bx'], ['c', 'xa']),
    ('[!x]?', ['ab', '$w'], ['xb', 'a', 'abc']),
    ('a[0-9]b', ['a5b'], ['aab', 'a55b']),
    ('[a-c-]x', ['bx', '-x'], ['dx']),
    ('$web', ['$web'], ['web', 'xweb']),
    ('logs-??', ['logs-ab'], ['logs-a', 'logs-abc']),
]

#: Targets written as patterns that are not, and why (the save refuses each with it).
BROKEN_PATTERNS = [
    ('[ab', 'a "[" opens a class it never closes'),
    ('a]', 'a "]" closes no class'),
    ('[]', 'a class lists nothing'),
    ('[!]', 'a class lists nothing'),
    ('[z-a]', 'a range runs backwards'),
    ('[a-9]', 'a range runs between two letters of one case or two digits only'),
    ('[a b]', 'a class lists a character no name holds (letters, digits, "-", ".", "_" or "$")'),
    ('a[[b]', 'a class holds a "["'),
]


@pytest.mark.parametrize('pattern, names, others', SCOPE_PATTERNS)
def test_a_pattern_names_the_buckets_it_matches_and_no_other(pattern, names, others):
    assert scope_pattern_problem(pattern) is None
    for name in names:
        assert pattern_matches(pattern, name), name
    for name in others:
        assert not pattern_matches(pattern, name), name


def test_a_pattern_of_many_stars_is_matched_in_re2_and_names_nothing_it_does_not_spell():
    # A backtracking engine tries each way to divide the name among the stars before it says no,
    # holding the proxy's loop; RE2's time is linear in the name's length
    pattern = '*a*a*a*a*a*a*a*a*a*a*b'
    assert scope_pattern_problem(pattern) is None
    assert not isinstance(rules_module._name_regex(pattern), re.Pattern)
    assert not pattern_matches(pattern, 'a' * 40)
    assert pattern_matches(pattern, 'a' * 40 + 'b')


@pytest.mark.parametrize('pattern, reason', BROKEN_PATTERNS)
def test_a_target_written_as_a_pattern_that_is_not_one_is_named_and_matches_nothing(pattern, reason):
    assert scope_pattern_problem(pattern) == reason
    assert not pattern_matches(pattern, 'a')


# ==== allows: what a connection allows for one setting ==================================


@pytest.mark.parametrize(
    ('allowed', 'value', 'admitted'),
    [
        ('*', 'claude-haiku-4-5', True),
        ('*', 'models/gemini-2.5-pro', True),
        ('*', '', False),
        (['claude-haiku-4-5', 'claude-sonnet-4-6'], 'claude-sonnet-4-6', True),
        (['claude-haiku-4-5'], 'claude-opus-4-6', False),
        (['models/gemini-2.5-pro'], 'models/gemini-2.5-pro', True),
        (['logs-*'], 'logs-2026', True),
        (['logs-*'], 'log', False),
        (['*'], 'any-bucket', True),
        ({'min': 1, 'max': 8}, 4, True),
        ({'min': 1, 'max': 8}, 9, False),
        ({'min': 1, 'max': 8}, '4', False),
        ({'min': 1, 'max': 8}, True, False),
        (None, 'docs', False),
        ([], 'docs', False),
    ],
    ids=[
        'all',
        'all-a-choice-with-a-slash',
        'all-not-empty',
        'list',
        'list-not-listed',
        'list-a-choice-with-a-slash',
        'pattern',
        'pattern-no-match',
        'star-pattern',
        'range-within',
        'range-beyond',
        'range-text',
        'range-boolean',
        'absent',
        'empty-list',
    ],
)
def test_allows_reads_all_a_list_a_pattern_a_range_and_absent(allowed, value, admitted):
    assert rules_module.allows(allowed, value) is admitted


@pytest.mark.parametrize('value', ['db*prod', 'logs-*', '*', '[ab]'])
def test_a_value_holding_a_pattern_character_is_admitted_by_nothing_the_identical_entry_included(value):
    # An entry holding a pattern character is only ever a pattern, never the text it spells
    assert rules_module.allows(['logs-*', '*', value], value) is False


@pytest.mark.parametrize('value', ['a/b', 'a\\b', '..', 'a%62', 'a\nb', ''])
def test_a_text_value_that_is_no_plain_name_is_matched_by_no_pattern(value):
    # Such a value is admitted only by an entry equal to it, which a text list never stores: a choice's may
    assert rules_module.allows(['logs-*', '*'], value) is False


def test_an_entry_that_is_no_pattern_admits_its_own_text_and_nothing_else():
    assert rules_module.allows(['docs'], 'docs') is True
    assert rules_module.allows(['docs'], 'Docs') is False
    assert rules_module.allows(['docs'], 'docsx') is False
    # A pattern stored broken admits nothing, its own text included
    assert rules_module.allows(['[ab'], 'a') is False


def test_off_a_path_segment_a_text_value_may_hold_a_slash_and_a_star_matches_across_it():
    """A model id (``meta-llama/llama-3-70b``) is no URL path segment: a pattern may name a family of them."""
    assert rules_module.allows(['meta-llama/*'], 'meta-llama/llama-3-70b', segment=False) is True
    assert rules_module.allows(['*'], 'meta-llama/llama-3-70b', segment=False) is True
    assert rules_module.allows(['meta-llama/*'], 'mistral/large', segment=False) is False
    # Still refused off a segment: an escape, a backslash, a control character, a dot segment, a pattern character
    for value in ('a%62', 'a\\b', 'a\nb', '..', 'a*'):
        assert rules_module.allows(['*'], value, segment=False) is False
    # On a path segment (the default) a star never crosses a slash
    assert rules_module.allows(['meta-llama/*'], 'meta-llama/llama-3-70b') is False


@pytest.mark.parametrize('segment', [True, False], ids=['path-segment', 'not-a-segment'])
def test_a_star_alone_admits_every_value_its_setting_can_use_and_no_other(segment):
    """``["*"]``, what a new connection allows for a text setting: every value the setting's rule keeps."""
    values = ['sales', 'My Collection', '$root', 'a.b', 'logs-2026', 'x' * 256, 'meta-llama/llama-3', 'a/b']
    values += ['a%62', 'a\\b', '..', '.', 'a\nb', 'db*prod', '[ab]', '']
    for value in values:
        usable = rules_module.text_value_ok(value, segment=segment) and not rules_module.is_scope_pattern(value)
        assert rules_module.allows(['*'], value, segment=segment) is usable, value
    # An array setting's value: every member usable
    assert rules_module.allows(['*'], ['raw', 'clean'], segment=segment) is True
    assert rules_module.allows(['*'], ['raw', '..'], segment=segment) is False


@pytest.mark.parametrize(
    ('value', 'segment', 'kept'),
    [
        ('meta-llama/llama-3', False, True),
        ('meta-llama/llama-3', True, False),
        ('..', False, False),
        ('a%2F', False, False),
    ],
)
def test_a_text_value_is_held_to_the_rule_of_its_setting(value, segment, kept):
    assert rules_module.text_value_ok(value, segment=segment) is kept


def test_an_array_value_is_admitted_when_every_member_is():
    assert rules_module.allows(['a', 'logs-*'], ['a', 'logs-1']) is True
    assert rules_module.allows(['a'], ['a', 'b']) is False
    assert rules_module.allows(['a'], []) is False


@pytest.mark.parametrize(
    ('allowed', 'one'),
    [
        (['sales'], 'sales'),
        (['sales', 'hr'], None),
        (['logs-*'], None),
        ('*', None),
        ({'min': 3, 'max': 3}, 3),
        (None, None),
    ],
    ids=['one-value', 'two-values', 'a-pattern', 'all', 'a-range-of-one', 'absent'],
)
def test_only_is_the_one_exact_value_an_entry_allows(allowed, one):
    assert rules_module.only(allowed) == one


# ==== The map, as a keyring stores it ===================================================


def test_a_map_of_all_a_list_and_a_range_is_stored():
    stored = {'model': '*', 'database': ['sales', 'logs-*'], 'size': {'min': 1, 'max': 2}}
    assert rules_module.map_problem(stored) is None


@pytest.mark.parametrize(
    ('scopes', 'words'),
    [
        (['read', 'write'], 'scopes is an object of setting name'),
        ({'model': 'all'}, 'scopes.model: an entry is "*"'),
        ({'model': ['a', 'a']}, 'scopes.model: a value is listed twice'),
        ({'model': [f'm{i}' for i in range(257)]}, 'scopes.model: a setting allows at most 256 values'),
        ({'model': ['x' * 257]}, 'scopes.model: a value is text of 1 to 256 characters'),
        ({'model': ['']}, 'scopes.model: a value is text of 1 to 256 characters'),
        ({'model': ['a\nb']}, 'scopes.model: a value holds a control character'),
        ({'size': {'min': 3, 'max': 1}}, 'scopes.size: a range is'),
        ({'a b': '*'}, "scopes names 'a b', which is no setting name"),
    ],
    ids=['flat-list', 'word', 'twice', 'over-256', 'too-long', 'empty', 'control', 'backwards-range', 'bad-name'],
)
def test_a_map_that_cannot_be_stored_is_refused_naming_the_setting(scopes, words):
    problem = rules_module.map_problem(scopes)
    assert problem is not None and problem.startswith(words)


def test_an_old_flat_list_reads_as_an_empty_map_and_a_bad_entry_as_absent():
    assert rules_module.read_map(['write', 'sales']) == {}
    assert rules_module.read_map(None) == {}
    stored = {'model': ('a',), 'database': 'all', 'size': {'min': 1, 'max': 2}}
    assert rules_module.read_map(stored) == {'model': ['a'], 'size': {'min': 1, 'max': 2}}


def test_a_frozen_map_cannot_be_changed_and_reads_back_plain():
    frozen = rules_module.frozen_map({'model': ['a'], 'size': {'min': 1, 'max': 2}})
    with pytest.raises(TypeError):
        frozen['model'] = '*'
    assert rules_module.allows(frozen['model'], 'a') and rules_module.allows(frozen['size'], 2)
    assert rules_module.plain_map(frozen) == {'model': ['a'], 'size': {'min': 1, 'max': 2}}


@pytest.mark.parametrize(
    ('pattern', 'name', 'matches'),
    [
        ('logs-?', 'logs-a', True),
        ('logs-?', 'logs-ab', False),
        ('[ab]-x', 'b-x', True),
        ('[ab]-x', 'c-x', False),
        ('*', 'anything', True),
    ],
)
def test_a_pattern_matches_whole_names(pattern, name, matches):
    assert is_scope_pattern(pattern)
    assert pattern_matches(pattern, name) is matches


def test_a_plain_name_is_no_pattern():
    assert not is_scope_pattern('docs')
