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
A leaked default isolation, the tracked settings' set-back, a dict bound value, the scanner's bounds.

psycopg2's BEGIN opens a transaction with the session's
default_transaction_isolation / default_transaction_deferrable /
default_transaction_read_only, before any statement of the door's, and RESET
ALL leaves the running transaction's own alone. So every door opening states
its own (READ COMMITTED, NOT DEFERRABLE, read-write or READ ONLY as it is), the
three defaults are bound and pinned, and a read's message commits its reset
before the read's own transaction begins, so the read's rollback cannot undo it.

The live tests (``RR_TEST_PG_TENANT_DSN``) leave serializable, deferrable and read-only defaults on a session
and show the next unit and read run READ COMMITTED, read-write where they
write, and that the defaults are gone from the server connection after a read.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ai.common.database.statements import (
    BOUND_SETTINGS,
    PINNED_SETTINGS,
    SESSION_CLEAR,
    StatementError,
    parse_statement,
    refuse_statement,
    session_reset,
)
from ai.egress.doors import database

from .test_session_clear import TRACKED, _backend, _Conn

#: The isolation and DEFERRABLE every door opening states first.
HEAD = 'SET TRANSACTION ISOLATION LEVEL READ COMMITTED, NOT DEFERRABLE'


# ==== Every opening states its own transaction ===================================


def test_the_defaults_a_begin_reads_are_bound_and_pinned():
    for name in ('default_transaction_isolation', 'default_transaction_deferrable', 'default_transaction_read_only'):
        assert name in BOUND_SETTINGS and name in {pinned for pinned, _ in PINNED_SETTINGS}
    assert 'transaction_timeout' in BOUND_SETTINGS
    assert "SET LOCAL default_transaction_isolation = 'read committed'" in database._PG_PINNED


# ==== The tracked settings go back to the connection's own =======================


def test_the_reset_sets_the_tracked_settings_back_to_what_the_connection_opened_with():
    conn = _Conn()
    backend = _backend(conn)
    opened = dict(TRACKED, TimeZone='UTC', application_name='rr_door')
    backend._session_values = {id(conn.connection.dbapi_connection): opened}
    # libpq now holds the node's own TimeZone (TRACKED's Asia/Tokyo): the reset sets the connection's back
    assert backend._session_reset(conn) == session_reset(opened.get)
    assert "SET TimeZone = 'UTC'" in backend._session_reset(conn) and 'Asia/Tokyo' not in backend._session_reset(conn)
    # A connection whose opening values were never read: what libpq holds
    assert _backend(conn)._session_reset(conn) == session_reset(TRACKED.get)


# ==== An object bound as a value ==================================================


@pytest.mark.parametrize('params, index', [([{'a': 1}], 1), ([1, 'x', [[{}]]], 3)])
def test_an_object_bound_as_a_value_is_refused_naming_its_placeholder(params, index):
    backend = _backend(_Conn())
    with pytest.raises(ValueError, match=rf'"params" \${index} is an object.*\${index}::jsonb'):
        backend._params_arg({'params': params})


def test_values_with_no_object_pass_as_before():
    backend = _backend(_Conn())
    assert backend._params_arg({'params': [1, 'x', [1, [2, None]], None]}) == [1, 'x', [1, [2, None]], None]


# ==== Live ======================================================================


def _dsn():
    """The tenant's DSN: a tenant role on its own database; never a superuser's."""
    dsn = os.environ.get('RR_TEST_PG_TENANT_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_TENANT_DSN')
    return dsn


def _direct(dsn, sql):
    """Run ``sql`` on a direct connection as the door's role, autocommit: what the door makes no more on PostgreSQL."""
    conn = _connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


def _connect(dsn):
    psycopg2 = pytest.importorskip('psycopg2')
    from sqlalchemy.engine import make_url

    url = make_url(dsn)
    return psycopg2.connect(
        host=url.host, port=url.port or 5432, user=url.username, password=url.password, dbname=url.database
    )


#: What a session leaves for the next BEGIN on its server connection (as a function body could, past the rules).
_LEAVE = (
    "SELECT pg_catalog.set_config('default_transaction_isolation', 'serializable', false), "
    "pg_catalog.set_config('default_transaction_deferrable', 'on', false), "
    "pg_catalog.set_config('default_transaction_read_only', 'on', false)"
)

#: What a transaction runs as, and what the session will hand the next BEGIN.
_STATE = (
    "SELECT pg_catalog.current_setting('transaction_isolation') AS iso, "
    "pg_catalog.current_setting('transaction_deferrable') AS deferrable, "
    "pg_catalog.current_setting('transaction_read_only') AS ro, "
    "pg_catalog.current_setting('default_transaction_isolation') AS default_iso, "
    'pg_catalog.pg_backend_pid() AS pid'
)


@pytest.mark.parametrize('opening', ['unit', 'read'])
@pytest.mark.live_pg
def test_live_a_left_default_never_reaches_the_next_unit_or_read_and_a_read_clears_it_for_good(opening):
    """The door's exact opening on a session that left serializable, deferrable, read-only defaults."""
    conn = _connect(_dsn())
    try:
        with conn.cursor() as cur:
            cur.execute(_LEAVE)
            conn.commit()
            # psycopg2's BEGIN now opens SERIALIZABLE, DEFERRABLE, READ ONLY; the opening states its own
            reset = session_reset(conn.get_parameter_status)
            message = {
                'unit': (
                    f'{reset}; {SESSION_CLEAR}; {database._PG_RECOMMIT}; {database._PG_READ_WRITE}; {HEAD}; '
                    f'{database._pg_bounds(5)}'
                ),
                'read': database._pg_read_only_statements(5, reset=reset)[0],
            }[opening]
            cur.execute(message)
            cur.execute(_STATE)
            iso, deferrable, ro, _, _ = cur.fetchone()
            # A unit commits; a read rolls back, and its reset was committed before it began
            conn.commit() if opening == 'unit' else conn.rollback()
            cur.execute('SHOW default_transaction_isolation')
            after = cur.fetchone()[0]
            conn.rollback()
    finally:
        conn.close()
    assert (iso, deferrable, ro) == ('read committed', 'off', 'off' if opening == 'unit' else 'on')
    assert after == 'read committed'


def _door(dsn, key):
    from ai.egress.doors.targets import Target

    return database.DatabaseBackend(
        Target(key=key, kind='org', owner_id='o', org_id='o', dialect='postgresql', url=dsn, holder=uuid4().hex)
    )


def _rows(body):
    return [json.loads(row) if isinstance(row, (bytes, bytearray)) else row for row in body['rows']]


# ==== The hosted tenant role holds no way to the host =============================


@pytest.mark.live_pg
def test_live_the_tenant_role_is_no_superuser_and_holds_no_server_file_or_program_role():
    """
    COPY to or from a PROGRAM or a server file is the database role's own privilege, left to it: so the
    tenant role must hold none of it. R417's lockdown, asserted on the test server's tenant role.
    """
    from sqlalchemy.engine import make_url

    dsn = _dsn()
    conn = _connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_user, pg_catalog.current_setting('is_superuser'), "
                "pg_catalog.pg_has_role(current_user, 'pg_execute_server_program', 'MEMBER'), "
                "pg_catalog.pg_has_role(current_user, 'pg_read_server_files', 'MEMBER'), "
                "pg_catalog.pg_has_role(current_user, 'pg_write_server_files', 'MEMBER')"
            )
            role, superuser, program, read_files, write_files = cur.fetchone()
        conn.rollback()
    finally:
        conn.close()
    print(f'\n{role}: superuser {superuser}, program {program}, read files {read_files}, write files {write_files}')
    assert role == make_url(dsn).username
    assert superuser == 'off' and not program and not read_files and not write_files


# ==== A value Python cannot hold, in the door's words ============


def test_a_bc_date_or_a_huge_interval_is_refused_naming_its_column_and_type():
    date_plan = SimpleNamespace(family='cast', caster=SimpleNamespace(name='DATE'), element=None)
    failure = database._unrepresentable(ValueError('year -4713 is out of range'), 'born', date_plan)
    assert failure.kind == 'query' and '"born" (date)' in str(failure) and 'year -4713' not in str(failure)
    interval_plan = SimpleNamespace(family='cast', caster=SimpleNamespace(name='INTERVAL'), element=None)
    failure = database._unrepresentable(
        OverflowError('days=1000000000; must have magnitude <= 999999999'), 'span', interval_plan
    )
    assert '"span" (interval)' in str(failure) and 'magnitude' not in str(failure)
    array_plan = SimpleNamespace(
        family='array', caster=None, element=SimpleNamespace(caster=SimpleNamespace(name='DATETIMETZ'))
    )
    assert '(timestamptz[])' in str(
        database._unrepresentable(ValueError('year 10000 is out of range'), 'at', array_plan)
    )
    # Any other error is not this one: raised as it was
    assert database._unrepresentable(ValueError('invalid literal'), 'x', date_plan) is None


@pytest.mark.parametrize(
    'sql, column, sql_type',
    [
        ("SELECT '4714-11-24 BC'::date AS born", 'born', 'date'),
        ("SELECT interval '1000000000 days' AS span", 'span', 'interval'),
        ("SELECT ARRAY['0001-01-01 BC'::date] AS days", 'days', 'date[]'),
    ],
)
@pytest.mark.live_pg
def test_live_a_bc_date_or_a_huge_interval_is_refused_in_the_doors_words(sql, column, sql_type):
    from ai.egress.doors.backend import DoorQueryFailure

    door = _door(_dsn(), 'unholdable')
    try:
        for op in ('read', 'execute'):
            with pytest.raises(DoorQueryFailure) as caught:
                door.call(op, {'sql': sql}, None)
            words = str(caught.value)
            assert f'"{column}" ({sql_type})' in words, words
            assert 'out of range' not in words and 'magnitude' not in words and 'Overflow' not in words
        # The handle goes on, and 'infinity' reads as it did
        assert _rows(door.call('read', {'sql': "SELECT 'infinity'::timestamp::text AS t"}, None)[0]) == [
            {'t': 'infinity'}
        ]
    finally:
        door.close()


# ==== The server's memory settings are bound on the shared server ================

_MEMORY = ('work_mem', 'hash_mem_multiplier', 'maintenance_work_mem', 'temp_buffers', 'logical_decoding_work_mem')


@pytest.mark.parametrize('name', _MEMORY)
def test_a_node_cannot_set_the_servers_memory_settings(name):
    # Every PostgreSQL target of the door is the provisioner's shared server (targets.py): bound there, always
    assert name in BOUND_SETTINGS
    for sql in (
        f"SET {name} = '1GB'",
        f"SET LOCAL {name} = '1GB'",
        f'RESET {name}',
        f"SELECT pg_catalog.set_config('{name}', '1GB', true)",
        f"ALTER ROLE CURRENT_USER SET {name} = '1GB'",
    ):
        with pytest.raises(StatementError):
            refuse_statement(parse_statement(sql, 'postgresql'), read_path=False, in_transaction=True)


@pytest.mark.live_pg
def test_live_inside_the_nodes_transaction_the_memory_settings_are_put_back_before_every_statement():
    """
    A function made on a direct connection raises work_mem for the session; inside the node's transaction the next
    statement, and a cursor's next FETCH, run at the reset value again: the door puts the memory settings back
    before every statement and FETCH it sends.
    """
    dsn = _dsn()
    name = f'public.rr_pin_{uuid4().hex[:6]}'
    _direct(
        dsn,
        f'CREATE FUNCTION {name}() RETURNS text LANGUAGE sql AS '
        "$$ SELECT pg_catalog.set_config('work_mem', '64MB', false) $$",
    )
    door = _door(dsn, 'memory:pin')
    show = "SELECT pg_catalog.current_setting('work_mem') AS w"
    try:
        door.call('begin', {}, None)
        default = _rows(door.call('execute', {'sql': show}, None)[0])
        assert _rows(door.call('execute', {'sql': f'SELECT {name}() AS w'}, None)[0]) == [{'w': '64MB'}]
        after = _rows(door.call('execute', {'sql': show}, None)[0])
        opened = door.call('cursor_open', {'sql': show}, None)[0]
        door.call('execute', {'sql': f'SELECT {name}() AS w'}, None)
        fetched = _rows(door.call('cursor_fetch', {'cursorId': opened['cursorId'], 'maxRows': 10}, None)[0])
        door.call('rollback', {}, None)
    finally:
        try:
            door.call('execute', {'sql': f'DROP FUNCTION IF EXISTS {name}()'}, None)
        finally:
            door.close()
    assert default != [{'w': '64MB'}]
    assert after == default
    assert fetched == default


# ==== The tenant's account is the database owner's ================================

_ACCOUNT = "changes the tenant's account for every later session; the database's owner does that, not a node"


@pytest.mark.parametrize(
    'sql, code',
    [
        ('CREATE ROLE rr_acct_role', '42501'),
        ('DROP ROLE IF EXISTS rr_acct_none', '42501'),
        ('GRANT doors_audit_t1_rw TO doors_audit_t3_rw', '42501'),
        ('REVOKE doors_audit_t1_rw FROM doors_audit_t3_rw', '42501'),
        ('REASSIGN OWNED BY CURRENT_USER TO doors_audit_t3_rw', None),
        ('ALTER DEFAULT PRIVILEGES FOR ROLE doors_audit_t3_rw GRANT SELECT ON TABLES TO doors_audit_t1_rw', '42501'),
        ("COMMENT ON ROLE doors_audit_t1_rw IS 'x'", '42501'),
        ("COMMENT ON DATABASE doors_audit_t1 IS 'x'", '42501'),
        ("SECURITY LABEL ON ROLE doors_audit_t1_rw IS 'x'", '22023'),
        ("ALTER SYSTEM SET work_mem = '1MB'", None),
        ('DROP DATABASE doors_audit_t1', '25001'),
    ],
)
@pytest.mark.live_pg
def test_live_the_neighbours_the_tenant_role_cannot_run_are_refused_by_the_server(sql, code):
    """No door rule is needed for these: the server refuses the tenant role (or the door refuses one of its family)."""
    from ai.egress.doors.backend import DoorQueryFailure

    door = _door(_dsn(), 'account:neighbours')
    try:
        with pytest.raises((DoorQueryFailure, StatementError)) as refused:
            door.call('execute', {'sql': sql}, None)
    finally:
        door.close()
    words = str(refused.value)
    print(f'\n{sql}: {words}')
    if code is not None:
        assert f'Error {code}' in words, words
    else:
        # REASSIGN OWNED is refused at the door (its self-to-self form runs); ALTER SYSTEM of a bound setting too
        assert isinstance(refused.value, StatementError), words


@pytest.mark.live_pg
def test_live_object_grants_on_the_tenants_own_table_stay_the_nodes():
    door = _door(_dsn(), 'account:grant')
    table = f'rr_acct_{uuid4().hex[:6]}'
    try:
        door.call('execute', {'sql': f'CREATE TABLE {table} (a int)'}, None)
        door.call('execute', {'sql': f'GRANT SELECT ON {table} TO doors_audit_t3_rw'}, None)
        door.call('execute', {'sql': f'REVOKE SELECT ON {table} FROM doors_audit_t3_rw'}, None)
        door.call('execute', {'sql': 'ALTER DEFAULT PRIVILEGES REVOKE SELECT ON TABLES FROM doors_audit_t3_rw'}, None)
    finally:
        door.call('execute', {'sql': f'DROP TABLE IF EXISTS {table}'}, None)
        door.close()


# ==== What raised a bound past the scanner, and two misread forms =========

#: The memory refusal's words, and the support-function refusal's.
_SHARED_MEMORY = "is the shared database server's to set"
_SUPPORT = 'named as a function the database calls itself'
_EXECUTE = 'refuses EXECUTE of a prepared statement'


def _judged(sql, read_path):
    """The scanner's verdict on one statement on a path: None when taken, else the refusal's words."""
    try:
        refuse_statement(parse_statement(sql, 'postgresql'), read_path=read_path, in_transaction=not read_path)
    except StatementError as refused:
        return str(refused)
    return None


def _wire_judged(sql, read_path):
    """The wire check's verdict on the same text (it reads every token for the calls, the first few for the rules)."""
    from ai.common.database.statements import one_wire_statement

    statement = parse_statement(sql, 'postgresql')
    try:
        one_wire_statement(
            sql, 'postgresql', statement.first_keyword, read_path=read_path, in_transaction=not read_path
        )
    except StatementError as refused:
        return str(refused)
    return None


@pytest.mark.parametrize('read_path', [False, True])
@pytest.mark.parametrize(
    'sql, words',
    [
        # ALTER FUNCTION / PROCEDURE ... SET (a routine's creation is refused before its SET is read)
        ('ALTER PROCEDURE p() SET maintenance_work_mem FROM CURRENT', _SHARED_MEMORY),
        ("ALTER FUNCTION f(int) IMMUTABLE SET role = 'other'", "door's bounds"),
        # set_config (or another refused function) named as a support function, no call to see
        ('CREATE OR REPLACE AGGREGATE cfg(text, boolean) (sfunc = pg_catalog.set_config, stype = text)', _SUPPORT),
        ('CREATE AGGREGATE cfg(text, boolean) (SFUNC = "set_config", STYPE = text)', _SUPPORT),
        ('CREATE AGGREGATE cfg (BASETYPE = text, SFUNC = set_config, STYPE = text)', _SUPPORT),
        ('CREATE AGGREGATE cfg(text, boolean) (STYPE = text, SFUNC = set_config)', _SUPPORT),
        ('CREATE AGGREGATE a(int8) (SFUNC = int8pl, STYPE = int8, FINALFUNC = pg_advisory_lock)', _SUPPORT),
        ('CREATE AGGREGATE a(int) (SFUNC = int4pl, STYPE = int, COMBINEFUNC = dblink)', _SUPPORT),
        ('CREATE AGGREGATE a(text) (SFUNC = ts_rewrite, STYPE = tsquery)', _SUPPORT),
        # EXECUTE behind EXPLAIN and as CREATE TABLE ... AS EXECUTE
        ('EXPLAIN ANALYZE EXECUTE p', _EXECUTE),
        ('EXPLAIN (ANALYZE, BUFFERS) EXECUTE p', _EXECUTE),
        ('CREATE TABLE t AS EXECUTE p', _EXECUTE),
        ('CREATE TEMP TABLE IF NOT EXISTS t (a) AS EXECUTE p WITH NO DATA', _EXECUTE),
        ('EXPLAIN ANALYZE CREATE UNLOGGED TABLE t AS EXECUTE p', _EXECUTE),
        # The mutation pair of the next test: a role named mapping is still a role
        ("ALTER USER mapping SET search_path = 'x'", _ACCOUNT),
    ],
)
def test_what_raises_a_bound_past_the_scanner_or_runs_a_prepared_statement_is_refused(sql, words, read_path):
    """Failing first: each of these was taken on both paths."""
    told = _judged(sql, read_path)
    assert told is not None and words in told, told


@pytest.mark.parametrize('read_path', [False, True])
@pytest.mark.parametrize(
    'sql',
    [
        "CREATE AGGREGATE cfg(text, boolean) (SFUNC = set_config, STYPE = text, INITCOND = 'work_mem')",
        'CREATE AGGREGATE a(int8) (SFUNC = int8pl, STYPE = int8, FINALFUNC = pg_catalog.pg_advisory_lock)',
        'EXPLAIN ANALYZE EXECUTE p',
        'CREATE TABLE t AS EXECUTE p',
    ],
)
def test_the_wire_check_refuses_them_too(sql, read_path):
    assert _wire_judged(sql, read_path) is not None


@pytest.mark.parametrize('read_path', [False, True])
@pytest.mark.parametrize(
    'sql',
    [
        # A routine's SET of a setting that is no bound, its RESET, SET SCHEMA, a custom setting, an argument named set
        'ALTER FUNCTION f() SET search_path = public, pg_temp',
        'ALTER FUNCTION f() RESET work_mem',
        'ALTER FUNCTION f() SET SCHEMA other',
        "ALTER FUNCTION f() SET myapp.work_mem = '1'",
        'ALTER FUNCTION f(set int) OWNER TO CURRENT_USER',
        "ALTER TABLE t ALTER COLUMN c SET DEFAULT 'work_mem'",
        # An aggregate whose support functions are no refused one; a name that is only a column or an alias
        'CREATE AGGREGATE s(int) (SFUNC = myschema.my_step, STYPE = int, FINALFUNC = my_final)',
        'CREATE VIEW v AS SELECT a = b AS dblink FROM t',
        'SELECT * FROM t WHERE a = set_config',
        # execute only as a word of the statement, never a prepared statement
        'EXPLAIN ANALYZE SELECT execute FROM t',
        'CREATE TABLE t AS SELECT 1 AS execute',
        'PREPARE p(int) AS SELECT $1 + 1',
        # A user mapping is no account
        "ALTER USER MAPPING FOR CURRENT_USER SERVER s OPTIONS (SET password 'x')",
    ],
)
def test_what_changes_no_bound_stays_the_nodes(sql, read_path):
    """The mutation pairs: ALTER USER MAPPING was refused as ALTER USER (failing first)."""
    assert _judged(sql, read_path) is None
    assert _wire_judged(sql, read_path) is None


@pytest.mark.parametrize(
    'sql',
    [
        # A comment between the words, and ALL for the role (the plain forms: tests/database/test_statements.py)
        'ALTER/**/ROLE x SET search_path = a',
        'ALTER ROLE ALL IN DATABASE d SET x = 1',
    ],
)
def test_the_account_forms_are_still_refused_in_the_account_words(sql):
    for read_path in (False, True):
        told = _judged(sql, read_path)
        assert told is not None and _ACCOUNT in told, told


# ==== What a cancel is told =======================================================


def test_a_cancel_that_was_no_deadline_says_so_and_a_deadline_keeps_the_timeouts_sentence():
    from ai.egress.doors.backend import DoorQueryFailure

    timed = DoorQueryFailure('timeout', database._timeout_words(30, 300))
    aborted = DoorQueryFailure('aborted', database._aborted_by_timeout(30))
    # The watchdog's, at the deadline: as it was
    assert database._cancelled_words(timed, False) is timed and database._cancelled_words(aborted, False) is aborted
    # A close's or a binding's end: what happened, the same kind, no timeout named
    for failure in (timed, aborted):
        told = database._cancelled_words(failure, True)
        assert told.kind == failure.kind and 'handle was closed or its call ended' in str(told)
        assert 'ran longer than' not in str(told)
    assert 'Roll it back' in str(database._cancelled_words(aborted, True))
    # Any other failure is left alone
    other = DoorQueryFailure('query', 'relation "t" does not exist')
    assert database._cancelled_words(other, True) is other
