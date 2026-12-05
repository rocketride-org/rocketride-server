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

import re
import string
from urllib.parse import quote

import pytest

from ai.egress.label import (
    BINDING_HEADER,
    BINDING_SEPARATOR,
    CONTROL_ID_PREFIX,
    NO_BINDING,
    Label,
    LabelError,
    parse_binding,
    parse_label,
)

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


# A distinctive text for each part, so a message quoting any of it is caught
_MARK_CONTROL = 'deadbeef' * 3 + 'cafe'
_MARK_ACCOUNT = 'acct sentinel/xyzzy'
_MARK_SCOPE = 'Scope.Sentinel.Plugh'


@pytest.mark.parametrize(
    'make, marks',
    [
        (lambda: Label(_MARK_CONTROL, 'acct'), [_MARK_CONTROL]),
        (lambda: Label(CONTROL, _MARK_ACCOUNT), ['sentinel', 'xyzzy']),
        (lambda: Label(CONTROL, 'acct', (_MARK_SCOPE,)), ['Sentinel', 'Plugh']),
        (lambda: Label.for_control(f'=team/{_MARK_CONTROL}', 'acct'), [_MARK_CONTROL, '=team/']),
        (lambda: parse_label(f'{_MARK_CONTROL}~{_MARK_ACCOUNT}'), [_MARK_CONTROL, 'sentinel']),
        (lambda: parse_label(f'{CONTROL}~xyzzy-acct~Plugh'), [CONTROL, 'xyzzy', 'Plugh']),
    ],
)
def test_a_refusal_names_the_part_never_its_value(make, marks):
    # R98 item 28: the message reaches logs and error bodies, which quote nothing from a request
    with pytest.raises(LabelError) as refused:
        make()
    message = str(refused.value)
    assert message
    for mark in marks:
        assert mark not in message


def test_the_hook_headers_are_one_pair_wherever_they_are_imported_from():
    from ai.egress import client, http_relay, label

    assert (label.CREDENTIAL_HEADER, label.ENGINE_HEADER) == ('x-rr-credential', 'x-rr-engine')
    assert http_relay.CREDENTIAL_HEADER is label.CREDENTIAL_HEADER
    assert http_relay.ENGINE_HEADER is label.ENGINE_HEADER
    assert client.CREDENTIAL_HEADER is label.CREDENTIAL_HEADER
    assert client.ENGINE_HEADER is label.ENGINE_HEADER


def test_the_engines_client_loads_without_the_servers_relay():
    # R98 item 26: the engine's side imports neither the relay nor FastAPI.
    # A fresh interpreter, since this test process has imported both already
    import subprocess
    import sys

    code = (
        'import sys\n'
        'import ai.egress.client\n'
        'loaded = [m for m in ("ai.egress.http_relay", "fastapi", "starlette") if m in sys.modules]\n'
        'print(",".join(loaded))\n'
    )
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == ''


# ==== The binding a request names beside its label (R396) ==============================


@pytest.mark.parametrize('text', [None, ''])
def test_no_binding_part_is_an_unhooked_request(text):
    # R396: no part at all is the unhooked lane's, never the explicit none
    assert parse_binding(text) is None


def test_the_explicit_none_is_hooked_engine_level_work():
    # Failing first: '-' alone matches the binding grammar, so read as a binding it would be one
    assert NO_BINDING == '-'
    assert parse_binding(NO_BINDING) == ''
    # the pair: a binding is never mistaken for it, nor is it mistaken for no part
    assert parse_binding('--') == '--'
    assert parse_binding(NO_BINDING) is not None


def test_the_explicit_none_can_never_be_a_correlation_id():
    # the server mints a correlationId as uuid4().hex: 32 hex digits
    assert not re.fullmatch(r'[0-9a-f]{32}', NO_BINDING)


@pytest.mark.parametrize('text', ['0123456789abcdef0123456789abcdef', 'req-1', 'A_b-9', 'x' * 64])
def test_a_binding_is_kept_as_sent(text):
    assert parse_binding(text) == text


@pytest.mark.parametrize('text', ['has/slash', 'has~tilde', 'has space', 'x' * 65, 'é', 42])
def test_a_binding_that_is_not_well_formed_is_refused_without_quoting_it(text):
    with pytest.raises(LabelError) as info:
        parse_binding(text)
    assert str(text) not in str(info.value)


def test_the_binding_rides_a_header_of_its_own_and_the_login_users_last_part():
    # '/' is in no label part, so a login user <type>/<label>/<binding> splits one way only
    assert BINDING_HEADER == 'x-rr-binding'
    assert BINDING_SEPARATOR == '/'
    assert BINDING_SEPARATOR not in str(Label('0' * 32, 'node_1', ('read',)))
