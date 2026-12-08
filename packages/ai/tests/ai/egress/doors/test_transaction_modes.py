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
A node transaction's isolation level, READ ONLY and DEFERRABLE, and its lock_timeout (no loss allowed).

On develop rocketride_sql sent ``SET TRANSACTION ISOLATION LEVEL SERIALIZABLE``
or ``SET LOCAL lock_timeout`` as its session's first statement. Through the
database door: begin takes ``isolation``, ``readOnly`` and ``deferrable`` and
sets them at the head of the transaction's opening message (no round trip
more); ``SET TRANSACTION <modes>`` as the transaction's first statement, and
``BEGIN``/``START TRANSACTION <modes>``, set the same; ``lock_timeout`` is the
node's own, its wait never longer than the operation's time left.

The stand-in tests pin the messages and refusals through every layer that
carries begin. The live tests (``RR_TEST_PG_DSN``) prove the levels on a real
server: a serialization failure answered with its SQLSTATE and PostgreSQL's
words, a repeatable read's snapshot, the SQL form, and lock_timeout's 55P03.
"""

from __future__ import annotations

import json
import os
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.common.database.db_instance_base import BEGIN_MODE_PROPERTIES, DatabaseInstanceBase
from ai.common.database.door_session import DoorSqlSession
from ai.common.database.statements import (
    BOUND_SETTINGS,
    SESSION_CLEAR,
    StatementError,
    TransactionModes,
    begin_modes,
    isolation_level,
    parse_statement,
    refuse_statement,
    set_transaction_modes,
    transaction_head,
)
from ai.egress.doors import database

from .test_session_clear import RESET, _backend, _Conn

#: The opening of a node transaction with no mode named, on the stand-in connection: the reset and the clear
#: committed (R498), then the node's transaction, read-write, its isolation, the pins.
PLAIN = (
    f'{RESET}; {SESSION_CLEAR}; {database._PG_RECOMMIT}; {database._PG_READ_WRITE}; {transaction_head()}; '
    f'{database._PG_PINNED}'
)


def _sql(text):
    return parse_statement(text, 'postgresql')


# ==== The modes in the node's words =============================================


@pytest.mark.parametrize(
    'text, modes',
    [
        ('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE', TransactionModes('serializable')),
        ('set transaction isolation level repeatable read', TransactionModes('repeatable read')),
        ('SET TRANSACTION ISOLATION LEVEL READ COMMITTED', TransactionModes('read committed')),
        ('SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED', TransactionModes('read uncommitted')),
        ('SET TRANSACTION READ ONLY', TransactionModes(read_only=True)),
        ('SET TRANSACTION READ WRITE', TransactionModes(read_only=False)),
        (
            'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, READ ONLY, DEFERRABLE',
            TransactionModes('serializable', True, True),
        ),
        ('SET TRANSACTION READ ONLY NOT DEFERRABLE', TransactionModes(read_only=True, deferrable=False)),
        # A later mode of the same kind wins, as PostgreSQL applies them in turn
        (
            'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, ISOLATION LEVEL READ COMMITTED',
            TransactionModes('read committed'),
        ),
    ],
)
def test_set_transaction_is_read_as_its_modes(text, modes):
    assert set_transaction_modes(_sql(text)) == modes


@pytest.mark.parametrize(
    'text',
    [
        'SET TRANSACTION',
        'SET TRANSACTION ISOLATION LEVEL CHAOS',
        'SET TRANSACTION READ',
        'SET TRANSACTION READ ONLY,',
        'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE; SELECT 1',
        'SET TRANSACTION READ ONLY $$x$$',
    ],
)
def test_a_set_transaction_naming_no_mode_is_refused_in_words(text):
    try:
        statement = _sql(text)
    except StatementError:
        return  # more than one statement, or text the scanner refuses: never reaches the modes
    with pytest.raises(StatementError, match='transaction mode is ISOLATION LEVEL'):
        set_transaction_modes(statement)


def test_other_forms_are_no_set_transaction_and_stay_with_the_rules():
    for text in (
        "SET TRANSACTION SNAPSHOT '00000003-1'",
        'SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL SERIALIZABLE',
        'SET LOCAL transaction_isolation = serializable',
        'SELECT 1',
    ):
        assert set_transaction_modes(_sql(text)) is None, text
    # The rules still refuse SET TRANSACTION on their own (the read path, and anywhere the door does not take it)
    with pytest.raises(StatementError, match='TRANSACTION'):
        refuse_statement(_sql('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'), read_path=True, in_transaction=True)
    # The transaction's own settings point at the one way in
    with pytest.raises(StatementError, match="begin's arguments"):
        refuse_statement(_sql('SET LOCAL transaction_isolation = serializable'), read_path=False, in_transaction=True)


@pytest.mark.parametrize(
    'text, modes',
    [
        ('BEGIN ISOLATION LEVEL SERIALIZABLE', TransactionModes('serializable')),
        ('BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY', TransactionModes('repeatable read', True)),
        ('begin work read only', TransactionModes(read_only=True)),
        ('START TRANSACTION ISOLATION LEVEL READ COMMITTED', TransactionModes('read committed')),
        ('BEGIN', None),
        ('BEGIN WORK', None),
        ('START TRANSACTION', None),
        ('BEGIN IMMEDIATE', None),
        ('BEGIN EXCLUSIVE', None),
        ('SELECT 1', None),
    ],
)
def test_begin_with_modes_is_read_as_its_modes(text, modes):
    assert begin_modes(_sql(text)) == modes


def test_an_isolation_argument_is_read_in_any_case_and_spelling():
    assert isolation_level('Serializable') == 'serializable'
    assert isolation_level('REPEATABLE_READ') == 'repeatable read'
    assert isolation_level(' read-committed ') == 'read committed'
    assert isolation_level(None) is None
    for wrong in ('snapshot', 'read', 3, ''):
        with pytest.raises(ValueError, match='"isolation" must be one of'):
            isolation_level(wrong)


def test_the_modes_compose_postgresqls_own_set_transaction():
    assert TransactionModes().sql() == '' and not TransactionModes()
    assert TransactionModes('serializable', True, True).sql() == (
        'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, READ ONLY, DEFERRABLE'
    )
    assert TransactionModes(read_only=False, deferrable=False).sql() == 'SET TRANSACTION READ WRITE, NOT DEFERRABLE'
    assert TransactionModes('serializable').merged(TransactionModes(read_only=True)) == TransactionModes(
        'serializable', True
    )


def test_lock_timeout_is_the_nodes_own_and_the_lists_agree():
    # SET LOCAL lock_timeout as develop sent it; no pinned setting is ever a node's own
    assert 'lock_timeout' not in BOUND_SETTINGS
    assert not {name.lower() for name, _ in database.PINNED_SETTINGS} - BOUND_SETTINGS
    for text in (
        "SET LOCAL lock_timeout = '2s'",
        'SET lock_timeout TO 500',
        "SELECT set_config('lock_timeout', '1s', true)",
    ):
        refuse_statement(_sql(text), read_path=False, in_transaction=True)


# ==== The database door: begin's opening message ================================


def _begun(monkeypatch, args, dialect='postgresql'):
    monkeypatch.setattr(database, '_take_slot', lambda key: True)
    conn = _Conn()
    backend = _backend(conn)
    backend.dialect = dialect
    body = backend._begin(args)
    backend._holds_slot = False
    return backend, conn, body


def test_a_begin_with_no_mode_opens_as_before(monkeypatch):
    backend, conn, body = _begun(monkeypatch, {})
    assert conn.sent == [PLAIN] and body == {'inTransaction': False}
    assert backend._tx_fresh and not backend._tx_modes


def _opening(head, first=None):
    """A node transaction's opening: the reset and the clear committed, then read-write (or ``first``), ``head``, the pins."""
    own = f'{first or database._PG_READ_WRITE}; {head}; {database._PG_PINNED}'
    return f'{RESET}; {SESSION_CLEAR}; {database._PG_RECOMMIT}; {own}'


@pytest.mark.parametrize(
    'args, head',
    [
        ({}, 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, NOT DEFERRABLE'),
        ({'isolation': 'serializable'}, 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, NOT DEFERRABLE'),
        ({'isolation': 'repeatable read'}, 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, NOT DEFERRABLE'),
        ({'isolation': 'READ_COMMITTED'}, 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, NOT DEFERRABLE'),
        (
            {'isolation': 'serializable', 'deferrable': True},
            'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, DEFERRABLE',
        ),
        ({'readOnly': False}, 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, NOT DEFERRABLE'),
    ],
)
def test_begins_modes_head_its_one_opening_message(monkeypatch, args, head):
    # Before every statement that takes a snapshot (the node's first): PostgreSQL takes an isolation level only there. The
    # isolation and DEFERRABLE are stated whether named or not, whatever the session's defaults
    _, conn, _ = _begun(monkeypatch, args)
    assert conn.sent == [_opening(head)]


def test_a_read_only_begin_never_opens_read_write(monkeypatch):
    _, conn, _ = _begun(monkeypatch, {'isolation': 'serializable', 'readOnly': True, 'deferrable': True})
    assert conn.sent == [
        _opening('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, DEFERRABLE', first='SET TRANSACTION READ ONLY')
    ]
    assert database._PG_READ_WRITE not in conn.sent[0]


@pytest.mark.parametrize(
    'args, words',
    [
        ({'isolation': 'chaos'}, '"isolation" must be one of'),
        ({'isolation': 1}, '"isolation" must be one of'),
        ({'readOnly': 'yes'}, '"readOnly" must be true or false'),
        ({'deferrable': 1}, '"deferrable" must be true or false'),
    ],
)
def test_a_mode_of_the_wrong_shape_is_refused_before_anything_is_begun(monkeypatch, args, words):
    taken = []
    monkeypatch.setattr(database, '_take_slot', lambda key: taken.append(key) or True)
    conn = _Conn()
    with pytest.raises(ValueError, match=words):
        _backend(conn)._begin(args)
    assert conn.sent == [] and taken == []


def test_sqlite_takes_any_isolation_and_refuses_read_only_and_deferrable(monkeypatch):
    # Every SQLite transaction is serializable: no level asks for less than what runs
    for level in ('read committed', 'repeatable read', 'serializable'):
        backend, conn, _ = _begun(monkeypatch, {'isolation': level}, dialect='sqlite')
        assert conn.sent == [] and backend._tx_modes.isolation == level
    for args in ({'readOnly': True}, {'deferrable': True}):
        taken = []
        monkeypatch.setattr(database, '_take_slot', lambda key: taken.append(key) or True)
        backend = _backend(_Conn())
        backend.dialect = 'sqlite'
        with pytest.raises(ValueError, match='SQLite'):
            backend._begin(args)
        assert taken == []


# ==== The database door: the node's SET TRANSACTION and BEGIN <modes> ============


def _in_transaction(*, fresh, modes=TransactionModes()):
    """A backend whose node transaction is open; its PipeConnection's finish and begin recorded."""
    conn = _Conn(status=2)
    backend = _backend(conn, in_transaction=True)
    calls = []
    backend._pc.finish = lambda *, commit: calls.append(('finish', commit))
    backend._pc.begin = lambda: calls.append(('begin',))
    backend._tx_fresh, backend._tx_modes = fresh, modes
    return backend, conn, calls


def test_set_transaction_as_the_first_statement_opens_the_transaction_again_in_its_modes():
    backend, conn, calls = _in_transaction(fresh=True, modes=TransactionModes(read_only=True))
    body = backend._execute({'sql': 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'})
    # The empty transaction (only the door's opening ran in it) rolled back, begun again with the modes merged
    assert calls == [('finish', False), ('begin',)]
    assert conn.sent == [
        _opening('SET TRANSACTION ISOLATION LEVEL SERIALIZABLE, NOT DEFERRABLE', first='SET TRANSACTION READ ONLY')
    ]
    assert body == {'columns': [], 'rows': [], 'affectedRows': 0, 'inTransaction': True}
    # Still the first statement: a second SET TRANSACTION merges again
    assert backend._tx_fresh and backend._tx_modes == TransactionModes('serializable', True)


@pytest.mark.parametrize(
    'sql, words',
    [
        (
            'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE',
            'SET TRANSACTION ISOLATION LEVEL must be called before any query',
        ),
        ('SET TRANSACTION DEFERRABLE', r'SET TRANSACTION \[NOT\] DEFERRABLE must be called before any query'),
        ('SET TRANSACTION READ WRITE', 'transaction read-write mode must be set before any query'),
    ],
)
def test_a_mode_after_a_query_is_refused_in_postgresqls_words_and_the_transaction_stands(sql, words):
    backend, conn, calls = _in_transaction(fresh=False)
    with pytest.raises(ValueError, match=words):
        backend._execute({'sql': sql})
    assert conn.sent == [] and calls == []


def test_read_only_after_a_query_is_sent_as_postgresql_takes_it():
    backend, conn, calls = _in_transaction(fresh=False)
    backend._execute({'sql': 'SET TRANSACTION READ ONLY'})
    assert conn.sent == ['SET TRANSACTION READ ONLY'] and calls == []
    assert backend._tx_modes.read_only is True


def test_read_only_after_a_query_on_sqlite_is_refused_as_begin_refuses_it(tmp_path):
    # SQLite has no READ ONLY transaction: taken after a query, it was answered as set and enforced nothing, so
    # later writes committed. It is refused in begin's words, and the transaction stands as it was
    from ai.egress.doors.targets import Target

    url = f'sqlite:///{(tmp_path / "modes.db").as_posix()}'
    door = database.DatabaseBackend(Target(key=url, kind='org', owner_id='o', org_id='o', dialect='sqlite', url=url))
    try:
        _call(door, 'execute', {'sql': 'CREATE TABLE t (a INTEGER)'})
        _call(door, 'begin')
        _call(door, 'execute', {'sql': 'SELECT 1'})
        with pytest.raises(ValueError, match='This database is SQLite'):
            _call(door, 'execute', {'sql': 'SET TRANSACTION READ ONLY'})
        assert door._pc.in_transaction and not door._tx_modes
        _call(door, 'execute', {'sql': 'INSERT INTO t VALUES (1)'})
        _call(door, 'rollback')
        assert _rows(_call(door, 'read', {'sql': 'SELECT count(*) AS n FROM t'})) == [{'n': 0}]
    finally:
        door.close()


def test_set_transaction_with_no_transaction_open_is_refused_in_words():
    conn = _Conn()
    with pytest.raises(ValueError, match='none is open on this door'):
        _backend(conn)._execute({'sql': 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'})
    assert conn.sent == []


def test_begin_with_modes_through_execute_is_begin_with_them(monkeypatch):
    monkeypatch.setattr(database, '_take_slot', lambda key: True)
    conn = _Conn()
    backend = _backend(conn)
    body = backend._execute({'sql': 'BEGIN ISOLATION LEVEL REPEATABLE READ'})
    backend._holds_slot = False
    assert conn.sent == [_opening('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, NOT DEFERRABLE')]
    assert body['columns'] == [] and 'inTransaction' in body


def test_the_first_statement_is_gone_once_the_node_runs_anything_in_the_transaction():
    backend, _, _ = _in_transaction(fresh=True)
    backend._settle()  # still open: nothing changes
    assert backend._tx_fresh
    backend._pc.in_transaction = False
    backend._settle()  # ended: the modes go with it
    assert not backend._tx_fresh and not backend._tx_modes


# ==== The layers that carry begin =================================================


def test_the_node_tool_offers_the_modes_only_where_its_begin_takes_them():
    takes = SimpleNamespace(_beginTakesModes=lambda: True, _db_display_name=lambda: 'RocketRide SQL')
    plain = SimpleNamespace(_beginTakesModes=lambda: False, _db_display_name=lambda: 'PostgreSQL')
    # The shared tool names none (db_postgres, db_mysql, db_clickhouse); rocketride_sql's own begin names the modes
    assert DatabaseInstanceBase.begin.__tool_meta__['input_schema'] == {'type': 'object', 'properties': {}}
    assert set(BEGIN_MODE_PROPERTIES) == {'isolation', 'readOnly', 'deferrable'}
    assert BEGIN_MODE_PROPERTIES['isolation']['enum'][:3] == ['read committed', 'repeatable read', 'serializable']
    args = {'isolation': 'serializable', 'readOnly': True}
    assert DatabaseInstanceBase._beginModes(takes, args) == {
        'isolation': 'serializable',
        'read_only': True,
        'deferrable': None,
    }
    with pytest.raises(ValueError, match='takes no transaction mode'):
        DatabaseInstanceBase._beginModes(plain, args)
    assert DatabaseInstanceBase._beginModes(plain, {}) == {'isolation': None, 'read_only': None, 'deferrable': None}


def test_the_door_session_passes_the_modes_named_to_the_door():
    begun = []
    door = SimpleNamespace(in_transaction=False, begin=lambda **modes: begun.append(modes))
    session = DoorSqlSession.__new__(DoorSqlSession)
    session._door, session._lock = door, threading.Lock()
    session.begin(isolation='serializable', deferrable=True)
    session.begin()
    assert begun == [{'isolation': 'serializable', 'deferrable': True}, {}]


def test_rocketlibs_database_door_sends_only_the_modes_named():
    from rocketlib.doors import NodeDatabase

    sent = []
    door = NodeDatabase.__new__(NodeDatabase)
    door._call = lambda op, **arguments: sent.append((op, arguments))
    door.begin()
    door.begin('serializable', read_only=True)
    assert sent == [('begin', {}), ('begin', {'isolation': 'serializable', 'readOnly': True})]


# ==== Live: PostgreSQL itself ====================================================


def _dsn():
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN')
    return dsn


def _door(dsn, key='modes:live'):
    from ai.egress.doors.targets import Target

    return database.DatabaseBackend(
        Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn, holder=uuid4().hex)
    )


def _rows(body):
    """A reply's rows as Python values (a row kept as its reply bytes is read back from them)."""
    return [json.loads(row) if isinstance(row, (bytes, bytearray)) else row for row in body['rows']]


def _call(door, op, args=None):
    return door.call(op, args or {}, None)[0]


@pytest.fixture
def table():
    """A table of the tenant's, two rows (k 1 and 2, v 0), dropped after."""
    dsn = _dsn()
    name = f'rr_modes_{uuid4().hex[:6]}'
    door = _door(dsn, 'modes:setup')
    _call(door, 'execute', {'sql': f'CREATE TABLE {name} (k int PRIMARY KEY, v int)'})
    _call(door, 'execute', {'sql': f'INSERT INTO {name} VALUES (1, 0), (2, 0)'})
    try:
        yield dsn, name
    finally:
        _call(door, 'execute', {'sql': f'DROP TABLE IF EXISTS {name}'})
        door.close()


@pytest.mark.live_pg
def test_live_two_serializable_transactions_that_conflict_end_one_with_40001_in_postgresqls_words(table):
    """Write skew: each reads both rows and writes one; the second to commit fails, its SQLSTATE and words intact."""
    dsn, name = table
    a, b = _door(dsn, 'modes:a'), _door(dsn, 'modes:b')
    told = []
    try:
        for door in (a, b):
            _call(door, 'begin', {'isolation': 'serializable'})
        for door, k in ((a, 1), (b, 2)):
            _call(door, 'execute', {'sql': f'UPDATE {name} SET v = (SELECT sum(v) FROM {name}) + 1 WHERE k = {k}'})
        _call(a, 'commit')
        try:
            _call(b, 'commit')
            told.append('ok')
        except Exception as exc:  # noqa: BLE001 - the answer is what is tested
            told.append(f'{type(exc).__name__}[{getattr(exc, "kind", "")}]: {exc}')
    finally:
        for door in (a, b):
            try:
                _call(door, 'rollback')
            except Exception:  # noqa: BLE001 - already ended
                pass
            door.close()
    print(f'\nthe second commit: {told}')
    assert '40001' in told[0] and 'could not serialize access' in told[0], told


@pytest.mark.live_pg
def test_live_repeatable_read_sees_its_snapshot_to_its_end(table):
    dsn, name = table
    a, b = _door(dsn, 'modes:rr'), _door(dsn, 'modes:writer')
    try:
        _call(a, 'begin', {'isolation': 'repeatable read'})
        level = _rows(_call(a, 'execute', {'sql': "SELECT current_setting('transaction_isolation') AS level"}))
        before = _rows(_call(a, 'read', {'sql': f'SELECT count(*) AS n FROM {name}'}))
        _call(b, 'execute', {'sql': f'INSERT INTO {name} VALUES (3, 0)'})
        during = _rows(_call(a, 'read', {'sql': f'SELECT count(*) AS n FROM {name}'}))
        _call(a, 'commit')
        after = _rows(_call(a, 'read', {'sql': f'SELECT count(*) AS n FROM {name}'}))
    finally:
        a.close()
        b.close()
    assert level == [{'level': 'repeatable read'}]
    assert before == during == [{'n': 2}] and after == [{'n': 3}]


@pytest.mark.live_pg
def test_live_set_transaction_as_the_nodes_first_statement_sets_the_level(table):
    dsn, name = table
    door = _door(dsn, 'modes:sql')
    try:
        _call(door, 'begin')
        _call(door, 'execute', {'sql': 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE'})
        _call(door, 'execute', {'sql': 'SET TRANSACTION READ ONLY'})
        modes = _rows(
            _call(
                door,
                'execute',
                {
                    'sql': "SELECT current_setting('transaction_isolation') AS level, "
                    "current_setting('transaction_read_only') AS ro"
                },
            )
        )
        # After a query, PostgreSQL's own rule, and the transaction is left as it was
        with pytest.raises(ValueError, match='must be called before any query'):
            _call(door, 'execute', {'sql': 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED'})
        still = _rows(_call(door, 'execute', {'sql': f'SELECT count(*) AS n FROM {name}'}))
        _call(door, 'commit')
        # BEGIN with modes, through execute, as a person types it
        _call(door, 'execute', {'sql': 'BEGIN ISOLATION LEVEL REPEATABLE READ'})
        typed = _rows(_call(door, 'execute', {'sql': "SELECT current_setting('transaction_isolation') AS level"}))
        _call(door, 'execute', {'sql': 'COMMIT'})
    finally:
        door.close()
    assert modes == [{'level': 'serializable', 'ro': 'on'}]
    assert still == [{'n': 2}] and typed == [{'level': 'repeatable read'}]


@pytest.mark.live_pg
def test_live_a_read_only_transaction_refuses_writes(table):
    dsn, name = table
    door = _door(dsn, 'modes:ro')
    try:
        _call(door, 'begin', {'isolation': 'serializable', 'readOnly': True, 'deferrable': True})
        with pytest.raises(Exception, match='25006'):
            _call(door, 'execute', {'sql': f'UPDATE {name} SET v = 9'})
        _call(door, 'rollback')
    finally:
        door.close()


@pytest.mark.live_pg
def test_live_lock_timeout_fires_as_55p03_and_the_time_left_caps_it(table):
    """The node's own lock_timeout ends a lock wait as lock_not_available; past the time left, the door's timeout does."""
    dsn, name = table
    psycopg2 = pytest.importorskip('psycopg2')
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    holder = psycopg2.connect(
        host=url.host, port=url.port or 5432, user=url.username, password=url.password, dbname=url.database
    )
    door = _door(dsn, 'modes:lock')
    try:
        with holder.cursor() as cur:
            cur.execute(f'SELECT v FROM {name} WHERE k = 1 FOR UPDATE')
        # Inside the node's transaction: SET LOCAL lock_timeout, as develop sent it
        _call(door, 'begin')
        _call(door, 'execute', {'sql': "SET LOCAL lock_timeout = '300ms'"})
        with pytest.raises(Exception, match='55P03') as waited:
            _call(door, 'execute', {'sql': f'UPDATE {name} SET v = 1 WHERE k = 1', 'timeout': 30})
        _call(door, 'rollback')
        # A lock_timeout past the time left: the operation's own timeout ends the wait first
        _call(door, 'begin')
        _call(door, 'execute', {'sql': "SET LOCAL lock_timeout = '10min'"})
        with pytest.raises(Exception) as capped:
            _call(door, 'execute', {'sql': f'UPDATE {name} SET v = 1 WHERE k = 1', 'timeout': 1})
        _call(door, 'rollback')
    finally:
        holder.rollback()
        holder.close()
        door.close()
    print(f'\nlock_timeout: {waited.value}; capped: {capped.value}')
    assert 'lock timeout' in str(waited.value)
    assert getattr(capped.value, 'kind', '') == 'aborted' and '1 s' in str(capped.value)
