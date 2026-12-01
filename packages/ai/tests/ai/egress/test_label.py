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

"""
Unit tests for ai.egress.label: the label a node holds in place of a key.

A label must survive every place it travels (headers, URL paths, the AWS
Credential field, Basic auth, connection URLs), so only URL-unreserved
characters may appear in it, and two labels asking for the same thing must be
the same string so the proxy's cache treats them as one.
"""

from __future__ import annotations

import string
from urllib.parse import quote

import pytest

from ai.egress.label import CONTROL_ID_PREFIX, Label, LabelError, parse_label

CONTROL = '0123456789abcdef0123456789abcdef'
UNRESERVED = set(string.ascii_letters + string.digits + '-._~')


def test_a_label_round_trips_through_its_text():
    label = Label(CONTROL, 'work-gmail', ('gmail_read', 'gmail_send'))
    assert str(label) == f'{CONTROL}~work-gmail~gmail_read.gmail_send'
    assert parse_label(str(label)) == label


def test_no_scopes_is_an_empty_third_part():
    label = Label(CONTROL, 'prod-cluster')
    assert str(label) == f'{CONTROL}~prod-cluster~'
    assert parse_label(str(label)).scopes == ()


def test_scopes_are_sorted_and_without_repeats():
    a = Label(CONTROL, 'acct', ('write', 'read', 'read'))
    b = Label(CONTROL, 'acct', ('read', 'write'))
    assert a == b
    assert str(a) == str(b)
    assert a.scopes == ('read', 'write')


def test_every_character_is_url_unreserved():
    label = Label(CONTROL, 'Work_DB-2', ('read', 'ddl'))
    text = str(label)
    assert set(text) <= UNRESERVED
    # nothing in it would be escaped in a URL path or a userinfo part
    assert quote(text, safe='-._~') == text


def test_for_control_takes_a_full_control_id_and_gives_it_back():
    label = Label.for_control(f'{CONTROL_ID_PREFIX}{CONTROL}', 'acct', ['read'])
    assert label.control == CONTROL
    assert label.control_id == f'=control/{CONTROL}'


@pytest.mark.parametrize('control_id', [CONTROL, f'=team/{CONTROL}', '', None])
def test_for_control_refuses_anything_but_the_control_id_spelling(control_id):
    with pytest.raises(LabelError):
        Label.for_control(control_id, 'acct')


@pytest.mark.parametrize(
    'control',
    [
        '',
        CONTROL[:-1],
        CONTROL + '0',
        CONTROL.upper(),
        f'=control/{CONTROL}',
        CONTROL[:-1] + 'g',
    ],
)
def test_the_control_part_is_exactly_32_lowercase_hex_digits(control):
    with pytest.raises(LabelError):
        Label(control, 'acct')


@pytest.mark.parametrize('account', ['', 'a~b', 'a.b', 'a b', 'a/b', 'a:b', 'a@b', 'é', 'x' * 65])
def test_an_account_name_holds_only_letters_digits_dash_and_underscore(account):
    with pytest.raises(LabelError):
        Label(CONTROL, account)


@pytest.mark.parametrize('scope', ['', 'Read', 'a.b', 'a~b', 'a-b', 'gmail.readonly', 'x' * 65])
def test_a_scope_is_a_lowercase_catalog_short_name(scope):
    with pytest.raises(LabelError):
        Label(CONTROL, 'acct', (scope,))


@pytest.mark.parametrize(
    'text',
    [
        '',
        CONTROL,
        f'{CONTROL}~acct',
        f'{CONTROL}~acct~read~extra',
        f'{CONTROL}~~read',
        f'{CONTROL}~acct~read..write',
        f'{CONTROL}~acct~.read',
    ],
)
def test_parse_refuses_a_malformed_label(text):
    with pytest.raises(LabelError):
        parse_label(text)


def test_parse_refuses_what_is_not_text():
    with pytest.raises(LabelError):
        parse_label(None)  # type: ignore[arg-type]


def test_a_label_is_frozen():
    label = Label(CONTROL, 'acct')
    with pytest.raises(AttributeError):
        label.account = 'other'  # type: ignore[misc]
