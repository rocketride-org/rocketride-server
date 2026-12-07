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

"""ai.common.scopes: whether a connection's scopes admit a target, by name or by a pattern they list."""

import pytest

from ai.common.scopes import is_scope_pattern, pattern_matches, scopes_admit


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
