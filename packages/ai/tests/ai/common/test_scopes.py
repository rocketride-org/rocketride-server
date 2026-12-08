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

"""Unit tests for ai.common.scopes: a type's allow and deny rules, the shared qdrant type's own, and the paths no rule is tried on."""

from __future__ import annotations

import re

import pytest


import re2

from ai.common import scopes as rules_module
from ai.common.scopes import (
    is_scope_pattern,
    pattern_matches,
    scope_pattern_problem,
    scope_pattern_regex,
    scopes_admit,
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
        assert refusal.startswith(f'{field} holds a name the egress proxy cannot match in a path')
    # Every kind of name usable_target refuses is named in it, so a person knows what to change
    assert all(f'"{part}"' in target_refusal('scopes') for part in ('/', '\\', '%', '.', '..'))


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


@pytest.mark.parametrize('pattern, names, others', SCOPE_PATTERNS)
def test_a_patterns_path_form_matches_the_same_names_as_a_client_sends_them(pattern, names, others):
    # In $scopes: a name as it is and as a client escapes it ($web as %24web), never another
    expression = scope_pattern_regex(pattern)
    for name in names:
        for form in {name, name.replace('$', '%24')}:
            assert re2.fullmatch(expression, form), form
    for name in others:
        assert not re2.fullmatch(expression, name), name


def test_a_patterns_path_form_never_reaches_past_its_segment_or_an_empty_one():
    # "*" is one or more of a name's characters: never "", "/", or an escape other than %24
    for pattern in ('*', 'a*', '?', '[!x]'):
        expression = scope_pattern_regex(pattern)
        for segment in ('', 'a/b', 'a%2Fb', 'a%2fb', 'a%25', 'a%5Cb', '%00', '%78'):
            assert not re2.fullmatch(expression, segment), (pattern, segment)
    assert re2.fullmatch(scope_pattern_regex('*'), '%24web')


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
    assert scope_pattern_regex(pattern) is None and not pattern_matches(pattern, 'a')


def test_a_list_admits_a_name_by_itself_or_by_a_pattern_and_a_nodes_pattern_by_itself_or_star():
    assert scopes_admit(['logs-*'], 'logs-a')
    assert not scopes_admit(['logs-*'], 'log')
    # a node's own pattern (a converted pipe's path): the same pattern, or "*", never one judged to lie within
    assert scopes_admit(['logs-*'], 'logs-*')
    assert scopes_admit(['*'], 'logs-*')
    assert not scopes_admit(['logs-*'], 'logs-b*')
    # a pattern stored broken admits nothing but itself
    assert not scopes_admit(['[ab'], 'a')


@pytest.mark.parametrize(
    ('allowed', 'target', 'admitted'),
    [
        (['*'], 'any-bucket', True),
        (['logs-*'], 'logs-2026', True),
        (['docs'], 'docs', True),
        (['docs', 'logs-*'], 'reports', False),
        ([], 'docs', False),
    ],
    ids=['star', 'prefix', 'plain-name', 'no-match', 'empty'],
)
def test_one_rule_for_every_type_a_name_or_a_pattern_the_list_holds(allowed, target, admitted):
    """An existing connection set to * keeps working: the same rule for storage, collections and users."""
    assert scopes_admit(allowed, target) is admitted


def test_a_targets_own_pattern_is_admitted_by_the_same_pattern_or_star_only():
    assert scopes_admit(['logs-*'], 'logs-*')
    assert scopes_admit(['*'], 'logs-*')
    assert not scopes_admit(['logs-*'], 'logs-b*')


def test_a_pattern_stored_broken_admits_nothing_but_itself():
    assert not scopes_admit(['[ab'], 'a')
    assert scopes_admit(['[ab'], '[ab')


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
