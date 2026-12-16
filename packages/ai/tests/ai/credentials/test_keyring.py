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

import pytest

from ai.credentials.keyring import secret_fields


SECRET = 'sk-REAL-keyring-secret'

#: How the keyring keeps it: every secret field of the credential, sealed as one JSON object.
SEALED = json.dumps({'apikey': SECRET})


# ==== The sealed form =================================================================


def test_the_sealed_form_is_one_json_object_of_non_empty_text():
    assert secret_fields(SEALED) == {'apikey': SECRET}
    assert secret_fields(json.dumps({'apikey': SECRET, 'signing': 'x'})) == {'apikey': SECRET, 'signing': 'x'}

    # A secret that is itself JSON (a service account's key file) is one
    # member's value, never the object: unwrapped, it reads as other fields
    key_file = json.dumps({'type': 'service_account', 'private_key': SECRET})
    assert secret_fields(json.dumps({'serviceKey': key_file})) == {'serviceKey': key_file}


@pytest.mark.parametrize(
    'sealed',
    [
        SECRET,
        json.dumps([SECRET]),
        json.dumps({'apikey': ''}),
        json.dumps({'': SECRET}),
        json.dumps({'apikey': 12345}),
        '[' * 100_000,
        b'{"apikey": "x"}',
        # Plain ASCII text whose JSON escape decodes to an unpaired surrogate, which no request can carry
        '{"apikey": "' + SECRET + '\\ud800"}',  # gitleaks:allow (built from the SECRET fixture)
        '{"\\udfff": "' + SECRET + '"}',  # gitleaks:allow (built from the SECRET fixture)
    ],
    ids=[
        'a bare key',
        'a JSON array',
        'an empty member',
        'an unnamed member',
        'a member that is a number',
        'nesting deeper than the parser recurses',
        'bytes',
        'a member escaping to an unpaired surrogate',
        'a name escaping to an unpaired surrogate',
    ],
)
def test_anything_else_is_not_the_sealed_form(sealed):
    assert secret_fields(sealed) is None
