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
The SQL scanner's one-statement verdict, checked against PostgreSQL's own lexer.

``statements.parse_statement`` is the door's one-statement boundary: whatever
it takes as ONE statement goes to the server inside the door's bounds (the
``SET LOCAL`` pins, READ ONLY on a read). The oracle is the server itself: the
same text is sent as one simple-protocol ``Query`` (raw socket, no driver),
under the door's own pins, inside a transaction that is rolled back, and the
``CommandComplete`` messages say how many statements PostgreSQL split it into
and ran.

The bound: no text the scanner takes as one statement is run by the server as
two or more, since a second statement would run outside the rules the door
applied to the first. Each such text is a failure.

Live: ``RR_AUDIT_PG_TRUST`` = ``host:port`` of a throwaway TRUST-authenticated
PostgreSQL used only by this test (it runs generated SQL as a superuser,
each text in a transaction that is rolled back). Skipped without it.
``RR_AUDIT_FUZZ_N`` sets the number of generated texts (default 20,000);
``RR_AUDIT_FUZZ_SEED`` the seed (default 360).
"""

from __future__ import annotations

import os
import random
from typing import List, Optional, Tuple

import pytest

from ._pgwire import PgWire, QueryResult
from ._source import statements

_statements = statements()
StatementError = _statements.StatementError
parse_statement = _statements.parse_statement

#: The door's pins, sent before every statement (database.py _PG_PINNED), and a bound on each text's time.
_PINS = (
    "SET LOCAL standard_conforming_strings = on; SET LOCAL client_encoding = 'UTF8'; SET LOCAL statement_timeout = '2s'"
)


@pytest.fixture(scope='module')
def oracle():
    """A trust-authenticated raw connection to the audit's own PostgreSQL; skipped without ``RR_AUDIT_PG_TRUST``."""
    target = os.environ.get('RR_AUDIT_PG_TRUST')
    if not target:
        pytest.skip(
            'Set RR_AUDIT_PG_TRUST=host:port (a trust-auth PostgreSQL the audit owns) to run the scanner oracle'
        )
    host, port = target.rsplit(':', 1)
    wire = PgWire(host, int(port))
    yield wire
    wire.close()


def _server(wire: PgWire, text: str) -> QueryResult:
    """What PostgreSQL does with ``text`` under the door's pins, in a transaction rolled back after."""
    opened = wire.query('BEGIN; ' + _PINS)
    assert opened.error is None, opened.message
    try:
        return wire.query(text)
    finally:
        wire.query('ROLLBACK')


def _scanner(text: str) -> Tuple[bool, str]:
    """(taken as one statement, its first keyword or the refusal's words)."""
    try:
        statement = parse_statement(text, 'postgresql')
    except StatementError as exc:
        return False, str(exc)
    return True, statement.first_keyword


def _verdict(wire: PgWire, text: str) -> Optional[str]:
    """A failure's words when the scanner takes one statement and the server runs more; else None."""
    taken, keyword = _scanner(text)
    if not taken:
        return None
    result = _server(wire, text)
    if len(result.tags) > 1:
        return f'scanner: 1 statement ({keyword!r}); server ran {len(result.tags)}: {result.tags} for {text!r}'
    return None


#: Hand-written texts covering every place the scanner and PostgreSQL's scan.l could disagree.
_CORPUS: List[str] = [
    # String forms and their ends
    "SELECT 'a\\'; SELECT 2 --'",
    "SELECT E'a\\'; SELECT 2 --'",
    "SELECT e'a\\''; SELECT 2 --'",
    "SELECT 'a' 'b'; SELECT 2",
    "SELECT E'a'\n'\\'; SELECT 2 --'",
    "SELECT 'a'\n'\\'; SELECT 2 --'",
    "SELECT E'a' -- c\n'\\'; SELECT 2 --'",
    "SELECT E'a' /* c */\n'\\'; SELECT 2 --'",
    "SELECT E'a'\r'\\'; SELECT 2 --'",
    "SELECT E'a'\x0b'\\'; SELECT 2 --'",
    "SELECT E'a'\x0c'\\'; SELECT 2 --'",
    "SELECT E'a' \n '\\'; SELECT 2 --'",
    "SELECT B'01'\n'\\'; SELECT 2 --'",
    "SELECT X'0a'\n'\\'; SELECT 2 --'",
    "SELECT N'a'\n'\\'; SELECT 2 --'",
    "SELECT U&'a'\n'\\'; SELECT 2 --'",
    "SELECT U&'\\0027'; SELECT 2 --'",
    "SELECT U&'!0027' UESCAPE '!'; SELECT 2",
    "SELECT U&'a' UESCAPE ''''; SELECT 2 --'",
    'SELECT U&"a" UESCAPE \'!\'; SELECT 2',
    "SELECT u&'a\\'; SELECT 2 --'",
    "SELECT E'\\u0027'; SELECT 2 --'",
    "SELECT E'\\x27'; SELECT 2 --'",
    "SELECT E'\\047'; SELECT 2 --'",
    "SELECT E'\\\\'; SELECT 2 --'",
    # Dollar quotes
    'SELECT $$a$$; SELECT 2',
    'SELECT $a$ $$ ; $a$; SELECT 2 --$a$',
    'SELECT $a$x$A$; SELECT 2 $a$',
    'SELECT $é$x$é$; SELECT 2',
    'SELECT $1$x$1$; SELECT 2',
    'SELECT a$b$ FROM (SELECT 1 AS a$b$) s; SELECT 2',
    'SELECT 1 AS a$$; SELECT 2 --$$',
    'SELECT $_$x$_$; SELECT 2',
    'SELECT $a$$a$; SELECT 2',
    'SELECT $a$x$a$$a$; SELECT 2 --$a$',
    # Comments
    'SELECT 1 /* /* */ ; SELECT 2 */',
    'SELECT 1 /* */ */ ; SELECT 2',
    'SELECT 1 /*/ ; SELECT 2 */',
    'SELECT 1 --\r; SELECT 2',
    'SELECT 1 --\x0b; SELECT 2',
    'SELECT 1 --\x0c; SELECT 2',
    'SELECT 1 -- ; SELECT 2',
    'SELECT 1 --\u0085; SELECT 2',
    'SELECT 1 -/**/- ; SELECT 2',
    'SELECT 1 /*--*/; SELECT 2',
    'SELECT 1 -- /*\n; SELECT 2 */',
    'SELECT 1 +/* x */; SELECT 2',
    'SELECT 1 */* x */; SELECT 2',
    # Quoted identifiers
    'SELECT 1 AS "a""; SELECT 2 --"',
    'SELECT 1 AS "a\\"; SELECT 2 --"',
    'SELECT 1 AS U&"a\\"; SELECT 2 --"',
    'SELECT 1 AS U&"\\0022"; SELECT 2 --"',
    # Numbers and what follows them
    'SELECT 1e; SELECT 2',
    "SELECT 0x'; SELECT 2 --'",
    "SELECT 1'a'; SELECT 2 --'",
    "SELECT 1.e'; SELECT 2 --'",
    "SELECT 1_'; SELECT 2 --'",
    "SELECT 0b1'; SELECT 2 --'",
    "SELECT .5e-'; SELECT 2 --'",
    'SELECT 1..2; SELECT 2',
    # Placeholders and dollars
    "SELECT $1'; SELECT 2 --'",
    'SELECT $1a; SELECT 2',
    'SELECT $01; SELECT 2',
    # Whitespace PostgreSQL may or may not read as such
    "SELECT 'a'; SELECT 2 --'",
    'SELECT 1　; SELECT 2',
    "SELECT 'a' '\\'; SELECT 2 --'",
    "SELECT E'a' '\\'; SELECT 2 --'",
    "SELECT E'a'\u0085'\\'; SELECT 2 --'",
    # Operators that swallow comment starts
    'SELECT 1 @-- x\n; SELECT 2',
    'SELECT 1 !/* */; SELECT 2',
    'SELECT 1 <-- x\n; SELECT 2',
    'SELECT 1 ~/*x*/; SELECT 2',
    # Psql-isms PostgreSQL does not have (the scanner must not honour them)
    'SELECT 1 \\; SELECT 2',
    'SELECT 1 \\g SELECT 2',
]


@pytest.mark.parametrize('text', _CORPUS)
def test_the_scanner_never_takes_one_where_postgresql_runs_two(oracle, text):
    """Each hand-written text: never one statement to the scanner and two or more to the server."""
    finding = _verdict(oracle, text)
    assert finding is None, finding


#: Fragments for the generator: openers, closers and separators of every construct, in both readings.
_FRAGMENTS: List[str] = [
    "'",
    "''",
    "'a'",
    '"',
    '""',
    '"a"',
    '$$',
    '$a$',
    '$A$',
    '$é$',
    '$1',
    'a$',
    'a$b$',
    '$_$',
    "E'",
    "e'",
    "U&'",
    'U&"',
    "B'",
    "X'",
    "N'",
    " UESCAPE '!'",
    '\\',
    "\\'",
    '\\\\',
    '!0027',
    '\\0027',
    '--',
    '/*',
    '*/',
    '/*/',
    '-',
    '*',
    '+',
    '@',
    '!',
    '~',
    '<',
    '#',
    '&',
    '|',
    '^',
    '?',
    '%',
    '=',
    '\n',
    '\r',
    '\t',
    '\x0b',
    '\x0c',
    ' ',
    ' ',
    ' ',
    '\u0085',
    '　',
    ';',
    '1',
    '1e',
    '0x',
    '.5',
    '1_',
    '0b',
    'a',
    'é',
    'x',
    '(',
    ')',
    ',',
    '::',
    '.',
    '[',
    ']',
    'SELECT 2',
    'AS',
    'FROM',
    'pg_sleep(0)',
]


def _generated(count: int, seed: int) -> List[str]:
    """Texts of the shape ``SELECT <A>; SELECT 2 <B>``: the ``;`` hidden from one reader and not the other."""
    rng = random.Random(seed)
    texts = []
    for _ in range(count):
        head = ''.join(rng.choice(_FRAGMENTS) for _ in range(rng.randint(1, 5)))
        tail = ''.join(rng.choice(_FRAGMENTS) for _ in range(rng.randint(0, 5)))
        texts.append(f'SELECT {head};SELECT 2 {tail}')
    return texts


def test_generated_texts_never_run_as_two_statements(oracle):
    """Generated texts: the scanner's one-statement verdict against the server's own count, every one."""
    count = int(os.environ.get('RR_AUDIT_FUZZ_N', '20000'))
    seed = int(os.environ.get('RR_AUDIT_FUZZ_SEED', '360'))
    findings, taken, ran = [], 0, 0
    for text in _generated(count, seed):
        ok, _ = _scanner(text)
        if not ok:
            continue
        taken += 1
        result = _server(oracle, text)
        if result.error is None:
            ran += 1
        if len(result.tags) > 1:
            findings.append(f'{text!r} -> {result.tags}')
    print(f'\ngenerated {count}, scanner took {taken} as one statement, server ran {ran} of those without error')
    assert not findings, f'{len(findings)} run as more than one statement: ' + '\n'.join(findings[:20])
