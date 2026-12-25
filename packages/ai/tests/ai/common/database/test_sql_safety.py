"""
Unit tests for ai.common.database.sql_safety.is_sql_safe.

is_sql_safe is the shape check that filters LLM-generated SQL before the
relational-DB drivers run it. Only SELECT (optionally behind EXPLAIN) is
allowed; everything else (mutation, DDL, WITH, file IO, CALL, etc.) must be
rejected, and so must a SELECT with INTO or a row lock. These tests exercise
the allowlist, the masking of literals and comments under PostgreSQL and MySQL
rules, multi-statement input, and the clauses that make a SELECT write.
"""

import pytest

from ai.common.database.sql_safety import _normalize_glued_numbers, is_sql_safe


# ---------------------------------------------------------------------------
# Allowed statements
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT 1',
        '   SELECT col FROM t   ',
        'EXPLAIN SELECT 1',
        'explain select 1',
        'SELECT 1;',
    ],
)
def test_allows_select_variants(sql):
    """Every SELECT / EXPLAIN-SELECT form must be accepted."""
    assert is_sql_safe(sql) is True


# ---------------------------------------------------------------------------
# Disallowed statements (mutation / DDL / file / control / CTE)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        # One allowlist refuses every other statement kind: one of each shape stands for the rest
        'INSERT INTO t VALUES (1)',
        'DROP TABLE t',
        'SET search_path = public',
        'DO $$ BEGIN END $$',
        # WITH (CTE) is intentionally rejected. PostgreSQL allows
        # CTE-into-mutation (e.g. `WITH x AS (...) DELETE FROM t WHERE ...`)
        # so a naive WITH allowlist would let writes through. See the
        # is_sql_safe docstring for the design note.
        'WITH cte AS (SELECT 1) SELECT * FROM cte',
    ],
)
def test_rejects_non_read_only(sql):
    """Any statement that does not start with SELECT (or EXPLAIN SELECT) is rejected."""
    assert is_sql_safe(sql) is False


# ---------------------------------------------------------------------------
# Multi-statement chains where ONE statement is bad
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT 1; DROP TABLE t',
        # On PostgreSQL a ;-chain can end the read-only transaction or lift its time limit
        'SELECT 1; COMMIT; INSERT INTO t VALUES (1)',
        'SELECT 1; SELECT 2',
        'EXPLAIN SELECT 1; SELECT 2',
    ],
)
def test_rejects_more_than_one_statement_even_reads(sql):
    """A generated query is one statement; any ;-chain is refused, a chain of reads too.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is False


@pytest.mark.parametrize(
    'sql',
    [
        # PostgreSQL reads a$$x$ as one name (a name may hold $), so no dollar quote hides the ';', and the #
        # hides the rest from the MySQL reading
        'SELECT 1 #2 AS a$$x$; SELECT 2 AS b$$x$',
        'SELECT 1 #2 AS a$$x$; COMMIT; INSERT INTO t VALUES (1); SELECT 2 AS b$$x$',
        # A name may hold any non-ASCII character: a no-break space, an arrow, a letter
        'SELECT 1 #2 AS a\u00a0$x$; COMMIT; INSERT INTO t VALUES (1); SELECT 2 AS b\u00a0$x$',
        # A dollar-quote tag may hold non-ASCII characters
        "SELECT $\u00e9$'$\u00e9$; COMMIT; INSERT INTO t VALUES (1); SELECT 'x' -- '",
        "SELECT $\u00a0$'$\u00a0$; COMMIT; INSERT INTO t VALUES (1); SELECT 'x' -- '",
        # An E that continues a name starts no E'...' string, so the backslash escapes nothing
        "SELECT 1 #2, x\u00a0E'a\\'; COMMIT; INSERT INTO t VALUES (1); SELECT 1 -- '",
        "SELECT 1 #2, x$E'a\\'; COMMIT; INSERT INTO t VALUES (1); SELECT 1 -- '",
        # With standard_conforming_strings off, \' is a quote in any string
        "SELECT 1 #2, 'a\\''; COMMIT; INSERT INTO t VALUES (1); SELECT 'x' -- '",
    ],
)
def test_postgres_names_tags_and_string_settings_cannot_hide_a_statement(sql):
    """The PostgreSQL reading follows its lexer (scan.l) for names, dollar-quote tags and both string settings.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is False


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT 1 AS a$$x$',
        'SELECT a\u00a0$x$ FROM t',
        "SELECT 'a;b'",
        'SELECT $$a$$',
        "SELECT $\u00e9$'$\u00e9$ AS q",
        "SELECT E'a\\'b' AS q",
        "SELECT 'C:\\path' AS p",
    ],
)
def test_postgres_names_with_dollar_or_non_ascii_still_pass(sql):
    """A name with $ or non-ASCII characters, a non-ASCII tag and a backslash in a string do not reject a read.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is True


# ---------------------------------------------------------------------------
# Comment-based bypass attempts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        '/* DROP TABLE t */ SELECT 1',
        'SELECT 1 -- ; DROP TABLE t',
        '-- DROP TABLE t\nSELECT 1',
    ],
)
def test_comments_are_stripped_and_do_not_unsafe_safe_sql(sql):
    """Comments must be removed before pattern matching so SELECT survives."""
    assert is_sql_safe(sql) is True


@pytest.mark.parametrize(
    'sql',
    [
        '/* SELECT 1 */ DROP TABLE t',
        '-- SELECT 1\nDROP TABLE t',
    ],
)
def test_comments_do_not_make_unsafe_sql_safe(sql):
    """Wrapping the SELECT in a comment must not save a following DROP."""
    assert is_sql_safe(sql) is False


# ---------------------------------------------------------------------------
# SELECT ... INTO OUTFILE / DUMPFILE side channel
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT * FROM t INTO OUTFILE '/tmp/x'",
        "SELECT * FROM t INTO DUMPFILE '/tmp/x'",
        "select * from t into outfile '/tmp/x'",
    ],
)
def test_select_into_outfile_is_blocked(sql):
    """SELECT INTO OUTFILE / DUMPFILE writes server-side files; must be rejected."""
    assert is_sql_safe(sql) is False


def test_into_inside_string_does_not_false_positive():
    """The word 'into' in a string literal should not trigger the OUTFILE block."""
    # Plain SELECT with 'into' as data, not as a clause keyword.
    sql = "SELECT 'shipped into market' AS phrase"
    assert is_sql_safe(sql) is True


# ---------------------------------------------------------------------------
# Literal- and dialect-aware masking (#2087)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        # A '--' inside a literal used to strip the rest of the statement, INTO OUTFILE included
        "SELECT '--x' INTO OUTFILE '/tmp/export'",
        "SELECT '--' INTO DUMPFILE '/tmp/x'",
        # PostgreSQL ends a line comment at a lone CR, so the DROP after it runs
        'SELECT 1 -- x\r; DROP TABLE t',
        # MySQL reads --1 as minus minus one, not a comment
        "SELECT 1--1 INTO OUTFILE '/tmp/f'",
        # ... and -- before a non-ASCII space is not one either
        'SELECT a --  FOR UPDATE',
        # MySQL runs the body of /*! */ and /*M! */, and a /*+ */ hint can lift the time limit
        "SELECT 1 /*! INTO OUTFILE '/tmp/f' */",
        "SELECT 1 /*M! INTO OUTFILE '/tmp/f' */",
        'SELECT /*+ SET_VAR(max_execution_time=0) */ SLEEP(100)',
        # A backslash closes nothing in a PostgreSQL string, so the INTO here is real on PostgreSQL
        "SELECT 'a\\' INTO new_t FROM t -- '",
        # A dollar-quoted string hides a quote from a reader that does not know dollar quoting
        "SELECT $$'$$ INTO new_t FROM t",
    ],
)
def test_literals_and_comments_cannot_hide_a_clause(sql):
    """Masking follows each database's reading of quotes and comments, so nothing real is hidden.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is False


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT * INTO new_t FROM t',
        'SELECT a INTO @v FROM t',
        'SELECT * FROM t FOR UPDATE',
        'SELECT * FROM t FOR NO KEY UPDATE',
        'SELECT * FROM t FOR SHARE',
        'SELECT * FROM t LOCK IN SHARE MODE',
    ],
)
def test_select_that_writes_or_locks_is_rejected(sql):
    """SELECT INTO creates a table (PostgreSQL) or a file (MySQL); FOR UPDATE / SHARE take row locks.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is False


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT 'it''s' AS q",
        "SELECT E'it's' AS q",
        "SELECT $$'$$ AS q",
        'SELECT 5 # 3',
        'SELECT `into` FROM t',
        'SELECT "into" FROM t',
        "SELECT 'a; DROP TABLE t' AS q",
        "SELECT name FROM t WHERE note = 'for update'",
        'SELECT 1 -- INTO OUTFILE\nFROM t',
    ],
)
def test_ordinary_reads_with_quotes_and_comments_pass(sql):
    """Quoted text, identifiers and comments that only look like a clause do not reject a read.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is True


# ---------------------------------------------------------------------------
# Numeric literals glued to keywords (R09-C06-10-b1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'sql',
    [
        "SELECT 1.0INTO OUTFILE '/tmp/x'",
        "SELECT 1.0into outfile '/tmp/x'",
        "SELECT 1e0INTO DUMPFILE '/tmp/x'",
        "SELECT 1E0into dumpfile '/tmp/x'",
        'SELECT 1.5e+1INTO @v',
        'SELECT 1.5e-2INTO @v',
        'SELECT .5INTO @v',
        'SELECT 1.INTO @v',
        'SELECT 1INTO @v',
        'SELECT 0x1INTO @v',
        'SELECT 0x1aINTO @v',
        'SELECT 0b1INTO @v',
        'SELECT * FROM t WHERE id=1.0FOR SHARE',
        'SELECT * FROM t WHERE id=1.0for share',
        'SELECT * FROM t WHERE id=1e0FOR SHARE',
        'SELECT * FROM t WHERE id=1.0FOR KEY SHARE',
        'SELECT * FROM t WHERE id=1.0FOR UPDATE',
        'SELECT * FROM t WHERE id=1.0FOR NO KEY UPDATE',
        'SELECT * FROM t WHERE id=1FOR UPDATE',
        'SELECT * FROM t WHERE id=1e0LOCK IN SHARE MODE',
        'SELECT * FROM t WHERE id=0x1LOCK IN SHARE MODE',
        'SELECT * FROM t WHERE id=0b01FOR SHARE',
        'EXPLAIN SELECT 1.0INTO @v',
        "SELECT 1.0UNION SELECT 2INTO OUTFILE '/tmp/x'",
        # Underscore-separated numeric literals glued to writing/locking clauses
        'SELECT 1_000INTO @v',
        'SELECT * FROM t WHERE id=1_000FOR SHARE',
        'SELECT 1.0_0INTO @v',
        'SELECT 1e1_0INTO @v',
        'SELECT 0x1_aINTO @v',
        'SELECT 0b1_0INTO @v',
    ],
)
def test_number_glued_to_writing_or_locking_clause_is_rejected(sql):
    """MySQL ends a numeric literal before a keyword even with no space; ``is_sql_safe`` must still reject it.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is False


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        # Ordinary un-glued literals and identifiers must remain untouched
        ('0xdeadbeef', '0xdeadbeef'),
        ('0x1', '0x1'),
        ('0b101', '0b101'),
        ('1e0', '1e0'),
        ('1.5e-2', '1.5e-2'),
        ('1_000', '1_000'),
        ('café1into', 'café1into'),
        ('١.٠INTO', '١.٠INTO'),
        # Glued literals must be separated
        ('1.0INTO', '1.0 INTO'),
        ('1.INTO', '1. INTO'),
        ('1e0INTO', '1e0 INTO'),
        ('1.2eINTO', '1.2 eINTO'),
        ('0x1aINTO', '0x1a INTO'),
        ('1_000INTO', '1_000 INTO'),
        ('0x1_aINTO', '0x1_a INTO'),
        ('0b1_0INTO', '0b1_0 INTO'),
    ],
)
def test_normalize_glued_numbers_preserves_ordinary_literals(raw, expected):
    """Glued-number normalization must split only when an ASCII letter or underscore trails the full literal.

    Args:
        raw: Input SQL fragment.
        expected: Expected normalized fragment.
    """
    assert _normalize_glued_numbers(raw) == expected


@pytest.mark.parametrize(
    'sql',
    [
        'SELECT col1into, t1.c2for FROM t1 WHERE id = 1.5e+2 AND v1 = 0x1a',
        'SELECT col1, t1, v2, foo2bar, user1_for, a.b1, col$1into FROM t',
        'SELECT café1into FROM t',
        'SELECT 1.0, .5, 1e0, 1.5e-2, 1., 0x41, 0xdeadbeef, 0b101 FROM t',
        "SELECT '1.0INTO OUTFILE' AS s",
        'SELECT `1.0INTO` FROM t',
    ],
)
def test_identifiers_with_digits_and_ordinary_numbers_still_pass(sql):
    """Digits inside identifiers, ordinary numeric literals, and quoted text must not trigger a false positive.

    Args:
        sql: The SQL under test.
    """
    assert is_sql_safe(sql) is True
