# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The revision a node's resolved credential value carries: which write of its connection it runs on.

The value is part of what the global key hashes, so a mark that changes on
every write of the row changes the key a node's IGlobal is shared by, and the
next start after a rotation or an edit builds a fresh one. The mark is a hash
of the connection's id and the row's revision only: it tells a node that the
row changed, never what it holds. A keyring that keeps no revision adds none,
and the value is then exactly the shape it was before revisions existed.
"""

from __future__ import annotations

import dataclasses
import hashlib

import pytest

from ai.egress.keyring import AccountRef
from ai.modules.task.task_credentials import REVOKED_REVISION, revision_mark, with_connection

from . import test_credentials as credentials_tests
from .test_credentials import ROW, _bindings, _entry, _node, _proxied, _stored
from .test_task_engine_sharing import _start

# The credentialed catalog's fixtures, under their own names
catalog = credentials_tests.catalog
engines = credentials_tests.engines
keyring = credentials_tests.keyring
stores = credentials_tests.stores

#: The connection id the tests' keyring gives every row.
CONNECTION = 'c' * 32

#: A secret-looking string the tests put in every place a caller could: it must never reach the mark.
SECRET = (
    'sk-live-THIS-IS-THE-SECRET-0123456789'  # gitleaks:allow (a fixture: the tests prove it never reaches the mark)
)

#: A node's value as resolved, before its connection is added.
VALUE = {'node': 'store_1', 'control': '=control/' + 'a' * 32, 'type': 'qdrant', 'scopes': ['read']}


def _account(revision: str = '', **fields) -> AccountRef:
    """ROW at ``revision``, its fields replaced when any are given."""
    return dataclasses.replace(ROW, revision=revision, **({'fields': fields} if fields else {}))


# =============================================================================
# THE MARK
# =============================================================================


def test_the_mark_is_a_hash_of_the_connection_and_the_revision_alone():
    """32 hex digits of SHA-256 over ``connection:revision``: nothing else of the row goes in."""
    expected = hashlib.sha256(f'{CONNECTION}:3'.encode('utf-8')).hexdigest()[:32]

    assert revision_mark(CONNECTION, '3') == expected
    assert len(expected) == 32 and set(expected) <= set('0123456789abcdef')

    # The row's other fields, a secret among them, change nothing: the mark is the connection's and revision's
    plain = with_connection(VALUE, CONNECTION, _account('3'))
    holding = with_connection({**VALUE, 'note': SECRET}, CONNECTION, _account('3', apikey=SECRET))
    assert plain['revision'] == holding['revision'] == expected
    assert SECRET not in plain['revision'] and SECRET not in holding['revision']


def test_each_write_and_a_revocation_mark_a_value_apart():
    """Two revisions are two marks, and the revoked one is neither: each changes the node's key."""
    first = with_connection(VALUE, CONNECTION, _account('1'))['revision']
    second = with_connection(VALUE, CONNECTION, _account('2'))['revision']
    revoked = with_connection(VALUE, CONNECTION, _account('2'), REVOKED_REVISION)['revision']

    assert len({first, second, revoked}) == 3
    assert revoked == revision_mark(CONNECTION, REVOKED_REVISION)
    # Another connection at the same revision is another mark: two rows never share one
    assert with_connection(VALUE, 'd' * 32, _account('1'))['revision'] != first


def test_a_keyring_that_keeps_no_revision_adds_none_and_the_value_keeps_its_old_shape():
    """An account whose revision is empty: the value is the node's, plus its connection, and nothing more."""
    marked = with_connection(VALUE, CONNECTION, _account(''))

    assert marked == {**VALUE, 'connection': CONNECTION}
    assert set(marked) == {'node', 'control', 'type', 'scopes', 'connection'}
    # A new dict: the value it was given is not changed
    assert 'connection' not in VALUE and marked is not VALUE


def test_a_revision_given_is_marked_in_place_of_the_rows():
    """The server marks a revoked connection with REVOKED_REVISION, whatever revision the row last had."""
    assert with_connection(VALUE, CONNECTION, _account('5'), REVOKED_REVISION)['revision'] == revision_mark(
        CONNECTION, REVOKED_REVISION
    )
    # And for a keyring that keeps none, the revocation is still marked
    assert with_connection(VALUE, CONNECTION, _account(''), REVOKED_REVISION)['revision'] == revision_mark(
        CONNECTION, REVOKED_REVISION
    )


# =============================================================================
# THE RESOLVED VALUE A RUN CARRIES
# =============================================================================


@pytest.mark.asyncio
async def test_a_runs_resolved_value_carries_the_mark_of_the_rows_revision(catalog, engines, stores, keyring):
    """The keyring's row at revision 7: the node's value, and so what the global key hashes, carries its mark."""
    keyring.rows[ROW.row_id] = _account('7')
    keyring.connection_id = lambda row_id: CONNECTION
    ts = _proxied()

    control = await _start(ts, _stored())

    value = control.credentials['store_1'].value
    assert value['connection'] == CONNECTION
    assert value['revision'] == revision_mark(CONNECTION, '7')
    index = control.index_map.to_index('store_1')
    assert control.resolved_caller_config()[index]['credential']['revision'] == value['revision']


@pytest.mark.asyncio
async def test_a_runs_resolved_value_carries_no_revision_when_the_keyring_keeps_none(catalog, engines, stores, keyring):
    """A row whose revision is empty: the value is the one a run carried before revisions existed."""
    keyring.connection_id = lambda row_id: CONNECTION
    ts = _proxied()

    control = await _start(ts, _stored())

    value = control.credentials['store_1'].value
    assert set(value) == {'node', 'control', 'type', 'scopes', 'connection'}


# =============================================================================
# WHERE THE REVISION NEVER GOES
# =============================================================================


@pytest.mark.asyncio
async def test_a_validates_bindings_never_carry_the_revision(stores, keyring):
    """A binding names the row by id and name: a row's revision, which only its nodes read, is not in it."""
    keyring.rows[ROW.row_id] = _account('7')
    keyring.connection_id = lambda row_id: CONNECTION
    keyring.everyone = None
    keyring.choose('user', 'user-a', 'store_1', ROW.row_id)

    check = await _bindings([_node('store_1')])

    assert check.bindings == [
        _entry('store_1', status='bound', level='user', connection={'id': 'row-1', 'name': 'work'})
    ]
    assert 'revision' not in repr(check.bindings) and revision_mark(CONNECTION, '7') not in repr(check.bindings)
