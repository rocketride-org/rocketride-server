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

The value is part of what the global key hashes, so a revision that moves on
every write of the row changes the key a node's IGlobal is shared by, and the
next start after a rotation or an edit builds a fresh one. The value carries
the row's revision as its keyring gives it, a count of its writes and never a
secret. A keyring that keeps no revision adds none, and the value is then
exactly the shape it was before revisions existed.
"""

from __future__ import annotations

import dataclasses

import pytest

from ai.credentials.keyring import AccountRef
from ai.modules.task.task_credentials import with_connection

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

#: A secret-looking string the tests put in every place a caller could: it must never reach the value's revision.
SECRET = (
    'sk-live-THIS-IS-THE-SECRET-0123456789'  # gitleaks:allow (a fixture: the tests prove it never reaches the revision)
)

#: A node's value as resolved, before its connection is added.
VALUE = {'node': 'store_1', 'control': '=control/' + 'a' * 32, 'type': 'qdrant', 'scopes': ['read']}


def _account(revision: str = '', **fields) -> AccountRef:
    """ROW at ``revision``, its fields replaced when any are given."""
    return dataclasses.replace(ROW, revision=revision, **({'fields': fields} if fields else {}))


# =============================================================================
# THE REVISION IN THE VALUE
# =============================================================================


def test_the_value_carries_the_rows_revision_and_nothing_else_of_the_row():
    """The row's revision as its keyring gives it: the row's other fields, a secret among them, change nothing."""
    plain = with_connection(VALUE, CONNECTION, _account('3'))
    holding = with_connection({**VALUE, 'note': SECRET}, CONNECTION, _account('3', apikey=SECRET))

    assert plain['revision'] == holding['revision'] == '3'
    assert plain == {**VALUE, 'connection': CONNECTION, 'revision': '3'}


def test_each_write_gives_a_value_apart():
    """Two revisions of one row are two values, so two global keys."""
    first = with_connection(VALUE, CONNECTION, _account('1'))
    second = with_connection(VALUE, CONNECTION, _account('2'))

    assert first != second and first['revision'] != second['revision']


def test_a_keyring_that_keeps_no_revision_adds_none_and_the_value_keeps_its_old_shape():
    """An account whose revision is empty: the value is the node's, plus its connection, and nothing more."""
    marked = with_connection(VALUE, CONNECTION, _account(''))

    assert marked == {**VALUE, 'connection': CONNECTION}
    assert set(marked) == {'node', 'control', 'type', 'scopes', 'connection'}
    # A new dict: the value it was given is not changed
    assert 'connection' not in VALUE and marked is not VALUE


# =============================================================================
# THE RESOLVED VALUE A RUN CARRIES
# =============================================================================


@pytest.mark.asyncio
async def test_a_runs_resolved_value_carries_the_rows_revision(catalog, engines, stores, keyring):
    """The keyring's row at revision 7: the node's value, and so what the global key hashes, carries it."""
    keyring.rows[ROW.row_id] = _account('7')
    keyring.connection_id = lambda row_id: CONNECTION
    ts = _proxied()

    control = await _start(ts, _stored())

    value = control.credentials['store_1'].value
    assert value['connection'] == CONNECTION
    assert value['revision'] == '7'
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
    assert 'revision' not in repr(check.bindings)
