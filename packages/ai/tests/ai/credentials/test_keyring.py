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

from ai.credentials.keyring import AccountRef, keyring_backend, secret_fields, set_keyring_backend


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

    def choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id):
        return None

    def set_choice(self, *, org_id, owner_kind, owner_id, pipeline_key, node_id, row_id):
        pass

    def choices_of(self, *, org_id, row_id, except_pipeline=''):
        return 0

    def put_requirements(self, *, org_id, pipeline_key, nodes, recorded_by=None):
        pass

    def requirements(self, *, org_id, pipeline_key=None):
        return []


# ==== The seam ========================================================================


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
    fields = {'region': 'eu'}
    ref = AccountRef('row-1', 'team', 'qdrant', 'work', '', fields, ['read'])

    # Its fields are a read-only copy and its scopes a tuple, so a ref handed
    # to the proxy's thread cannot change under it
    fields['region'] = 'us'
    assert ref.fields == {'region': 'eu'} and ref.scopes == ('read',)
    with pytest.raises(TypeError):
        ref.fields['region'] = 'us'
    with pytest.raises(AttributeError):
        ref.name = 'other'

    # Hashable despite its mapping, and nothing secret anywhere on it
    assert hash(ref) == hash(AccountRef('row-1', 'team', 'qdrant', 'work', '', {}, ('read',)))
    assert not hasattr(ref, 'secret')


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
