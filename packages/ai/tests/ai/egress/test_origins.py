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

"""Unit tests for ai.egress.origins: a keyring row's own origin, saved before credential types, read as its type reads origins now (R198)."""

from __future__ import annotations

import pytest

from ai.egress.credential_types import parse_type
from ai.egress.keyring import AccountRef
from ai.egress.origins import effective_fields, origin_problem

from .types_fixture import bearer

#: A type whose origin is its connection's url field, and one whose origin is fixed.
FIELD = parse_type('lan', bearer())
FIXED = parse_type('openai', {**bearer(origin='https://api.openai.com'), 'label': 'OpenAI'})


def _row(origin='', **fields):
    """A keyring row saved with that origin of its own and those fields."""
    return AccountRef('row-1', 'user', 'lan', 'work', origin, fields, ())


# ==== effective_fields ==================================================================


@pytest.mark.parametrize('held', [None, '', '  '], ids=['missing', 'empty', 'blank'])
def test_an_empty_origin_field_takes_the_origin_the_row_was_saved_with(held):
    row = _row(' https://q.example.com:6333 ', **({} if held is None else {'url': held}), region='eu')
    assert effective_fields(row, FIELD) == {'region': 'eu', 'url': 'https://q.example.com:6333'}
    # The row's own fields are never changed
    assert row.fields.get('url') == held


@pytest.mark.parametrize('held', ['https://new.example', 0], ids=['text', 'a-number'])
def test_a_value_in_the_origin_field_wins_and_the_saved_origin_is_ignored(held):
    row = _row('https://old.example', url=held)
    assert effective_fields(row, FIELD) is row.fields


def test_a_row_saved_with_no_origin_and_a_fixed_origin_type_are_read_as_they_are():
    empty = _row('', region='eu')
    assert effective_fields(empty, FIELD) is empty.fields
    saved = _row('https://x.example', region='eu')
    assert effective_fields(saved, FIXED) is saved.fields


# ==== origin_problem ====================================================================


@pytest.mark.parametrize(
    'saved',
    ['', '   ', 'https://api.openai.com', 'https://api.openai.com/', 'HTTPS://API.OPENAI.COM:443/v1?x=1'],
)
def test_a_row_saved_with_none_or_its_types_own_origin_has_no_problem(saved):
    assert origin_problem(_row(saved), FIXED) is None


@pytest.mark.parametrize(
    'saved',
    [
        'https://x.example',
        'http://api.openai.com',  # another scheme
        'https://api.openai.com:8443',  # another port
        'https://api.openai.com:0',  # port 0 is a port, never the default
        'https://api.openai.com.evil.example',
        'api.openai.com',  # no scheme: no address the type's can be
        'https://[::1',  # not a URL at all
    ],
)
def test_a_row_saved_with_another_address_than_its_types_fixed_origin_has_a_problem_naming_the_type(saved):
    problem = origin_problem(_row(saved), FIXED)
    assert problem == (
        'This connection was saved with its own address, which OpenAI connections no longer take: create it again'
    )
    assert saved not in problem


def test_a_type_whose_origin_is_a_field_has_no_problem_whatever_the_row_was_saved_with():
    assert origin_problem(_row('https://anything.example'), FIELD) is None
