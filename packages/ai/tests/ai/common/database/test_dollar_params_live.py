# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
"""The ``execute`` tool binds only the ``$n`` each database reads as a placeholder, on the real drivers (#3099).

``to_driver_sql`` decides where each ``$n`` is from the database's own lexer rules and the live server's quoting
modes, and the driver fills the values in. These tests run the statements on a real server; each skips when its
DSN is not set:

- ``RR_TEST_PG_DSN`` (PostgreSQL, psycopg2),
- ``RR_TEST_MYSQL_DSN`` (MySQL or MariaDB, ``mysql+pymysql://...``),
- ``RR_TEST_CLICKHOUSE_DSN`` (``clickhouse+native://...``).
"""

import os

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import ProgrammingError

from ai.common.database.tx_registry import to_driver_sql

_DSN_ENV = {'postgresql': 'RR_TEST_PG_DSN', 'mysql': 'RR_TEST_MYSQL_DSN', 'clickhouse': 'RR_TEST_CLICKHOUSE_DSN'}

# A value that closes the string the misread $1 would sit in, and adds a column: run as SQL, it changes the result
_CLOSES_THE_STRING = "x', 1 AS injected, 'y"
_CLOSES_THE_DOLLAR_QUOTE = '$é$, 1 AS injected, $é$'


@pytest.fixture(params=sorted(_DSN_ENV))
def engine(request):
    """Yield an engine on the live server of each database, skipping one whose DSN is not set.

    Args:
        request: pytest's ``request``; its ``param`` is the dialect.

    Yields:
        The engine.
    """
    dsn = os.environ.get(_DSN_ENV[request.param])
    if not dsn:
        pytest.skip(f'Set {_DSN_ENV[request.param]} to run against a live {request.param} server')
    live = create_engine(dsn)
    yield live
    live.dispose()


def _run(conn, sql, params):
    """Bind ``params`` into ``sql`` as the ``execute`` tool does and return the rows.

    Args:
        conn: The connection.
        sql: The statement.
        params: The values of ``$1``, ``$2``, ...

    Returns:
        The rows, as tuples.
    """
    statement, binds = to_driver_sql(conn, sql, params)
    return [tuple(row) for row in conn.exec_driver_sql(statement, binds).fetchall()]


def test_live_colons_percent_signs_and_a_value_reach_the_server_as_written(engine):
    """``:name`` and ``%`` in the text stay text, and ``$1`` gets its value, on each driver.

    Args:
        engine: The live engine.
    """
    with engine.connect() as conn:
        rows = _run(conn, "SELECT ':b1' AS a, 'a :x' AS b, '100%' AS c, $1 AS d", ['v'])

    assert rows == [(':b1', 'a :x', '100%', 'v')]


def test_live_a_value_cannot_close_the_string_a_dollar_number_sits_in(engine):
    """A ``$1`` inside a string is not bound, so a value that holds the closing quote stays a value.

    Args:
        engine: The live engine.
    """
    with engine.connect() as conn:
        if conn.dialect.name == 'postgresql':
            rows = _run(conn, 'SELECT $é$ costs $1 $é$ AS s, $1 AS v', [_CLOSES_THE_DOLLAR_QUOTE])
            assert rows == [(' costs $1 ', _CLOSES_THE_DOLLAR_QUOTE)]
        else:
            # MySQL and ClickHouse read the backslash as an escape: the string runs on past it
            rows = _run(conn, "SELECT 'a\\' , $1' AS s, $1 AS v", [_CLOSES_THE_STRING])
            assert rows == [("a' , $1", _CLOSES_THE_STRING)]


def test_live_a_value_does_not_join_the_text_beside_it(engine):
    """``-$1`` with ``-3`` is two minus signs, not ClickHouse's ``--`` comment, which would drop the rest of the line.

    Args:
        engine: The live engine.
    """
    with engine.connect() as conn:
        rows = _run(conn, 'SELECT 10 -$1, 7', [-3])

    assert rows == [(13, 7)]


def test_live_mysql_reads_two_minus_signs_before_a_value():
    """``5--$1`` is 5 minus minus the value; a space before the value would make ``-- `` a comment.

    With ``NO_BACKSLASH_ESCAPES`` pymysql sends a line break as it is, which would end such a comment.
    """
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN to run against a live MySQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn:
            conn.exec_driver_sql("SET SESSION sql_mode = CONCAT(@@SESSION.sql_mode, ',NO_BACKSLASH_ESCAPES')")
            number = _run(conn, 'SELECT 5--$1 AS a, 7 AS b', [3])
            text = _run(conn, 'SELECT 5--$1 AS a, 7 AS b', ['2\n, 1 AS injected, 1 AS c -- '])
            conn.invalidate()
    finally:
        live.dispose()
    assert number == [(8, 7)]
    assert text == [(7, 7)]


def test_live_postgresql_does_not_go_on_with_a_string_in_the_value():
    """``E'a'``, a line break and a value is a syntax error, not one string that the value's backslash could end."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn, pytest.raises(ProgrammingError, match='syntax error'):
            _run(conn, "SELECT E'a'\n$1 AS s, 2 AS t", ["\\' , 9 AS injected --"])
    finally:
        live.dispose()


def test_live_mysql_binds_nothing_into_a_versioned_comment_the_server_skips():
    """A value that holds ``*/`` cannot end a comment: one inside it is part of it, and MariaDB skips ``/*!80000``."""
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN to run against a live MySQL server')
    value = '*/ , 1 AS injected /*'
    live = create_engine(dsn)
    try:
        with live.connect() as conn:
            skipped = _run(conn, 'SELECT 1 AS a /*!999999 x /* y */ , $1 AS b */ , $1 AS c', [value])
            runs_on_mysql = _run(conn, 'SELECT 1 AS a /*!80000 , $1 AS b */', [value])
            mariadb = conn.dialect.is_mariadb
    finally:
        live.dispose()
    assert skipped == [(1, value)]
    assert runs_on_mysql == ([(1,)] if mariadb else [(1, value)])


def test_live_postgresql_casts_a_bound_value():
    """``$1::int`` reaches PostgreSQL as a value and a cast; ``text()`` used to drop the bind."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn:
            rows = _run(conn, 'SELECT $1::int + 1 AS n, col$1 FROM (SELECT 2 AS col$1) t', ['5'])
    finally:
        live.dispose()
    assert rows == [(6, 2)]


def test_live_postgresql_reads_standard_conforming_strings_from_the_connection():
    """With ``standard_conforming_strings`` off, a backslash escapes the quote, and the binder knows it at once.

    psycopg2 reports each change of the setting, so no query asks for it.
    """
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run against a live PostgreSQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn:
            conn.exec_driver_sql('SET standard_conforming_strings = off')
            rows = _run(conn, "SELECT 'x\\' , $1' AS s, $1 AS v", [_CLOSES_THE_STRING])
            conn.rollback()
    finally:
        live.dispose()
    assert rows == [("x' , $1", _CLOSES_THE_STRING)]


def test_live_mysql_reads_no_backslash_escapes_from_the_connection():
    """With ``NO_BACKSLASH_ESCAPES``, a backslash ends nothing, and pymysql's status flags tell the binder."""
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN to run against a live MySQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn:
            conn.exec_driver_sql("SET SESSION sql_mode = CONCAT(@@SESSION.sql_mode, ',NO_BACKSLASH_ESCAPES')")
            rows = _run(conn, "SELECT 'a\\' AS s, $1 AS v", ['w'])
            conn.invalidate()
    finally:
        live.dispose()
    assert rows == [('a\\', 'w')]


def test_live_mysql_refuses_a_reading_that_depends_on_ansi_quotes():
    """The protocol does not tell ``ANSI_QUOTES``; where ``"..."`` decides the placeholders, nothing is bound."""
    dsn = os.environ.get('RR_TEST_MYSQL_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_MYSQL_DSN to run against a live MySQL server')
    live = create_engine(dsn)
    try:
        with live.connect() as conn, pytest.raises(ValueError, match='ANSI_QUOTES'):
            to_driver_sql(conn, 'SELECT "a\\" , $1", $1', [1])
    finally:
        live.dispose()
