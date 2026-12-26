# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The database door's backend, operation by operation, on a real SQLite file.

Each test builds ``DatabaseBackend`` on a file of its own and calls it as the doors service does
(``call(op, args, None)``). What only PostgreSQL does is ``test_door_end_to_end``'s, on a live server.
"""

from __future__ import annotations

import datetime
import json
import socket
import sqlite3
from decimal import Decimal

import pytest

from ai.common.database.statements import StatementError
from ai.doors import database
from ai.doors.backend import MAX_REPLY_BYTES, DoorConnectFailure, DoorQueryFailure, DoorRefusal, Target, reply_bytes
from ai.doors.database import DatabaseBackend
from ai.doors.values import decode_value, encode_value


def _target(path, dialect='sqlite', url=None):
    return Target(
        key=str(path),
        kind='org',
        owner_id='org-1',
        org_id='org-1',
        dialect=dialect,
        url=url or f'sqlite:///{path.as_posix()}',
    )


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'door.db'


@pytest.fixture
def handles(db_path):
    """Open handles on one file; every one is closed when the test ends."""
    opened = []

    def open_handle(**options):
        backend = DatabaseBackend(_target(db_path, **options))
        opened.append(backend)
        return backend

    yield open_handle
    for backend in opened:
        backend.close()


@pytest.fixture
def door(handles):
    """One handle with a table ``t (id INTEGER PRIMARY KEY, name TEXT)``."""
    backend = handles()
    _call(backend, 'execute', sql='CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)')
    return backend


def _call(backend, op, **args):
    body, payload = backend.call(op, args, None)
    assert payload is None
    return body


def _failure(backend, op, **args):
    with pytest.raises(DoorQueryFailure) as raised:
        _call(backend, op, **args)
    return raised.value


def _names(backend):
    return [row['name'] for row in _call(backend, 'read', sql='SELECT name FROM t ORDER BY id')['rows']]


# ==== execute and read =================================================================================


def test_execute_writes_and_commits_and_read_answers_rows_by_column_or_in_order(door, handles):
    wrote = _call(door, 'execute', sql='INSERT INTO t (id, name) VALUES ($1, $2), ($3, $4)', params=[1, 'a', 2, 'b'])
    assert wrote == {'columns': [], 'rows': [], 'affectedRows': 2}

    assert _call(door, 'read', sql='SELECT id, name FROM t ORDER BY id') == {
        'columns': ['id', 'name'],
        'rows': [{'id': 1, 'name': 'a'}, {'id': 2, 'name': 'b'}],
        'affectedRows': 0,
    }
    assert _call(door, 'read', sql='SELECT id, name FROM t ORDER BY id', rowMode='array')['rows'] == [
        [1, 'a'],
        [2, 'b'],
    ]
    # Committed by itself: another handle on the file sees it
    assert _names(handles()) == ['a', 'b']
    # RETURNING answers rows from execute
    assert _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (3, 'c') RETURNING id")['rows'] == [{'id': 3}]


def test_values_travel_as_the_wires_tagged_values_both_ways(door):
    _call(door, 'execute', sql='CREATE TABLE v (raw BLOB, amount TEXT, day TEXT)')
    sent = [encode_value(b'\x00\xff'), encode_value(Decimal('1.10')), encode_value(datetime.date(2026, 12, 15))]
    _call(door, 'execute', sql='INSERT INTO v VALUES ($1, $2, $3)', params=sent)
    (row,) = _call(door, 'read', sql='SELECT raw FROM v')['rows']
    assert decode_value(row['raw']) == b'\x00\xff'
    # A value is bound only at a real placeholder: a $1 inside a literal stays text
    assert _call(door, 'read', sql="SELECT '$1' AS s, $1 AS n", params=[7])['rows'] == [{'s': '$1', 'n': 7}]


@pytest.mark.parametrize(
    'args, words',
    [
        ({}, '"sql" must be a non-empty string'),
        ({'sql': '  '}, '"sql" must be a non-empty string'),
        ({'sql': 'SELECT 1', 'params': 'x'}, '"params" must be an array'),
        ({'sql': 'SELECT $1', 'params': [{'k': 1}]}, '"params" $1 is an object'),
        ({'sql': 'SELECT 1', 'rowMode': 'tuple'}, '"rowMode" must be'),
        ({'sql': 'SELECT 1', 'maxRows': 0}, '"maxRows" must be a positive whole number'),
        ({'sql': 'SELECT 1', 'generated': 'yes'}, '"generated" must be true or false'),
    ],
)
def test_arguments_not_of_an_operations_shape_are_refused_naming_the_argument(door, args, words):
    with pytest.raises(ValueError, match=words.replace('$', r'\$')):
        _call(door, 'read', **args)


def test_an_operation_the_door_has_not_and_a_closed_handle_are_refused(door):
    with pytest.raises(ValueError, match='"cursor_open" is not an operation of the database door'):
        _call(door, 'cursor_open', sql='SELECT 1')
    door.close()
    door.close()
    with pytest.raises(DoorRefusal, match='closed'):
        _call(door, 'read', sql='SELECT 1')


def test_a_database_error_is_a_query_failure_without_the_statement(door):
    failure = _failure(door, 'read', sql='SELECT secret_marker FROM missing')
    assert failure.kind == 'query' and 'missing' in str(failure) and 'secret_marker FROM' not in str(failure)
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _failure(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'again')").kind == 'query'
    # The failed unit rolled back, and the handle is usable
    assert _names(door) == ['a']


# ==== The limits =======================================================================================


def test_more_rows_than_max_rows_is_an_overflow_whose_unit_rolls_back_unless_a_read_is_cut(door):
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a'), (2, 'b'), (3, 'c')")
    assert _failure(door, 'read', sql='SELECT id FROM t', maxRows=2).kind == 'overflow'
    assert _call(door, 'read', sql='SELECT id FROM t ORDER BY id', maxRows=2, cut=True)['rows'] == [
        {'id': 1},
        {'id': 2},
    ]
    # A write whose RETURNING overflows is not committed
    overflow = _failure(door, 'execute', sql="UPDATE t SET name = 'x' RETURNING id", maxRows=2)
    assert overflow.kind == 'overflow' and _names(door) == ['a', 'b', 'c']
    assert _failure(door, 'read', sql='SELECT 1', maxRows=10**9).kind == 'overflow'


def test_a_result_over_the_reply_limit_is_an_overflow_naming_the_limit(door):
    under = _call(door, 'read', sql=f"SELECT printf('%.*c', {MAX_REPLY_BYTES // 2}, 'k') AS v")
    assert len(under['rows'][0]['v']) == MAX_REPLY_BYTES // 2
    over = _failure(door, 'read', sql=f"SELECT printf('%.*c', {MAX_REPLY_BYTES + 1}, 'k') AS v")
    assert over.kind == 'overflow' and str(MAX_REPLY_BYTES) in str(over)


def test_a_write_whose_result_the_backend_takes_is_one_the_service_takes_and_past_it_nothing_is_committed(door):
    """A backend and the service measure a reply the same way, so no committed write is answered as an overflow.

    Fails before this change: the backend held the rows to the limit as UTF-8, and the service measured the whole
    body with every non-ASCII character escaped (three times the bytes for this value), after the write committed.
    """
    # Two bytes a character as UTF-8: eight tenths of the limit
    wide = MAX_REPLY_BYTES * 4 // 10
    returning = "RETURNING printf('%.*c', {count}, 'é') AS v"
    body = _call(door, 'execute', sql=f"INSERT INTO t (id, name) VALUES (1, 'a') {returning.format(count=wide)}")
    assert len(body['rows'][0]['v']) == wide and _names(door) == ['a']
    # What the service holds a reply to, and what it measured before (every character escaped)
    assert reply_bytes(body) <= MAX_REPLY_BYTES < len(json.dumps(body))

    # Past the limit by that one measure: an overflow, and the write is not committed
    over = _failure(door, 'execute', sql=f"INSERT INTO t (id, name) VALUES (2, 'b') {returning.format(count=wide * 2)}")
    assert over.kind == 'overflow' and _names(door) == ['a']


def test_a_statement_past_the_time_limit_is_stopped_and_answered_as_a_timeout(door, monkeypatch):
    monkeypatch.setattr(database, 'OPERATION_SECONDS', 0.2)
    endless = 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n'
    assert _failure(door, 'read', sql=endless).kind == 'timeout'
    monkeypatch.setattr(database, 'OPERATION_SECONDS', 30.0)
    assert _call(door, 'read', sql='SELECT 1 AS one')['rows'] == [{'one': 1}]


# ==== read is read-only ================================================================================


def test_read_changes_nothing(door):
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'kept')")
    with pytest.raises((DoorQueryFailure, StatementError)):
        _call(door, 'read', sql="UPDATE t SET name = 'changed'")
    with pytest.raises((DoorQueryFailure, StatementError)):
        _call(door, 'read', sql="INSERT INTO t (id, name) VALUES (2, 'new') RETURNING id")
    assert _names(door) == ['kept']
    # And the handle writes again afterwards
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'after')")
    assert _names(door) == ['kept', 'after']


def test_one_statement_a_call_and_no_transaction_control_of_its_own(door):
    with pytest.raises(StatementError):
        _call(door, 'execute', sql='INSERT INTO t (id) VALUES (1); INSERT INTO t (id) VALUES (2)')
    with pytest.raises(StatementError):
        _call(door, 'read', sql='SELECT 1; SELECT 2')
    with pytest.raises(StatementError):
        _call(door, 'execute', sql='SAVEPOINT s')
    assert _names(door) == []


def test_the_file_is_the_doors_own_no_attach_and_no_vacuum_into(door, tmp_path):
    other = tmp_path / 'other.db'
    sqlite3.connect(other).close()
    for sql in (f"ATTACH DATABASE '{other.as_posix()}' AS o", f"VACUUM INTO '{(tmp_path / 'copy.db').as_posix()}'"):
        with pytest.raises((DoorQueryFailure, StatementError)):
            _call(door, 'execute', sql=sql)
    assert not (tmp_path / 'copy.db').exists()


# ==== The transaction ==================================================================================


def test_a_transaction_holds_its_writes_until_commit_and_rollback_drops_them(door, handles):
    other = handles()
    assert _call(door, 'begin') == {'inTransaction': True} and door.in_transaction
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'pending')")
    # A read inside the transaction sees its writes; another handle does not
    assert _names(door) == ['pending'] and _names(other) == []
    assert _call(door, 'rollback') == {'inTransaction': False}
    assert _names(door) == []

    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'stays')")
    assert _call(door, 'commit') == {'inTransaction': False}
    assert _names(other) == ['stays']


def test_begin_commit_and_rollback_written_as_sql_are_the_doors_own(door):
    assert _call(door, 'execute', sql='BEGIN')['inTransaction'] is True
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _call(door, 'execute', sql='ROLLBACK')['inTransaction'] is False and _names(door) == []
    _call(door, 'execute', sql='BEGIN')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _call(door, 'execute', sql='COMMIT')['inTransaction'] is False and _names(door) == ['a']


@pytest.mark.parametrize('end', ['COMMIT', 'ROLLBACK'])
def test_a_write_after_an_end_written_as_sql_is_never_answered_as_nothing_committed(door, handles, end):
    # An SDK transaction handle still sends after its end: the write commits by itself, so the commit after it
    # must not say nothing was committed (no_transaction carries the code the SDKs read so)
    _call(door, 'execute', sql='BEGIN')
    _call(door, 'execute', sql=end)
    if end == 'ROLLBACK':
        assert _kind(door, 'commit') == 'no_transaction'
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _names(handles()) == ['a']
    assert (_kind(door, 'commit'), _kind(door, 'rollback')) == ('no_transaction_work', 'no_transaction_work')
    # The next begin clears it
    _call(door, 'begin')
    _call(door, 'rollback')
    assert _kind(door, 'commit') == 'no_transaction'


def test_a_failed_statement_leaves_the_transaction_open_and_savepoints_work_inside_it(door):
    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _failure(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'dup')").kind == 'query'
    assert door.in_transaction
    _call(door, 'execute', sql='SAVEPOINT s')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    _call(door, 'execute', sql='ROLLBACK TO SAVEPOINT s')
    _call(door, 'commit')
    assert _names(door) == ['a']


def test_the_ends_of_a_transaction_that_is_not_there_are_named_by_kind(door):
    assert _failure(door, 'commit').kind == 'no_transaction'
    assert _failure(door, 'rollback').kind == 'no_transaction'
    _call(door, 'begin')
    with pytest.raises(ValueError):
        _call(door, 'begin')
    with pytest.raises(StatementError, match='none is open'):
        _call(handles_new := door, 'execute', sql='ROLLBACK') and _call(
            handles_new, 'execute', sql='SET TRANSACTION READ ONLY'
        )


def test_a_generated_statement_never_runs_inside_the_transaction(door):
    assert _call(door, 'read', sql='SELECT 1 AS one', generated=True)['rows'] == [{'one': 1}]
    _call(door, 'begin')
    assert _failure(door, 'read', sql='SELECT 1', generated=True).kind == 'generated_in_transaction'
    assert _failure(door, 'explain', sql='SELECT 1', generated=True).kind == 'generated_in_transaction'
    # A statement the node wrote itself joins it
    assert _call(door, 'read', sql='SELECT 1 AS one')['rows'] == [{'one': 1}]


def test_sqlite_has_no_read_only_or_deferrable_transaction(door):
    with pytest.raises(ValueError, match='READ ONLY or DEFERRABLE'):
        _call(door, 'begin', readOnly=True)
    assert _call(door, 'begin', isolation='serializable') == {'inTransaction': True}


def test_close_rolls_an_open_transaction_back(door, handles):
    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'lost')")
    door.close()
    assert _names(handles()) == []


# ==== A transaction a failure ended ====================================================================

#: A write that never finishes and stores nothing meanwhile: the count of an endless series.
_ENDLESS_WRITE = 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) INSERT INTO t (id, name) SELECT 99, count(*) FROM n'


def _kind(backend, op, **args):
    """The kind an operation failed with; None when it answered."""
    try:
        _call(backend, op, **args)
    except DoorQueryFailure as failure:
        return failure.kind
    return None


def _timed_out_in_a_transaction(door):
    """Open a transaction on the handle, write row 1 in it, and let its next statement run past its time limit."""
    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    return _failure(door, 'execute', sql=_ENDLESS_WRITE, timeout=0.2)


def test_after_a_timeout_in_a_transaction_nothing_more_runs_and_the_commit_says_it_was_rolled_back(door, handles):
    other = handles()
    timed_out = _timed_out_in_a_transaction(door)
    assert timed_out.kind == 'not_committed' and 'rolled back' in str(timed_out)

    # The rest of the batch: a write, a read, the commit. None runs, so none is saved by itself
    wrote = _kind(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    read = _kind(door, 'read', sql='SELECT name FROM t')
    with pytest.raises(DoorQueryFailure) as committed:
        _call(door, 'commit')
    assert _names(other) == []
    assert (wrote, read, committed.value.kind) == ('aborted', 'aborted', 'aborted_commit')
    assert 'rolled back' in str(committed.value) and 'no changes were committed' in str(committed.value)
    assert not door.in_transaction

    # The commit was the acknowledgment: the handle works again, each statement a unit of its own
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (3, 'c')")
    assert _names(other) == ['c']
    assert _kind(door, 'commit') == 'no_transaction'


def test_a_rollback_acknowledges_a_transaction_a_timeout_ended_and_the_handle_works_again(door, handles):
    other = handles()
    _timed_out_in_a_transaction(door)
    refused = _kind(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    again = _kind(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    assert _names(other) == [] and (refused, again) == ('aborted', 'aborted')

    # The rollback answers as any rollback, and what follows runs: alone, then in a transaction of its own
    assert _call(door, 'rollback') == {'inTransaction': False}
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (3, 'c')")
    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (4, 'd')")
    assert _names(other) == ['c']
    _call(door, 'commit')
    assert _names(other) == ['c', 'd']


def test_a_begin_acknowledges_a_transaction_a_timeout_ended_and_opens_a_new_one(door, handles):
    other = handles()
    _timed_out_in_a_transaction(door)
    assert _call(door, 'begin') == {'inTransaction': True}
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    assert _names(other) == []
    _call(door, 'commit')
    assert _names(other) == ['b']


@pytest.mark.parametrize('how', ['insert or rollback', 'a trigger that raises rollback'])
def test_a_transaction_sqlite_rolled_back_by_itself_saves_nothing_sent_after_it(door, handles, db_path, how):
    # A trigger that ends the whole transaction, as INSERT OR ROLLBACK does on a conflict
    raw = sqlite3.connect(db_path)
    raw.execute(
        "CREATE TRIGGER refuse_bad BEFORE INSERT ON t WHEN NEW.name = 'bad' "
        "BEGIN SELECT RAISE(ROLLBACK, 'refused'); END"
    )
    raw.commit()
    raw.close()
    other = handles()
    _call(door, 'begin')
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    if how == 'insert or rollback':
        failed = _failure(door, 'execute', sql="INSERT OR ROLLBACK INTO t (id, name) VALUES (1, 'dup')")
    else:
        failed = _failure(door, 'execute', sql="INSERT INTO t (id, name) VALUES (5, 'bad')")
    # The node is told the transaction ended with nothing of it committed, in the database's own words
    assert failed.kind == 'not_committed' and not door.in_transaction
    assert ('UNIQUE' if how == 'insert or rollback' else 'refused') in str(failed)

    # SQLite has no transaction open any more: what follows is refused, never run and saved by itself
    wrote = _kind(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    committed = _kind(door, 'commit')
    assert _names(other) == []
    assert (wrote, committed) == ('aborted', 'aborted_commit')
    assert 'rolled back' in str(failed)

    # And after the acknowledgment the handle works again
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (3, 'c')")
    assert _names(other) == ['c']


def test_a_failure_outside_a_transaction_leaves_the_handle_as_it_was(door, handles):
    other = handles()
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (1, 'a')")
    assert _failure(door, 'execute', sql=_ENDLESS_WRITE, timeout=0.2).kind == 'timeout'
    assert _failure(door, 'execute', sql="INSERT OR ROLLBACK INTO t (id, name) VALUES (1, 'dup')").kind == 'query'
    _call(door, 'execute', sql="INSERT INTO t (id, name) VALUES (2, 'b')")
    assert _names(other) == ['a', 'b']
    assert _failure(door, 'rollback').kind == 'no_transaction'


# ==== explain and schema ===============================================================================


def test_explain_answers_valid_or_the_databases_error(door):
    assert _call(door, 'explain', sql='SELECT id FROM t') == {'valid': True, 'error': None}
    planned = _call(door, 'explain', sql='SELECT id FROM missing')
    assert planned['valid'] is False and 'missing' in planned['error']


def test_schema_lists_tables_columns_and_keys_and_only_the_tables_asked_for(door):
    _call(door, 'execute', sql='CREATE TABLE child (id INTEGER PRIMARY KEY, t_id INTEGER REFERENCES t (id))')
    schema = _call(door, 'schema')
    assert set(schema) == {'tables', 'primary_key', 'foreign_keys'}
    assert [column['name'] for column in schema['tables']['t']] == ['id', 'name']
    assert schema['primary_key'] == {'t': ['id'], 'child': ['id']}
    assert schema['foreign_keys']['child'] == [{'columns': ['t_id'], 'referred_table': 't', 'referred_columns': ['id']}]
    assert set(_call(door, 'schema', tables=['child', 'no_such'])['tables']) == {'child'}
    with pytest.raises(ValueError, match='"tables" must be an array'):
        _call(door, 'schema', tables='t')
    # Inside a transaction it sees the transaction's own uncommitted table
    _call(door, 'begin')
    _call(door, 'execute', sql='CREATE TABLE pending (id INTEGER)')
    assert 'pending' in _call(door, 'schema')['tables']
    _call(door, 'rollback')
    assert 'pending' not in _call(door, 'schema')['tables']


# ==== Targets and connecting ===========================================================================


def test_a_target_the_door_does_not_speak_or_whose_url_is_another_databases_is_refused_without_the_url(db_path):
    with pytest.raises(ValueError, match='does not speak the mysql dialect'):
        DatabaseBackend(_target(db_path, dialect='mysql'))
    secret = 'postgresql://user:hunter2@db.internal/x'
    with pytest.raises(ValueError) as refused:
        DatabaseBackend(_target(db_path, dialect='sqlite', url=secret))
    assert 'hunter2' not in str(refused.value) and 'db.internal' not in str(refused.value)


def test_a_database_that_cannot_be_reached_fails_in_a_fixed_sentence(db_path):
    # A port nothing listens on
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    backend = DatabaseBackend(
        _target(db_path, dialect='postgresql', url=f'postgresql://user:hunter2@127.0.0.1:{port}/nothing')
    )
    try:
        with pytest.raises(DoorConnectFailure) as refused:
            _call(backend, 'read', sql='SELECT 1')
        assert 'hunter2' not in str(refused.value) and str(port) not in str(refused.value)
    finally:
        backend.close()


def test_cancel_interrupts_a_running_statement_from_another_thread(door, monkeypatch):
    import threading

    endless = 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n'
    threading.Timer(0.3, door.cancel).start()
    assert _failure(door, 'read', sql=endless).kind == 'timeout'
    door.cancel()
