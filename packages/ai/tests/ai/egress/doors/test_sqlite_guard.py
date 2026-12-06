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
Tests for ai.egress.doors.sqlite_guard: one owner's SQLite file and nothing else (reviews A1, A5).

Each test guards a real sqlite3 connection on a file under ``tmp_path``, as
the database and vector doors guard theirs.
"""

from __future__ import annotations

import sqlite3

import pytest

from ai.egress.doors import backend, sqlite_guard


@pytest.fixture
def guarded(tmp_path):
    """A guarded connection to the owner's file, with a table of its own named pragma_docs."""
    connection = sqlite3.connect(str(tmp_path / 'owner.sqlite'))
    connection.execute('CREATE TABLE pragma_docs (x TEXT)')
    connection.execute("INSERT INTO pragma_docs VALUES ('mine')")
    connection.commit()
    sqlite_guard.guard(connection)
    yield connection
    connection.close()


# ==== A1: a table named pragma_<something> is the owner's ==========================


def test_a_table_named_pragma_docs_is_readable_through_the_guard(guarded):
    # Failing first (Egres's A1 follow-up): every pragma_ name was denied, so a table, or a vector collection
    # named pragma_docs, was created and could never be read
    assert guarded.execute('SELECT x FROM pragma_docs').fetchall() == [('mine',)]
    guarded.execute('CREATE TABLE pragma_notes (x)')
    assert guarded.execute('SELECT x FROM pragma_notes').fetchall() == []


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT file FROM pragma_database_list',
        'SELECT * FROM PRAGMA_DATABASE_LIST()',
        'SELECT * FROM pragma_compile_options',
        'PRAGMA database_list',
        'PRAGMA writable_schema = ON',
    ],
)
def test_a_real_pragma_outside_the_allowed_ones_is_still_refused(guarded, sql):
    # The mutation pair: the names that ARE pragmas stay denied, in every spelling
    # SQLite words the authorizer's denial by version: "not authorized" before 3.53, "access to <table>.<column> is
    # prohibited" in 3.53 (the engine's); either is the refusal
    with pytest.raises(sqlite3.DatabaseError, match='not authorized|is prohibited'):
        guarded.execute(sql).fetchall()


def test_the_allowed_pragmas_are_read(guarded):
    assert [row[1] for row in guarded.execute("SELECT * FROM pragma_table_info('pragma_docs')")] == ['x']


def test_the_pragma_names_hold_the_documented_ones_and_the_linked_sqlites_own():
    assert {'database_list', 'writable_schema', 'table_info', 'pragma_list'} <= sqlite_guard.PRAGMA_NAMES
    assert 'docs' not in sqlite_guard.PRAGMA_NAMES and 'notes' not in sqlite_guard.PRAGMA_NAMES
    assert sqlite_guard._linked_pragmas() <= sqlite_guard.PRAGMA_NAMES


def test_attach_stays_refused(guarded, tmp_path):
    other = tmp_path / 'other.sqlite'
    with pytest.raises(sqlite3.DatabaseError):
        guarded.execute(f"ATTACH DATABASE '{other.as_posix()}' AS o")
    assert not other.exists()


# ==== A5: no value larger than one result may be ==================================

needs_setlimit = pytest.mark.skipif(
    not hasattr(sqlite3.Connection, 'setlimit'), reason='sqlite3 sets limits from Python 3.11'
)


@needs_setlimit
def test_the_length_limit_is_the_result_cap(guarded):
    assert guarded.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) == backend.MAX_RESULT_BYTES
    assert guarded.getlimit(sqlite3.SQLITE_LIMIT_ATTACHED) == 0


@needs_setlimit
def test_a_value_past_the_cap_fails_in_sqlite_before_it_takes_the_memory(tmp_path):
    # Failing first: SELECT zeroblob(999999999) three times held about 3 GB before any row was checked. A
    # zeroblob's size is checked against the limit before anything is allocated, so the real cap is used here
    connection = sqlite3.connect(str(tmp_path / 'owner.sqlite'))
    try:
        sqlite_guard.guard(connection)
        with pytest.raises(sqlite3.DatabaseError, match='too big'):
            connection.execute(f'SELECT zeroblob({backend.MAX_RESULT_BYTES + 1})').fetchall()
        # The mutation pair: a value of the cap itself is allowed (its length read, never materialised)
        assert connection.execute(f'SELECT length(zeroblob({backend.MAX_RESULT_BYTES}))').fetchone() == (
            backend.MAX_RESULT_BYTES,
        )
    finally:
        connection.close()
