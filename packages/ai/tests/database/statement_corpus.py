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

r"""
The statement scanner's corpus (review A3): tricky inputs with the statement count PostgreSQL gives them.

:mod:`test_statements` checks the scanner against every count here, and a
LIVE test runs :data:`COUNTED` and :func:`generated` against a real
PostgreSQL and fails on any input whose executed statements differ from the
scanner's count.

How a live server counts. Every statement of a :data:`COUNTED` input (and of
every generated one) is a probe: ``SELECT nextval('rr_probe')`` with more
select items after it. A sequence is not transactional, so the probe's value
after the input, less its value before, less one, is how many statements the
server ran, whatever the scanner thinks. A probe hidden inside a string or a
comment the scanner misread runs (or does not) on the server, and the counts
part. Each input is valid SQL on PostgreSQL 14 and later with
``standard_conforming_strings = on`` and UTF-8, so the whole simple query
runs (PostgreSQL parses every statement of a Query message before it runs
any, so one syntax error would run none).

The inputs cover each quoting form (plain, E, B, X, N, U&, dollar with and
without a tag, quoted identifiers), nested comments, line comments ended by
``\n`` or ``\r``, string continuation across a newline (in E mode too), the
review's failing inputs, comments around ``;``, quoted identifiers holding
``;``, and the advisory-lock calls the rules refuse.
"""

from __future__ import annotations

import random
from typing import List, Tuple

#: The probe statement: one sequence step each time the server runs it.
PROBE = "SELECT nextval('rr_probe')"
P = PROBE

#: ``(name, sql, count)``: inputs whose every statement is a probe, run against a live server too.
COUNTED: List[Tuple[str, str, int]] = [
    ('one', P, 1),
    ('trailing semicolon', P + ';', 1),
    ('trailing semicolon and comment', P + '; -- done', 1),
    ('two', P + '; ' + P, 2),
    ('empty statements around', ';; ' + P + ';;; ' + P + ';', 2),
    ('comments at the start', '/* lead ; */ -- lead ;\n' + P, 1),
    ('semicolon in a string', P + ", 'a;b'", 1),
    ('doubled quote', P + ", 'it''s; ok'", 1),
    ('a backslash ends nothing in a standard string', P + r", 'back\'; " + P, 2),
    ('escaped quote in an E string', P + r", E'a\';b'", 1),
    ('escaped backslash in an E string', P + r", E'\\'; " + P, 2),
    ('lower-case e string', P + r", e'x\\\';y'", 1),
    ('E string escapes', P + r", E'\x3b\073;\U0000003b\n\t'", 1),
    ('Unicode string', P + r", U&'d\0061t;a'", 1),
    ('Unicode string with UESCAPE', P + r", U&'d!0061t;' UESCAPE '!'", 1),
    ('bit, hex and national strings', P + ", B'0101', X'1F', N'a;b'", 1),
    ('dollar quote', P + ', $$a;b$$', 1),
    ('named dollar quote holding quotes', P + ", $t$ ;'$$ $t$", 1),
    ('dollar tag with digits and underscore', P + ', $a_1$;$a_1$; ' + P, 2),
    ('dollar quote holding a dollar', P + ', $x$$$x$', 1),
    ('non-ASCII dollar tag', P + ', $é$;$é$', 1),
    ('a dollar inside an identifier opens no quote', P + ' AS a$b$; ' + P + ' AS c$b$', 2),
    ('quoted identifier holding a semicolon', P + ' AS "a;b"', 1),
    ('quoted identifier with a doubled quote', P + ' AS "a""; b"', 1),
    ('quoted identifier holding a dollar tag', P + ' AS "$a$"; ' + P + ' AS "$a$"', 2),
    ('string holding a dollar tag', P + ", '$a$'; " + P + ", '$a$'", 2),
    ('block comments around semicolons', P + ' /* ; */ ; /* ; */ ' + P, 2),
    ('nested block comment', P + ' /* a /* ; */ ; still a comment */', 1),
    ('line comment holding a semicolon', P + ' --;\n, 1', 1),
    ('line comment to the end', P + '--; ' + P, 1),
    ('carriage return ends a line comment', P + ' -- note\r; ' + P, 2),
    ('comment start inside an operator', P + ' + 0 */* ; */ 1', 1),
    ('string continued across a newline', P + ", 'a'\n'b;c'", 1),
    ('E string continued in E mode', P + r", E'a'" + '\n' + r"'\''; " + P, 2),
    ('string continued past a line comment', P + ", 'a' -- c\n'b;c'", 1),
    ('whitespace of every kind', '\f\t' + P.replace(' ', '\t') + '\r\n;\n', 1),
    ('transaction-level advisory lock', "SELECT pg_advisory_xact_lock(1), nextval('rr_probe')", 1),
    ('non-ASCII identifier', P + ' AS café', 1),
    ('numbers', P + ', 1.5e3, .5, 0.5E-2', 1),
    ('a cast', P + '::bigint', 1),
]

#: ``(name, sql, count)``: inputs the scanner counts, not run live (they change a database, wait, need values, or
#: are not valid SQL: only the count is checked).
UNCOUNTED: List[Tuple[str, str, int]] = [
    ('review: a SET LOCAL chain', 'SET LOCAL statement_timeout = 0; SELECT pg_sleep(1e9)', 2),
    ('review: a COMMIT chain in a read', 'COMMIT; DELETE FROM t', 2),
    ('review: a COMMIT chain in an explain', 'SELECT 1; COMMIT; DELETE FROM t', 3),
    ('session advisory lock', 'SELECT pg_advisory_lock(1)', 1),
    ('qualified session advisory lock', 'SELECT pg_catalog.pg_try_advisory_lock(1)', 1),
    ('session advisory lock in a string', "SELECT 'pg_advisory_lock(1)'", 1),
    ('placeholders', 'SELECT $1; SELECT $2', 2),
    ('a placeholder then a dollar quote', 'SELECT $1, $q$;$q$', 1),
    ('a block comment does not continue a string', "SELECT 'a' /* x */\n'b'; SELECT 2", 2),
    ('no newline, no continuation', "SELECT 'a' 'b;'; SELECT 2", 2),
    ('hex and underscore numbers', 'SELECT 0x1F, 1_000', 1),
    ('only comments', '-- nothing\n/* here */', 0),
    ('only semicolons', ';;;', 0),
    ('empty', '', 0),
    ('whitespace', '  \n\t\r\f', 0),
]

#: Inputs the scanner refuses and a live server refuses too: a quote, a dollar quote or a comment never closed.
UNTERMINATED: List[Tuple[str, str]] = [
    ('string', "SELECT 'abc"),
    ('E string ending in an escaped quote', r"SELECT E'abc\'"),
    ('quoted identifier', 'SELECT "abc'),
    ('dollar quote', 'SELECT $$abc'),
    ('dollar quote closed by another tag', 'SELECT $a$abc$b$'),
    ('nested block comment', 'SELECT 1 /* a /* b */'),
    ('continued string', "SELECT 'a'\n'b"),
]

#: Inputs the scanner refuses: PostgreSQL refuses each too, or the scanner cannot read it for certain (fail closed).
UNREAD: List[Tuple[str, str]] = [
    ('a $ that opens nothing', 'SELECT $a'),
    ('a placeholder with junk (PostgreSQL 15+: trailing junk)', 'SELECT $1a'),
    ('a short Unicode escape', r"SELECT E'\u12'"),
    ('a short long Unicode escape', r"SELECT E'\U0001F6'"),
    ('a NUL', "SELECT 'a\x00b'"),
    ('a lone surrogate', "SELECT '\ud800'"),
    ('a backslash outside a string', 'SELECT 1 \\ 2'),
    ('a brace', 'SELECT {1}'),
    ('an empty quoted identifier', 'SELECT ""'),
    ('an empty Unicode identifier', 'SELECT U&""'),
    ('a short escape in a Unicode identifier', r'SELECT U&"a\12" FROM t'),
    ('a lone surrogate in a Unicode identifier', r'SELECT U&"\D800" FROM t'),
    ('UESCAPE with no one-character string', 'SELECT U&"a" UESCAPE \'ab\' FROM t'),
    ('UESCAPE of a hex digit', 'SELECT U&"a" UESCAPE \'a\' FROM t'),
    ('UESCAPE followed by no string', 'SELECT U&"a" UESCAPE x'),
]

#: ``(name, sql, count)``: valid SQL PostgreSQL accepts (some only before 15, or from 16) that the scanner must
#: read, and the rules must take on execute: each was once a false refusal (review A3, Egres's pg_lex).
VALID: List[Tuple[str, str, int]] = [
    ('an E string with \\% (LIKE escape)', r"SELECT E'50\%'", 1),
    ('an E string with \\_', r"SELECT E'\_'", 1),
    ('an E string with \\a', r"SELECT E'\a'", 1),
    ('an E string with \\v', r"SELECT E'\v'", 1),
    ('an E string with a hex escape', r"SELECT E'\x41'", 1),
    ('an E string with \\x and no digit', r"SELECT E'\x'", 1),
    ('an E string with \\"', r"SELECT E'\"'", 1),
    ('an E string with \\q', r"SELECT E'\q'", 1),
    ('an E string with a long Unicode escape', r"SELECT E'\U0001F600', E'é'", 1),
    ('an E string with \\; then a statement', r"SELECT E'\;'; SELECT 2", 2),
    ('a vertical tab (PostgreSQL 16+)', 'SELECT 1\v', 1),
    ('a Unicode identifier', r'SELECT U&"d\0061t" FROM t', 1),
    ('a Unicode identifier with UESCAPE', 'SELECT U&"d!0061t" UESCAPE \'!\' FROM t', 1),
    ('a Unicode identifier with a six-digit escape', r'SELECT U&"\+01F600" FROM t', 1),
    ('a Unicode identifier holding a semicolon', 'SELECT U&"a;b" FROM t; SELECT 2', 2),
    ('a custom setting', "SET LOCAL myapp.x = '1'", 1),
    ('a custom setting named like a bound one', 'SET LOCAL statement_timeout.x = 0', 1),
    ('a reset of a custom setting', 'RESET myapp.x', 1),
    ('a number then a keyword (1and)', 'SELECT 1 FROM t WHERE a = 1and b = 2', 1),
    ('a number then a keyword (1OFFSET)', 'SELECT 1 FROM pg_class LIMIT 1OFFSET 0', 1),
    ('a number then letters', 'SELECT 12abc', 1),
    ('a number then a dollar quote', 'SELECT 1$a$;$a$', 1),
    ('a number then an E string', r"SELECT 1e'\';'", 1),
    ('nested dollar quotes with other tags', 'SELECT $a$ $b$ ; $b$ $a$', 1),
    ('a non-ASCII dollar tag', 'SELECT $é$ ; $é$', 1),
]

#: ``(name, sql, params, postgresql text, sqlite text, sqlite values)``: what :func:`driver_sql` makes of a statement
#: holding ``:name``, ``%`` and ``$n`` inside strings, dollar quotes, quoted identifiers and comments (Egres's
#: pg_inject.py): only a real ``$n`` is a placeholder, and everything else is sent as text (with ``%`` doubled for
#: psycopg2). The sqlite values are the tuple sqlite3 binds, one per ``?`` in order: a ``$n`` out of order or used
#: twice gives its own value at each place. The payload is the review's: through SQLAlchemy's text(), ``:b1`` in the
#: string became a bind and the payload ran three statements.
PAYLOAD = '; COMMIT; CREATE TEMP TABLE pwn_a3(x int); --'
BINDS: List[Tuple[str, str, list, str, str, tuple]] = [
    (
        'a string holding :b1',
        "SELECT ':b1' AS a, $1 AS b",
        [PAYLOAD],
        "SELECT ':b1' AS a, %(p1)s AS b",
        "SELECT ':b1' AS a, ? AS b",
        (PAYLOAD,),
    ),
    (
        'a dollar quote holding :b1 and $1',
        'SELECT $$:b1 $1$$ AS a, $1 AS b',
        ['$$' + PAYLOAD],
        'SELECT $$:b1 $1$$ AS a, %(p1)s AS b',
        'SELECT $$:b1 $1$$ AS a, ? AS b',
        ('$$' + PAYLOAD,),
    ),
    (
        'a quoted identifier holding :b1 and %',
        'SELECT 1 AS "x :b1 %", $1 AS b',
        ['"' + PAYLOAD],
        'SELECT 1 AS "x :b1 %%", %(p1)s AS b',
        'SELECT 1 AS "x :b1 %", ? AS b',
        ('"' + PAYLOAD,),
    ),
    (
        'a block comment holding :b1, % and $1',
        'SELECT 1 /* :b1 % $1 */ AS a, $1 AS b',
        ['*/' + PAYLOAD],
        'SELECT 1 /* :b1 %% $1 */ AS a, %(p1)s AS b',
        'SELECT 1 /* :b1 % $1 */ AS a, ? AS b',
        ('*/' + PAYLOAD,),
    ),
    (
        'a line comment holding :b1',
        'SELECT 1 AS a -- :b1 %s $1\n, $1 AS b',
        ['\n' + PAYLOAD],
        'SELECT 1 AS a -- :b1 %%s $1\n, %(p1)s AS b',
        'SELECT 1 AS a -- :b1 %s $1\n, ? AS b',
        ('\n' + PAYLOAD,),
    ),
    (
        'a string holding % and a LIKE pattern',
        "SELECT $2 AS b WHERE 'a%' LIKE $1",
        ['a%', 'x'],
        "SELECT %(p2)s AS b WHERE 'a%%' LIKE %(p1)s",
        "SELECT ? AS b WHERE 'a%' LIKE ?",
        ('x', 'a%'),
    ),
    (
        'a placeholder used twice',
        'SELECT $1 AS a, $1 AS b',
        ['x'],
        'SELECT %(p1)s AS a, %(p1)s AS b',
        'SELECT ? AS a, ? AS b',
        ('x', 'x'),
    ),
    (
        'placeholders out of order and one used twice',
        'SELECT $2 AS a, $1 AS b, $2 AS c',
        [10, 20],
        'SELECT %(p2)s AS a, %(p1)s AS b, %(p2)s AS c',
        'SELECT ? AS a, ? AS b, ? AS c',
        (20, 10, 20),
    ),
]

#: ``(name, sql, sqlite count, sqlite first keyword, postgresql count or None for refused)``: where SQLite's
#: non-nesting block comments read the text differently from PostgreSQL's.
SQLITE: List[Tuple[str, str, int, str, object]] = [
    ('a COMMIT PostgreSQL would read as a comment', '/* /* */ COMMIT; -- */ SELECT 1', 1, 'commit', 1),
    ('a nested open does not nest', '/* a /* b */ SELECT 1', 1, 'select', None),
]

# ==== The generator ==========================================================

#: Select items with every quoting form; each is valid SQL on its own.
_PIECES = (
    "'a;b'",
    "'it''s;'",
    r"'x\'",
    r"E'\';'",
    r"E'\\'",
    r"E'\x3b'",
    r"U&'\0061;'",
    "B'01'",
    "X'3B'",
    "N'n;'",
    '$$;$$',
    "$t$;'$t$",
    '$_x1$ $$ ; $_x1$',
    "'a'\n';b'",
    "E'a'\n" + r"'\';'",
    "'--'",
    "'/*'",
    '$c$*/$c$',
    '1',
    '1.5e3',
    '.5',
    '(2 + 3)',
)

#: Aliases, quoted and not, holding ; and $.
_ALIASES = ('', ' AS a', ' AS a$b$', ' AS "x;y"', ' AS "q""t;"', ' AS café', ' AS "--"')

#: What may stand between two tokens.
_GAPS = (' ', '\n', '\t', ' /* ; */ ', ' /* a /* ; */ b */ ', ' -- ;\n', '--;\n', '\r\n', '/**/', '\f')

#: What may stand between two statements.
_SEPARATORS = (';', ' ; ', ';\n', '; /* ; */ ', ';;', '; -- c\n', '\n;\n')

#: What may come before the first statement and after the last.
_LEADS = ('', ';', ' ', '/* x; */ ', '-- x;\n')
_TRAILS = ('', ';', '; -- end', ';;', '\n', ' /* ; */')


def _statement(rng: random.Random) -> str:
    """One probe statement with zero to four extra select items, gaps between its tokens."""
    parts = ['SELECT', rng.choice(_GAPS), "nextval('rr_probe')"]
    for _ in range(rng.randint(0, 4)):
        parts += [',', rng.choice(_GAPS), rng.choice(_PIECES), rng.choice(_ALIASES)]
    return ''.join(parts)


def generated(seed: int = 290, count: int = 300) -> List[Tuple[str, int]]:
    """
    ``count`` random mixes of the pieces above, each with the number of statements it was built from.

    Args:
        seed: The generator's seed (the same mixes every run).
        count: How many.

    Returns:
        ``(sql, statements)`` pairs.
    """
    rng = random.Random(seed)
    mixes = []
    for _ in range(count):
        statements = [_statement(rng) for _ in range(rng.randint(1, 4))]
        body = statements[0]
        for statement in statements[1:]:
            body += rng.choice(_SEPARATORS) + rng.choice(('', ' ', '/* ; */')) + statement
        mixes.append((rng.choice(_LEADS) + body + rng.choice(_TRAILS), len(statements)))
    return mixes
