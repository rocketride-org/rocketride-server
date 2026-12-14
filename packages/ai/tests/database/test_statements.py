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
Tests for ai.common.database.statements: the one-statement scanner and its rules.

The scanner's counts are checked against the corpus
(:mod:`statement_corpus`), and, when ``RR_TEST_PG_DSN`` names a PostgreSQL
(a SQLAlchemy URL, the variable the store suites use), against what a live
server runs: every corpus input is sent as one simple query on a scratch
schema, and the statements the server ran (counted by the probe's sequence)
must equal the scanner's count.
"""

from __future__ import annotations

import ast
import base64
import os
import re
import time
import tracemalloc
from pathlib import Path
from uuid import uuid4

import pytest

from ai.common.database import statements
from ai.common.database.statements import (
    BOUND_SETTINGS,
    CLIENT_COPY_REFUSAL,
    MAX_STATEMENT_CHARS,
    QUERY_TEXT_FUNCTIONS,
    ROWS_CURSOR,
    ROWS_DECLARE,
    ROWS_FETCH,
    ROWS_NONE,
    ROWS_RETURNING,
    SESSION_ADVISORY_LOCKS,
    SETTINGS_UPDATE_REFUSAL,
    UNREAD_BODY_REFUSAL,
    StatementError,
    chunk_columns,
    chunk_guard,
    chunked_query,
    declare_plan,
    declare_query,
    declare_statement,
    describe_statement,
    driver_sql,
    fetch_plan,
    fetch_statement,
    fetch_text,
    first_keyword,
    guarded_query,
    null_guard,
    one_statement,
    one_wire_statement,
    parse_statement,
    refuse_statement,
    returning_statement,
    row_route,
    statement_count,
    transaction_verb,
    wire_check_values,
)

from ..ai.linear_time import assert_linear_time
from .statement_corpus import BINDS, COUNTED, PAYLOAD, SQLITE, UNCOUNTED, UNREAD, UNTERMINATED, VALID, generated

# ==== Counts =================================================================


@pytest.mark.parametrize('name, sql, count', COUNTED + UNCOUNTED, ids=[case[0] for case in COUNTED + UNCOUNTED])
def test_the_scanner_counts_the_corpus_as_postgresql_does(name, sql, count):
    assert statement_count(sql) == count


def test_the_generated_mixes_count_as_they_were_built():
    mixes = generated()
    assert len(mixes) == 300
    wrong = [(sql, built, statement_count(sql)) for sql, built in mixes if statement_count(sql) != built]
    assert wrong == []


@pytest.mark.parametrize('name, sql', UNTERMINATED + UNREAD, ids=[case[0] for case in UNTERMINATED + UNREAD])
def test_text_the_scanner_does_not_fully_understand_is_refused(name, sql):
    with pytest.raises(StatementError):
        statement_count(sql)
    with pytest.raises(ValueError):
        one_statement(sql)


def test_text_that_is_not_a_string_is_refused():
    with pytest.raises(StatementError, match='text'):
        statement_count(b'SELECT 1')


def test_the_e_string_continuation_is_read_in_e_mode():
    # The hole a plain-mode continuation would open: PostgreSQL ends the string after \'' and runs what follows
    sql = "SELECT E'a'\n'\\''; DELETE FROM t; --'"
    assert statement_count(sql) == 2
    # The mutation pair: a plain continuation holds a backslash literally, and the same text is one statement
    assert statement_count("SELECT 'a'\n'\\''; DELETE FROM t; --'") == 1


def test_a_dollar_after_an_identifier_character_is_part_of_the_identifier():
    # a$b$ is one identifier: reading its $b$ as a dollar quote would hide the DELETE
    assert statement_count('SELECT 1 AS a$b$; DELETE FROM t; SELECT 1 AS c$b$') == 3
    assert statement_count('SELECT $b$; DELETE FROM t; $b$') == 1


# ==== One statement ============================================================


def test_one_statement_is_the_text_from_its_first_token_to_its_last():
    assert one_statement('  /* lead */ SELECT 1 /* inner */ + 2 ; -- done\n') == 'SELECT 1 /* inner */ + 2'
    assert one_statement(';; SELECT $q$;$q$;;') == 'SELECT $q$;$q$'


def test_more_than_one_statement_or_none_is_refused_in_words_naming_the_rule():
    with pytest.raises(StatementError, match='holds 2 statements; this door takes exactly one'):
        parse_statement('SELECT 1; SELECT 2')
    with pytest.raises(StatementError, match='holds no statement'):
        parse_statement('-- only a comment')
    with pytest.raises(StatementError, match='dialect'):
        parse_statement('SELECT 1', 'mysql')


def test_the_first_keywords_are_read_from_the_tokens():
    statement = parse_statement('/* c */ Rollback -- x\n Work To s')
    assert statement.words(3) == ('rollback', 'work', 'to')
    assert statement.first_keyword == 'rollback'
    # A quoted identifier is never a keyword
    assert parse_statement('"commit"').first_keyword == ''
    assert first_keyword('  /* a /* b */ c */ CREATE TABLE x (a int)') == 'create'
    assert first_keyword("SELECT 'unterminated") == 'select'
    assert first_keyword('/* unterminated') == ''


@pytest.mark.parametrize(
    'sql, route',
    [
        ('SELECT a FROM t', ROWS_CURSOR),
        ('WITH x AS (SELECT 1) SELECT * FROM x', ROWS_CURSOR),
        ('VALUES (1), (2)', ROWS_CURSOR),
        ('TABLE t', ROWS_CURSOR),
        ('SELECT "insert" FROM t', ROWS_CURSOR),
        ("SELECT 'update' FROM t", ROWS_CURSOR),
        # The keyword test once sent each to the plain cursor, which buffered the whole result
        ("(SELECT repeat('x', 1048576) FROM generate_series(1, 100000))", ROWS_CURSOR),
        ('(SELECT 1) UNION ALL (SELECT 2)', ROWS_CURSOR),
        ('SELECT 1 AS update FROM t', ROWS_CURSOR),
        ('SELECT g AS into FROM generate_series(1, 9) g', ROWS_CURSOR),
        ('SELECT t.into FROM t', ROWS_CURSOR),
        ('SELECT insert(g) FROM t', ROWS_CURSOR),
        ('SELECT a FROM t FOR UPDATE', ROWS_CURSOR),
        # A FETCH from the node's own cursor has a route of its own; MOVE returns no rows; EXECUTE, were it allowed
        # (EXECUTE_REFUSED), is sent as it is
        ('FETCH ALL FROM c', ROWS_FETCH),
        ('fetch 10 from c', ROWS_FETCH),
        ('MOVE ALL FROM c', ROWS_NONE),
        ('EXECUTE p', ROWS_NONE),
        ('WITH RECURSIVE c(x) AS (SELECT 1) SEARCH DEPTH FIRST BY x SET o SELECT * FROM c', ROWS_CURSOR),
        # DML: rows only through RETURNING, wrapped and LIMITed
        ('INSERT INTO t VALUES (1) RETURNING a', ROWS_RETURNING),
        ("INSERT INTO t SELECT g FROM generate_series(1, 100000) g RETURNING repeat('x', 1048576)", ROWS_RETURNING),
        ('UPDATE t SET a = 1 RETURNING *', ROWS_RETURNING),
        ('WITH s AS (SELECT 1) INSERT INTO t SELECT * FROM s RETURNING a', ROWS_RETURNING),
        ('WITH d AS (DELETE FROM t RETURNING a) SELECT a FROM d', ROWS_RETURNING),
        ('INSERT INTO t VALUES (1)', ROWS_NONE),
        ('DELETE FROM t WHERE a IN (SELECT a FROM u)', ROWS_NONE),
        ('WITH d AS (DELETE FROM t RETURNING *) INSERT INTO archive SELECT * FROM d', ROWS_NONE),
        # No rows by the grammar, or one row of a utility
        ('SELECT a INTO t2 FROM t', ROWS_NONE),
        ('CREATE TABLE t2 AS SELECT * FROM t', ROWS_NONE),
        ('SHOW search_path', ROWS_NONE),
        ('EXPLAIN ANALYZE INSERT INTO t VALUES (1) RETURNING a', ROWS_NONE),
        ('CALL p()', ROWS_NONE),
    ],
)
def test_a_statements_rows_are_read_by_construction(sql, route):
    assert row_route(parse_statement(sql)) == route


@pytest.mark.parametrize(
    'sql',
    [
        'FETCH c',
        'FETCH FROM c',
        'FETCH NEXT FROM c',
        'FETCH PRIOR IN c',
        'FETCH FIRST c',
        'FETCH LAST FROM c',
        'FETCH ABSOLUTE -3 FROM c',
        'FETCH RELATIVE 5 FROM c',
        'FETCH FORWARD FROM c',
        'FETCH BACKWARD FROM c',
    ],
)
def test_a_fetch_of_one_row_is_sent_as_it_is(sql):
    statement = parse_statement(sql)
    assert fetch_statement(statement, 26) is statement


@pytest.mark.parametrize(
    'sql, sent',
    [
        ('FETCH 10 FROM c', 'FETCH FORWARD 10 FROM c'),
        ('FETCH -10 FROM c', 'FETCH BACKWARD 10 FROM c'),
        ('FETCH +7 IN c', 'FETCH FORWARD 7 IN c'),
        ('FETCH FORWARD 5 FROM c', 'FETCH FORWARD 5 FROM c'),
        ('FETCH BACKWARD 5 FROM c', 'FETCH BACKWARD 5 FROM c'),
        ('FETCH FORWARD -5 FROM c', 'FETCH BACKWARD 5 FROM c'),
        ('FETCH BACKWARD -5 FROM c', 'FETCH FORWARD 5 FROM c'),
        ('FETCH 0x10 FROM c', 'FETCH FORWARD 16 FROM c'),
        ('FETCH 010 FROM c', 'FETCH FORWARD 10 FROM c'),
        # Held to the limit (the cap plus one): ALL in every direction, and a count past it
        ('FETCH ALL FROM c', 'FETCH FORWARD 26 FROM c'),
        ('FETCH FORWARD ALL FROM c', 'FETCH FORWARD 26 FROM c'),
        ('FETCH BACKWARD ALL FROM c', 'FETCH BACKWARD 26 FROM c'),
        ('FETCH 1_000_000 FROM c', 'FETCH FORWARD 26 FROM c'),
        ('fetch backward 99 /* c */ from "My Cursor"', 'FETCH BACKWARD 26 from "My Cursor"'),
        # A cursor named like a keyword, quoted: its name is never ALL
        ('FETCH ALL FROM "all"', 'FETCH FORWARD 26 FROM "all"'),
        ('FETCH 3 FROM "all"', 'FETCH FORWARD 3 FROM "all"'),
    ],
)
def test_a_fetch_count_or_all_is_held_to_the_limit(sql, sent):
    # Failing first: FETCH went through DECLARE, which cannot take it, so a node's own cursor was
    # refused; before the doors FETCH ALL was read whole
    assert fetch_statement(parse_statement(sql), 26).text == sent


def test_an_unclamped_fetch_count_would_be_sent_and_is_not():
    # The mutation pair: a count within the limit is kept, one past it is cut to it
    assert fetch_statement(parse_statement('FETCH 26 FROM c'), 26).text == 'FETCH FORWARD 26 FROM c'
    assert fetch_statement(parse_statement('FETCH 27 FROM c'), 26).text == 'FETCH FORWARD 26 FROM c'


@pytest.mark.parametrize('sql', ['FETCH 1.5 FROM c', 'FETCH 1e3 FROM c', 'FETCH FORWARD .5 FROM c'])
def test_a_fetch_count_that_is_no_whole_number_is_refused(sql):
    with pytest.raises(StatementError, match='whole number'):
        fetch_statement(parse_statement(sql), 26)


def test_execute_of_a_prepared_statement_is_refused_naming_what_to_send(monkeypatch):
    for read_path in (False, True):
        with pytest.raises(StatementError, match='send the statement itself') as caught:
            refuse_statement(parse_statement('EXECUTE p(1)'), read_path=read_path, in_transaction=False)
        assert 'EXECUTE' in str(caught.value) and 'pooler' in str(caught.value)
    # The mutation pair: with EXECUTE_REFUSED reversed it is taken, and sent as it is
    monkeypatch.setattr(statements, 'EXECUTE_REFUSED', False)
    refuse_statement(parse_statement('EXECUTE p(1)'), read_path=False, in_transaction=False)
    assert row_route(parse_statement('EXECUTE p(1)')) == ROWS_NONE


def test_the_returning_wrapper_bounds_its_bytes_on_the_server():
    # The LIMIT bounds rows only; the guard sends no row after the one whose running size passes the cap
    wrapped = returning_statement(
        parse_statement('INSERT INTO t VALUES ($1) RETURNING a'), 11, max_bytes=500, suffix='s1'
    )
    assert wrapped.text == (
        'WITH rr_returning_s1 AS (INSERT INTO t VALUES ($1) RETURNING a) SELECT * FROM (SELECT rr_q.*, '
        'pg_catalog.octet_length((rr_q.*)::pg_catalog.text) AS rr_row_s1, '
        'pg_catalog.sum(pg_catalog.octet_length((rr_q.*)::pg_catalog.text)) OVER (ROWS BETWEEN UNBOUNDED '
        'PRECEDING AND CURRENT ROW) AS rr_total_s1 FROM rr_returning_s1 AS rr_q) AS rr_g WHERE (rr_g.rr_total_s1 OPERATOR(pg_catalog.-) '
        'rr_g.rr_row_s1) OPERATOR(pg_catalog.<=) 500 LIMIT 11'
    )
    assert statement_count(wrapped.text) == 1 and driver_sql(wrapped, [7], 'postgresql')[1] == {'p1': 7}
    # The mutation pair: with no byte cap, rows only
    assert 'rr_total_' not in returning_statement(parse_statement('DELETE FROM t RETURNING a'), 11).text


def test_a_query_is_described_then_read_under_the_null_guard_its_order_and_placeholders_kept():
    statement = parse_statement('SELECT a, a FROM t WHERE b = $1 ORDER BY a')
    # The describe: the query's columns, LIMIT 0, so nothing of it runs
    assert (
        describe_statement(statement).text
        == 'SELECT * FROM (SELECT a, a FROM t WHERE b = $1 ORDER BY a) AS rr_q LIMIT 0'
    )
    size = (
        "COALESCE(pg_catalog.octet_length(pg_catalog.format('%s', rr_q.rr_1_s1))::pg_catalog.int8, 0) "
        'OPERATOR(pg_catalog.+) '
        "COALESCE(pg_catalog.octet_length(pg_catalog.format('%s', rr_q.rr_2_s1))::pg_catalog.int8, 0)"
    )
    inner = (
        f'SELECT rr_q.rr_1_s1, rr_q.rr_2_s1, ({size}) AS rr_row_s1 FROM (SELECT a, a FROM t WHERE b = $1 ORDER BY a) '
        'AS rr_q(rr_1_s1, rr_2_s1) OFFSET 0'
    )
    # Cumulative: from the row whose running size passes the cap on, NULLs and the flag; no WHERE
    assert guarded_query(statement, 2, cap=64, suffix='s1').text == (
        'SELECT CASE WHEN rr_total_s1 OPERATOR(pg_catalog.<=) 64 THEN rr_run_s1.rr_1_s1 END AS rr_1_s1, CASE WHEN '
        'rr_total_s1 OPERATOR(pg_catalog.<=) 64 THEN rr_run_s1.rr_2_s1 END AS rr_2_s1, (rr_total_s1 '
        'OPERATOR(pg_catalog.>) 64) AS rr_over_s1 FROM (SELECT rr_sized_s1.*, '
        'pg_catalog.sum(rr_row_s1) OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS rr_total_s1 FROM '
        f'({inner}) AS rr_sized_s1) AS rr_run_s1'
    )
    # Paging: a row alone past the cap as NULLs and the flag; the sizes of the next 500 and 50 rows (sliding sums)
    assert guarded_query(statement, 2, cap=64, suffix='s1', ahead=500).text == (
        'SELECT CASE WHEN rr_row_s1 OPERATOR(pg_catalog.<=) 64 THEN rr_sized_s1.rr_1_s1 END AS rr_1_s1, CASE WHEN '
        'rr_row_s1 OPERATOR(pg_catalog.<=) 64 THEN rr_sized_s1.rr_2_s1 END AS rr_2_s1, (rr_row_s1 '
        'OPERATOR(pg_catalog.>) 64) AS rr_over_s1, COALESCE(pg_catalog.sum(rr_row_s1) OVER '
        '(ROWS BETWEEN 1 FOLLOWING AND 500 FOLLOWING), 0) AS rr_ahead_s1, COALESCE(pg_catalog.sum(rr_row_s1) OVER '
        f'(ROWS BETWEEN 1 FOLLOWING AND 50 FOLLOWING), 0) AS rr_near_s1 FROM ({inner}) AS rr_sized_s1'
    )
    # The mutation pair of the performance fix: no window recomputed per row (a max frame)
    assert 'max(' not in guarded_query(statement, 2, cap=64, suffix='s1', ahead=500).text
    assert statement_count(guarded_query(statement, 2, cap=64, suffix='s1', ahead=500).text) == 1
    # Two calls, two suffixes: no query can know the guard's column names
    assert len({statements.guard_suffix() for _ in range(50)}) == 50


@pytest.mark.parametrize(
    'sql, locking, scroll, hold',
    [
        ('DECLARE c CURSOR FOR SELECT * FROM t', False, None, False),
        ('DECLARE "My C" NO SCROLL CURSOR WITH HOLD FOR (SELECT 1) UNION (SELECT 2)', False, False, True),
        ('DECLARE c SCROLL CURSOR WITHOUT HOLD FOR VALUES (1)', False, True, False),
        ('DECLARE c CURSOR FOR SELECT * FROM t FOR UPDATE', True, None, False),
        ('DECLARE c CURSOR FOR SELECT * FROM t FOR NO KEY UPDATE OF t', True, None, False),
        ('DECLARE c CURSOR FOR SELECT * FROM t FOR KEY SHARE', True, None, False),
        # A lock inside a subquery is not the cursor's
        ('DECLARE c CURSOR FOR SELECT * FROM t WHERE a IN (SELECT a FROM u FOR SHARE)', False, None, False),
    ],
)
def test_a_nodes_declare_is_read_and_wrapped_unless_it_locks_rows(sql, locking, scroll, hold):
    statement = parse_statement(sql)
    assert row_route(statement) == ROWS_DECLARE
    plan = declare_plan(statement)
    assert (plan.locking, plan.scroll, plan.hold) == (locking, scroll, hold)
    query = declare_query(statement, plan)
    assert query.text == statement.text[statement.span(plan.query)[0] :]
    # A SCROLL cursor is never wrapped (a backward fetch would move over a chunked row's parts); nor one that locks
    assert plan.wrapped is (not locking and not plan.updatable and scroll is not True)
    wrapped = declare_statement(statement, plan, 1, cap=64, chunk=8, suffix='s1').text
    assert f'FROM (SELECT * FROM ({query.text}) AS rr_q(rr_1_s1) OFFSET 0) AS rr_q OFFSET 0' in wrapped
    assert 'OVER (' not in wrapped and wrapped.count(query.text) == 1
    # Neither SCROLL nor NO SCROLL: declared NO SCROLL, read forward in logical rows
    added = wrapped.upper().count('NO SCROLL') - statement.text.upper().count('NO SCROLL')
    assert added == (1 if scroll is None else 0)
    assert declare_plan(parse_statement('DECLARE c')) is None


def test_a_binary_cursor_is_never_wrapped():
    # The guard measures text; a binary array is several times that on the wire
    plan = declare_plan(parse_statement('DECLARE c BINARY CURSOR FOR SELECT t.a FROM t JOIN u USING (id)'))
    assert plan.binary is True and plan.wrapped is False
    # The mutation pair: the same cursor not BINARY is wrapped
    assert declare_plan(parse_statement('DECLARE c CURSOR FOR SELECT t.a FROM t JOIN u USING (id)')).wrapped is True


def test_the_chunk_guard_has_no_window_and_runs_the_query_once_a_row():
    # Failing first: the paging guard's ROWS BETWEEN 1 FOLLOWING AND 1000 FOLLOWING made the
    # WindowAgg hold 1000 whole rows ahead before the first came back. The chunk
    # guard has no window and no sort: nothing ahead of the row being sent is held
    statement = parse_statement('SELECT a, nextval($$rr_seq$$) AS n, c FROM t WHERE b = $1')
    text = chunked_query(statement, 3, cap=64, chunk=8, suffix='s1', padded=[2]).text
    assert ' OVER (' not in text.upper() and 'ORDER BY' not in text.upper()
    # The node's query once, in a level of its own (OFFSET 0: a volatile function in it runs once a row), then each
    # row's size once, its text once
    assert text.count(statement.text) == 1
    inner = f'FROM (SELECT * FROM ({statement.text}) AS rr_q(rr_1_s1, rr_2_s1, rr_3_s1) OFFSET 0) AS rr_q OFFSET 0'
    assert inner in text and text.count('OFFSET 0') == 3
    # A bpchar is sized padded (its own octet_length: its cast to text drops the padding), the others by their text
    assert 'pg_catalog.octet_length(rr_q.rr_3_s1)::pg_catalog.int8' in text
    assert "pg_catalog.octet_length(pg_catalog.format('%s', rr_q.rr_1_s1))::pg_catalog.int8" in text
    # Built-in functions only, schema-qualified: no object is created (SELECT rights, read-only, a standby)
    for name in ('octet_length', 'format', 'convert_to', 'num_nulls', 'generate_series', 'substr', 'encode'):
        assert f'pg_catalog.{name}(' in text
    assert 'CREATE' not in text.upper()
    assert statement_count(text) == 1 and driver_sql(parse_statement(text), [5], 'postgresql')[1] == {'p1': 5}
    # Its columns: the query's, renamed by position, then the flag, the part, the parts, the lengths, the chunk, and
    # a whole row's size (the measure each FETCH is sized by under work_mem; NULL on a part)
    assert chunk_columns(3, 's1') == [
        'rr_1_s1',
        'rr_2_s1',
        'rr_3_s1',
        'rr_over_s1',
        'rr_part_s1',
        'rr_parts_s1',
        'rr_lens_s1',
        'rr_chunk_s1',
        'rr_row_s1',
    ]
    assert (
        'CASE WHEN (rr_u_s1.rr_part_s1 OPERATOR(pg_catalog.=) 0) THEN rr_u_s1.rr_row_s1 END AS rr_row_s1 FROM (' in text
    )
    assert text.startswith(
        'SELECT CASE WHEN (rr_u_s1.rr_part_s1 OPERATOR(pg_catalog.=) 0) AND (rr_u_s1.rr_row_s1 OPERATOR(pg_catalog.<=) '
        '64) THEN rr_u_s1.rr_1_s1 END AS rr_1_s1, '
    )
    assert (
        chunk_guard('(SELECT 1)', 1, cap=64, chunk=8, suffix='s2').count(
            'OPERATOR(pg_catalog.>) 8) AND (rr_s_s2.rr_row_s2 OPERATOR(pg_catalog.<=) 64)'
        )
        == 2
    )
    # The mutation pair: the null guard's paging form, the cursor's guard before, holds its window
    assert 'OVER (ROWS BETWEEN 1 FOLLOWING' in guarded_query(statement, 3, cap=64, suffix='s1', ahead=500).text


def test_every_operator_in_the_guards_sql_is_named_in_pg_catalog():
    # Proven on PostgreSQL 18: a node owns its search_path and may create operators in its own
    # schema (CREATE OPERATOR public.<= ...; SET search_path = public, pg_catalog), which turned the guard's bare
    # <= and > into its own and switched the guard off. No bare operator is left in any guard the door writes
    texts = [
        returning_statement(
            parse_statement('INSERT INTO t VALUES (1) RETURNING a'), 11, max_bytes=500, suffix='s1'
        ).text,
        null_guard('(SELECT 1, 2)', 2, cap=64, suffix='s1'),
        null_guard('(SELECT 1, 2)', 2, cap=64, suffix='s1', ahead=500),
        chunk_guard('(SELECT 1, 2)', 2, cap=64, chunk=8, suffix='s1'),
    ]
    bare = re.compile(r'(?<![A-Za-z_.(])(<=|>=|<>|!=|\|\||[=<>+*/]| - )(?![A-Za-z_.)])')
    for text in texts:
        # The node's own query text (here a literal SELECT) is the only place an operator may stand unqualified
        guard = text.replace('INSERT INTO t VALUES (1) RETURNING a', '').replace('(SELECT 1, 2)', '')
        # Without the qualified operators and SELECT's star list (no operator)
        stripped = re.sub(r'OPERATOR\(pg_catalog\.[^)]+\)', '', guard).replace('SELECT *', 'SELECT')
        assert not bare.search(stripped), stripped[max(0, bare.search(stripped).start() - 40) :][:100]
        assert 'OPERATOR(pg_catalog.' in text
    # The mutation pair: the text before the fix had a bare <= that the check finds
    assert bare.search('WHERE (rr_g.rr_total_s1 - rr_g.rr_row_s1) <= 500')


def test_no_guard_measures_a_column_through_a_cast_the_node_could_own():
    # Proven on PostgreSQL 18 for a node-owned composite, an array of one and a composite holding
    # one: value::text picked the node's own CREATE CAST, so a value of any size measured '' and went whole.
    # Every column is measured through its output function, format('%s', v); a bpchar by its own octet_length
    guards = [
        null_guard('(SELECT 1, 2)', 2, cap=64, suffix='s1'),
        null_guard('(SELECT 1, 2)', 2, cap=64, suffix='s1', ahead=500),
        chunk_guard('(SELECT 1, 2)', 2, cap=64, chunk=8, suffix='s1'),
        chunk_guard('(SELECT 1, 2, 3)', 3, cap=64, chunk=8, suffix='s1', padded=[2]),
    ]
    column_cast = re.compile(r'rr_q\.rr_\d+_s1::')
    for text in guards:
        assert not column_cast.search(text), text
        assert "pg_catalog.format('%s', rr_q.rr_1_s1)" in text
    # The mutation pair: the measure before the fix is what the check finds
    assert column_cast.search('pg_catalog.octet_length(rr_q.rr_1_s1::pg_catalog.text)')


@pytest.mark.parametrize(
    'sql',
    [
        'UPDATE t SET a = 1 WHERE CURRENT OF c RETURNING *',
        'DELETE FROM t WHERE CURRENT OF c RETURNING a',
    ],
)
def test_dml_where_current_of_with_returning_is_sent_as_written(sql):
    # PostgreSQL may refuse CURRENT OF inside the RETURNING wrapper's WITH; it touches one row
    assert row_route(parse_statement(sql)) == ROWS_NONE
    # The mutation pair: RETURNING without CURRENT OF is wrapped
    assert row_route(parse_statement(sql.replace('CURRENT OF c', 'a = 2'))) == ROWS_RETURNING


# ==== The settings that change how a literal is lexed ==========================================================


@pytest.mark.parametrize('name', ['standard_conforming_strings', 'backslash_quote', 'escape_string_warning'])
def test_the_settings_that_lex_a_literal_are_bounds_on_every_path(name):
    assert name in BOUND_SETTINGS
    for sql in (f'SET {name} = off', f'SET LOCAL {name} TO on', f'RESET {name}'):
        for read_path in (False, True):
            with pytest.raises(StatementError, match="door's bounds"):
                refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)


@pytest.mark.parametrize(
    'sql',
    [
        'ALTER ROLE CURRENT_USER SET standard_conforming_strings = off',
        'ALTER USER someone SET backslash_quote TO on',
        'ALTER ROLE someone IN DATABASE d SET escape_string_warning = off',
        'ALTER DATABASE d SET standard_conforming_strings = off',
        'ALTER DATABASE d RESET statement_timeout',
        'ALTER ROLE someone RESET ALL',
        'ALTER SYSTEM SET standard_conforming_strings = off',
        'alter role current_user set "STANDARD_CONFORMING_STRINGS" = off',
    ],
)
def test_a_role_or_database_default_of_a_bound_setting_is_refused(sql):
    # Failing first: execute("ALTER ROLE CURRENT_USER SET standard_conforming_strings = off") passed the
    # rules, and every later session of the role quoted for the other lexing. Now every ALTER ROLE,
    # USER and DATABASE is refused as an account change; ALTER SYSTEM keeps the bound-setting rule
    with pytest.raises(StatementError, match="door's bounds|RESET ALL|tenant's account"):
        refuse_statement(parse_statement(sql), read_path=False, in_transaction=False)


#: The account change's refusal words, exactly.
_ACCOUNT_WORDS = "changes the tenant's account for every later session; the database's owner does that, not a node"


@pytest.mark.parametrize(
    'sql, form',
    [
        # Each a statement the tenant role runs on itself (verified live as doors_audit_t1_rw on PostgreSQL 18.3)
        ('ALTER ROLE someone SET search_path = app', 'ALTER ROLE'),
        ('ALTER ROLE CURRENT_USER RESET enable_seqscan', 'ALTER ROLE'),
        ('ALTER ROLE CURRENT_USER IN DATABASE d SET lock_timeout = 1', 'ALTER ROLE'),
        ("ALTER ROLE CURRENT_USER PASSWORD 'x'", 'ALTER ROLE'),
        ('alter user current_user set row_security = off', 'ALTER USER'),
        ('DROP OWNED BY CURRENT_USER', 'DROP OWNED'),
        ('REASSIGN OWNED BY CURRENT_USER TO CURRENT_USER', 'REASSIGN OWNED'),
        # And the forms the server itself refuses the role, refused all the same (every form)
        ('ALTER ROLE CURRENT_USER CONNECTION LIMIT 1', 'ALTER ROLE'),
        ("ALTER ROLE CURRENT_USER VALID UNTIL '2000-01-01'", 'ALTER ROLE'),
        ('ALTER ROLE someone RENAME TO other', 'ALTER ROLE'),
        ('ALTER ROLE someone WITH NOLOGIN', 'ALTER ROLE'),
        ('ALTER GROUP g ADD USER someone', 'ALTER GROUP'),
        ('ALTER DATABASE d SET TABLESPACE fast', 'ALTER DATABASE'),
        ('ALTER DATABASE d OWNER TO someone', 'ALTER DATABASE'),
        ('ALTER DATABASE d CONNECTION LIMIT 1', 'ALTER DATABASE'),
        ('ALTER ROLE someone SET myapp.x = 1', 'ALTER ROLE'),
    ],
)
def test_every_alter_of_the_tenants_account_is_refused_in_the_account_words(sql, form):
    # A role's or a database's default is every later session's, and PASSWORD locks the tenant out
    for read_path in (False, True):
        with pytest.raises(StatementError) as refused:
            refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)
        assert f'{form} {_ACCOUNT_WORDS}.' in str(refused.value)


@pytest.mark.parametrize(
    'sql',
    [
        # Object privileges on the tenant's own tables, as develop allowed them
        'GRANT SELECT ON t TO someone',
        'REVOKE INSERT ON t FROM someone',
        'ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO someone',
        # Statements the tenant role cannot run at all (the server refuses it; verified live): no door rule
        'GRANT someone TO other',
        'CREATE ROLE r',
        'DROP ROLE r',
        "COMMENT ON ROLE r IS 'x'",
        "SECURITY LABEL ON ROLE r IS 'x'",
        'ALTER DEFAULT PRIVILEGES FOR ROLE other GRANT SELECT ON TABLES TO someone',
        # ALTER SYSTEM of an unbound setting: never in a transaction block, and the role holds no ALTER SYSTEM
        'ALTER SYSTEM SET search_path = app',
    ],
)
def test_object_privileges_and_what_the_role_cannot_run_are_left_to_the_database(sql):
    refuse_statement(parse_statement(sql), read_path=False, in_transaction=False)


def test_set_config_of_a_bound_setting_or_of_no_literal_name_is_refused():
    for sql in (
        "SELECT set_config('standard_conforming_strings', 'off', false)",
        "SELECT pg_catalog.set_config('Statement_Timeout', '0', true)",
        "SELECT set_config('backslash_quote', 'on', true)",
    ):
        with pytest.raises(StatementError, match="set_config\\('.*'.*bounds"):
            refuse_statement(parse_statement(sql), read_path=True, in_transaction=False)
    # A name the door cannot read (an expression, a column, a concatenation, an E string) is refused on every path
    for sql in (
        "SELECT set_config(name, 'off', true) FROM t",
        "SELECT set_config('standard' || '_conforming_strings', 'off', true)",
        "SELECT set_config(E'statement\\x5ftimeout', '0', true)",
    ):
        for read_path in (False, True):
            with pytest.raises(StatementError, match='not one plain string literal'):
                refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)
    # The mutation pair: a custom or an unbound setting named as a literal is taken
    for sql in ("SELECT set_config('myapp.x', '1', true)", "SELECT set_config('enable_seqscan', 'off', true)"):
        refuse_statement(parse_statement(sql), read_path=True, in_transaction=False)


def test_the_client_check_interval_is_a_bound_no_node_sql_changes():
    # Failing first: the database door sets client_connection_check_interval in every
    # transaction, so the server ends a statement whose client it cut off; a node's SQL setting it to 0 (or a
    # function's set_config, or a role default) would let such a statement run on, so each is refused in words
    assert 'client_connection_check_interval' in BOUND_SETTINGS
    for sql in (
        'SET client_connection_check_interval = 0',
        'SET LOCAL client_connection_check_interval TO 0',
        'RESET client_connection_check_interval',
        'ALTER ROLE CURRENT_USER SET client_connection_check_interval = 0',
    ):
        for read_path in (False, True):
            with pytest.raises(StatementError, match="door's bounds|tenant's account"):
                refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)
    for sql in (
        "SELECT set_config('client_connection_check_interval', '0', false)",
        "SELECT pg_catalog.set_config('Client_Connection_Check_Interval', '0', true)",
    ):
        for read_path in (False, True):
            with pytest.raises(StatementError, match="set_config\\('.*'.*bounds"):
                refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)
    # The mutation pair: a setting beside it that is no bound is taken
    for sql in ('SET tcp_keepalives_idle = 30', "SELECT set_config('tcp_keepalives_idle', '30', true)"):
        refuse_statement(parse_statement(sql), read_path=False, in_transaction=False)


def test_set_config_of_an_unread_name_is_taken_once_the_switch_is_off(monkeypatch):
    # SET_CONFIG_UNREAD_REFUSED False takes a name the door cannot read, and still refuses
    # a literal naming a bound setting
    monkeypatch.setattr(statements, 'SET_CONFIG_UNREAD_REFUSED', False)
    refuse_statement(
        parse_statement("SELECT set_config(name, 'off', true) FROM t"), read_path=True, in_transaction=False
    )
    with pytest.raises(StatementError, match='bounds'):
        refuse_statement(
            parse_statement("SELECT set_config('standard_conforming_strings', 'off', false)"),
            read_path=True,
            in_transaction=False,
        )


@pytest.mark.parametrize(
    'sql, rows, one_row, forward, tail, cursor',
    [
        ('FETCH 10 FROM c', 10, False, True, 'FROM c', 'c'),
        ('FETCH ALL IN "My C"', None, False, True, 'IN "My C"', 'My C'),
        ('FETCH BACKWARD 3 c', 3, False, False, 'c', 'c'),
        ('FETCH -2 FROM c', 2, False, False, 'FROM c', 'c'),
        ('FETCH NEXT FROM c', 1, True, True, '', 'c'),
        ('FETCH c', 1, True, True, '', 'c'),
        ('FETCH 0 FROM c', 1, True, True, '', 'c'),
    ],
)
def test_a_nodes_fetch_is_read_for_the_door_to_size(sql, rows, one_row, forward, tail, cursor):
    plan = fetch_plan(parse_statement(sql))
    assert (plan.rows, plan.one_row, plan.forward, plan.tail, plan.cursor) == (rows, one_row, forward, tail, cursor)
    if not one_row:
        assert fetch_text(plan, 7).startswith(f'FETCH {"FORWARD" if forward else "BACKWARD"} 7')


@pytest.mark.parametrize(
    'query, wrapped',
    [
        # Simply updatable, or not placed: left as written (WHERE CURRENT OF may use it), fetched one row at a time
        ('SELECT * FROM t', False),
        ('SELECT a, b FROM public.t WHERE a > $1 ORDER BY a', False),
        ('SELECT * FROM ONLY t WHERE a IN (SELECT a FROM u GROUP BY a)', False),
        ('SELECT a FROM t WHERE a IS DISTINCT FROM b', False),
        ('SELECT "group", "limit" FROM t', False),
        ('SELECT a FROM t AS x(a, b)', False),
        ('TABLE t', False),
        ('SELECT f(a) FROM t', False),
        # A marker rules it out: guarded
        ('SELECT t.a FROM t JOIN u USING (id)', True),
        ('SELECT t.a FROM t, u WHERE t.id = u.id', True),
        ('SELECT a, count(*) FROM t GROUP BY a', True),
        ('SELECT max(a) FROM t', True),
        ('SELECT a FROM t GROUP BY a HAVING a > 1', True),
        ('SELECT DISTINCT a FROM t', True),
        ('SELECT a, rank() OVER (ORDER BY a) FROM t', True),
        ('SELECT a FROM t WINDOW w AS (ORDER BY a)', True),
        ('SELECT a FROM t UNION SELECT a FROM u', True),
        ('SELECT a FROM t LIMIT 10', False),
        ('SELECT a FROM t OFFSET 5', False),
        ('SELECT a FROM t FETCH FIRST 3 ROWS ONLY', False),
        ('SELECT a FROM (SELECT a FROM t) AS s', True),
        ('SELECT * FROM generate_series(1, 10) AS g', True),
        ('SELECT * FROM t, LATERAL f(t.a)', True),
        ('WITH x AS (SELECT 1) SELECT * FROM x', True),
        ('VALUES (1), (2)', True),
        ('(SELECT a FROM t)', True),
        ('SELECT 1', True),
    ],
)
def test_a_nodes_cursor_is_guarded_only_when_its_query_cannot_be_simply_updatable(query, wrapped):
    # UPDATE ... WHERE CURRENT OF works on a simply updatable cursor declared without FOR UPDATE,
    # and the guard's wrap breaks it. Read conservatively: only a marker that rules it out wraps the cursor
    plan = declare_plan(parse_statement(f'DECLARE c CURSOR FOR {query}'))
    assert plan.wrapped is wrapped and plan.updatable is not wrapped
    # Locking rows leaves it as written whatever its shape
    assert declare_plan(parse_statement(f'DECLARE c CURSOR FOR {query} FOR UPDATE')).wrapped is False


def test_live_postgres_where_current_of_needs_the_cursor_left_as_written(live_postgres):
    # The mutation pair, on a live server: UPDATE ... WHERE CURRENT OF works on the plain cursor, and
    # fails on the same query under the guard (no longer a simply updatable scan of the table)
    psycopg2, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_upd (a int)')
            cur.execute('INSERT INTO rr_upd SELECT g FROM generate_series(1, 5) g')
            sql = 'DECLARE rr_c CURSOR FOR SELECT * FROM rr_upd WHERE a > 2'
            statement = parse_statement(sql)
            assert declare_plan(statement).wrapped is False
            cur.execute(sql)
            cur.execute('FETCH NEXT FROM rr_c')
            cur.execute('UPDATE rr_upd SET a = 30 WHERE CURRENT OF rr_c')
            assert cur.rowcount == 1
            cur.execute('CLOSE rr_c')
            cur.execute('SAVEPOINT rr_s')
            cur.execute(
                declare_statement(statement, declare_plan(statement), 1, cap=10**9, chunk=32768, suffix='t4').text
            )
            cur.execute('FETCH NEXT FROM rr_c')
            with pytest.raises(psycopg2.Error):
                cur.execute('UPDATE rr_upd SET a = 40 WHERE CURRENT OF rr_c')
            cur.execute('ROLLBACK TO SAVEPOINT rr_s')
    finally:
        conn.rollback()
        conn.autocommit = True


# ==== What reaches the wire ======================================================

#: A statement that continues an E string over a newline, and the value psycopg2 quotes into it.
CONTINUED = "SELECT E'a'\n$1 AS a"
LOCK_VALUE = "\\', pg_catalog.pg_advisory_lock(77) AS z --"


def test_a_placeholder_that_a_bound_literal_would_continue_a_string_with_is_refused():
    # Failing first: psycopg2's quoted value, after the newline, continued the E string in E mode; its
    # \' escaped and the next ' closed it, and pg_advisory_lock(77) ran as code
    for sql in (CONTINUED, "SELECT 'a'\n  $1", "SELECT 'a' -- note\n$1", "SELECT U&'a'\r\n$1"):
        with pytest.raises(StatementError, match='on the line after a string'):
            driver_sql(parse_statement(sql), [LOCK_VALUE], 'postgresql')
    # The mutation pair: no newline, a comma, a block comment or a dollar quote between them continues nothing;
    # and SQLite binds on the server, so nothing is quoted into the text
    for sql in ("SELECT 'a' $1", "SELECT E'a',\n$1", "SELECT 'a' /* c */\n$1", 'SELECT $q$a$q$\n$1'):
        driver_sql(parse_statement(sql), [LOCK_VALUE], 'postgresql')
    driver_sql(parse_statement(CONTINUED, 'sqlite'), [LOCK_VALUE], 'sqlite')


def test_the_wire_text_is_judged_by_the_rules_of_the_path():
    # The backstop: the text psycopg2 would have sent for CONTINUED, the lock outside every string
    wire = "SELECT E'a'\n'\\'', pg_catalog.pg_advisory_lock(77) AS z --' AS a"
    with pytest.raises(StatementError, match='advisory lock'):
        one_wire_statement(wire, 'postgresql', 'select')
    # Every rule, on the path's own terms: a CALL is no read, a SAVEPOINT needs the door's transaction
    with pytest.raises(StatementError, match='CALL or DO'):
        one_wire_statement('CALL p()', 'postgresql', 'call')
    one_wire_statement('CALL p()', 'postgresql', 'call', read_path=False)
    with pytest.raises(StatementError, match='SAVEPOINT'):
        one_wire_statement('SAVEPOINT s', 'postgresql', 'savepoint', read_path=False)
    one_wire_statement('SAVEPOINT s', 'postgresql', 'savepoint', read_path=False, in_transaction=True)
    # The mutation pair: the transaction-level lock, and the session lock inside a string, are taken
    one_wire_statement("SELECT pg_advisory_xact_lock(77), 'pg_advisory_lock(1)'", 'postgresql', 'select')


@pytest.mark.parametrize(
    'wire, keyword',
    [
        ('COMMIT', 'commit'),
        ('BEGIN', 'begin'),
        ("EXECUTE stmt('x')", 'execute'),
        ('SAVEPOINT s', 'savepoint'),
        ("SELECT set_config(name, 'off', false) FROM t", 'select'),
        ("SET standard_conforming_strings = 'off'", 'set'),
        ('SELECT pg_advisory_lock(77)', 'select'),
        ("SELECT query_to_xml('SELECT 1', true, true, '')", 'select'),
    ],
)
def test_the_check_only_form_runs_none_of_the_doors_rules_and_the_door_still_does(wire, keyword):
    # R10's customer-database connections: a customer's own database runs its own statements; only the
    # one-statement and first-keyword check applies. The door's paths still refuse each (the pair)
    one_wire_statement(wire, 'postgresql', keyword, read_path=False, rules=False)
    with pytest.raises(StatementError):
        one_wire_statement(wire, 'postgresql', keyword, read_path=False)


def test_a_bound_list_of_numbers_is_stood_in_for_by_one_element_and_others_are_kept():
    # A frame-sized int[] made the wire re-check read every one of its tokens. A list of only numbers, bools and NULLs
    # cannot change the statement's shape, so the check reads it at a length of one, at every level of a nested array;
    # every other value is checked as it is
    big = list(range(1_000_000))
    values = {'p1': big, 'p2': [[1.5, 2.5], [3.5, 4.5]], 'p3': ['a', "b'; DROP TABLE t; --"], 'p4': 'x', 'p5': (1, 2)}
    checked = wire_check_values(values)
    assert checked['p1'] == [0] and checked['p2'] == [[1.5]] and checked['p5'] == (1,)
    # The pair: strings (in a list or alone) are never stood in for, so any one is still read on the wire
    assert checked['p3'] == values['p3'] and checked['p4'] == 'x'
    assert wire_check_values([big, None, True])[0] == [0] and wire_check_values(None) is None
    assert wire_check_values([[], [None, True]]) == [[], [None]]


def test_a_long_wire_check_gives_up_the_interpreter_and_stops_at_its_deadline_never_at_a_length(monkeypatch):
    # Nothing is refused for its length (develop sent it); every WIRE_YIELD_TOKENS the check hands the
    # interpreter to any waiting thread (a zero-length sleep) and looks at its operation's deadline, so a huge
    # statement costs its own operation its own time and nobody else's
    from ai.common.database import statements as statements_module

    monkeypatch.setattr(statements_module, 'WIRE_YIELD_TOKENS', 10)
    sleeps = []
    monkeypatch.setattr(statements_module.time, 'sleep', sleeps.append)
    long = 'SELECT ' + ', '.join(f"'{n}'" for n in range(200))
    one_wire_statement(long, 'postgresql', 'select')
    assert len(sleeps) >= 30 and set(sleeps) == {0}
    # Past its deadline it stops, a timeout (nothing sent), never a refusal of the statement
    now = [0.0]
    with pytest.raises(statements_module.WireCheckTimedOut, match="operation's time ran out"):
        one_wire_statement(
            long, 'postgresql', 'select', deadline=5.0, clock=lambda: now.__setitem__(0, now[0] + 1) or now[0]
        )
    # The pair: within its deadline the same statement passes
    one_wire_statement(long, 'postgresql', 'select', deadline=1e9, clock=lambda: 0.0)


@pytest.mark.full
def test_a_long_wire_check_does_not_hold_another_thread_off_the_interpreter():
    # The yield, measured: a thread that needs the interpreter keeps ticking while a long check runs
    import threading

    ticks, stop = [], threading.Event()

    def tick():
        while not stop.is_set():
            ticks.append(time.perf_counter())
            time.sleep(0.001)

    thread = threading.Thread(target=tick, daemon=True)
    thread.start()
    try:
        long = 'SELECT ' + ', '.join(f"'{n}'" for n in range(200_000))
        started = time.perf_counter()
        one_wire_statement(long, 'postgresql', 'select')
        ended = time.perf_counter()
    finally:
        stop.set()
        thread.join(2)
    during = [tick for tick in ticks if started <= tick <= ended]
    gaps = [b - a for a, b in zip(during, during[1:])]
    # The other thread ran throughout: no gap near the whole check's length
    assert during and (not gaps or max(gaps) < max(0.25, (ended - started) / 4))


def test_the_check_only_form_still_refuses_two_statements_and_another_keyword():
    with pytest.raises(StatementError, match='2 statement'):
        one_wire_statement('SELECT 1; SELECT 2', 'postgresql', 'select', rules=False)
    with pytest.raises(StatementError, match='not the one "select"'):
        one_wire_statement('DELETE FROM t', 'postgresql', 'select', rules=False)


@pytest.mark.parametrize('name', sorted(QUERY_TEXT_FUNCTIONS))
def test_a_function_that_runs_a_query_given_as_text_is_refused(name):
    # Failing first: query_to_xml('SELECT pg_advisory_lock(1)', ...) took the lock
    for sql in (
        f"SELECT {name}('SELECT pg_advisory_lock(1)', true, true, '')",
        f"SELECT pg_catalog.{name}('SELECT 1')",
        f"SELECT * FROM {name.upper()} /* c */ ('SELECT 1') AS x(a int)",
        f'SELECT "{name}"(1)',
    ):
        for read_path in (True, False):
            with pytest.raises(StatementError, match=f'{name}\\(\\): it runs a query given as text'):
                refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=False)


def test_ts_rewrite_is_refused_only_in_its_form_that_runs_a_query():
    with pytest.raises(StatementError, match='ts_rewrite'):
        refuse_statement(
            parse_statement("SELECT ts_rewrite('a & b'::tsquery, 'SELECT t, s FROM aliases')"),
            read_path=True,
            in_transaction=False,
        )
    # The mutation pair: three arguments run nothing; a nested call's commas are its own
    for sql in (
        "SELECT ts_rewrite('a'::tsquery, 'a'::tsquery, 'c'::tsquery)",
        "SELECT ts_rewrite(f(1, 2), g(3), 'c'::tsquery)",
    ):
        refuse_statement(parse_statement(sql), read_path=True, in_transaction=False)


def test_names_of_these_functions_that_call_nothing_are_taken():
    # The mutation pair of the refusals: in a string, a comment, a column, and the XML of a table by its name
    for sql in (
        "SELECT 'query_to_xml(1)'",
        'SELECT 1 /* dblink(1) */',
        'SELECT query_to_xml FROM t',
        "SELECT table_to_xml('t', true, true, '')",
        'SELECT "QUERY_TO_XML"(1)',
    ):
        refuse_statement(parse_statement(sql), read_path=True, in_transaction=False)


def test_the_wire_scan_keeps_no_token_of_a_large_literal(monkeypatch):
    # A 48 MB string literal is one token and no copy of it is made: past the text's own check (its UTF-8 test
    # copies the text once), the scan peaks at kilobytes, where a copy would be 48 MB
    text = "SELECT '" + 'x' * (48 * 1024 * 1024) + "' AS a"
    check = statements._check_text

    def checked(sql):
        check(sql)
        tracemalloc.reset_peak()

    monkeypatch.setattr(statements, '_check_text', checked)
    tracemalloc.start()
    try:
        one_wire_statement(text, 'postgresql', 'select')
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024, peak


def test_dml_returning_is_wrapped_with_a_limit_and_its_own_with_list_kept():
    wrapped = returning_statement(parse_statement('INSERT INTO t VALUES ($1) RETURNING a'), 11, suffix='s1')
    assert (
        wrapped.text
        == 'WITH rr_returning_s1 AS (INSERT INTO t VALUES ($1) RETURNING a) SELECT * FROM rr_returning_s1 LIMIT 11'
    )
    assert wrapped.first_keyword == 'with'
    # A WITH list stays in front, the main statement becomes the last CTE (data-modifying WITH must be top level)
    sql = 'WITH d AS (DELETE FROM t RETURNING a) SELECT a FROM d WHERE a > $1'
    assert returning_statement(parse_statement(sql), 3, suffix='s1').text == (
        'WITH d AS (DELETE FROM t RETURNING a), rr_returning_s1 AS (SELECT a FROM d WHERE a > $1) '
        'SELECT * FROM rr_returning_s1 LIMIT 3'
    )
    # The placeholders are kept for the driver's text
    assert driver_sql(wrapped, [7], 'postgresql')[1] == {'p1': 7}


def test_a_nodes_own_cte_named_like_the_doors_is_kept_beside_the_doors_cte():
    # R479: the door's CTE was always rr_returning, so a node's own WITH of that name was refused as a duplicate;
    # its name now carries the statement's random suffix, as the guard's columns do
    sql = 'WITH rr_returning AS (SELECT 1 AS a) INSERT INTO t SELECT a FROM rr_returning RETURNING a'
    wrapped = returning_statement(parse_statement(sql), 3, max_bytes=500)
    names = re.findall(r'(rr_returning\w*) AS \(', wrapped.text)
    assert names[0] == 'rr_returning' and names[1].startswith('rr_returning_') and len(set(names)) == 2
    # Two wraps never share a name (the pair: a fixed name would)
    other = returning_statement(parse_statement(sql), 3, max_bytes=500)
    assert re.findall(r'(rr_returning_\w+) AS \(', other.text) != re.findall(r'(rr_returning_\w+) AS \(', wrapped.text)


def test_a_returning_column_named_like_the_guards_columns_never_meets_them():
    # R478: rr_row_bytes / rr_total_bytes were fixed names; a RETURNING column of either name met the guard's own.
    # The guard's columns carry the statement's random suffix, so a node's column of any rr_ name stays its own
    sql = 'INSERT INTO t VALUES (1) RETURNING 1 AS rr_row_bytes, 2 AS rr_total_bytes, 3 AS rr_row_, 4 AS rr_total_'
    wrapped = returning_statement(parse_statement(sql), 3, max_bytes=500)
    # The guard's own two columns: the row's size (its text's length) and the running sum over the window
    row, total = (
        re.findall(r'::pg_catalog\.text\) AS (rr_row_\w+), ', wrapped.text)[0],
        re.findall(r'CURRENT ROW\) AS (rr_total_\w+) FROM', wrapped.text)[0],
    )
    assert row not in ('rr_row_bytes', 'rr_row_') and total not in ('rr_total_bytes', 'rr_total_')
    assert len(row) > len('rr_row_') + 8 and len(total) > len('rr_total_') + 8


# ==== The driver's text (a bind name inside a literal) ===========================


@pytest.mark.parametrize('name, sql, params, postgres, sqlite, sqlite_values', BINDS, ids=[case[0] for case in BINDS])
def test_only_a_real_placeholder_is_bound_and_everything_else_is_text(
    name, sql, params, postgres, sqlite, sqlite_values
):
    statement = parse_statement(sql)
    text, values = driver_sql(statement, params, 'postgresql')
    assert text == postgres
    assert values == {f'p{n}': params[n - 1] for n in range(1, len(params) + 1) if f'%(p{n})s' in postgres}
    # SQLite binds each ? in order: the values themselves, so a $n out of order or used twice gets its own value
    # (the tuple's length alone passed a wrong value)
    text, values = driver_sql(parse_statement(sql, 'sqlite'), params, 'sqlite')
    assert text == sqlite
    assert values == sqlite_values


def test_a_bind_name_inside_a_string_never_takes_the_payload():
    # Failing first: R10's to_sqlalchemy_text gave SQLAlchemy text() "SELECT ':b1' AS a, :b1 AS b", which read the
    # :b1 inside the string as its bind, and psycopg2 put the quoted payload inside the string: three statements ran
    text, values = driver_sql(parse_statement("SELECT ':b1' AS a, $1 AS b"), [PAYLOAD], 'postgresql')
    assert text == "SELECT ':b1' AS a, %(p1)s AS b" and values == {'p1': PAYLOAD}
    # The wire text as psycopg2 quotes it is one statement: the backstop takes it
    one_wire_statement("SELECT ':b1' AS a, " + "'" + PAYLOAD.replace("'", "''") + "' AS b", 'postgresql', 'select')
    # The mutation pair: the text the old rewrite sent (the quoted payload put inside ':b1', closing it) is refused
    quoted = "'" + PAYLOAD + "'"
    with pytest.raises(StatementError, match='reads as 3 statement'):
        one_wire_statement(f"SELECT '{quoted}' AS a, {quoted} AS b", 'postgresql', 'select')


def test_text_with_no_placeholder_is_sent_as_written_with_no_values():
    # psycopg2 reads % only when it gets values: none are given, so a % stays one %
    for dialect in ('postgresql', 'sqlite'):
        assert driver_sql(parse_statement("SELECT '50%' /* %s */, ':x'", dialect), None, dialect) == (
            "SELECT '50%' /* %s */, ':x'",
            None,
        )
        assert driver_sql(parse_statement("SELECT '$1'", dialect), ['unused'], dialect) == ("SELECT '$1'", None)


def test_a_placeholder_past_the_values_or_zero_is_refused():
    for sql, params in (('SELECT $2', [1]), ('SELECT $1', None), ('SELECT $0', [1])):
        with pytest.raises(StatementError, match='placeholder'):
            driver_sql(parse_statement(sql), params, 'postgresql')


def test_the_wire_text_must_be_one_statement_with_the_keyword_read():
    one_wire_statement("SELECT 'a;b'", 'postgresql', 'select')
    with pytest.raises(StatementError):
        one_wire_statement('SELECT 1; DELETE FROM t', 'postgresql', 'select')
    with pytest.raises(StatementError):
        one_wire_statement('DELETE FROM t', 'postgresql', 'select')
    with pytest.raises(StatementError):
        one_wire_statement("SELECT 'a", 'postgresql', 'select')
    # SQLite's comments do not nest: the text is read in its dialect
    with pytest.raises(StatementError):
        one_wire_statement('/* /* */ COMMIT; -- */ SELECT 1', 'sqlite', 'select')
    # Bound values may make the wire text longer than the statement cap: it is still read
    one_wire_statement("SELECT '" + 'x' * (MAX_STATEMENT_CHARS + 10) + "'", 'postgresql', 'select')


def test_the_module_imports_only_the_standard_library():
    # statements.py is the scanner's one home, shared with R10's customer-database connections
    tree = ast.parse(Path(statements.__file__).read_text(encoding='utf-8'))
    imported = {
        (node.module if isinstance(node, ast.ImportFrom) else alias.name).split('.')[0]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    # rocketlib is the one home of the transaction-statement recognizer the node side shares; importing this
    # package already loads rocketlib through ai.common.database's __init__, so nothing new is loaded
    assert imported <= {'__future__', 're', 'secrets', 'time', 'array', 'dataclasses', 'typing', 'rocketlib'}


# ==== The length cap and the scanner's cost ======================================


def test_a_statement_past_the_cap_is_refused_naming_it_before_it_is_scanned():
    # Unterminated as well: the cap's words, not the scanner's, prove nothing was scanned
    too_long = "SELECT '" + 'x' * MAX_STATEMENT_CHARS
    for check in (parse_statement, statement_count, one_statement):
        with pytest.raises(StatementError, match='MAX_STATEMENT_CHARS'):
            check(too_long)
    # The mutation pair: a statement of exactly the cap is read
    at_cap = "SELECT '" + 'x' * (MAX_STATEMENT_CHARS - 9) + "'"
    assert len(at_cap) == MAX_STATEMENT_CHARS and statement_count(at_cap) == 1


def test_the_scanner_keeps_a_few_bytes_per_token():
    # A long statement: one Token object per character once took about 150 bytes a character
    sql = 'SELECT ' + '1,' * 100_000 + '1'
    tracemalloc.start()
    try:
        statement = parse_statement(sql)
        refuse_statement(statement, read_path=False, in_transaction=False)
        row_route(statement)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(statement) == 200_002
    assert peak < 16 * 1024 * 1024


#: Shapes that each took a quadratic or per-character path once, made to a size in characters
_ONCE_QUADRATIC = {
    'dollar quotes': lambda n: 'SELECT ' + '$a$x$a$ ' * (n // 8),
    'string continuations': lambda n: "SELECT 'a'" + "\n'a'" * (n // 4),
    'spaces after a string': lambda n: "SELECT 'a'" + ' ' * n,
    'doubled quotes': lambda n: "SELECT '" + "''" * (n // 2) + "'",
    'nested comments': lambda n: 'SELECT ' + '/*' * (n // 4) + '*/' * (n // 4) + ' 1',
    'line comments after a string': lambda n: "SELECT 'a'" + '\n--x' * (n // 4),
    'strings apart': lambda n: ("'a'" + ' ' * 50) * (n // 53),
    'line comments': lambda n: 'SELECT 1' + ' -- c\n' * (n // 6),
}


@pytest.mark.parametrize('shape', sorted(_ONCE_QUADRATIC))
@pytest.mark.full
def test_the_scanner_is_linear_on_shapes_that_were_once_quadratic(shape):
    # Four times the text, up to a tenth of the cap, costs about four times as much (linear_time.py)
    make = _ONCE_QUADRATIC[shape]
    assert_linear_time(statement_count, make(MAX_STATEMENT_CHARS // 40), make(MAX_STATEMENT_CHARS // 10))


def _exact_count(sql, dialect='postgresql'):
    """The count by the full scan, token by token (statement_count reads runs of inert characters at once)."""
    count, open_ = 0, False
    for kind, _, _ in statements._lex(sql, dialect == 'postgresql'):
        if kind == statements._SEMI:
            count, open_ = count + (1 if open_ else 0), False
        else:
            open_ = True
    return count + (1 if open_ else 0)


def test_the_count_only_scan_agrees_with_the_full_scan():
    inputs = [sql for _, sql, _ in COUNTED + UNCOUNTED + VALID] + [sql for sql, _ in generated()]
    assert [statement_count(sql) for sql in inputs] == [_exact_count(sql) for sql in inputs]


# ==== Valid SQL is taken (no false refusals) =====================================


@pytest.mark.parametrize('name, sql, count', VALID, ids=[case[0] for case in VALID])
def test_valid_sql_is_read_and_taken(name, sql, count):
    assert statement_count(sql) == count
    if count == 1:
        statement = parse_statement(sql)
        refuse_statement(statement, read_path=False, in_transaction=False)


def test_numbers_end_where_postgresql_ends_them():
    statement = parse_statement('SELECT 1 FROM t LIMIT 1OFFSET 0')
    assert [token.text for token in statement.tokens[-3:]] == ['1', 'offset', '0']
    assert [token.kind for token in parse_statement('SELECT 1and').tokens[1:]] == [statements.NUMBER, statements.WORD]
    # An underscore only between digits: 1_e'...' is 1, the word _e, then a PLAIN string, as PostgreSQL reads it
    assert statement_count("SELECT 1_e'\\'; SELECT 2; --'") == 2


def test_a_unicode_identifier_is_read_by_its_name():
    assert parse_statement('SELECT U&"d\\0061t" FROM t').tokens[1].text == 'dat'
    assert parse_statement('SELECT U&"d!0061t" UESCAPE \'!\' FROM t').tokens[1].text == 'dat'
    # Its name is what the rules read: a bound setting spelled with escapes is still refused
    with pytest.raises(StatementError, match="door's bounds"):
        refuse_statement(parse_statement('SET U&"statement\\005ftimeout" = 0'), read_path=False, in_transaction=False)
    with pytest.raises(StatementError, match='advisory lock'):
        refuse_statement(parse_statement('SELECT U&"pg_advisory_lock"(1)'), read_path=False, in_transaction=False)


# ==== The rules ===============================================================


def _refused(sql, *, read_path=False, in_transaction=False):
    """Whether the rules refuse the statement on that path."""
    try:
        refuse_statement(parse_statement(sql), read_path=read_path, in_transaction=in_transaction)
    except StatementError:
        return True
    return False


@pytest.mark.parametrize(
    'sql',
    [
        'COMMIT',
        'commit and chain',
        'ROLLBACK',
        'ROLLBACK WORK',
        'END',
        'ABORT',
        'BEGIN',
        'BEGIN ISOLATION LEVEL SERIALIZABLE',
        'START TRANSACTION',
        "PREPARE TRANSACTION 'x'",
        "COMMIT PREPARED 'x'",
        "ROLLBACK PREPARED 'x'",
        '/* a */ -- b\n end;',
    ],
)
def test_statements_that_end_or_open_a_transaction_are_refused_on_every_path(sql):
    for read_path in (False, True):
        for in_transaction in (False, True):
            assert _refused(sql, read_path=read_path, in_transaction=in_transaction)


@pytest.mark.parametrize(
    'sql', ['SAVEPOINT s', 'RELEASE s', 'RELEASE SAVEPOINT s', 'ROLLBACK TO s', 'ROLLBACK WORK TO SAVEPOINT s']
)
def test_savepoints_are_taken_only_on_execute_inside_the_doors_transaction(sql):
    assert not _refused(sql, in_transaction=True)
    assert _refused(sql, in_transaction=False)
    assert _refused(sql, read_path=True, in_transaction=True)


@pytest.mark.parametrize('name', sorted(BOUND_SETTINGS))
def test_set_and_reset_of_a_bound_setting_are_refused(name):
    for sql in (
        f'SET {name} = 0',
        f'SET LOCAL {name} TO 0',
        f'SET SESSION {name} = 0',
        f'RESET {name}',
        f'SET "{name}" = 0',
    ):
        assert _refused(sql), sql


@pytest.mark.parametrize(
    'sql',
    [
        'SET SESSION AUTHORIZATION someone',
        'RESET SESSION AUTHORIZATION',
        'SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE',
        'SET ROLE someone',
        'RESET ROLE',
        'SET TRANSACTION READ WRITE',
        'SET LOCAL TRANSACTION ISOLATION LEVEL READ COMMITTED',
        "SET NAMES 'GBK'",
        'RESET ALL',
        'DISCARD ALL',
        'DISCARD PLANS',
        'SET',
    ],
)
def test_the_session_forms_are_refused(sql):
    assert _refused(sql)


@pytest.mark.parametrize(
    'sql',
    [
        'SET search_path TO app',
        'SET LOCAL enable_seqscan = off',
        'RESET search_path',
        'SET CONSTRAINTS ALL DEFERRED',
        # The node's own wait; work_mem is a bound setting
        "SET LOCAL lock_timeout = '2s'",
    ],
)
def test_other_settings_are_taken(sql):
    # The mutation pair of the refusals above
    assert not _refused(sql)
    assert not _refused(sql, in_transaction=True)


@pytest.mark.parametrize('name', sorted(SESSION_ADVISORY_LOCKS))
def test_session_advisory_locks_are_refused_by_name_and_call(name):
    for sql in (
        f'SELECT {name}(1)',
        f'SELECT pg_catalog.{name}(1)',
        f'SELECT {name.upper()} /* c */ (1)',
        f'SELECT "{name}"(1)',
        f'SELECT 1 FROM t WHERE {name}(hashtext(x))',
    ):
        assert _refused(sql), sql
        assert _refused(sql, read_path=True), sql


def test_advisory_lock_words_that_call_nothing_are_taken():
    # The mutation pair: in a string, a comment, a quoted name of another case, or not followed by (
    assert not _refused("SELECT 'pg_advisory_lock(1)'")
    assert not _refused('SELECT 1 /* pg_advisory_lock(1) */')
    assert not _refused('SELECT "PG_ADVISORY_LOCK"(1)')
    assert not _refused('SELECT pg_advisory_lock FROM t')
    assert not _refused('SELECT pg_advisory_xact_lock(1)')
    assert not _refused('SELECT pg_try_advisory_xact_lock_shared(1)')


def test_call_is_refused_on_the_read_paths_only():
    # DO is refused on every path on PostgreSQL (test_on_postgresql_do_and_a_routines_creation_are_refused_...)
    assert _refused('CALL p()', read_path=True)
    assert not _refused('CALL p()')


def test_ordinary_statements_are_taken_on_every_path():
    for sql in ('SELECT 1', 'WITH x AS (SELECT 1) SELECT * FROM x', 'EXPLAIN SELECT 1', 'SHOW search_path'):
        assert not _refused(sql, read_path=True)
    for sql in ('INSERT INTO t VALUES (1)', 'UPDATE t SET a = 1', 'CREATE TABLE t (a int)', 'DELETE FROM t'):
        assert not _refused(sql)
        assert not _refused(sql, in_transaction=True)


# ==== SQLite ===================================================================


@pytest.mark.parametrize('name, sql, count, keyword, postgres', SQLITE, ids=[case[0] for case in SQLITE])
def test_sqlite_block_comments_do_not_nest(name, sql, count, keyword, postgres):
    assert statement_count(sql, 'sqlite') == count
    assert parse_statement(sql, 'sqlite').first_keyword == keyword
    if postgres is None:
        with pytest.raises(StatementError):
            statement_count(sql)
    else:
        assert statement_count(sql) == postgres


@pytest.mark.parametrize('sql', ['SELECT $1 AS [a;b]', 'SELECT $1 AS `a;b`', 'SELECT $1 AS `a``;b`'])
def test_sqlite_bracket_and_backtick_names_are_one_token(sql):
    """SQLite reads [a;b] and `a;b` as one quoted name, so the ; inside is no statement end; PostgreSQL does not.

    Before (CodeRabbit, #3745): the scanner read the ; inside as a statement end and refused the query.
    """
    assert statement_count(sql, 'sqlite') == 1
    text, values = driver_sql(parse_statement(sql, 'sqlite'), [7], 'sqlite')
    assert values == (7,) and text.count('?') == 1


@pytest.mark.parametrize('sql', ['SELECT 1 AS [a', 'SELECT 1 AS `a', 'SELECT 1 AS `a``'])
def test_sqlite_a_quoted_name_never_closed_is_refused(sql):
    with pytest.raises(StatementError, match='never closed'):
        statement_count(sql, 'sqlite')


def test_a_sqlite_line_comment_ends_at_lf_only_and_a_postgresql_one_at_cr_too():
    """SQLite keeps reading a -- comment past a bare CR (only LF ends it); PostgreSQL ends it at CR or LF.

    Before (CodeRabbit, #3745): ``SELECT $1 -- note\\r, $2`` was read with two placeholders for SQLite, which sees one.
    """
    sql = 'SELECT $1 -- note\r, $2'
    sqlite = parse_statement(sql, 'sqlite')
    assert [sqlite.text[s:e] for k, s, e in _spans(sqlite) if k == statements.PARAM] == ['$1']
    postgres = parse_statement(sql)
    assert [postgres.text[s:e] for k, s, e in _spans(postgres) if k == statements.PARAM] == ['$1', '$2']


def _spans(statement):
    """Each token of a parsed statement as (kind, start, end)."""
    return [(statement.kind(index), *statement.span(index)) for index in range(len(statement))]


def test_a_commit_sqlite_reads_past_a_nested_comment_is_refused():
    # Read by PostgreSQL's rules, this text is one SELECT; SQLite's tokenizer runs its COMMIT. The door reads it
    # in its target's dialect, so the rule sees the COMMIT
    sql = '/* /* */ COMMIT; -- */ SELECT 1'
    with pytest.raises(StatementError, match='end or open a transaction'):
        refuse_statement(parse_statement(sql, 'sqlite'), read_path=True, in_transaction=False)
    refuse_statement(parse_statement(sql), read_path=True, in_transaction=False)


# ==== Live: what a PostgreSQL server runs =======================================


def _psycopg2_connect_args(dsn: str) -> dict:
    """The keyword arguments psycopg2.connect takes for a SQLAlchemy URL, its client encoding set to UTF-8.

    SQLAlchemy's psycopg2 dialect reads the URL as an engine on it would, repeated ``host`` options (failover)
    included; only ``client_encoding`` is set here, in the arguments, so a URL that already names it does not pass
    it twice (a TypeError).
    """
    from sqlalchemy.engine import make_url

    url = make_url(dsn).set(drivername='postgresql+psycopg2')
    _args, params = url.get_dialect()().create_connect_args(url)
    params['client_encoding'] = 'UTF8'
    return params


def test_the_live_dsn_keeps_repeated_hosts_and_sets_utf8():
    params = _psycopg2_connect_args(
        'postgresql://u:p@/db?host=h1:5432&host=h2:5433&client_encoding=latin1&sslmode=require'
    )
    assert params['host'] == 'h1,h2'
    assert params['port'] == '5432,5433'
    assert params['client_encoding'] == 'UTF8'
    assert params['sslmode'] == 'require'


@pytest.fixture(scope='module')
def live_postgres():
    """A psycopg2 connection on a scratch schema holding the probe's sequence; skipped without ``RR_TEST_PG_DSN``."""
    dsn = os.environ.get('RR_TEST_PG_DSN')
    if not dsn:
        pytest.skip('Set RR_TEST_PG_DSN to run the statement scanner against a live PostgreSQL server')
    psycopg2 = pytest.importorskip('psycopg2')
    conn = psycopg2.connect(**_psycopg2_connect_args(dsn))
    conn.autocommit = True
    schema = f'rr_statements_{uuid4().hex[:12]}'
    with conn.cursor() as cur:
        cur.execute(f'CREATE SCHEMA {schema}')
        cur.execute(f'SET search_path TO {schema}')
        cur.execute('SET standard_conforming_strings = on')
        cur.execute('CREATE SEQUENCE rr_probe')
    try:
        yield psycopg2, conn
    finally:
        with conn.cursor() as cur:
            cur.execute(f'DROP SCHEMA {schema} CASCADE')
        conn.close()


def _executed(conn, sql):
    """How many statements of ``sql`` the server ran: the probe sequence's steps across it."""
    with conn.cursor() as cur:
        cur.execute("SELECT nextval('rr_probe')")
        before = cur.fetchone()[0]
        cur.execute(sql)
        cur.execute("SELECT nextval('rr_probe')")
        after = cur.fetchone()[0]
    return after - before - 1


def test_live_postgres_runs_as_many_statements_as_the_scanner_counts(live_postgres):
    _, conn = live_postgres
    inputs = [(name, sql) for name, sql, _ in COUNTED] + [
        (f'generated {i}', sql) for i, (sql, _) in enumerate(generated())
    ]
    disagreements = []
    for name, sql in inputs:
        ran, counted = _executed(conn, sql), statement_count(sql)
        if ran != counted:
            disagreements.append((name, sql, ran, counted))
    assert disagreements == []


@pytest.mark.parametrize('name, sql', UNTERMINATED, ids=[case[0] for case in UNTERMINATED])
def test_live_postgres_refuses_what_the_scanner_finds_unterminated(live_postgres, name, sql):
    psycopg2, conn = live_postgres
    with pytest.raises(StatementError):
        statement_count(sql)
    with pytest.raises(psycopg2.Error):
        with conn.cursor() as cur:
            cur.execute(sql)


def test_live_postgres_runs_a_bind_name_in_a_literal_as_one_value(live_postgres):
    # Through driver_sql: the payload is one value, the temp table is never made
    _, conn = live_postgres
    statement = parse_statement("SELECT ':b1' AS a, $1 AS b")
    text, values = driver_sql(statement, [PAYLOAD], 'postgresql')
    with conn.cursor() as cur:
        one_wire_statement(cur.mogrify(text, values).decode('utf-8'), 'postgresql', 'select')
        cur.execute(text, values)
        assert cur.fetchall() == [(':b1', PAYLOAD)]
        cur.execute("SELECT to_regclass('pg_temp.pwn_a3') IS NULL")
        assert cur.fetchone()[0] is True


def test_live_postgres_declares_every_query_and_refuses_a_modifying_with(live_postgres):
    # The facts the row routes rest on: DECLARE takes a parenthesised query and a UNION of them, refuses a data-
    # modifying WITH (0A000) and DML (42601); the RETURNING wrap runs its DML whole with LIMIT on the plain cursor
    psycopg2, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_wrap (a int)')
            for query in ('(SELECT 1)', '(SELECT 1) UNION ALL (SELECT 2)', 'SELECT 1 AS update', 'SELECT 1 AS into'):
                cur.execute(f'DECLARE rr_c CURSOR FOR {query}')
                cur.execute('CLOSE rr_c')
            for refused, code in (
                ('WITH d AS (DELETE FROM rr_wrap RETURNING a) SELECT a FROM d', '0A000'),
                ('INSERT INTO rr_wrap VALUES (1) RETURNING a', '42601'),
            ):
                cur.execute('SAVEPOINT rr_s')
                with pytest.raises(psycopg2.Error) as caught:
                    cur.execute(f'DECLARE rr_c CURSOR FOR {refused}')
                assert caught.value.pgcode == code
                cur.execute('ROLLBACK TO SAVEPOINT rr_s')
            wrapped = returning_statement(
                parse_statement('INSERT INTO rr_wrap SELECT g FROM generate_series(1, 50) g RETURNING a'), 4
            )
            cur.execute(wrapped.text)
            assert len(cur.fetchall()) == 4
            cur.execute('SELECT count(*) FROM rr_wrap')
            assert cur.fetchone()[0] == 50
    finally:
        conn.rollback()
        conn.autocommit = True


def test_live_postgres_guards_the_returning_wrappers_bytes(live_postgres):
    # A RETURNING row read as text through the guard's alias ((rr_q.*)::text) works, a column named
    # rr_returning does not stand in for the row, and no row after the crossing one is sent, while the DML runs
    # whole
    _, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_guard (a int, b text)')
            statement = parse_statement(
                "INSERT INTO rr_guard SELECT g, repeat('x', 100) FROM generate_series(1, 50) g "
                "RETURNING 'x' AS rr_returning, a, b"
            )
            cur.execute(returning_statement(statement, 51, max_bytes=1000).text)
            rows = cur.fetchall()
            assert 5 <= len(rows) < 50
            # The outer query has no ORDER BY, so the crossing row need not come last: exactly one row's running size
            # passes the cap, and every row was sent while the rows before it stayed within it
            assert sum(1 for row in rows if row[-1] > 1000) == 1
            assert all(row[-1] - row[-2] <= 1000 for row in rows)
            # Each row measured whole (its 100-byte b), never as the one-byte rr_returning column
            assert all(row[-2] > 100 for row in rows)
            cur.execute('SELECT count(*) FROM rr_guard')
            assert cur.fetchone()[0] == 50
    finally:
        conn.rollback()
        conn.autocommit = True


def test_live_postgres_runs_the_guards_on_every_query_form_and_keeps_its_order(live_postgres):
    # The cumulative and the paging guard over VALUES, TABLE, a UNION in parentheses and ORDER BY; the
    # window over the subquery keeps the subquery's order (a SubqueryScan under a WindowAgg sorts nothing)
    _, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_forms (a int)')
            cur.execute('INSERT INTO rr_forms SELECT g FROM generate_series(1, 2000) g')
            for sql, expected, ordered in (
                ('SELECT a FROM rr_forms ORDER BY a DESC', list(range(2000, 0, -1)), True),
                ('VALUES (3), (1), (2)', [3, 1, 2], True),
                ('TABLE rr_forms', list(range(1, 2001)), False),
                ('(SELECT 1) UNION ALL (SELECT 2)', [1, 2], True),
            ):
                for wrapped in (
                    guarded_query(parse_statement(sql), 1, cap=10**9, suffix='t1'),
                    guarded_query(parse_statement(sql), 1, cap=10**9, suffix='t2', ahead=500),
                    chunked_query(parse_statement(sql), 1, cap=10**9, chunk=32768, suffix='t5'),
                ):
                    cur.execute(wrapped.text)
                    rows = [row[0] for row in cur.fetchall()]
                    assert (rows if ordered else sorted(rows)) == expected
    finally:
        conn.rollback()
        conn.autocommit = True


def test_live_postgres_declares_a_guarded_cursor_in_every_form_the_door_wraps(live_postgres):
    # The chunk guard on a live server, NO SCROLL (the door adds it when neither SCROLL nor NO
    # SCROLL is given) and WITH HOLD: small rows whole (part 0); a row over the chunk as parts of its columns' texts
    # (base64, the lengths and the part count on the first), joined exactly; a row over the cap as NULLs and the flag
    psycopg2, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_cur (a int, b text)')
            cur.execute(
                "INSERT INTO rr_cur SELECT g, CASE WHEN g = 3 THEN repeat('é', 600) WHEN g = 4 THEN "
                "repeat('x', 9000) ELSE 'a' END FROM generate_series(1, 5) g"
            )
            for sql in (
                'DECLARE rr_c CURSOR FOR SELECT a, b FROM rr_cur ORDER BY a',
                'DECLARE rr_c CURSOR WITH HOLD FOR SELECT a, b FROM rr_cur ORDER BY a',
            ):
                statement = parse_statement(sql)
                cur.execute('SAVEPOINT rr_s')
                cur.execute(
                    declare_statement(statement, declare_plan(statement), 2, cap=5000, chunk=100, suffix='t3').text
                )
                # (a, b, over, part, parts, lengths, chunk): rows 1 and 2 whole
                cur.execute('FETCH FORWARD 2 FROM rr_c')
                assert [row[:4] for row in cur.fetchall()] == [(1, 'a', False, 0), (2, 'a', False, 0)]
                # Row 3: 1201 bytes of text ('3' and 600 two-byte characters) in 13 parts of 100 bytes, joined exactly
                cur.execute('FETCH FORWARD 13 FROM rr_c')
                parts = cur.fetchall()
                assert [row[3] for row in parts] == list(range(1, 14)) and parts[0][4] == 13
                assert parts[0][:3] == (None, None, False) and list(parts[0][5]) == [1, 1200]
                data = b''.join(base64.b64decode(row[6]) for row in parts)
                assert data.decode('utf-8') == '3' + 'é' * 600
                # Row 4: past the cap, NULLs and the flag; row 5 whole
                cur.execute('FETCH FORWARD 2 FROM rr_c')
                assert [row[:4] for row in cur.fetchall()] == [(None, None, True, 0), (5, 'a', False, 0)]
                # NO SCROLL: PostgreSQL refuses a backward fetch
                with pytest.raises(psycopg2.Error):
                    cur.execute('FETCH BACKWARD 1 FROM rr_c')
                cur.execute('ROLLBACK TO SAVEPOINT rr_s')
                cur.execute('CLOSE ALL')
    finally:
        conn.rollback()
        conn.autocommit = True


def test_live_postgres_refuses_the_wrapper_for_a_views_rules_and_answers_it_unwrapped(live_postgres):
    # The fact the database door's retry rests on: a multi-statement DO INSTEAD rule cannot run in a data-modifying
    # WITH (0A000, "... rules are not supported for data-modifying statements in WITH"); unwrapped it is answered
    psycopg2, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_base (a int)')
            cur.execute('CREATE TEMP TABLE rr_log (a int)')
            cur.execute('CREATE TEMP VIEW rr_view AS SELECT a FROM rr_base')
            cur.execute(
                'CREATE RULE rr_insert AS ON INSERT TO rr_view DO INSTEAD '
                '(INSERT INTO rr_base VALUES (new.a) RETURNING rr_base.a; INSERT INTO rr_log VALUES (new.a))'
            )
            statement = parse_statement('INSERT INTO rr_view VALUES (7) RETURNING a')
            cur.execute('SAVEPOINT rr_s')
            with pytest.raises(psycopg2.Error) as caught:
                cur.execute(returning_statement(statement, 5).text)
            assert caught.value.pgcode == '0A000'
            assert 'rules are not supported for data-modifying statements in WITH' in str(caught.value)
            cur.execute('ROLLBACK TO SAVEPOINT rr_s')
            cur.execute(statement.text)
            assert cur.fetchall() == [(7,)]
    finally:
        conn.rollback()
        conn.autocommit = True


def test_the_module_names_its_public_surface():
    assert set(statements.__all__) >= {
        'statement_count',
        'one_statement',
        'parse_statement',
        'refuse_statement',
        'driver_sql',
        'one_wire_statement',
        'row_route',
        'returning_statement',
        'MAX_STATEMENT_CHARS',
    }


@pytest.mark.parametrize(
    'sql, verb',
    [
        ('BEGIN', 'begin'),
        ('begin transaction', 'begin'),
        ('START TRANSACTION', 'begin'),
        ('COMMIT WORK', 'commit'),
        ('END', 'commit'),
        ('ROLLBACK', 'rollback'),
        ('ABORT TRANSACTION', 'rollback'),
        ('BEGIN ISOLATION LEVEL SERIALIZABLE', None),
        ('ROLLBACK TO SAVEPOINT a', None),
        ('COMMIT AND CHAIN', None),
        ("PREPARE TRANSACTION 'x'", None),
        ('START TRANSACTION READ ONLY', None),
        ('SELECT 1', None),
    ],
)
def test_only_a_bare_transaction_statement_names_a_door_operation(sql, verb):
    assert transaction_verb(parse_statement(sql, 'postgresql')) == verb


@pytest.mark.parametrize(
    'sql',
    [
        'COPY t TO STDOUT',
        'copy (select 1) to stdout with (format csv)',
        'COPY t TO /* a comment */ STDOUT CSV',
        'COPY t (a, b) FROM STDIN',
        'COPY t FROM -- a comment\n stdin',
        'COPY "T" FROM STDIN WITH (FORMAT binary)',
    ],
)
@pytest.mark.parametrize('read_path', [True, False])
def test_copy_to_or_from_the_client_is_refused_in_every_spelling_before_it_is_sent(sql, read_path):
    # psycopg2 refuses both once the server has started the COPY (on develop too), which left a
    # backend mid-COPY; refused before sending, so no node loses anything it ever had
    with pytest.raises(StatementError) as refused:
        refuse_statement(parse_statement(sql, 'postgresql'), read_path=read_path, in_transaction=False)
    assert str(refused.value) == CLIENT_COPY_REFUSAL


@pytest.mark.parametrize(
    'sql',
    [
        "COPY t TO '/tmp/out.csv'",
        "COPY t FROM '/tmp/in.csv' WITH (FORMAT csv)",
        "COPY t FROM PROGRAM 'cat /tmp/x'",
        "COPY (SELECT 1 FROM stdin) TO '/tmp/f'",
    ],
)
def test_copy_to_or_from_a_server_file_or_a_program_is_left_to_the_databases_own_permissions(sql):
    # The mutation pair: a server file or PROGRAM is not the client; the role needs pg_*_server_files / _program
    refuse_statement(parse_statement(sql, 'postgresql'), read_path=False, in_transaction=False)


# ==== Bodies the rules cannot read, and the settings they could change ======================================


def _refusal(sql: str, read_path: bool, dialect: str = 'postgresql') -> str:
    """The words refuse_statement raises for ``sql`` on one path; ``''`` when it takes it."""
    try:
        refuse_statement(parse_statement(sql, dialect), read_path=read_path, in_transaction=True)
    except StatementError as error:
        return str(error)
    return ''


@pytest.mark.parametrize(
    'sql',
    [
        'DO $$ BEGIN PERFORM 1; END $$',
        'DO LANGUAGE plpgsql $$ BEGIN PERFORM 1; END $$',
        '/* first */ do $b$ begin null; end $b$',
        'CREATE FUNCTION f() RETURNS int LANGUAGE plpgsql AS $$ BEGIN RETURN 1; END $$',
        "CREATE OR REPLACE FUNCTION f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
        'CREATE FUNCTION f() RETURNS int LANGUAGE sql RETURN 1',
        'CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC END',
        "CREATE PROCEDURE p() LANGUAGE sql AS 'SELECT 1'",
        'CREATE OR REPLACE PROCEDURE p() LANGUAGE plpgsql AS $$ BEGIN NULL; END $$',
        "CREATE /* a */ OR /* b */ REPLACE FUNCTION f() RETURNS int AS 'SELECT 1' LANGUAGE sql",
        'create function "F"() returns int language sql as $$select 1$$',
    ],
)
@pytest.mark.parametrize('read_path', [False, True], ids=['execute', 'read'])
def test_on_postgresql_do_and_a_routines_creation_are_refused_with_the_same_words_on_every_path(sql, read_path):
    # Every PostgreSQL target is a RocketRide-hosted database: a body the rules cannot read never reaches it
    assert _refusal(sql, read_path) == UNREAD_BODY_REFUSAL


def test_a_body_inside_a_second_statement_or_split_by_its_own_semicolons_is_refused_before_the_rules():
    # One statement per call: the refused statement cannot hide behind another, and a body whose own statements end
    # in ; reads as more than one
    for sql in (
        'SELECT 1; DO $$ BEGIN NULL; END $$',
        'CREATE FUNCTION f() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; END',
    ):
        with pytest.raises(StatementError, match='exactly one per call'):
            parse_statement(sql, 'postgresql')


@pytest.mark.parametrize(
    'sql',
    [
        # The mutation pairs: DO and CREATE later in a statement are no body of their own
        'INSERT INTO t VALUES (1) ON CONFLICT DO NOTHING',
        'CREATE RULE r AS ON INSERT TO v DO INSTEAD INSERT INTO t VALUES (new.a)',
        'CREATE TABLE t (create_function int, "function" int)',
        # A statement that names a function the database already has, never one the node wrote here
        'CREATE AGGREGATE a(int) (SFUNC = int4pl, STYPE = int)',
        'CREATE TRIGGER g BEFORE UPDATE ON t FOR EACH ROW EXECUTE FUNCTION suppress_redundant_updates_trigger()',
        'CREATE EXTENSION IF NOT EXISTS pg_trgm',
        'ALTER FUNCTION f() SET search_path = public',
        "SELECT name, setting FROM pg_catalog.pg_settings WHERE name = 'work_mem'",
        # A copy of pg_settings holds rows and no update rule: it only reads
        'CREATE TABLE t AS SELECT * FROM pg_settings',
        'CREATE MATERIALIZED VIEW m AS SELECT name, setting FROM pg_catalog.pg_settings',
    ],
)
def test_statements_that_carry_no_body_of_their_own_are_still_taken(sql):
    assert _refusal(sql, read_path=False) == ''


def test_on_sqlite_the_body_rule_does_not_apply():
    # The OSS door's SQLite has no DO and no routines: its words are SQLite's own, unchanged
    for sql in ('CREATE FUNCTION f', 'DO 1', "UPDATE pg_settings SET setting = '1' WHERE name = 'x'"):
        assert _refusal(sql, read_path=False, dialect='sqlite') == ''


@pytest.mark.parametrize(
    'sql',
    [
        "UPDATE pg_settings SET setting = '1GB' WHERE name = 'work_mem'",
        "UPDATE pg_catalog.pg_settings SET setting = '1GB' WHERE name = 'work_mem'",
        'UPDATE ONLY "pg_catalog"."pg_settings" SET setting = \'1GB\' WHERE name = \'work_mem\'',
        "update /* x */ PG_SETTINGS set setting = 'on' where name = 'search_path'",
        "WITH u AS (UPDATE pg_settings SET setting = '1GB' WHERE name = 'work_mem' RETURNING 1) SELECT * FROM u",
        "CREATE RULE r AS ON INSERT TO t DO ALSO UPDATE pg_settings SET setting = '1GB' WHERE name = 'work_mem'",
        # Past a database name, and ONLY's parenthesis
        "UPDATE tenant_db.pg_catalog.pg_settings SET setting = '1GB' WHERE name = 'work_mem'",
        "UPDATE ONLY (pg_settings) SET setting = '1GB' WHERE name = 'work_mem'",
        "UPDATE ONLY ((pg_catalog.pg_settings)) SET setting = '1GB' WHERE name = 'work_mem'",
        # Anything made over it: an update of the view sets what it names under another name
        'CREATE TEMP VIEW s AS SELECT * FROM pg_settings',
        'CREATE OR REPLACE VIEW s AS SELECT name, setting FROM pg_catalog.pg_settings',
        'CREATE OR REPLACE RULE r AS ON INSERT TO t DO ALSO SELECT * FROM pg_settings',
    ],
)
@pytest.mark.parametrize('read_path', [False, True], ids=['execute', 'read'])
def test_an_update_of_pg_settings_is_refused_on_every_path(sql, read_path):
    # PostgreSQL's rule on the view makes it set_config of whatever setting it names, which no rule reads
    assert _refusal(sql, read_path) == SETTINGS_UPDATE_REFUSAL


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT set_config('work_mem', '1GB', false)",
        "SELECT pg_catalog.set_config('work_mem', '1GB', true)",
        'SELECT "pg_catalog"."set_config"(\'work_mem\', \'1GB\', true)',
        "SELECT PG_CATALOG.Set_Config('WORK_MEM', '1GB', true)",
        "SELECT pg_catalog /*a*/ . /*b*/ set_config /*c*/ ( /*d*/ 'work_mem' , '1GB', true)",
        "WITH s AS (SELECT set_config('work_mem', '1GB', true)) SELECT * FROM s",
        "VALUES (set_config('work_mem', '1GB', true))",
        "SELECT (SELECT set_config('hash_mem_multiplier', '100', true))",
        "SELECT * FROM set_config('maintenance_work_mem', '1GB', true)",
        "SELECT set_config(new_value => '1GB', setting_name => 'work_mem', is_local => true)",
        "SELECT set_config(lower('WORK_MEM'), '1GB', true)",
        "SELECT set_config($$work_mem$$, '1GB', true)",
        "SELECT set_config($1, '1GB', true)",
        "CREATE TABLE t (a text DEFAULT set_config('work_mem', '1GB', false))",
        "CREATE VIEW v AS SELECT set_config('temp_buffers', '1GB', false)",
        "CREATE RULE r AS ON INSERT TO t DO ALSO SELECT set_config('work_mem', '1GB', false)",
        "CREATE POLICY p ON t USING (set_config('work_mem', '1GB', false) IS NOT NULL)",
        "CREATE INDEX i ON t ((set_config('work_mem', '1GB', false)))",
        'CREATE AGGREGATE a(text) (SFUNC = set_config, STYPE = text)',
        'CREATE OPERATOR === (FUNCTION = set_config, LEFTARG = text, RIGHTARG = text)',
        'CREATE CAST (text AS bool) WITH FUNCTION set_config(text, text, bool)',
        # A support function named by a string literal: PostgreSQL reads it as the function's name
        "CREATE AGGREGATE pg_temp.cfg(text, boolean) (SFUNC = 'set_config', STYPE = text, INITCOND = 'work_mem')",
        "CREATE AGGREGATE cfg(text, boolean) (SFUNC = 'pg_catalog.set_config', STYPE = text)",
        "CREATE OPERATOR === (FUNCTION = 'set_config', LEFTARG = text, RIGHTARG = text)",
        "CREATE AGGREGATE a(text) (SFUNC = 'dblink', STYPE = text)",
        # A string no plain literal after = in a CREATE or ALTER: the door cannot read it
        'CREATE AGGREGATE cfg(text, boolean) (SFUNC = $$set_config$$, STYPE = text)',
        "CREATE AGGREGATE cfg(text, boolean) (SFUNC = E'set_config', STYPE = text)",
        "CREATE AGGREGATE cfg(text, boolean) (SFUNC = U&'set_config', STYPE = text)",
        'CREATE OPERATOR === (FUNCTION = $f$set_config$f$, LEFTARG = text, RIGHTARG = text)',
        'SET "WORK_MEM" = \'1GB\'',
        "ALTER ROUTINE f() SET temp_buffers = '1GB'",
    ],
)
@pytest.mark.parametrize('read_path', [False, True], ids=['execute', 'read'])
def test_every_direct_form_of_changing_a_memory_setting_is_refused_on_every_path(sql, read_path):
    # The forms the rules read without a body: set_config however it is spelled or wherever it stands, the support
    # function a CREATE names, and SET with a quoted name (GUC names compare case-insensitively)
    assert _refusal(sql, read_path) != ''
