# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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

"""Tests for how ``_run_statement`` binds a node's ``$1..$n`` values (R10 binds).

The node's text never goes to SQLAlchemy's ``text()``: values are bound only at the ``$n`` tokens that are code by
the dialect's own lexical rules. On the client-side drivers (psycopg2, PyMySQL, clickhouse-driver) the text is made
exactly as the driver would send it, read again as exactly one statement, and that text is sent with no
parameters. The drivers are recording stand-ins that quote values the way the real ones do, so every case reads at
text level what reaches the database; the SQLite cases run on a real in-memory database.

The PostgreSQL inputs are Egres's (``pg_inject.py``, ``pg_lex.py``): on the old ``text()`` path each one either put
a quoted value inside a string literal and ran a second statement, or failed outright.
"""

import os
import warnings
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql.pymysql import MySQLDialect_pymysql
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

# The three client-side drivers' own quoting is what the binding is checked against, so they are gate requirements
# (packages/ai/tests/requirements.txt): a missing one fails the run, never skips its tests. So is the ClickHouse
# dialect db_clickhouse runs on, whose native cursor carries a statement and its settings to clickhouse-driver
try:
    import psycopg2
    import pymysql
    from clickhouse_driver import Client as ClickHouseClient
    from clickhouse_driver.util import escape as clickhouse_escape
    from clickhouse_sqlalchemy.drivers.native import connector as clickhouse_connector
    from psycopg2 import extensions as psycopg2_extensions
except ImportError as missing:
    raise ImportError(
        f'{missing.name} is not installed: the R10 binding tests check the real drivers (psycopg2-binary, pymysql, '
        'clickhouse-driver, clickhouse-sqlalchemy), installed from packages/ai/tests/requirements.txt.'
    ) from missing

from ai.common.database.db_connection import (
    _MYSQL_SESSION_QUERY,
    _MYSQL_UTF8,
    PipeConnection,
    _mysql_kept,
    _run_statement,
    exec_as_written,
)
from ai.common.database.db_instance_base import _isDbFailure
from ai.common.database.statements import StatementError
from ai.common.database.statements_mysql_clickhouse import driver_sql, one_wire_statement

#: Egres's payload: a value that, pasted unquoted after a string, commits the READ ONLY transaction and writes.
PAYLOAD = '; COMMIT; CREATE TEMP TABLE pwn_a3(x int); --'

#: What exec_driver_sql is given for a statement sent with no parameters.
SENT_AS_WRITTEN = {'no_parameters': True}


def _sent(conn, text):
    """How a statement with no parameters reaches exec_driver_sql on ``conn`` (db_connection.exec_as_written).

    ClickHouse goes through do_execute, which carries the execution context (its per-query settings), with no
    values: clickhouse-driver formats the text with % against the empty dict, so each literal % is doubled first.
    Every other dialect: the text as written, with no_parameters.
    """
    if conn.dialect.name == 'clickhouse':
        return (text.replace('%', '%%'), None, None)
    return (text, None, SENT_AS_WRITTEN)


# ---------------------------------------------------------------------------
# Stand-ins: the drivers' own quoting, and a connection that records what is sent
# ---------------------------------------------------------------------------


def _pg_quote(value):
    """Quote a value as psycopg2 does with standard_conforming_strings on: '' doubling, backslashes as they are.

    A negative number gets a space before it, as psycopg2 writes one, so ``x-$1`` never becomes ``x--1``.
    """
    if value is None:
        return 'NULL'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return (' ' if value < 0 else '') + repr(value)
    return "'" + str(value).replace("'", "''") + "'"


_MYSQL_ESCAPES = {'\\': '\\\\', "'": "\\'", '"': '\\"', '\n': '\\n', '\r': '\\r', '\x00': '\\0', '\x1a': '\\Z'}


def _mysql_quote(value, backslash=True):
    """Quote a value as PyMySQL does: backslash escapes, or '' doubling under NO_BACKSLASH_ESCAPES."""
    if value is None:
        return 'NULL'
    if isinstance(value, (int, float)):
        return repr(value)
    if not backslash:
        return "'" + str(value).replace("'", "''") + "'"
    return "'" + ''.join(_MYSQL_ESCAPES.get(c, c) for c in str(value)) + "'"


_CLICKHOUSE_ESCAPES = {
    '\b': '\\b',
    '\f': '\\f',
    '\r': '\\r',
    '\n': '\\n',
    '\t': '\\t',
    '\0': '\\0',
    '\a': '\\a',
    '\v': '\\v',
    '\\': '\\\\',
    "'": "\\'",
}


def _clickhouse_quote(value):
    """Quote a value as clickhouse-driver's escape_param does (``util/escape.py``)."""
    if value is None:
        return 'NULL'
    if isinstance(value, str):
        return "'" + ''.join(_CLICKHOUSE_ESCAPES.get(c, c) for c in value) + "'"
    return value


#: The text the binding renders one value alone with, to learn where each value lies in the text sent.
ONE_VALUE = '%(v)s'


class _Cursor:
    """A DBAPI cursor whose mogrify %-formats the text with the driver's quoting, as psycopg2 and PyMySQL do."""

    def __init__(self, quote, encode):
        """Record nothing yet.

        Args:
            quote: How a value is quoted.
            encode: Whether mogrify returns bytes (psycopg2) or text (PyMySQL).
        """
        self.quote = quote
        self.encode = encode
        # The statements filled in, and apart from them each value rendered alone
        self.mogrified = []
        self.rendered = []
        self.closed = False
        # What a query run on the cursor answers (the MySQL session read), and the queries run
        self.row = None
        self.executed = []
        # An error the query raises, as a dropped connection's driver raises it
        self.fails = None

    def execute(self, query):
        """Run a query: record it; its answer is ``row``, or it raises ``fails``."""
        self.executed.append(query)
        if self.fails is not None:
            raise self.fails

    def fetchone(self):
        """The answer of the query run."""
        return self.row

    def mogrify(self, text, binds):
        """Fill the values in, recording what was asked."""
        (self.rendered if text == ONE_VALUE else self.mogrified).append((text, binds))
        wire = text % {key: self.quote(value) for key, value in binds.items()}
        return wire.encode('utf-8') if self.encode else wire

    def close(self):
        """Record the close."""
        self.closed = True


class _ClickHouseClient:
    """clickhouse-driver's Client, as far as the binding uses it: its context and substitute_params."""

    def __init__(self, server_side_params=False, quote=_clickhouse_quote):
        """A client that fills values in on the client, unless told otherwise."""
        self.quote = quote
        self.connection = SimpleNamespace(
            context=SimpleNamespace(client_settings={'server_side_params': server_side_params})
        )
        # The statements filled in, and apart from them each value rendered alone
        self.substituted = []
        self.rendered = []

    def substitute_params(self, query, params, context):
        """What clickhouse-driver's ``Client.substitute_params`` does: ``query % escape_params(params)``."""
        (self.rendered if query == ONE_VALUE else self.substituted).append((query, params))
        return query % {key: self.quote(value) for key, value in params.items()}


#: SQLAlchemy's own PyMySQL dialect, for its is_disconnect: which driver errors mean the connection is lost.
_PYMYSQL_DIALECT = MySQLDialect_pymysql(dbapi=pymysql)


class _Conn:
    """A SQLAlchemy Connection as far as ``_run_statement`` uses it; records every exec_driver_sql."""

    def __init__(self, dialect, driver, raw):
        """A connection of the dialect and driver, on the given DBAPI connection.

        On PyMySQL the dialect tells a lost connection from any other error as SQLAlchemy's own does.
        """
        disconnect = _PYMYSQL_DIALECT.is_disconnect if driver == 'pymysql' else None
        self.dialect = SimpleNamespace(name=dialect, driver=driver, is_disconnect=disconnect)
        self.connection = SimpleNamespace(dbapi_connection=raw)
        self.sent = []
        self.invalidated_by = None

    def invalidate(self, exception=None):
        """Record that the connection was marked invalid, and why."""
        self.invalidated_by = exception

    def exec_driver_sql(self, statement, parameters=None, execution_options=None):
        """Record the call; the result carries no rows."""
        self.sent.append((statement, parameters, execution_options))
        return SimpleNamespace(returns_rows=False, rowcount=1)


def _postgres(quote=_pg_quote, conforming='on'):
    """A psycopg2 connection stand-in: UTF8, standard_conforming_strings as given."""
    cursor = _Cursor(quote, encode=True)
    raw = SimpleNamespace(
        encoding='UTF8',
        cursor=lambda: cursor,
        get_parameter_status=lambda name: conforming if name == 'standard_conforming_strings' else None,
    )
    return _Conn('postgresql', 'psycopg2', raw), cursor


#: MySQL 8's default sql_mode.
MYSQL_DEFAULT_MODE = (
    'ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,'
    'NO_ENGINE_SUBSTITUTION'
)


def _mysql(backslash=True, quote=None, dialect='mysql', driver='pymysql', client_charset='utf8mb4', sql_mode=None):
    """A PyMySQL connection stand-in, encoding in utf8mb4.

    server_status carries NO_BACKSLASH_ESCAPES (512) when backslash is off, and the session read answers the client
    charset and the sql_mode (MySQL's default, with NO_BACKSLASH_ESCAPES when backslash is off).
    """
    cursor = _Cursor(quote or (lambda value: _mysql_quote(value, backslash)), encode=False)
    if sql_mode is None:
        sql_mode = MYSQL_DEFAULT_MODE + ('' if backslash else ',NO_BACKSLASH_ESCAPES')
    cursor.row = (client_charset, sql_mode)
    raw = SimpleNamespace(cursor=lambda: cursor, charset='utf8mb4', server_status=2 if backslash else 2 | 512)
    return _Conn(dialect, driver, raw), cursor


def _clickhouse(**kwargs):
    """A clickhouse-sqlalchemy native connection stand-in: its transport is clickhouse-driver's Client."""
    client = _ClickHouseClient(**kwargs)
    return _Conn('clickhouse', 'native', SimpleNamespace(transport=client)), client


def _run(conn, sql, params):
    """Run one statement through ``_run_statement``."""
    return _run_statement(conn, sql, params, 'object', 10)


# ---------------------------------------------------------------------------
# No params: the node's text is sent unchanged, and the driver does no %-formatting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT ':x' AS a",
        "SELECT 'a:b' AS a",
        "SELECT '{\"k\":1}'::jsonb->>'k' AS a",
        'SELECT ARRAY[1,2,3][1:2] AS a',
        "SELECT '50%' AS a",
        'SELECT $1',
    ],
)
@pytest.mark.parametrize('make', [_postgres, _mysql, _clickhouse], ids=['postgresql', 'mysql', 'clickhouse'])
def test_no_params_sends_the_text_unchanged(make, sql):
    """No params: the text goes to exec_driver_sql exactly as written, with no_parameters, and nothing is bound."""
    conn, driver = make()
    _run(conn, sql, None)
    _run(conn, sql, [])
    assert conn.sent == [_sent(conn, sql)] * 2
    assert getattr(driver, 'mogrified', getattr(driver, 'substituted', None)) == []


@pytest.mark.parametrize('make', [_postgres, _mysql, _clickhouse], ids=['postgresql', 'mysql', 'clickhouse'])
def test_params_with_no_real_placeholder_send_the_text_unformatted(make):
    """Params given, but no $n is code: nothing is filled in, and the text (its % as written) is sent as written."""
    conn, driver = make()
    sql = "SELECT '50%' AS a, /* $2 */ '$1' AS b"
    _run(conn, sql, ['unused'])
    assert conn.sent == [_sent(conn, sql)]
    assert getattr(driver, 'mogrified', getattr(driver, 'substituted', None)) == []


@pytest.mark.parametrize('dialect', ['mysql', 'clickhouse'])
def test_driver_text_without_a_placeholder_is_the_text_and_no_binds(dialect):
    """As statements.driver_sql: no placeholder gives the text as it is and None, so the driver formats nothing."""
    assert driver_sql("SELECT '50%'", ['v'], dialect) == ("SELECT '50%'", None, 'select')


def test_no_params_reaches_the_cursor_without_a_parameter_collection():
    """On a real engine, no params takes SQLAlchemy's do_execute_no_params: cursor.execute(statement) alone."""
    engine = create_engine('sqlite://')
    calls = []
    event.listen(engine, 'do_execute_no_params', lambda cursor, statement, context: calls.append(statement))
    with engine.connect() as conn:
        shaped = _run(conn, "SELECT ':b1' AS a, '50%' AS b", None)
    assert calls == ["SELECT ':b1' AS a, '50%' AS b"]
    assert shaped == {'rows': [{'a': ':b1', 'b': '50%'}], 'affected_rows': 0}


# ---------------------------------------------------------------------------
# PostgreSQL: Egres's injection inputs, at text level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql,params,driver_text,wire',
    [
        (
            "SELECT ':b1' AS a, $1 AS b, 1 AS insert",
            [PAYLOAD],
            "SELECT ':b1' AS a, %(p1)s AS b, 1 AS insert",
            f"SELECT ':b1' AS a, '{PAYLOAD}' AS b, 1 AS insert",
        ),
        (
            "SELECT ':b1' AS a, $1 AS b",
            [PAYLOAD],
            "SELECT ':b1' AS a, %(p1)s AS b",
            f"SELECT ':b1' AS a, '{PAYLOAD}' AS b",
        ),
        (
            'SELECT $$:b1$$ AS a, $1 AS b, 1 AS insert',
            ['$$' + PAYLOAD],
            'SELECT $$:b1$$ AS a, %(p1)s AS b, 1 AS insert',
            f"SELECT $$:b1$$ AS a, '$${PAYLOAD}' AS b, 1 AS insert",
        ),
        (
            'SELECT 1 AS "x :b1", $1 AS b, 1 AS insert',
            ['"' + PAYLOAD],
            'SELECT 1 AS "x :b1", %(p1)s AS b, 1 AS insert',
            f'SELECT 1 AS "x :b1", \'"{PAYLOAD}\' AS b, 1 AS insert',
        ),
        (
            'SELECT 1 /* :b1 */ AS a, $1 AS b, 1 AS insert',
            ['*/' + PAYLOAD],
            'SELECT 1 /* :b1 */ AS a, %(p1)s AS b, 1 AS insert',
            f"SELECT 1 /* :b1 */ AS a, '*/{PAYLOAD}' AS b, 1 AS insert",
        ),
        (
            'SELECT 1 AS a, $1 AS b, 1 AS insert -- :b1',
            ['\n COMMIT; CREATE TEMP TABLE pwn_a3(x int);'],
            # The statement's text ends at its last token: the trailing comment is not sent
            'SELECT 1 AS a, %(p1)s AS b, 1 AS insert',
            "SELECT 1 AS a, '\n COMMIT; CREATE TEMP TABLE pwn_a3(x int);' AS b, 1 AS insert",
        ),
        (
            "SELECT 1 AS a WHERE $1 = 'x'",
            ["x'; COMMIT; --"],
            "SELECT 1 AS a WHERE %(p1)s = 'x'",
            "SELECT 1 AS a WHERE 'x''; COMMIT; --' = 'x'",
        ),
    ],
    ids=[
        'plain-string',
        'plain-string-streamed',
        'dollar-quote',
        'quoted-identifier',
        'block-comment',
        'line-comment',
        'control',
    ],
)
def test_postgres_binds_only_the_real_placeholder(sql, params, driver_text, wire):
    """A :b1 inside a literal, a name or a comment stays literal; the one real $1 becomes a quoted value.

    The value stays inside its own quotes, so the statement sent is one statement: the payload is data.
    """
    conn, cursor = _postgres()
    _run(conn, sql, params)
    assert cursor.mogrified == [(driver_text, {'p1': params[0]})]
    assert cursor.closed
    assert conn.sent == [(wire, None, SENT_AS_WRITTEN)]


@pytest.mark.parametrize(
    'sql,params',
    [
        ("SELECT E'a'\n'\\'$1' AS a, 1 AS insert", [PAYLOAD]),
        ('SELECT $é$ $1 $é$ AS a, 1 AS insert', ['$é$' + PAYLOAD]),
    ],
    ids=['e-string-continuation', 'non-ascii-dollar-tag'],
)
def test_postgres_a_placeholder_inside_what_postgres_reads_as_a_string_is_not_bound(sql, params):
    """An E-string continued on the next line, and a dollar quote with a non-ASCII tag, hold their $1 as text.

    The old rewriter bound both, putting the quoted payload inside what PostgreSQL reads as a string. With no real
    placeholder there is nothing to fill in: the text is re-read as it is and sent with no parameters.
    """
    conn, cursor = _postgres()
    _run(conn, sql, params)
    assert cursor.mogrified == []
    assert conn.sent == [(sql, None, SENT_AS_WRITTEN)]
    assert PAYLOAD not in conn.sent[0][0]


def test_postgres_a_value_that_would_form_a_second_statement_is_refused():
    """A driver whose quoting failed (here: none at all) yields two statements; the re-scan refuses, nothing is sent."""
    conn, cursor = _postgres(quote=lambda value: f"'{value}'")
    with pytest.raises(StatementError):
        _run(conn, "SELECT 1 AS a WHERE $1 = 'x'", ["x'; COMMIT; --"])
    assert cursor.mogrified and conn.sent == []


def test_postgres_with_standard_conforming_strings_off_is_refused():
    """With standard_conforming_strings off a backslash escapes in '...': nothing is bound or sent."""
    conn, cursor = _postgres(conforming='off')
    with pytest.raises(StatementError, match='standard_conforming_strings'):
        _run(conn, 'SELECT $1', ['x'])
    assert cursor.mogrified == [] and conn.sent == []


def test_postgres_standard_conforming_strings_is_read_for_every_statement():
    """The setting is read for each statement, never kept from an earlier one.

    A SET on the session (or set_config, or a SET LOCAL) makes the server send ParameterStatus, which libpq applies
    as it reads the reply, so get_parameter_status gives the new value: the next statement with params is refused.
    """
    status = {'standard_conforming_strings': 'on'}
    conn, _cursor = _postgres()
    conn.connection.dbapi_connection.get_parameter_status = status.get
    _run(conn, 'SELECT $1', ['x'])
    status['standard_conforming_strings'] = 'off'
    with pytest.raises(StatementError, match='standard_conforming_strings'):
        _run(conn, 'SELECT $1', ['y'])
    assert [statement for statement, _params, _options in conn.sent] == ["SELECT 'x'"]


#: A negative number filled in right after a minus: unpadded, ``x--1``, whose ``--`` opens a comment on ClickHouse
#: and PostgreSQL, so the owner filter would be gone while the text still reads as one SELECT.
NEGATIVE_AFTER_MINUS = "SELECT * FROM t WHERE x-$1 > 5 AND owner = 'me'"


def test_postgres_a_negative_number_after_a_minus_keeps_the_rest():
    """psycopg2 writes a space before a negative number, so x-$1 is x- -1 and the token check passes it."""
    conn, _cursor = _postgres()
    _run(conn, NEGATIVE_AFTER_MINUS, [-1])
    assert conn.sent == [("SELECT * FROM t WHERE x- -1 > 5 AND owner = 'me'", None, SENT_AS_WRITTEN)]


def test_postgres_a_value_that_joins_the_text_beside_it_is_refused():
    """A driver that wrote -1 unpadded would make x--1: outside the value the tokens differ, so nothing is sent."""
    conn, _cursor = _postgres(quote=repr)
    with pytest.raises(StatementError, match='joined the text'):
        _run(conn, NEGATIVE_AFTER_MINUS, [-1])
    assert conn.sent == []


def test_postgres_a_number_that_joins_the_number_after_it_is_refused():
    """$1.5 with 1 would be the one number 1.5: a token crossing the value's edge is refused."""
    conn, _cursor = _postgres()
    with pytest.raises(StatementError, match='joined the text'):
        _run(conn, 'SELECT $1.5', [1])
    assert conn.sent == []


def test_a_driver_that_does_not_fill_each_value_in_as_its_own_text_is_refused():
    """Where each value lies is known only when the text sent is the node's text with each value's own text in it."""
    calls = iter(range(100))
    conn, _cursor = _postgres(quote=lambda value: f"'{value}{next(calls)}'")
    with pytest.raises(StatementError, match='own text'):
        _run(conn, 'SELECT $1', ['x'])
    assert conn.sent == []


def test_postgres_a_chain_with_params_is_refused_before_anything_is_sent():
    """Two statements in the node's text are refused before the driver is asked anything."""
    conn, cursor = _postgres()
    with pytest.raises(StatementError):
        _run(conn, 'SELECT $1; SELECT 2', ['x'])
    assert cursor.mogrified == [] and conn.sent == []


# ---------------------------------------------------------------------------
# PostgreSQL: parity with what text() broke
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql,params,driver_text,wire',
    [
        ('SELECT $1::text AS a', ['x'], 'SELECT %(p1)s::text AS a', "SELECT 'x'::text AS a"),
        ("SELECT 'a:b' AS a, $1 AS b", ['x'], "SELECT 'a:b' AS a, %(p1)s AS b", "SELECT 'a:b' AS a, 'x' AS b"),
        (
            'SELECT \'{"k":1}\'::jsonb->>$1 AS a',
            ['k'],
            'SELECT \'{"k":1}\'::jsonb->>%(p1)s AS a',
            "SELECT '{\"k\":1}'::jsonb->>'k' AS a",
        ),
        (
            'SELECT ARRAY[1,2,3][1:2] AS a, $1 AS b',
            [1],
            'SELECT ARRAY[1,2,3][1:2] AS a, %(p1)s AS b',
            'SELECT ARRAY[1,2,3][1:2] AS a, 1 AS b',
        ),
        ("SELECT '50%' AS a, $1 AS b", ['x'], "SELECT '50%%' AS a, %(p1)s AS b", "SELECT '50%' AS a, 'x' AS b"),
        (
            "update t set note = 'costs $1 per unit' where id = $1",
            [7],
            "update t set note = 'costs $1 per unit' where id = %(p1)s",
            "update t set note = 'costs $1 per unit' where id = 7",
        ),
        ('select $tag$x $1$tag$, $1', [2], 'select $tag$x $1$tag$, %(p1)s', 'select $tag$x $1$tag$, 2'),
        ('select /* $2 /* $3 */ */ $1', [1], 'select /* $2 /* $3 */ */ %(p1)s', 'select /* $2 /* $3 */ */ 1'),
        ('select "col$1", $1', [4], 'select "col$1", %(p1)s', 'select "col$1", 4'),
    ],
    ids=[
        'cast',
        'colon-in-literal',
        'jsonb',
        'array-slice',
        'percent',
        'dollar-in-string',
        'dollar-tag',
        'nested-comment',
        'name',
    ],
)
def test_postgres_parity(sql, params, driver_text, wire):
    """Casts, colons and % in literals, JSON and array slices bind and run as PostgreSQL reads them."""
    conn, cursor = _postgres()
    _run(conn, sql, params)
    assert cursor.mogrified == [(driver_text, {'p1': params[0]})]
    assert conn.sent == [(wire, None, SENT_AS_WRITTEN)]


def test_postgres_multi_digit_placeholders_are_their_own():
    """$10 and $11 are placeholders of their own, not $1 followed by a digit."""
    conn, cursor = _postgres()
    columns = ', '.join(f'c{i}' for i in range(1, 12))
    values = ', '.join(f'${i}' for i in range(1, 12))
    _run(conn, f'INSERT INTO t ({columns}) VALUES ({values})', list(range(1, 12)))
    [(driver_text, binds)] = cursor.mogrified
    assert binds == {f'p{i}': i for i in range(1, 12)}
    assert driver_text.endswith('VALUES (' + ', '.join(f'%(p{i})s' for i in range(1, 12)) + ')')


def test_postgres_out_of_range_placeholder_is_refused():
    """A placeholder past the end of params is refused, naming it, before anything is sent."""
    conn, _cursor = _postgres()
    with pytest.raises(ValueError, match=r'\$3'):
        _run(conn, 'select $3', [1])
    assert conn.sent == []


# ---------------------------------------------------------------------------
# MySQL and MariaDB
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql,driver_text',
    [
        ("SELECT 'it''s $1', $1", "SELECT 'it''s $1', %(p1)s"),
        ("SELECT 'a\\\\b $1', $1", "SELECT 'a\\\\b $1', %(p1)s"),
        ('SELECT "a$1", $1', 'SELECT "a$1", %(p1)s'),
        ('SELECT `a``$1`, $1', 'SELECT `a``$1`, %(p1)s'),
        ('SELECT `a\\`, $1', 'SELECT `a\\`, %(p1)s'),
        ('SELECT 1 # $2\n, $1', 'SELECT 1 # $2\n, %(p1)s'),
        ('SELECT 1 -- $2\n, $1', 'SELECT 1 -- $2\n, %(p1)s'),
        ('SELECT 1 --\t$2\n, $1', 'SELECT 1 --\t$2\n, %(p1)s'),
        ('SELECT 1--$1', 'SELECT 1--%(p1)s'),
        ('SELECT /* $2 */ $1', 'SELECT /* $2 */ %(p1)s'),
        ('SELECT /*+ BKA(t) */ $1', 'SELECT /*+ BKA(t) */ %(p1)s'),
        ('SELECT col$1, $1', 'SELECT col$1, %(p1)s'),
        ('SELECT t1.e5$1, $1', 'SELECT t1.e5$1, %(p1)s'),
        # A digit-led qualifier is a name on MySQL; only ASCII digits before a . are a number (CodeRabbit, #4143)
        ('SELECT 1a.e5$1, $1', 'SELECT 1a.e5$1, %(p1)s'),
        ('SELECT 1_0.e5$1, $1', 'SELECT 1_0.e5$1, %(p1)s'),
        ("SELECT '50%', $1", "SELECT '50%%', %(p1)s"),
        ('SELECT $1;', 'SELECT %(p1)s;'),
    ],
    ids=[
        'doubled-quote',
        'escaped-backslash',
        'double-quoted',
        'backticks',
        'backslash-in-backticks',
        'hash-comment',
        'dash-comment',
        'dash-tab-comment',
        'dash-dash-is-minus',
        'block-comment',
        'hint',
        'dollar-in-name',
        'dollar-in-qualified-name',
        'digit-led-qualifier',
        'underscore-qualifier',
        'percent',
        'trailing-semicolon',
    ],
)
def test_mysql_driver_text(sql, driver_text):
    """Only the $1 that is code in every sql_mode becomes %(p1)s; every other % is doubled."""
    assert driver_sql(sql, ['v'], 'mysql') == (driver_text, {'p1': 'v'}, 'select')


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT 'it\\'s $1', $1",
        'SELECT "a\\"$1", $1',
        "SELECT 'a\\', $1",
    ],
    ids=['backslash-quote', 'backslash-in-double-quotes', 'trailing-backslash'],
)
def test_mysql_text_that_reads_differently_by_sql_mode_is_refused(sql):
    """NO_BACKSLASH_ESCAPES and ANSI_QUOTES move where a string ends: the session's mode is unknown, so it is refused."""
    with pytest.raises(StatementError, match='sql_mode'):
        driver_sql(sql, ['v'], 'mysql')


@pytest.mark.parametrize(
    'sql,words',
    [
        ('SELECT $1; SELECT 2', '2 statements'),
        ('SELECT $1a', 'directly after a \\$n placeholder'),
        ('SELECT @$1', 'variable'),
        ('SELECT .5$1', 'digit'),
        ('SELECT 1.5$1', 'digit'),
        ('SELECT 1e5$1', 'digit'),
        ('SELECT 1.e5$1', 'follows a number'),
        ('SELECT 1$2, $1', 'digit'),
        ("SELECT /*!50000 'x' */ $1", '/\\*!'),
        ('SELECT /*!50000 $1 */ 1', '/\\*!'),
        ('SELECT /* $1', 'never closed'),
        ('-- only a comment', 'no statement'),
    ],
    ids=[
        'chain',
        'placeholder-then-letters',
        'user-variable',
        'fraction-dollar',
        'decimal-dollar',
        'exponent-dollar',
        'dot-exponent-dollar',
        'number-dollar',
        'versioned-quote',
        'versioned-placeholder',
        'unclosed',
        'empty',
    ],
)
def test_mysql_refusals(sql, words):
    """Text whose placeholders or statements cannot be known for certain is refused, in words naming why."""
    with pytest.raises(StatementError, match=words):
        driver_sql(sql, ['v'], 'mysql')


def test_mysql_out_of_range_placeholder_keeps_its_words():
    """A placeholder past the end of params is refused with the words it always had."""
    with pytest.raises(ValueError, match=r'^placeholder \$3 out of range for 1 param\(s\)$'):
        driver_sql('SELECT $3', ['v'], 'mysql')


@pytest.mark.parametrize('dialect', ['mysql', 'mariadb'])
def test_mysql_sends_the_text_pymysql_made(dialect):
    """The value is quoted by PyMySQL's own mogrify, and that text, re-read as one statement, is what is sent."""
    conn, cursor = _mysql(dialect=dialect)
    _run(conn, "SELECT ':b1' AS a WHERE $1 = '50%'", ["x'; DROP TABLE t; --"])
    assert cursor.mogrified == [("SELECT ':b1' AS a WHERE %(p1)s = '50%%'", {'p1': "x'; DROP TABLE t; --"})]
    assert conn.sent == [("SELECT ':b1' AS a WHERE 'x\\'; DROP TABLE t; --' = '50%'", None, SENT_AS_WRITTEN)]


def test_mysql_rereads_in_the_escaping_pymysql_used():
    """Under NO_BACKSLASH_ESCAPES PyMySQL doubles quotes; the re-read follows the server's flag, so the value passes."""
    conn, _cursor = _mysql(backslash=False)
    _run(conn, 'SELECT $1', ["a\\'; DROP TABLE t; --"])
    assert conn.sent == [("SELECT 'a\\''; DROP TABLE t; --'", None, SENT_AS_WRITTEN)]


def test_mysql_a_backslash_escape_passes_on_a_session_that_reads_backslash_escapes():
    """The session's escaping is known from the connection's status flag, so only its two sql_modes are read.

    A default session reads a quote escaped with a backslash one way in both of its modes (with and without
    ANSI_QUOTES), so it is no longer refused for how a NO_BACKSLASH_ESCAPES session would read it; on such a session
    it still is.
    """
    sql = "SELECT 'it\\'s', $1"
    conn, _cursor = _mysql()
    _run(conn, sql, ['v'])
    assert conn.sent == [("SELECT 'it\\'s', 'v'", None, SENT_AS_WRITTEN)]
    conn, cursor = _mysql(backslash=False)
    with pytest.raises(StatementError):
        _run(conn, sql, ['v'])
    assert cursor.mogrified == [] and conn.sent == []


@pytest.mark.parametrize('backslash_escapes', [True, False])
def test_mysql_driver_text_reads_only_the_modes_of_the_known_escaping(backslash_escapes):
    """driver_sql takes the session's escaping: a doubled quote reads the same either way, a backslash escape only in one."""
    assert driver_sql("SELECT 'it''s', $1", ['v'], 'mysql', backslash_escapes=backslash_escapes).text == (
        "SELECT 'it''s', %(p1)s"
    )
    if backslash_escapes:
        assert driver_sql("SELECT 'it\\'s', $1", ['v'], 'mysql', backslash_escapes=True).text == (
            "SELECT 'it\\'s', %(p1)s"
        )
    else:
        with pytest.raises(StatementError):
            driver_sql("SELECT 'it\\'s', $1", ['v'], 'mysql', backslash_escapes=False)


def test_mysql_a_negative_number_after_a_minus_is_two_minus_signs():
    """PyMySQL writes -1 unpadded, so x-$1 is x--1: on MySQL that is x minus -1, and it is sent.

    MySQL reads -- as a comment only before a space or a control character, so the tokens outside the value are the
    node's own.
    """
    conn, _cursor = _mysql()
    _run(conn, NEGATIVE_AFTER_MINUS, [-1])
    assert conn.sent == [("SELECT * FROM t WHERE x--1 > 5 AND owner = 'me'", None, SENT_AS_WRITTEN)]


def _bytes_as_pymysql_before_1_2(value):
    """Quote a value as PyMySQL before 1.2 does: a bytes value's bytes as they are (surrogateescape), in quotes."""
    if isinstance(value, bytes):
        return "'" + value.decode('ascii', 'surrogateescape').replace('\\', '\\\\').replace("'", "\\'") + "'"
    return _mysql_quote(value)


@pytest.mark.parametrize(
    'value',
    [b'\xff\xfeA', b'\xc3\xa9', b"\x80'; DROP TABLE t; --"],
    ids=['invalid-bytes', 'bytes-that-are-utf8', 'bytes-with-a-quote'],
)
def test_mysql_a_bytes_value_with_high_bytes_is_read_as_the_server_reads_it(value):
    """PyMySQL before 1.2 sends a bytes value's bytes as they are; the check reads them as the server does, and sends.

    Each byte from 0x80 up is a character of its own (never a quote or a backslash), so the value stays in its string.
    """
    conn, _cursor = _mysql(quote=_bytes_as_pymysql_before_1_2)
    _run(conn, 'SELECT $1 AS a', [value])
    assert conn.sent == [(f'SELECT {_bytes_as_pymysql_before_1_2(value)} AS a', None, SENT_AS_WRITTEN)]


def test_mysql_a_lone_surrogate_pymysql_cannot_send_is_refused():
    """A text value holding a surrogate that stands for no byte cannot be encoded by PyMySQL: refused, nothing sent."""
    conn, _cursor = _mysql()
    with pytest.raises(StatementError, match='lone surrogate'):
        _run(conn, 'SELECT $1 AS a', ['\ud800'])
    assert conn.sent == []


def test_mysql_a_value_that_would_form_a_second_statement_is_refused():
    """A driver whose quoting failed yields text that is not one statement; nothing is sent."""
    conn, _cursor = _mysql(quote=lambda value: f"'{value}'")
    with pytest.raises(StatementError):
        _run(conn, 'SELECT $1', ["x'; DROP TABLE t; SELECT '"])
    assert conn.sent == []


def test_mysql_through_another_driver_is_refused():
    """Only PyMySQL's quoting was checked: a statement with params through another driver is refused."""
    conn, cursor = _mysql(driver='mysqldb')
    with pytest.raises(StatementError, match='pymysql'):
        _run(conn, 'SELECT $1', ['x'])
    assert cursor.mogrified == [] and conn.sent == []


def test_mysql_wire_reread_counts_statements():
    """The re-read of the sent text refuses a second statement, in the session's escaping."""
    one_wire_statement("SELECT 'x\\'; DROP', 1", 'mysql', 'select', backslash_escapes=True)
    with pytest.raises(StatementError, match='2 statements'):
        one_wire_statement("SELECT 'x'; DROP TABLE t; -- '", 'mysql', 'select', backslash_escapes=True)


# ---------------------------------------------------------------------------
# ClickHouse
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql,driver_text',
    [
        ("SELECT 'it''s $1', $1", "SELECT 'it''s $1', %(p1)s"),
        ("SELECT 'it\\'s $1', $1", "SELECT 'it\\'s $1', %(p1)s"),
        ('SELECT "a\\"$1", $1', 'SELECT "a\\"$1", %(p1)s'),
        ('SELECT `a``$1`, `b\\`$1`, $1', 'SELECT `a``$1`, `b\\`$1`, %(p1)s'),
        ('SELECT 1 # $2\n, $1', 'SELECT 1 # $2\n, %(p1)s'),
        ('SELECT 1 #! $2\n, $1', 'SELECT 1 #! $2\n, %(p1)s'),
        ('SELECT 1 -- $2\n, $1', 'SELECT 1 -- $2\n, %(p1)s'),
        ('SELECT 1--$2\n, $1', 'SELECT 1--$2\n, %(p1)s'),
        ('SELECT 1 // $2\n, $1', 'SELECT 1 // $2\n, %(p1)s'),
        ("SELECT 1 // it's\n, $1", "SELECT 1 // it's\n, %(p1)s"),
        ('SELECT $1 // ; 2\n', 'SELECT %(p1)s // ; 2\n'),
        ('SELECT /* $2 */ $1', 'SELECT /* $2 */ %(p1)s'),
        ('SELECT $$ $2 $$, $1', 'SELECT $$ $2 $$, %(p1)s'),
        ('SELECT $tag$ $2 $tag$, $1', 'SELECT $tag$ $2 $tag$, %(p1)s'),
        ('SELECT col$1, $1', 'SELECT col$1, %(p1)s'),
        ('SELECT t1.e5$1, $1', 'SELECT t1.e5$1, %(p1)s'),
        ('SELECT 1a.e5$1, $1', 'SELECT 1a.e5$1, %(p1)s'),
        ('SELECT 1_.e5$1, $1', 'SELECT 1_.e5$1, %(p1)s'),
        ("SELECT 'é $2', $1", "SELECT 'é $2', %(p1)s"),
        ("SELECT '50%', $1", "SELECT '50%%', %(p1)s"),
    ],
    ids=[
        'doubled-quote',
        'backslash-quote',
        'double-quoted-name',
        'backticks',
        'hash-comment',
        'shebang-comment',
        'dash-comment',
        'dash-dash-always-comment',
        'slash-slash-comment',
        'quote-in-slash-slash-comment',
        'semicolon-in-slash-slash-comment',
        'block-comment',
        'heredoc',
        'tagged-heredoc',
        'dollar-in-name',
        'dollar-in-qualified-name',
        'digit-led-qualifier',
        'underscore-ended-qualifier',
        'non-ascii-in-string',
        'percent',
    ],
)
def test_clickhouse_driver_text(sql, driver_text):
    """Only the $1 that is code becomes %(p1)s; every other % is doubled."""
    assert driver_sql(sql, ['v'], 'clickhouse') == (driver_text, {'p1': 'v'}, 'select')


@pytest.mark.parametrize(
    'sql,words',
    [
        ('SELECT $1; SELECT 2', '2 statements'),
        ('SELECT $1a', 'directly after a \\$n placeholder'),
        ('SELECT 1 #x, $1', '#'),
        ('SELECT /* /* $2 */ $1 */ 1', 'nest'),
        ('SELECT $a b$ x $a b$, $1', 'heredoc'),
        ('SELECT $x, $1', 'neither'),
        ('SELECT é, $1', 'non-ASCII'),
        ('SELECT 1$2, $1', 'digit'),
        ('SELECT 1.e5$1', 'follows a number'),
        # ClickHouse reads 1_0 and 0x1F before a . as numbers, unlike MySQL
        ('SELECT 1_0.e5$1', 'follows a number'),
        ('SELECT 0X1F.a$1', 'follows a number'),
        ("SELECT 'a, $1", 'never closed'),
        # A digit-leading heredoc tag reads as a $n placeholder: refused, naming the fix (CodeRabbit, #3745)
        ('SELECT $123$note$123$, $1', 'tag starts with a digit'),
    ],
    ids=[
        'chain',
        'placeholder-then-letters',
        'hash-without-space',
        'nested-comment',
        'odd-heredoc-tag',
        'lone-dollar',
        'non-ascii',
        'number-dollar',
        'dot-exponent-dollar',
        'underscore-number-dollar',
        'hex-number-dollar',
        'unclosed',
        'digit-heredoc-tag',
    ],
)
def test_clickhouse_refusals(sql, words):
    """Text whose placeholders or statements cannot be known for certain is refused, in words naming why."""
    with pytest.raises(StatementError, match=words):
        driver_sql(sql, ['v'], 'clickhouse')


@pytest.mark.parametrize('dialect', ['mysql', 'clickhouse'])
@pytest.mark.parametrize(
    'sql',
    ['SELECT 1.$1', 'SELECT $1.5', 'SELECT $1.$2', 'SELECT 1e-$1', 'SELECT 1.5E+$1', 'SELECT .5e-$1', 'SELECT t.$1'],
    ids=['dot-before', 'dot-after', 'dot-between', 'exponent-minus', 'exponent-plus', 'fraction-exponent', 'qualified'],
)
def test_a_placeholder_a_value_would_join_to_a_number_is_refused(dialect, sql):
    """Neither scanner reads numbers: 1.$1 with 5 would be 1 . 5 here and the number 1.5 on the server: refused."""
    with pytest.raises(StatementError, match="beside a number's"):
        driver_sql(sql, ['5', '6'], dialect)


@pytest.mark.parametrize('dialect', ['mysql', 'clickhouse'])
@pytest.mark.parametrize(
    'sql', ['SELECT 1. $1', 'SELECT $1 .5', 'SELECT 1e- $1', 'SELECT x1e-$1', 'SELECT size-$1', 'SELECT ($1).x']
)
def test_a_placeholder_kept_apart_from_a_number_passes(dialect, sql):
    """A space or a parenthesis keeps the value apart, and an e that ends a name is no exponent."""
    assert driver_sql(sql, ['5'], dialect).binds == {'p1': '5'}


def test_clickhouse_out_of_range_placeholder_keeps_its_words():
    """A placeholder past the end of params is refused with the words it always had."""
    with pytest.raises(ValueError, match=r'^placeholder \$2 out of range for 1 param\(s\)$'):
        driver_sql('SELECT $2', ['v'], 'clickhouse')


def test_clickhouse_sends_the_text_the_driver_made():
    """The value is filled in by clickhouse-driver's substitute_params, and that text, re-read, is what is sent."""
    conn, client = _clickhouse()
    _run(conn, "SELECT ':b1' AS a WHERE $1 = '50%'", ["x'; DROP TABLE t; --"])
    assert client.substituted == [("SELECT ':b1' AS a WHERE %(p1)s = '50%%'", {'p1': "x'; DROP TABLE t; --"})]
    # Through do_execute, whose context carries the per-query settings (CodeRabbit, #3745): the driver's % formatting
    # against the empty dict gives back exactly the checked text. Before: sent with no_parameters, settings lost
    checked = "SELECT ':b1' AS a WHERE 'x\\'; DROP TABLE t; --' = '50%'"
    assert conn.sent == [(checked.replace('%', '%%'), None, None)]
    assert conn.sent[0][0] % {} == checked


def test_clickhouse_a_value_that_would_form_a_second_statement_is_refused():
    """A driver whose quoting failed yields two statements; nothing is sent."""
    conn, _client = _clickhouse(quote=lambda value: f"'{value}'")
    with pytest.raises(StatementError, match='2 statements'):
        _run(conn, 'SELECT $1', ["x'; DROP TABLE t; --"])
    assert conn.sent == []


def test_clickhouse_a_value_that_joins_the_text_beside_it_is_refused():
    """clickhouse-driver writes -1 unpadded, so x-$1 is x--1, and -- comments out the owner filter: refused.

    The same statement with a space after the minus keeps the value apart and is sent.
    """
    conn, client = _clickhouse()
    with pytest.raises(StatementError, match='joined the text'):
        _run(conn, NEGATIVE_AFTER_MINUS, [-1])
    assert client.substituted and conn.sent == []
    _run(conn, "SELECT * FROM t WHERE x - $1 > 5 AND owner = 'me'", [-1])
    assert conn.sent == [_sent(conn, "SELECT * FROM t WHERE x - -1 > 5 AND owner = 'me'")]


def test_clickhouse_server_side_params_are_refused():
    """A client that sends params to the server fills nothing in; that path is not read, so it is refused."""
    conn, client = _clickhouse(server_side_params=True)
    with pytest.raises(StatementError, match='server'):
        _run(conn, 'SELECT $1', ['x'])
    assert client.substituted == [] and conn.sent == []


@pytest.mark.parametrize('params', [None, ['unused']], ids=['no-params', 'no-real-placeholder'])
def test_clickhouse_server_side_params_refuse_the_text_sent_as_written(params):
    """A client that sends params to the server formats nothing, so the doubled % would reach the server as %%:
    refused, as the bound path refuses it, and nothing is sent. The default client sends it (the cases above).

    Before (CodeRabbit round 2, #3745): sent, and SELECT '50%' answered 50%%.
    """
    conn, client = _clickhouse(server_side_params=True)
    with pytest.raises(StatementError, match='server_side_params'):
        _run(conn, "SELECT '50%' AS label", params)
    assert client.substituted == [] and conn.sent == []


class _RecordingClickHouseClient(ClickHouseClient):
    """clickhouse-driver's own Client up to the socket: what its execute would send, with the query's settings.

    ``execute`` does what ``Client.execute`` and ``process_ordinary_query`` do before the wire (the settings made
    the query's by ``make_query_settings``, the params put in by ``substitute_params``), records the text and the
    settings, and answers one row. Nothing connects.
    """

    def __init__(self, **settings):
        """A client of localhost that never connects; ``settings`` are its own (``server_side_params``)."""
        super().__init__('localhost', settings=settings)
        self.wire = []

    def execute(self, query, params=None, with_column_types=False, settings=None, **kwargs):
        """Record the text and settings the server would get; the dialect's own questions get their answers."""
        self.make_query_settings(settings)
        if params is not None:
            query = self.substitute_params(query, params, self.connection.context)
        self.wire.append((query, dict(self.connection.context.settings)))
        if 'version()' in query:
            return [('23.8.1.1',)], [('version()', 'String')]
        if 'currentDatabase()' in query:
            return [('default',)], [('currentDatabase()', 'String')]
        return [('50%',)], [('label', 'String')]

    def disconnect(self):
        """Nothing is connected."""


def _clickhouse_engine(**settings):
    """A clickhouse+native engine on clickhouse-sqlalchemy's own connector and cursor, its transport recording."""
    raw = clickhouse_connector.Connection('clickhouse://localhost/default')
    raw.transport = _RecordingClickHouseClient(**settings)
    return create_engine('clickhouse+native://localhost/default', creator=lambda: raw), raw.transport


def test_clickhouse_text_and_settings_reach_clickhouse_drivers_transport():
    """Through the pinned dialect and its native cursor: a statement holding % reaches clickhouse-driver's Client
    as written, with the per-query readonly and max_execution_time the read-only block sets, no live server needed.

    The stand-in cases above apply % {} themselves; this one fails if the connector stops passing the execution
    context or the empty params on (CodeRabbit round 2, #3745).
    """
    engine, client = _clickhouse_engine()
    try:
        with engine.connect() as conn:
            conn.execution_options(settings={'readonly': 1, 'max_execution_time': 2})
            shaped = _run(conn, "SELECT '50%' AS label", None)
    finally:
        engine.dispose()
    assert shaped == {'rows': [{'label': '50%'}], 'affected_rows': 0}
    [(query, settings)] = [sent for sent in client.wire if 'label' in sent[0]]
    assert query == "SELECT '50%' AS label"
    assert settings['readonly'] == 1 and settings['max_execution_time'] == 2


def test_clickhouse_server_side_params_are_read_from_clickhouse_drivers_client():
    """The refusal reads the real Client's own setting through the native connector: nothing reaches its transport."""
    engine, client = _clickhouse_engine(server_side_params=True)
    try:
        with engine.connect() as conn:
            with pytest.raises(StatementError, match='server_side_params'):
                _run(conn, "SELECT '50%' AS label", None)
    finally:
        engine.dispose()
    assert [sent for sent in client.wire if 'label' in sent[0]] == []


# ---------------------------------------------------------------------------
# The real drivers' own quoting (imported at the top: a missing driver fails the run)
# ---------------------------------------------------------------------------

#: A text value holding a quote and a backslash.
TRICKY_TEXT = "it's \\ here"


def _psycopg2_adapt():
    """psycopg2's own quoting of one value: ``adapt(value).getquoted()``, with no connection.

    With no connection psycopg2 does not know the session's standard_conforming_strings, so it doubles a backslash
    (a connection's mogrify with the setting on would not); quotes are doubled either way.
    """
    return lambda value: psycopg2_extensions.adapt(value).getquoted().decode('utf-8')


@pytest.mark.parametrize(
    'sql,value,wire',
    [
        ('SELECT $1 AS a', -1, 'SELECT  -1 AS a'),
        ('SELECT $1 AS a', [1, -2], 'SELECT ARRAY[1, -2] AS a'),
        ('SELECT $1 AS a', TRICKY_TEXT, None),
        (NEGATIVE_AFTER_MINUS, -1, "SELECT * FROM t WHERE x- -1 > 5 AND owner = 'me'"),
    ],
    ids=['negative', 'list', 'quote-and-backslash', 'negative-after-minus'],
)
def test_postgres_with_psycopg2s_own_quoting(sql, value, wire):
    """psycopg2's adapt quotes the value; the text sent is the node's with that text in place, and it passes."""
    quote = _psycopg2_adapt()
    conn, _cursor = _postgres(quote=quote)
    _run(conn, sql, [value])
    assert conn.sent == [(wire or sql.replace('$1', quote(value)), None, SENT_AS_WRITTEN)]
    if value == TRICKY_TEXT:
        assert "''" in conn.sent[0][0]


def test_postgres_psycopg2_cannot_quote_a_dict_and_nothing_is_sent(monkeypatch):
    """psycopg2 has no quoting for a dict (without Json or hstore registered): the driver refuses it and nothing is sent.

    The error comes as SQLAlchemy raises a driver's, the driver's own in ``.orig``, so the node formats it as every
    other database failure ('SQL execution failed: ...'). Before (CodeRabbit, #3745): mogrify runs on the raw cursor,
    out of SQLAlchemy's sight, and the bare psycopg2 error reached the caller unformatted and unlogged.
    """
    # register_hstore adapts every dict process-wide, whatever connection it is given; a test before this one
    # on the same worker (a door connection to a database with hstore) may have called it
    monkeypatch.delitem(psycopg2_extensions.adapters, (dict, psycopg2_extensions.ISQLQuote), raising=False)
    conn, _cursor = _postgres(quote=_psycopg2_adapt())
    with pytest.raises(SQLAlchemyError) as caught:
        _run(conn, 'SELECT $1 AS a', [{'k': 1}])
    assert isinstance(caught.value.orig, psycopg2.ProgrammingError)
    assert _isDbFailure(caught.value)
    assert conn.sent == []


def _pymysql_connection(backslash=True, client_charset='utf8mb4', sql_mode=None):
    """A real PyMySQL connection object that never connects, answering as a server in the given session would.

    Its cursors are PyMySQL's own (their mogrify and quoting are the driver's), except that the one query the binding
    runs, the session read, is answered here with the client charset and the sql_mode; the status flags carry
    NO_BACKSLASH_ESCAPES as the server reports it.
    """
    if sql_mode is None:
        sql_mode = MYSQL_DEFAULT_MODE + ('' if backslash else ',NO_BACKSLASH_ESCAPES')

    class _SessionCursor(pymysql.cursors.Cursor):
        """PyMySQL's cursor; the session read is answered as the server would answer it."""

        def execute(self, query, args=None):
            """Answer the session read; nothing else is ever run on it here."""
            assert query == 'SELECT @@SESSION.character_set_client, @@SESSION.sql_mode'
            self.session = (client_charset, sql_mode)
            return 1

        def fetchone(self):
            """The session read's one row."""
            return self.session

    raw = pymysql.connections.Connection(defer_connect=True, cursorclass=_SessionCursor)
    raw.server_status = 2 if backslash else 2 | 512
    return _Conn('mysql', 'pymysql', raw)


#: A value whose quote PyMySQL escapes with a backslash: '中\'' in UTF-8 ends E4 B8 AD 5C, and gbk (big5, sjis,
#: cp932 and gb18030 alike) reads AD 5C as one character, so a gbk session loses the backslash and the quote ends the
#: string, leaving OR 1=1 as code.
GBK_ATTACK = "中' OR 1=1 #"
GBK_SQL = "SELECT * FROM t WHERE owner = 'me' AND name = $1"


def test_the_gbk_attack_eats_the_backslash():
    """What the refusal is for: PyMySQL's quoting of the value, read as gbk bytes, has lost its escaping backslash."""
    wire = _pymysql_connection().connection.dbapi_connection.escape(GBK_ATTACK)
    assert wire == "'中\\' OR 1=1 #'"
    assert '\\' not in wire.encode('utf-8').decode('gbk', 'replace')


@pytest.mark.parametrize('client_charset', ['gbk', 'big5', 'sjis', 'cp932', 'gb18030', 'latin1'])
def test_mysql_a_session_reading_another_charset_is_refused(client_charset):
    """The session's character_set_client is read on the connection; anything but UTF-8 is refused, nothing sent.

    The driver encodes in utf8mb4 either way: the refusal follows what the session answered.
    """
    conn = _pymysql_connection(client_charset=client_charset)
    with pytest.raises(StatementError, match='character_set_client'):
        _run(conn, GBK_SQL, [GBK_ATTACK])
    assert conn.sent == []


def test_mysql_a_driver_error_reading_the_session_marks_the_connection_invalid():
    """The session read runs on the raw PyMySQL cursor, out of SQLAlchemy's sight, so a dropped connection's error is
    marked here: the pipe then replaces the connection, or reports its transaction lost, on its next call.

    Before (CodeRabbit, #3745): nothing marked it, and every later statement with params failed on the dead connection.
    The error comes as SQLAlchemy raises a driver's, so the node formats it as every other database failure.
    """
    conn, cursor = _mysql()
    lost = pymysql.err.OperationalError(2013, 'Lost connection to MySQL server during query')
    cursor.fails = lost
    with pytest.raises(SQLAlchemyError) as caught:
        _run(conn, 'SELECT $1', ['v'])
    assert caught.value.orig is lost and caught.value.connection_invalidated and _isDbFailure(caught.value)
    assert conn.invalidated_by is lost and conn.sent == []


def test_mysql_a_driver_error_reading_the_session_on_a_live_connection_keeps_it():
    """An interrupted session read (a KILL QUERY's 1317) leaves the connection working: it is not marked invalid, so
    the pipe's open transaction, and the writes already in it, stay; the error is formatted as a database failure.

    Before (CodeRabbit round 2, #3745): every driver error marked it, and the transaction was rolled back with it.
    """
    conn, cursor = _mysql()
    interrupted = pymysql.err.OperationalError(1317, 'Query execution was interrupted')
    cursor.fails = interrupted
    with pytest.raises(SQLAlchemyError) as caught:
        _run(conn, 'SELECT $1', ['v'])
    assert caught.value.orig is interrupted and not caught.value.connection_invalidated
    assert _isDbFailure(caught.value)
    assert conn.invalidated_by is None and conn.sent == []


# ---------------------------------------------------------------------------
# MySQL: the session read is kept while nothing that could change the session ran
# ---------------------------------------------------------------------------


class _Result:
    """A PyMySQL result stand-in: PyMySQL makes a new one for every statement sent on the connection."""


class _KeptSession:
    """A PyMySQL stand-in whose every statement, the session read included, makes a new result, as PyMySQL's do.

    ``order`` records the session reads and the statements sent, in order; ``fails`` is raised by the next send.
    """

    def __init__(self, **kwargs):
        """A connection with no result yet, on server connection 7."""
        self.conn, self.cursor = _mysql(**kwargs)
        self.raw = self.conn.connection.dbapi_connection
        self.raw._result, self.raw.server_thread_id = None, (7,)
        self.order = []
        self.fails = None
        read, send = self.cursor.execute, self.conn.exec_driver_sql

        def reading(query):
            """The session read: recorded, and its result made."""
            self.order.append(('read', query))
            read(query)
            self.raw._result = _Result()

        def sending(statement, parameters=None, execution_options=None):
            """A statement: recorded, and its result made (none for one that fails)."""
            self.order.append(('sent', statement))
            if self.fails is not None:
                self.raw._result = None
                raise self.fails
            answer = send(statement, parameters, execution_options)
            self.raw._result = _Result()
            return answer

        self.cursor.execute, self.conn.exec_driver_sql = reading, sending

    def reads(self, sql='SELECT $1', params=(1,)):
        """Whether a bound statement sent now is preceded by the session read."""
        self.order.clear()
        _run(self.conn, sql, list(params))
        return self.order[0] == ('read', _MYSQL_SESSION_QUERY)


def test_mysql_a_bound_statement_after_one_that_cannot_change_the_session_sees_its_row_count():
    # Failing first: the session read ran before every bound statement, so ROW_COUNT() and the warnings a bound
    # statement read described that read, never the node's statement before it
    session = _KeptSession()
    _run(session.conn, 'INSERT INTO t (v) VALUES ($1)', ['a'])
    _run(session.conn, 'INSERT INTO log (n, tag) VALUES (ROW_COUNT(), $1)', ['b'])
    _run(session.conn, 'SHOW WARNINGS', None)
    _run(session.conn, 'SELECT ROW_COUNT(), $1', [7])
    assert session.order == [
        ('read', _MYSQL_SESSION_QUERY),
        ('sent', "INSERT INTO t (v) VALUES ('a')"),
        ('sent', "INSERT INTO log (n, tag) VALUES (ROW_COUNT(), 'b')"),
        ('sent', 'SHOW WARNINGS'),
        ('sent', 'SELECT ROW_COUNT(), 7'),
    ]


@pytest.mark.parametrize(
    'between',
    [
        'SET NAMES utf8mb4',
        "SET SESSION sql_mode = 'ANSI_QUOTES'",
        'SET STATEMENT max_statement_time = 1 FOR SELECT 1',
        'USE other',
        'CALL p()',
        'EXECUTE s',
        'DO 1',
        'SELECT 1; SELECT 2',
        # A versioned comment the server runs: its first word outside the comment is the INSERT() function
        '/*!40101 SET NAMES gbk, @x = */ insert(1, 1, 1, 2)',
        'SELECT /*+ SET_VAR(sql_mode = ANSI_QUOTES) */ 1',
    ],
)
def test_mysql_a_statement_that_can_change_the_session_has_it_read_again(between):
    session = _KeptSession()
    assert session.reads()
    assert not session.reads()
    _run(session.conn, between, None)
    assert session.reads()
    # The mutation pair: a statement that cannot change it keeps it
    _run(session.conn, 'SELECT 1', None)
    assert not session.reads()


def test_mysql_the_session_is_read_again_after_another_path_a_reconnect_a_new_charset_or_a_failure():
    session = _KeptSession()
    assert session.reads() and not session.reads()
    # A statement sent by any other path (the read path's own SET, SQLAlchemy's): PyMySQL's result is another one
    session.raw._result = _Result()
    assert session.reads()
    # A reconnect: another server connection
    session.raw.server_thread_id = (8,)
    assert session.reads()
    # Another connection charset (still UTF-8)
    session.raw.charset = 'utf8mb3'
    assert session.reads()
    # A statement that failed
    session.fails = RuntimeError('Lost connection to MySQL server during query')
    with pytest.raises(RuntimeError):
        _run(session.conn, 'SELECT 1', None)
    session.fails = None
    assert session.reads()
    # A refused binding, which sends nothing
    with pytest.raises(StatementError):
        _run(session.conn, 'SELECT $2', [1])
    assert session.reads()


def test_mysql_a_session_moved_off_utf8_is_still_refused_with_the_read_kept_before():
    # The point of the read: a SET NAMES gbk drops what was kept, so the gbk session is read and refused
    session = _KeptSession()
    assert session.reads()
    session.cursor.row = ('gbk', MYSQL_DEFAULT_MODE)
    _run(session.conn, 'SET NAMES gbk', None)
    with pytest.raises(StatementError, match='character_set_client'):
        _run(session.conn, GBK_SQL, [GBK_ATTACK])
    assert session.order[-1] == ('read', _MYSQL_SESSION_QUERY)
    # PyMySQL's own NO_BACKSLASH_ESCAPES flag is checked on every statement, kept or read
    session = _KeptSession()
    assert session.reads()
    session.raw.server_status |= 512
    with pytest.raises(StatementError, match='NO_BACKSLASH_ESCAPES'):
        _run(session.conn, 'SELECT $1', ['v'])
    session.raw.server_status &= ~512
    assert session.reads()


def test_mysql_a_session_refusal_leaves_the_connection_in_use():
    """A refusal (the session reads another charset) is no broken connection: it and its transaction stay usable."""
    conn, _cursor = _mysql(client_charset='gbk')
    with pytest.raises(StatementError, match='character_set_client'):
        _run(conn, 'SELECT $1', ['v'])
    assert conn.invalidated_by is None


@pytest.mark.parametrize('client_charset', ['utf8mb4', 'utf8mb3', 'utf8', 'UTF8MB4'])
def test_mysql_a_utf8_session_sends_the_value_inside_its_string(client_charset):
    """On a UTF-8 session the backslash escapes the quote, so the value stays one string, and it is sent."""
    conn = _pymysql_connection(client_charset=client_charset)
    _run(conn, GBK_SQL, [GBK_ATTACK])
    assert conn.sent == [("SELECT * FROM t WHERE owner = 'me' AND name = '中\\' OR 1=1 #'", None, SENT_AS_WRITTEN)]


def test_mysql_the_session_is_read_for_every_bound_statement():
    """With nothing kept (no PyMySQL result to keep the read by), the session is read for each bound statement."""
    conn, cursor = _mysql()
    _run(conn, 'SELECT $1', ['a'])
    cursor.row = ('gbk', MYSQL_DEFAULT_MODE)
    with pytest.raises(StatementError, match='character_set_client'):
        _run(conn, 'SELECT $1', ['b'])
    assert cursor.executed == ['SELECT @@SESSION.character_set_client, @@SESSION.sql_mode'] * 2
    assert [statement for statement, _params, _options in conn.sent] == ["SELECT 'a'"]


def test_mysql_a_bound_statement_follows_the_session_read_and_an_unbound_one_goes_alone():
    """What reaches the session, in order: a bound statement right after the session read; an unbound one alone.

    So a bound statement the session read precedes cannot see ROW_COUNT() or the warnings of the statement before
    it (the session read is the statement before it; the binding keeps the read, so only the first bound statement after
    one that could change the session is preceded by it), an unbound one can, and the affected-row count returned
    is the statement's own.
    """
    conn, cursor = _mysql()
    order = []
    read, send = cursor.execute, conn.exec_driver_sql

    def reading(query):
        """Record the session read where it lands."""
        order.append(('read', query))
        return read(query)

    def sending(statement, parameters=None, execution_options=None):
        """Record the statement where it lands."""
        order.append(('sent', statement))
        return send(statement, parameters, execution_options)

    cursor.execute, conn.exec_driver_sql = reading, sending

    # Bound: the session read, then the statement; its count is its own result's
    shaped = _run(conn, 'INSERT INTO t (v) VALUES ($1)', ['x'])
    assert order == [('read', _MYSQL_SESSION_QUERY), ('sent', "INSERT INTO t (v) VALUES ('x')")]
    assert shaped == {'rows': [], 'affected_rows': 1}

    # Unbound: only the statement itself, so it reads the session state the statement before it left
    order.clear()
    _run(conn, 'SELECT ROW_COUNT()', None)
    assert order == [('sent', 'SELECT ROW_COUNT()')]


def test_mysql_a_driver_encoding_in_another_charset_is_refused():
    """PyMySQL encodes in its connection charset; only UTF-8 is checked, so another is refused before any read."""
    conn, cursor = _mysql()
    conn.connection.dbapi_connection.charset = 'gbk'
    with pytest.raises(StatementError, match='encodes in gbk'):
        _run(conn, 'SELECT $1', ['a'])
    assert cursor.executed == [] and conn.sent == []


def test_mysql_a_sql_mode_the_driver_does_not_quote_for_is_refused():
    """PyMySQL quotes by its status flag; a sql_mode that says otherwise leaves the quoting unknown: refused."""
    conn, _cursor = _mysql(sql_mode=MYSQL_DEFAULT_MODE + ',NO_BACKSLASH_ESCAPES')
    with pytest.raises(StatementError, match='disagree'):
        _run(conn, 'SELECT $1', ['a'])
    assert conn.sent == []


def test_mysql_the_real_sql_mode_decides_ansi_quotes():
    """The session's own ANSI_QUOTES is read, not guessed both ways.

    A double-quoted run ending in a backslash is a name with ANSI_QUOTES, and an unclosed string without it.
    """
    sql = 'SELECT "a\\", $1'
    conn = _pymysql_connection(sql_mode=MYSQL_DEFAULT_MODE + ',ANSI_QUOTES')
    _run(conn, sql, ['v'])
    assert conn.sent == [(sql.replace('$1', "'v'"), None, SENT_AS_WRITTEN)]
    conn = _pymysql_connection()
    with pytest.raises(StatementError):
        _run(conn, sql, ['v'])
    assert conn.sent == []


def test_mysql_pymysql_escape_item_quotes_as_the_binding_expects():
    """PyMySQL's own escape_item: a negative number unpadded, a quote and a backslash backslash-escaped, no dict."""
    assert pymysql.converters.escape_item(-1, 'utf8') == '-1'
    assert pymysql.converters.escape_item(TRICKY_TEXT, 'utf8') == "'it\\'s \\\\ here'"
    with pytest.raises(TypeError):
        pymysql.converters.escape_item({'k': 1}, 'utf8')


@pytest.mark.parametrize(
    'sql,value,backslash,wire',
    [
        ('SELECT $1 AS a', -1, True, 'SELECT -1 AS a'),
        ('SELECT $1 AS a', [1, -2], True, 'SELECT (1,-2) AS a'),
        ('SELECT $1 AS a', TRICKY_TEXT, True, "SELECT 'it\\'s \\\\ here' AS a"),
        ('SELECT $1 AS a', TRICKY_TEXT, False, "SELECT 'it''s \\ here' AS a"),
        (NEGATIVE_AFTER_MINUS, -1, True, "SELECT * FROM t WHERE x--1 > 5 AND owner = 'me'"),
    ],
    ids=['negative', 'list', 'quote-and-backslash', 'quote-and-backslash-no-backslash-escapes', 'negative-after-minus'],
)
def test_mysql_with_pymysqls_own_mogrify(sql, value, backslash, wire):
    """A real PyMySQL cursor's mogrify fills the value in, in the session's escaping, and that text is sent."""
    conn = _pymysql_connection(backslash)
    _run(conn, sql, [value])
    assert conn.sent == [(wire, None, SENT_AS_WRITTEN)]


def test_mysql_pymysqls_own_quoting_of_a_bytes_value_with_high_bytes_is_sent():
    """A bytes value with bytes from 0x80 up binds through the real PyMySQL (X'..' from 1.2, the bytes before it)."""
    conn = _pymysql_connection()
    value = b"\xff\x00'x"
    _run(conn, 'SELECT $1 AS a', [value])
    assert conn.sent == [(f'SELECT {conn.connection.dbapi_connection.escape(value)} AS a', None, SENT_AS_WRITTEN)]


def test_mysql_pymysql_cannot_quote_a_dict_and_nothing_is_sent():
    """PyMySQL refuses a dict as a value: the driver's own error, and nothing is sent."""
    conn = _pymysql_connection()
    with pytest.raises(TypeError):
        _run(conn, 'SELECT $1 AS a', [{'k': 1}])
    assert conn.sent == []


def _clickhouse_escape():
    """clickhouse-driver's own client: ``substitute_params`` is ``query % escape_params(params, context)``."""

    class _Client(_ClickHouseClient):
        """The stand-in client, filling values in with clickhouse-driver's escape_params."""

        def substitute_params(self, query, params, context):
            """Exactly ``Client.substitute_params`` with client-side params."""
            (self.rendered if query == ONE_VALUE else self.substituted).append((query, params))
            return query % clickhouse_escape.escape_params(params, context)

    client = _Client()
    return _Conn('clickhouse', 'native', SimpleNamespace(transport=client)), client


@pytest.mark.parametrize(
    'sql,value,wire',
    [
        ('SELECT $1 AS a', -1, 'SELECT -1 AS a'),
        ('SELECT $1 AS a', [1, -2], 'SELECT [1, -2] AS a'),
        ('SELECT $1 AS a', {'k': 1}, "SELECT {'k': 1} AS a"),
        ('SELECT $1 AS a', TRICKY_TEXT, "SELECT 'it\\'s \\\\ here' AS a"),
    ],
    ids=['negative', 'list', 'dict', 'quote-and-backslash'],
)
def test_clickhouse_with_clickhouse_drivers_own_escaping(sql, value, wire):
    """clickhouse-driver's escape_params fills the value in, and that text, its tokens checked, is sent."""
    conn, _client = _clickhouse_escape()
    _run(conn, sql, [value])
    assert conn.sent == [_sent(conn, wire)]


def test_clickhouse_drivers_own_escaping_of_a_negative_after_a_minus_is_refused():
    """With clickhouse-driver's own escaping, x-$1 with -1 is x--1, a comment: refused, nothing sent."""
    conn, _client = _clickhouse_escape()
    with pytest.raises(StatementError, match='joined the text'):
        _run(conn, NEGATIVE_AFTER_MINUS, [-1])
    assert conn.sent == []


# ---------------------------------------------------------------------------
# SQLite: real binding on a real database
# ---------------------------------------------------------------------------


def test_sqlite_binds_for_real():
    """SQLite gets ? and a tuple: the value is never part of the text, and :b1 and % in literals stay literal."""
    engine = create_engine('sqlite://')
    sent = []
    event.listen(
        engine,
        'before_cursor_execute',
        lambda conn, cursor, statement, parameters, *rest: sent.append((statement, parameters)),
    )
    with engine.connect() as conn:
        shaped = _run(conn, "SELECT ':b1' AS a, '50%' AS b, $1 AS c", [PAYLOAD])
    assert shaped == {'rows': [{'a': ':b1', 'b': '50%', 'c': PAYLOAD}], 'affected_rows': 0}
    [(statement, parameters)] = sent
    assert '?' in statement and PAYLOAD not in statement and tuple(parameters) == (PAYLOAD,)


# ---------------------------------------------------------------------------
# Other dialects
# ---------------------------------------------------------------------------


def test_another_dialect_refuses_params_and_sends_without():
    """A dialect with no checked binding refuses a statement with params; without params it is sent as written."""
    conn = _Conn('oracle', 'oracledb', SimpleNamespace())
    with pytest.raises(StatementError, match='oracle'):
        _run(conn, 'SELECT :1 FROM dual WHERE x = $1', ['x'])
    assert conn.sent == []
    _run(conn, 'SELECT 1 FROM dual', None)
    assert conn.sent == [('SELECT 1 FROM dual', None, SENT_AS_WRITTEN)]


# ---------------------------------------------------------------------------
# Live MySQL: what a statement sees of the one before it (RR_TEST_MYSQL_DSN)
# ---------------------------------------------------------------------------


@pytest.fixture
def live_mysql():
    """An engine on the MySQL or MariaDB server ``RR_TEST_MYSQL_DSN`` names, and a scratch table on it."""
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN (mysql+pymysql://...) to run against a live MySQL or MariaDB server')
    engine = create_engine(dsn, poolclass=NullPool)
    table = f'rr_binds_{uuid4().hex[:12]}'
    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE TABLE {table} (v varchar(20))')
    try:
        yield engine, table
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE IF EXISTS {table}')
        engine.dispose()


def test_live_mysql_row_count_reads_as_documented(live_mysql):
    """ROW_COUNT() after a statement, as _mysql_session's docstring and the db_mysql README say it reads.

    Inside a transaction opened with begin, a statement sees the statement before it, bound or not, as the session
    read is kept; only the first bound statement after one that could change the session (a SET) sees the
    session read instead (a SELECT, so -1). Outside a transaction each statement is committed on its own, so the
    next call does not see the last one's count. The affected-row count returned is always the statement's own.
    """
    engine, table = live_mysql
    pipe = PipeConnection(engine)
    try:
        # Inside a transaction: a bound INSERT's own count, then an unbound SELECT ROW_COUNT() reads it
        pipe.begin()
        inserted = pipe.execute(f'INSERT INTO {table} (v) VALUES ($1), ($2)', ['a', 'b'], 'array', 10)
        assert inserted['affected_rows'] == 2
        assert pipe.execute('SELECT ROW_COUNT()', None, 'array', 10)['rows'] == [[2]]

        # A bound statement right after a bound INSERT sees the INSERT (failing first: it saw the session read, -1)
        inserted = pipe.execute(f'INSERT INTO {table} (v) VALUES ($1)', ['c'], 'array', 10)
        assert inserted['affected_rows'] == 1
        assert pipe.execute('SELECT ROW_COUNT(), $1', [7], 'array', 10)['rows'] == [[1, 7]]
        # The mutation pair: after a SET the session is read again, and the bound statement sees that read
        pipe.execute('SET NAMES utf8mb4', None, 'array', 10)
        assert pipe.execute('SELECT ROW_COUNT(), $1', [7], 'array', 10)['rows'] == [[-1, 7]]
        pipe.finish(commit=False)

        # Outside a transaction: the INSERT is committed on its own, so the next call does not see its count
        inserted = pipe.execute(f'INSERT INTO {table} (v) VALUES ($1), ($2)', ['d', 'e'], 'array', 10)
        assert inserted['affected_rows'] == 2
        assert pipe.execute('SELECT ROW_COUNT()', None, 'array', 10)['rows'] != [[2]]
    finally:
        pipe.close()


# ---------------------------------------------------------------------------
# Live MySQL: the kept session read is the session's own after a routine, a trigger or a refused chain
# ---------------------------------------------------------------------------

#: A value whose quoting depends on the session's sql_mode: a backslash, then a quote. Read back whole only when
#: PyMySQL quoted it as the server reads it.
_KEPT_READ_VALUE = "a\\' OR 1=1 #b"

#: The sql_mode changes a routine or a trigger makes: added to the mode, or dropped from it. NO_BACKSLASH_ESCAPES is
#: mirrored in the server's status flag, ANSI_QUOTES in nothing the client sees, STRICT_TRANS_TABLES in neither and
#: decides nothing of the binding.
_KEPT_READ_MODE_CHANGES = [
    ('add', 'NO_BACKSLASH_ESCAPES'),
    ('add', 'ANSI_QUOTES'),
    ('drop', 'STRICT_TRANS_TABLES'),
    ('drop', 'NO_BACKSLASH_ESCAPES'),
    ('drop', 'ANSI_QUOTES'),
]


class SessionReadObserved(UserWarning):
    """What a live kept-read case met on this server (a refusal, or the routine ran): shown in the run's warnings."""


@pytest.fixture
def live_mysql_session():
    """
    One connection on ``RR_TEST_MYSQL_DSN``, its PyMySQL connection, and a unique prefix for what the test makes.

    Yields ``(conn, raw, prefix, made)``: the test appends ``(kind, name)`` to ``made`` (``FUNCTION``, ``TABLE``)
    for each object it creates; each is dropped at the end, on a connection of its own.
    """
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN (mysql+pymysql://...) to run against a live MySQL or MariaDB server')
    engine = create_engine(dsn, poolclass=NullPool)
    made = []
    conn = engine.connect()
    try:
        yield conn, conn.connection.dbapi_connection, f'rr_r477_{uuid4().hex[:10]}', made
    finally:
        conn.close()
        with engine.begin() as clean:
            for kind, name in reversed(made):
                clean.exec_driver_sql(f'DROP {kind} IF EXISTS {name}')
        engine.dispose()


def _r477_mode_expression(change, mode):
    """The SQL expression of the session's sql_mode with ``mode`` added or dropped."""
    if change == 'add':
        return f"CONCAT_WS(',', NULLIF(@@session.sql_mode, ''), '{mode}')"
    return f"TRIM(BOTH ',' FROM REPLACE(CONCAT(',', @@session.sql_mode, ','), ',{mode},', ','))"


def _r477_side(raw):
    """The session's sql_mode (as a set), character_set_client and character_set_connection, read on the side."""
    cursor = raw.cursor()
    try:
        cursor.execute('SELECT @@session.sql_mode, @@session.character_set_client, @@session.character_set_connection')
        mode, client, connection = cursor.fetchone()
    finally:
        cursor.close()
    modes = {part.strip().upper() for part in str(mode).split(',') if part.strip()}
    return modes, str(client).lower(), str(connection).lower()


def _r477_kept_now(conn, raw):
    """A bound statement, so the session read is kept as of a statement of the node's; asserted kept."""
    assert _run(conn, 'SELECT $1 AS v', [1])['rows'] == [{'v': 1}]
    assert _mysql_kept(raw) is not None


def _r477_then_bound(conn, raw):
    """
    What was kept right now, the next bound statement, and the session read on the side after it.

    Asserts that what was kept (when anything was) is the session's own: its NO_BACKSLASH_ESCAPES and ANSI_QUOTES
    as the session's sql_mode has them, and a UTF-8 character_set_client and character_set_connection. Asserts that
    the bound statement either read its value back whole, with the session's sql_mode, or was refused in the
    binding's words (the session and PyMySQL's flag disagree, or the session is not UTF-8): never a value read
    otherwise than it was quoted.

    Returns:
        ``(kept, seen)``: what was kept before the bound statement (None: dropped), and its row or refusal words.
    """
    kept = _mysql_kept(raw)
    try:
        seen = _run(conn, 'SELECT $1 AS v, @@session.sql_mode AS m', [_KEPT_READ_VALUE])['rows'][0]
    except StatementError as refused:
        seen = str(refused)
    modes, client, connection = _r477_side(raw)
    if kept is not None:
        assert kept == ('NO_BACKSLASH_ESCAPES' not in modes, 'ANSI_QUOTES' in modes), (kept, modes)
        assert client in _MYSQL_UTF8 and connection in _MYSQL_UTF8, (client, connection)
    if isinstance(seen, dict):
        assert seen['v'] == _KEPT_READ_VALUE, seen
        assert {part.strip().upper() for part in str(seen['m']).split(',') if part.strip()} == modes
    else:
        assert 'NO_BACKSLASH_ESCAPES' in seen or 'character_set_client' in seen, seen
    return kept, seen


def _r477_ran(conn, raw, sql, case):
    """
    Send ``sql`` (no params) through the node's path: True when it ran; False when the server refused it.

    A refusal drops what was kept, and is shown as an :class:`SessionReadObserved` warning naming ``case``.
    """
    try:
        _run(conn, sql, None)
    except SQLAlchemyError as refused:
        assert _mysql_kept(raw) is None
        warnings.warn(
            SessionReadObserved(f'{case}: the server refused it: {getattr(refused, "orig", refused)}'), stacklevel=2
        )
        return False
    return True


def _r477_created(conn, sql, case):
    """
    Create a routine or a trigger (``sql``): True when the server took it; False, with the refusal asserted a MySQL
    error and shown as an :class:`SessionReadObserved` warning naming ``case``, when it refused it.
    """
    try:
        exec_as_written(conn, sql)
    except SQLAlchemyError as refused:
        assert isinstance(getattr(refused, 'orig', None), pymysql.err.MySQLError), refused
        warnings.warn(SessionReadObserved(f'{case}: CREATE refused: {refused.orig}'), stacklevel=2)
        return False
    return True


def _r477_session_mode(conn, raw, change, mode):
    """For a ``drop`` case, put ``mode`` in the session first, so the routine has it to drop."""
    if change == 'drop' and mode != 'STRICT_TRANS_TABLES':
        _run(conn, f'SET SESSION sql_mode = {_r477_mode_expression("add", mode)}', None)


@pytest.mark.parametrize('change, mode', _KEPT_READ_MODE_CHANGES)
def test_live_mysql_a_function_that_sets_sql_mode_leaves_the_kept_read_true(live_mysql_session, change, mode):
    """
    A stored FUNCTION whose body SETs the session's sql_mode, called from a plain SELECT, then a bound statement.

    The SELECT keeps the session read; the function runs in its own stored sql_mode, which the server sets
    back when it returns. The case asserts the read kept is the session's own, and the bound statement reads its
    value back whole or is refused in the binding's words.
    """
    conn, raw, prefix, made = live_mysql_session
    function = f'{prefix}_f'
    made.append(('FUNCTION', function))
    created = _r477_created(
        conn,
        f'CREATE FUNCTION {function}() RETURNS INT NOT DETERMINISTIC NO SQL '
        f'BEGIN SET SESSION sql_mode = {_r477_mode_expression(change, mode)}; RETURN 1; END',
        f'function {change} {mode}',
    )
    if not created:
        return
    _r477_session_mode(conn, raw, change, mode)
    _r477_kept_now(conn, raw)
    if _r477_ran(conn, raw, f'SELECT {function}()', f'function {change} {mode}'):
        kept, seen = _r477_then_bound(conn, raw)
        assert kept is not None
        warnings.warn(
            SessionReadObserved(f'function {change} {mode}: ran; the bound statement saw {seen!r}'), stacklevel=1
        )


@pytest.mark.parametrize('change, mode', _KEPT_READ_MODE_CHANGES)
def test_live_mysql_a_trigger_that_sets_sql_mode_leaves_the_kept_read_true(live_mysql_session, change, mode):
    """
    A TRIGGER whose body SETs the session's sql_mode, fired by a plain INSERT, then a bound statement.

    The INSERT keeps the session read; the trigger runs in its own stored sql_mode, set back when it ends.
    The same assertions as the function's case.
    """
    conn, raw, prefix, made = live_mysql_session
    table, trigger = f'{prefix}_t', f'{prefix}_trg'
    made.append(('TABLE', table))
    exec_as_written(conn, f'CREATE TABLE {table} (v INT)')
    created = _r477_created(
        conn,
        f'CREATE TRIGGER {trigger} BEFORE INSERT ON {table} FOR EACH ROW '
        f'SET SESSION sql_mode = {_r477_mode_expression(change, mode)}',
        f'trigger {change} {mode}',
    )
    if not created:
        return
    _r477_session_mode(conn, raw, change, mode)
    _r477_kept_now(conn, raw)
    if _r477_ran(conn, raw, f'INSERT INTO {table} (v) VALUES (1)', f'trigger {change} {mode}'):
        kept, seen = _r477_then_bound(conn, raw)
        assert kept is not None
        warnings.warn(
            SessionReadObserved(f'trigger {change} {mode}: ran; the bound statement saw {seen!r}'), stacklevel=1
        )


def test_live_mysql_a_chain_that_sets_sql_mode_is_refused_and_drops_the_kept_read(live_mysql_session):
    """
    ``SELECT 1; SET SESSION sql_mode = 'ANSI_QUOTES'`` sent through the node's path.

    The node's PyMySQL connection does not ask for CLIENT.MULTI_STATEMENTS, so the server refuses the chain as a
    syntax error: the session's sql_mode is unchanged and the kept read is dropped. Were multi-statements on, the
    chain's two statements alone would drop it (the read is kept past one statement only).
    """
    conn, raw, _prefix, _made = live_mysql_session
    multi = bool(raw.client_flag & pymysql.constants.CLIENT.MULTI_STATEMENTS)
    _r477_kept_now(conn, raw)
    before, _, _ = _r477_side(raw)
    _r477_kept_now(conn, raw)
    chain = "SELECT 1; SET SESSION sql_mode = 'ANSI_QUOTES'"
    if multi:
        _run(conn, chain, None)
    else:
        with pytest.raises(SQLAlchemyError) as refused:
            _run(conn, chain, None)
        assert refused.value.orig.args[0] == 1064, refused.value.orig
    assert _mysql_kept(raw) is None
    after, _, _ = _r477_side(raw)
    if not multi:
        assert after == before
    _r477_kept_now(conn, raw)
    _r477_then_bound(conn, raw)


@pytest.mark.parametrize('setting', ['SET NAMES gbk', 'SET character_set_client = gbk', 'SET CHARACTER SET gbk'])
def test_live_mysql_a_function_that_moves_the_charset_is_refused_or_set_back(live_mysql_session, setting):
    """
    A stored FUNCTION whose body moves the session off UTF-8, called from a plain SELECT, then a bound statement.

    Either the server refuses the function (at CREATE or at the call: the refusal is asserted, and a refused call
    drops the kept read), or it sets the routine's character_set_client back when it returns, so the kept read is
    still true: the bound statement's value comes back whole and the session is UTF-8, as asserted.
    """
    conn, raw, prefix, made = live_mysql_session
    function = f'{prefix}_f'
    made.append(('FUNCTION', function))
    created = _r477_created(
        conn,
        f'CREATE FUNCTION {function}() RETURNS INT NOT DETERMINISTIC NO SQL BEGIN {setting}; RETURN 1; END',
        f'function {setting}',
    )
    if not created:
        return
    _r477_kept_now(conn, raw)
    if _r477_ran(conn, raw, f'SELECT {function}()', f'function {setting}'):
        kept, seen = _r477_then_bound(conn, raw)
        assert kept is not None and isinstance(seen, dict), seen
        warnings.warn(SessionReadObserved(f'function {setting}: ran; the session stayed UTF-8'), stacklevel=1)


@pytest.mark.parametrize(
    'statement',
    [
        'SELECT {f}() INTO @rr_r477_v',
        'WITH c AS (SELECT {f}() AS v) SELECT v FROM c',
        'SELECT 1 FROM DUAL WHERE {f}() = 1',
    ],
)
@pytest.mark.parametrize('mode', ['ANSI_QUOTES', 'NO_BACKSLASH_ESCAPES'])
def test_live_mysql_other_kept_statements_that_call_a_function_leave_the_kept_read_true(
    live_mysql_session, statement, mode
):
    """
    ``SELECT ... INTO @var``, a ``WITH`` and a ``WHERE`` calling a function that adds a mode to sql_mode.

    Each is a statement the read is kept after (SELECT, WITH), each runs the function: the same assertions as
    the plain SELECT's case.
    """
    conn, raw, prefix, made = live_mysql_session
    function = f'{prefix}_f'
    made.append(('FUNCTION', function))
    created = _r477_created(
        conn,
        f'CREATE FUNCTION {function}() RETURNS INT NOT DETERMINISTIC NO SQL '
        f'BEGIN SET SESSION sql_mode = {_r477_mode_expression("add", mode)}; RETURN 1; END',
        f'{statement} {mode}',
    )
    if not created:
        return
    _r477_kept_now(conn, raw)
    if _r477_ran(conn, raw, statement.format(f=function), f'{statement} {mode}'):
        kept, _seen = _r477_then_bound(conn, raw)
        assert kept is not None
