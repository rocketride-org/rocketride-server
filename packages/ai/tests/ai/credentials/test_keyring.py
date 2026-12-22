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
The keyring seam and the account store the proxy runs on (egress proxy plan §4).

``ai.credentials.keyring`` registers one backend for the process; the
:class:`KeyringAccountStore` turns a label's node, through the live control's
entry for it, into a grant, decrypting the row's secret on the proxy's worker
pool. The last test runs the real service end to end: a node's client built
from its credential's resolved value reaches a stand-in provider with the real
key written in.
"""

from __future__ import annotations

import json
import threading

import pytest

from ai.credentials.keyring import (
    AccountRef,
    KeyringAdmin,
    KeyringBackend,
    keyring_backend,
    secret_fields,
    set_keyring_backend,
)


SECRET = 'sk-REAL-keyring-secret'

#: How the keyring keeps it: every secret field of the credential, sealed as one JSON object.
SEALED = json.dumps({'apikey': SECRET})


class _Backend:
    """A keyring with rows and their secrets; records the thread every secret is read on."""

    def __init__(self, *rows: AccountRef, fail: bool = False) -> None:
        self.rows = {row.row_id: row for row in rows}
        self.secrets = {row.row_id: SEALED for row in rows}
        self.fail = fail
        self.read_on = []
        self.got = []

    def get(self, row_id):
        self.got.append(row_id)
        return self.rows.get(row_id)

    def secret(self, row_id):
        self.read_on.append(threading.current_thread().name)
        if self.fail:
            raise RuntimeError(f'the database is down while opening {SECRET}')
        return self.secrets[row_id]


# ==== The seam ========================================================================


#: Calls a keyring has none of: a node names its connection, so no store keeps a choice of one or what a pipeline needs
CHOOSING_CALLS = {'choice', 'set_choice', 'choices_of', 'put_requirements', 'requirements'}

#: Nor these: the server finds a connection by its name, never from a list of a type's rows (``usable``), and what a
#: connection allows changes only through an update (``add_scopes``)
LADDER_CALLS = {'usable', 'add_scopes'}


def test_the_keyring_protocol_reads_connections_and_keeps_no_choice_or_requirement():
    members = {name for name in vars(KeyringBackend) if not name.startswith('_')}
    assert {'get', 'named', 'secret', 'connection_id'} <= members
    assert members & CHOOSING_CALLS == set()


def test_a_connection_is_found_by_name_and_changed_by_update_alone():
    members = {name for protocol in (KeyringBackend, KeyringAdmin) for name in vars(protocol) if name[0] != '_'}
    assert {'named', 'create', 'update', 'delete', 'list'} <= members
    assert members & LADDER_CALLS == set()


def test_a_registered_backend_is_the_one_read_until_replaced_or_removed():
    assert keyring_backend() is None
    first, second = _Backend(), _Backend()
    try:
        set_keyring_backend(first)
        assert keyring_backend() is first
        set_keyring_backend(second)
        assert keyring_backend() is second
    finally:
        set_keyring_backend(None)
    assert keyring_backend() is None


def test_an_account_ref_is_frozen_and_holds_no_secret():
    fields, scopes = {'region': 'eu'}, {'collection': ['docs']}
    ref = AccountRef('row-1', 'team', 'qdrant', 'work', '', fields, scopes)

    # Its fields and its map of what it allows are read-only copies, so a ref handed
    # to another thread cannot change under it
    fields['region'] = 'us'
    scopes['collection'].append('more')
    assert ref.fields == {'region': 'eu'} and dict(ref.scopes) == {'collection': ('docs',)}
    with pytest.raises(TypeError):
        ref.fields['region'] = 'us'
    with pytest.raises(TypeError):
        ref.scopes['collection'] = '*'
    with pytest.raises(AttributeError):
        ref.name = 'other'

    # Hashable despite its mappings, and nothing secret anywhere on it
    assert hash(ref) == hash(AccountRef('row-1', 'team', 'qdrant', 'work', '', {}, {}))
    assert not hasattr(ref, 'secret')


def test_an_account_ref_holds_a_map_never_a_list_of_names():
    with pytest.raises(TypeError, match='map of setting name'):
        AccountRef('row-1', 'team', 'qdrant', 'work', '', {}, ['read'])


# ==== The sealed form =================================================================


def test_the_sealed_form_is_one_json_object_of_non_empty_text():
    assert secret_fields(SEALED) == {'apikey': SECRET}
    assert secret_fields(json.dumps({'apikey': SECRET, 'signing': 'x'})) == {'apikey': SECRET, 'signing': 'x'}

    # A secret that is itself JSON (a service account's key file) is one
    # member's value, never the object: unwrapped, it reads as other fields
    key_file = json.dumps({'type': 'service_account', 'private_key': SECRET})
    assert secret_fields(json.dumps({'serviceKey': key_file})) == {'serviceKey': key_file}


def test_no_member_is_the_sealed_form_of_a_connection_holding_no_secret():
    # A keyless local server's connection: whether its type may go without a key is the type's, checked at save
    assert secret_fields('{}') == {}
    assert secret_fields(json.dumps({})) == {}
    assert secret_fields(' { } ') == {}


@pytest.mark.parametrize(
    'sealed',
    [
        SECRET,
        '12345',
        json.dumps(SECRET),
        json.dumps([SECRET]),
        json.dumps([]),
        '',
        json.dumps({'apikey': ''}),
        json.dumps({'': SECRET}),
        json.dumps({'apikey': 12345}),
        json.dumps({'apikey': {'nested': SECRET}}),
        '[' * 100_000,
        None,
        b'{"apikey": "x"}',
        # Plain ASCII text whose JSON escape decodes to an unpaired surrogate, which no request can carry
        '{"apikey": "' + SECRET + '\\ud800"}',  # gitleaks:allow (built from the SECRET fixture)
        '{"\\udfff": "' + SECRET + '"}',  # gitleaks:allow (built from the SECRET fixture)
    ],
    ids=[
        'a bare key',
        'a bare key that parses as a number',
        'a JSON string',
        'a JSON array',
        'an empty JSON array',
        'no text',
        'an empty member',
        'an unnamed member',
        'a member that is a number',
        'a member that is an object',
        'nesting deeper than the parser recurses',
        'not text',
        'bytes',
        'a member escaping to an unpaired surrogate',
        'a name escaping to an unpaired surrogate',
    ],
)
def test_anything_else_is_not_the_sealed_form(sealed):
    assert secret_fields(sealed) is None
