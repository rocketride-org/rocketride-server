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
Tests for ai.common.database.statements: the one-statement scanner and its rules (review A3).

The scanner's counts are checked against the corpus
(:mod:`statement_corpus`), and, when ``RR_TEST_PG_DSN`` names a PostgreSQL
(a SQLAlchemy URL, the variable the store suites use), against what a live
server runs: every corpus input is sent as one simple query on a scratch
schema, and the statements the server ran (counted by the probe's sequence)
must equal the scanner's count.
"""

from __future__ import annotations

import ast
import os
import time
import tracemalloc
from pathlib import Path
from uuid import uuid4

import pytest

from ai.common.database import statements
from ai.common.database.statements import (
    BOUND_SETTINGS,
    MAX_STATEMENT_CHARS,
    ROWS_CURSOR,
    ROWS_FETCH,
    ROWS_NONE,
    ROWS_RETURNING,
    SESSION_ADVISORY_LOCKS,
    StatementError,
    driver_sql,
    fetch_statement,
    first_keyword,
    one_statement,
    one_wire_statement,
    parse_statement,
    refuse_statement,
    returning_statement,
    row_route,
    statement_count,
    transaction_verb,
)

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
        # A5, the review's inputs: the keyword test sent each to the plain cursor, which buffered the whole result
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
    # Failing first (Proxy's audit): FETCH went through DECLARE, which cannot take it, so a node's own cursor was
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
    # The mutation pair: with EXECUTE_REFUSED reversed (Rod's decisions item 53) it is taken, and sent as it is
    monkeypatch.setattr(statements, 'EXECUTE_REFUSED', False)
    refuse_statement(parse_statement('EXECUTE p(1)'), read_path=False, in_transaction=False)
    assert row_route(parse_statement('EXECUTE p(1)')) == ROWS_NONE


def test_the_returning_wrapper_bounds_its_bytes_on_the_server():
    # A5-ii: the LIMIT bounds rows only; the guard sends no row after the one whose running size passes the cap
    wrapped = returning_statement(parse_statement('INSERT INTO t VALUES ($1) RETURNING a'), 11, max_bytes=500)
    assert wrapped.text == (
        'WITH rr_returning AS (INSERT INTO t VALUES ($1) RETURNING a) SELECT * FROM (SELECT rr_returning.*, '
        'pg_catalog.octet_length(rr_returning::pg_catalog.text) AS rr_row_bytes, '
        'pg_catalog.sum(pg_catalog.octet_length(rr_returning::pg_catalog.text)) OVER (ROWS BETWEEN UNBOUNDED '
        'PRECEDING AND CURRENT ROW) AS rr_total_bytes FROM rr_returning) rr_guarded WHERE rr_total_bytes - '
        'rr_row_bytes <= 500 LIMIT 11'
    )
    assert statement_count(wrapped.text) == 1 and driver_sql(wrapped, [7], 'postgresql')[1] == {'p1': 7}
    # The mutation pair: with no byte cap, rows only
    assert 'rr_total_bytes' not in returning_statement(parse_statement('DELETE FROM t RETURNING a'), 11).text


def test_dml_returning_is_wrapped_with_a_limit_and_its_own_with_list_kept():
    wrapped = returning_statement(parse_statement('INSERT INTO t VALUES ($1) RETURNING a'), 11)
    assert (
        wrapped.text
        == 'WITH rr_returning AS (INSERT INTO t VALUES ($1) RETURNING a) SELECT * FROM rr_returning LIMIT 11'
    )
    assert wrapped.first_keyword == 'with'
    # A WITH list stays in front, the main statement becomes the last CTE (data-modifying WITH must be top level)
    sql = 'WITH d AS (DELETE FROM t RETURNING a) SELECT a FROM d WHERE a > $1'
    assert returning_statement(parse_statement(sql), 3).text == (
        'WITH d AS (DELETE FROM t RETURNING a), rr_returning AS (SELECT a FROM d WHERE a > $1) '
        'SELECT * FROM rr_returning LIMIT 3'
    )
    # The placeholders are kept for the driver's text
    assert driver_sql(wrapped, [7], 'postgresql')[1] == {'p1': 7}


# ==== The driver's text (review A3: the bind injection) ==========================


@pytest.mark.parametrize('name, sql, params, postgres, sqlite, sqlite_values', BINDS, ids=[case[0] for case in BINDS])
def test_only_a_real_placeholder_is_bound_and_everything_else_is_text(
    name, sql, params, postgres, sqlite, sqlite_values
):
    statement = parse_statement(sql)
    text, values = driver_sql(statement, params, 'postgresql')
    assert text == postgres
    assert values == {f'p{n}': params[n - 1] for n in range(1, len(params) + 1) if f'%(p{n})s' in postgres}
    # SQLite binds each ? in order: the values themselves, so a $n out of order or used twice gets its own value
    # (CodeRabbit round 2, #3745: the tuple's length alone passed a wrong value)
    text, values = driver_sql(parse_statement(sql, 'sqlite'), params, 'sqlite')
    assert text == sqlite
    assert values == sqlite_values


def test_the_reviews_injection_binds_its_payload_as_one_value():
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
    # psycopg2 reads % only when it gets values: none are given, so a % stays one %. The comment sits inside the
    # statement: Statement.text runs from its first token to its last, so a trailing comment is never sent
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
    assert imported <= {'__future__', 're', 'array', 'dataclasses', 'typing'}


# ==== The length cap and the scanner's cost (review A3) ==========================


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
    # Egres's scan_mem.py at a fifth of the size: one Token object per character took about 150 bytes a character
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


def test_the_scanner_is_linear_on_the_reviews_shapes():
    # Each of these took a quadratic or per-character path once; a tenth of the cap each, well under a second
    size = MAX_STATEMENT_CHARS // 10
    shapes = [
        'SELECT ' + '$a$x$a$ ' * (size // 8),
        "SELECT 'a'" + "\n'a'" * (size // 4),
        "SELECT 'a'" + ' ' * size,
        "SELECT '" + "''" * (size // 2) + "'",
        'SELECT ' + '/*' * (size // 4) + '*/' * (size // 4) + ' 1',
        "SELECT 'a'" + '\n--x' * (size // 4),
        ("'a'" + ' ' * 50) * (size // 53),
        'SELECT 1' + ' -- c\n' * (size // 6),
    ]
    for sql in shapes:
        started = time.perf_counter()
        statement_count(sql)
        assert time.perf_counter() - started < 5, sql[:20]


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


# ==== Valid SQL is taken (review A3: no false refusals) ==========================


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
    'sql', ['SET search_path TO app', 'SET LOCAL work_mem = 65536', 'RESET search_path', 'SET CONSTRAINTS ALL DEFERRED']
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


@pytest.mark.parametrize('sql', ['CALL p()', 'DO $$ BEGIN END $$', 'do language plpgsql $$ BEGIN END $$'])
def test_call_and_do_are_refused_on_the_read_paths_only(sql):
    assert _refused(sql, read_path=True)
    assert not _refused(sql)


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


def test_live_postgres_runs_the_injection_as_one_statement(live_postgres):
    # Egres's pg_inject.py through driver_sql: the payload is one value, the temp table is never made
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
    # The facts A5's routes rest on: DECLARE takes a parenthesised query and a UNION of them, refuses a data-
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
    # A5-ii: a RETURNING row read as text (rr_returning::text) works, and no row after the crossing one is sent,
    # while the DML still runs whole
    _, conn = live_postgres
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute('CREATE TEMP TABLE rr_guard (a int, b text)')
            statement = parse_statement(
                "INSERT INTO rr_guard SELECT g, repeat('x', 100) FROM generate_series(1, 50) g RETURNING a, b"
            )
            cur.execute(returning_statement(statement, 51, max_bytes=1000).text)
            rows = cur.fetchall()
            assert 5 <= len(rows) < 50
            # The outer query has no ORDER BY, so the crossing row need not come last: exactly one row's running size
            # passes the cap, and every row was sent while the rows before it stayed within it (CodeRabbit round 2)
            assert sum(1 for row in rows if row[-1] > 1000) == 1
            assert all(row[-1] - row[-2] <= 1000 for row in rows)
            assert all(row[-2] > 100 for row in rows)
            cur.execute('SELECT count(*) FROM rr_guard')
            assert cur.fetchone()[0] == 50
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
