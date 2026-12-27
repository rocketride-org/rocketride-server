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

"""
The databases a SQL statement reaches, read by its dialect's own rules.

A database node connects to one database, and its connection may allow only some (its ``database`` scope). The
login it holds may still read every database on the server. :func:`databases_named` reads a statement for the
databases it names besides the one the node is connected to, so the node can hold each to the connection
(``DatabaseGlobalBase.check_databases``) before anything is sent.

- MySQL and MariaDB reach another database by name: a qualified table (``payroll.salaries``), a three-part column
  (``payroll.salaries.amount``), a qualified routine or sequence (``payroll.bonus(1)``, ``NEXTVAL(payroll.seq)``),
  ``USE``, ``DATABASE``/``SCHEMA`` statements and ``SHOW ... FROM`` (whose first ``FROM`` names a table in
  ``SHOW COLUMNS`` and ``SHOW INDEX``). A two-part name in a table position (after ``FROM``, ``JOIN``, ``INTO``,
  ``UPDATE``, ``TABLE``, ``DESCRIBE``, a modifier such as ``LOW_PRIORITY``, a comma of a table list) is
  ``database.table``; elsewhere
  it is ``table.column``. A statement other than a query or a data change (DDL, ``GRANT``, ``LOAD DATA``) holds
  every qualified name to the rule. ``PREPARE`` and ``EXECUTE`` run SQL held in a string or a variable, which
  cannot be read, and so are refused.
- PostgreSQL reaches no other database by name (a three-part name is an error there); it reaches one through
  ``dblink`` or a foreign server (``postgres_fdw``), whose target sits in a string, so those are refused. A ``DO``
  block and a function or procedure body hold their statements in a string, which cannot be read, and so are
  refused too.
- Any other dialect is not read, and every statement is refused while the connection is limited.

Quotes and comments are read as the server reads them, and where a server setting changes that reading
(``NO_BACKSLASH_ESCAPES`` and ``ANSI_QUOTES`` on MySQL, ``standard_conforming_strings`` on PostgreSQL) the
statement is read every way and the names of all readings are held to the connection. MySQL's executed comments
(``/*! ... */``, ``/*M! ... */``) are read as code. A statement that does not end where a reading expects (an
unclosed string, identifier or comment) cannot be read.

This is a check the node makes on what it sends, not a wall: the database user's own grants are what the
database enforces. A login that may read only the allowed databases is the real limit.
"""

import re
from dataclasses import dataclass
from itertools import takewhile
from typing import Callable, Dict, Iterator, List, Optional, Set

__all__ = ['UNREADABLE', 'Unreadable', 'databases_named']

#: What the refusal of a statement that cannot be read for its databases says the connection does not allow.
UNREADABLE = 'a statement whose databases cannot be told'


class Unreadable(Exception):
    """A statement that cannot be read for the databases it reaches."""


@dataclass(frozen=True)
class _Token:
    """One token: its kind (``word``, ``ident``, ``string``, ``number``, ``var`` or ``punct``) and its text."""

    kind: str
    text: str

    def is_name(self) -> bool:
        """Whether the token can be part of a name: a bare word or a quoted identifier."""
        return self.kind in ('word', 'ident')

    def is_word(self, *words: str) -> bool:
        """Whether the token is a bare word, one of ``words`` when given (compared without case)."""
        return self.kind == 'word' and (not words or self.text.upper() in words)


# A run of name characters: ASCII letters, digits, _ and $, and any non-ASCII character
_NAME_RUN = re.compile(r'[A-Za-z0-9_$\x80-\U0010ffff]+')

# A run that is a number, not a name: digits, an exponent, a hex or binary literal
_NUMBER = re.compile(r'\d+(?:e\d*)?|0x[0-9a-f]+|0b[01]+', re.IGNORECASE)

# A PostgreSQL dollar-quote delimiter: $$ or $tag$ (scan.l dolq_start, dolq_cont)
_DOLLAR_TAG = re.compile(r'\$(?:[A-Za-z_\x80-\U0010ffff][A-Za-z0-9_\x80-\U0010ffff]*)?\$')


def _quoted(sql: str, i: int, quote: str, backslash: bool) -> tuple:
    """
    Read a quoted run that starts at ``sql[i]``.

    Args:
        sql: The statement.
        i: Index of the opening quote.
        quote: The quote; doubled inside, it is one quote.
        backslash: Whether a backslash escapes the next character.

    Returns:
        ``(text, end)``: what the quotes hold, and the index after the closing quote.

    Raises:
        Unreadable: The run is not closed.
    """
    out: List[str] = []
    j, n = i + 1, len(sql)
    while j < n:
        c = sql[j]
        if backslash and c == '\\':
            out.append(sql[j : j + 2])
            j += 2
        elif c == quote and sql.startswith(quote * 2, j):
            out.append(quote)
            j += 2
        elif c == quote:
            return ''.join(out), j + 1
        else:
            out.append(c)
            j += 1
    raise Unreadable('a quoted run is not closed')


def _word_or_number(run: str) -> _Token:
    """A run of name characters as a word, or as a number when it is one."""
    return _Token('number' if _NUMBER.fullmatch(run) else 'word', run)


def _mysql_tokens(sql: str, backslash: bool, ansi: bool) -> List[_Token]:
    """
    The tokens of MySQL or MariaDB text, read with one setting of each mode that changes quotes.

    Args:
        sql: The text.
        backslash: Whether a backslash escapes in strings (off under ``NO_BACKSLASH_ESCAPES``).
        ansi: Whether ``"..."`` is an identifier (``ANSI_QUOTES``) rather than a string.

    Returns:
        The tokens; comments and spaces dropped, an executed comment's body kept as code.

    Raises:
        Unreadable: A string, identifier or comment that is not closed, or a comment inside an executed one.
    """
    tokens: List[_Token] = []
    i, n = 0, len(sql)
    executed = False
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
        elif c == '#' or (sql.startswith('--', i) and (i + 2 == n or sql[i + 2] <= ' ' or sql[i + 2] == '\x7f')):
            end = sql.find('\n', i)
            i = n if end == -1 else end + 1
        elif executed and sql.startswith('*/', i):
            executed = False
            i += 2
        elif sql.startswith(('/*!', '/*M!'), i):
            if executed:
                raise Unreadable('an executed comment inside another')
            # The server runs the body: the marker and its version digits go, the body is read as code
            i += 3 if sql.startswith('/*!', i) else 4
            while i < n and sql[i].isdigit():
                i += 1
            executed = True
        elif sql.startswith('/*', i):
            if executed:
                raise Unreadable('a comment inside an executed comment')
            end = sql.find('*/', i + 2)
            if end == -1:
                raise Unreadable('a comment is not closed')
            i = end + 2
        elif c == "'" or (c == '"' and not ansi):
            text, i = _quoted(sql, i, c, backslash)
            tokens.append(_Token('string', text))
        elif c in ('`', '"'):
            text, i = _quoted(sql, i, c, False)
            tokens.append(_Token('ident', text))
        elif c == '@':
            # A variable: @name, @@scope.name, or @'quoted'
            j = i + 2 if sql.startswith('@@', i) else i + 1
            if j < n and sql[j] in '\'"`':
                _, j = _quoted(sql, j, sql[j], sql[j] != '`' and backslash)
            else:
                while j < n and (_NAME_RUN.match(sql, j) or sql[j] == '.'):
                    j = _NAME_RUN.match(sql, j).end() if _NAME_RUN.match(sql, j) else j + 1
            tokens.append(_Token('var', sql[i:j]))
            i = j
        else:
            run = _NAME_RUN.match(sql, i)
            if run:
                tokens.append(_word_or_number(run.group(0)))
                i = run.end()
            else:
                tokens.append(_Token('punct', c))
                i += 1
    if executed:
        raise Unreadable('an executed comment is not closed')
    return tokens


def _pg_name_char(c: str) -> bool:
    """Whether PostgreSQL reads ``c`` as part of a name already under way (scan.l ident_cont)."""
    return bool(c) and (c in '_$' or not c.isascii() or c.isalnum())


def _pg_comment_end(sql: str, i: int) -> int:
    """
    Where a PostgreSQL block comment that starts at ``i`` ends; PostgreSQL nests ``/* */``.

    Raises:
        Unreadable: The comment is not closed.
    """
    depth, j = 1, i + 2
    while j < len(sql) and depth:
        if sql.startswith('/*', j):
            depth, j = depth + 1, j + 2
        elif sql.startswith('*/', j):
            depth, j = depth - 1, j + 2
        else:
            j += 1
    if depth:
        raise Unreadable('a comment is not closed')
    return j


def _postgres_tokens(sql: str, backslash: bool) -> List[_Token]:
    """
    The tokens of PostgreSQL text, read with one setting of ``standard_conforming_strings``.

    Args:
        sql: The text.
        backslash: Whether every ``'...'`` string takes backslash escapes (the setting off).

    Returns:
        The tokens; comments and spaces dropped.

    Raises:
        Unreadable: A string, identifier, dollar quote or comment that is not closed.
    """
    tokens: List[_Token] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        before = sql[i - 1] if i else ''
        if c.isspace():
            i += 1
        elif sql.startswith('--', i):
            ends = [k for k in (sql.find('\n', i), sql.find('\r', i)) if k != -1]
            i = min(ends) + 1 if ends else n
        elif sql.startswith('/*', i):
            i = _pg_comment_end(sql, i)
        elif c == "'":
            # E'...' (the E not ending a longer name) takes backslash escapes
            escape = backslash or (before in ('e', 'E') and not (i > 1 and _pg_name_char(sql[i - 2])))
            text, i = _quoted(sql, i, "'", escape)
            tokens.append(_Token('string', text))
        elif c == '"':
            text, i = _quoted(sql, i, '"', False)
            tokens.append(_Token('ident', text))
        elif c == '$' and not _pg_name_char(before) and _DOLLAR_TAG.match(sql, i):
            tag = _DOLLAR_TAG.match(sql, i).group(0)
            end = sql.find(tag, i + len(tag))
            if end == -1:
                raise Unreadable('a dollar quote is not closed')
            tokens.append(_Token('string', sql[i + len(tag) : end]))
            i = end + len(tag)
        else:
            run = _NAME_RUN.match(sql, i)
            if run:
                tokens.append(_word_or_number(run.group(0)))
                i = run.end()
            else:
                tokens.append(_Token('punct', c))
                i += 1
    return tokens


def _statements(tokens: List[_Token]) -> Iterator[List[_Token]]:
    """The tokens of each statement, split at each ``;`` outside quotes and comments; empty ones skipped."""
    current: List[_Token] = []
    for token in tokens:
        if token.kind == 'punct' and token.text == ';':
            if current:
                yield current
            current = []
        else:
            current.append(token)
    if current:
        yield current


# A statement whose first word is one of these is a query or a data change: its two-part names are read by position
_MYSQL_DML = {
    'SELECT',
    'WITH',
    'INSERT',
    'REPLACE',
    'UPDATE',
    'DELETE',
    'TABLE',
    'VALUES',
    'EXPLAIN',
    'DESCRIBE',
    'DESC',
    'SET',
    'DO',
    'CALL',
    'TRUNCATE',
}

# Statements that run SQL held in a string or a variable
_MYSQL_DYNAMIC = {'PREPARE', 'EXECUTE', 'DEALLOCATE'}

# Words after which a table list starts: a name there is a table, and a two-part one is database.table
_TABLE_STARTS = {
    'FROM',
    'JOIN',
    'STRAIGHT_JOIN',
    'UPDATE',
    'INTO',
    'TABLE',
    'TABLES',
    'USING',
    'DELETE',
    'INSERT',
    'REPLACE',
    'CALL',
    'HANDLER',
    'TRUNCATE',
}

# Words that end a table list
_TABLE_ENDS = {
    'SELECT',
    'WHERE',
    'GROUP',
    'HAVING',
    'ORDER',
    'LIMIT',
    'UNION',
    'EXCEPT',
    'INTERSECT',
    'SET',
    'VALUES',
    'VALUE',
    'WINDOW',
    'RETURNING',
    'DUPLICATE',
    'LOCK',
    'PROCEDURE',
}

# Words after which a name stands where a table does: the table list's starts, FOR after NEXT VALUE, the modifiers
# that may come between a statement's start and its table (UPDATE LOW_PRIORITY t, INSERT IGNORE t, DELETE QUICK),
# and the statements that describe a table
_TABLE_PLACES = _TABLE_STARTS | {
    'FOR',
    'LOW_PRIORITY',
    'HIGH_PRIORITY',
    'DELAYED',
    'IGNORE',
    'QUICK',
    'DESCRIBE',
    'DESC',
    'EXPLAIN',
}

# SHOW statements about a table: their first FROM or IN names the table, a second its database
_SHOW_OF_A_TABLE = {'COLUMNS', 'FIELDS', 'INDEX', 'INDEXES', 'KEYS'}

# Words that start a table list as a statement and are functions before a parenthesis: REPLACE(), INSERT(), TRUNCATE()
_ALSO_FUNCTIONS = {'REPLACE', 'INSERT', 'TRUNCATE'}

# Functions whose argument is a sequence, named as a table is (MariaDB)
_SEQUENCE_FUNCTIONS = {'NEXTVAL', 'LASTVAL', 'SETVAL'}


def _is_punct(token: Optional[_Token], text: str) -> bool:
    """Whether a token is the punctuation ``text``."""
    return token is not None and token.kind == 'punct' and token.text == text


def _chain(tokens: List[_Token], i: int) -> List[str]:
    """
    The parts of the dotted name that starts at ``tokens[i]``: ``a``, ``a.b``, ``a.b.c`` (a part may be ``*``).

    Args:
        tokens: The statement's tokens.
        i: Index of a name token.

    Returns:
        The parts, at least one.
    """
    parts = [tokens[i].text]
    j = i + 1
    while (
        j + 1 < len(tokens) and _is_punct(tokens[j], '.') and (tokens[j + 1].is_name() or _is_punct(tokens[j + 1], '*'))
    ):
        parts.append(tokens[j + 1].text)
        j += 2
    return parts


def _mysql_statement(tokens: List[_Token], found: Set[str]) -> None:
    """
    Add the databases one MySQL or MariaDB statement names to ``found``.

    Args:
        tokens: The statement's tokens.
        found: Receives each database named.

    Raises:
        Unreadable: The statement runs SQL from a string or a variable, or names something no reading places.
    """
    first = tokens[0]
    if first.is_word(*_MYSQL_DYNAMIC):
        raise Unreadable('a statement that runs SQL held in a string')
    if first.is_word('USE'):
        if len(tokens) < 2 or not tokens[1].is_name():
            raise Unreadable('USE names no database')
        found.add(tokens[1].text)
        return
    positional = first.is_word(*_MYSQL_DML) or _is_punct(first, '(')
    show = first.is_word('SHOW')
    # Whether the next FROM or IN of a SHOW names a table, not a database
    show_table = show and any(
        token.is_word(*_SHOW_OF_A_TABLE) for token in takewhile(lambda t: not t.is_word('FROM', 'IN'), tokens)
    )

    # One frame per depth of parentheses: whether a table list is open there
    frames: List[bool] = [first.is_word('DESCRIBE', 'DESC', 'EXPLAIN')]
    previous: Optional[_Token] = None
    i, n = 0, len(tokens)
    while i < n:
        token = tokens[i]
        if token.kind == 'punct' and token.text == '(':
            # A table list continues inside a parenthesis only where a table may stand (a join group, a derived
            # table) or where a sequence function takes one; a function's or a list's parentheses start none
            opener = previous is not None and (
                _is_punct(previous, ',')
                or _is_punct(previous, '(')
                or (previous.kind == 'word' and previous.text.upper() in _TABLE_STARTS - _ALSO_FUNCTIONS)
            )
            sequence = previous is not None and previous.is_word(*_SEQUENCE_FUNCTIONS)
            frames.append(sequence or (frames[-1] and opener))
        elif token.kind == 'punct' and token.text == ')':
            if len(frames) > 1:
                frames.pop()
        elif token.kind == 'word' and not _is_punct(tokens[i + 1] if i + 1 < n else None, '.'):
            word = token.text.upper()
            after_for = previous is not None and previous.is_word('FOR')
            if word in _ALSO_FUNCTIONS and _is_punct(tokens[i + 1] if i + 1 < n else None, '('):
                # A function of that name, not a statement's start
                word = ''
            if word in ('DATABASE', 'SCHEMA') and i + 1 < n and not _is_punct(tokens[i + 1], '('):
                # A statement about a database names it next, after IF [NOT] EXISTS
                j = i + 1
                while j < n and tokens[j].is_word('IF', 'NOT', 'EXISTS'):
                    j += 1
                if j < n and tokens[j].is_name():
                    found.add(tokens[j].text)
            if show and word in ('FROM', 'IN') and i + 1 < n and tokens[i + 1].is_name():
                if show_table:
                    show_table = False
                else:
                    found.add(tokens[i + 1].text)
            if word in ('UPDATE',) and previous is not None and previous.is_word('KEY', 'FOR'):
                frames[-1] = False
            elif word in ('GROUP', 'ORDER') and after_for:
                pass
            elif word == 'FOR' and previous is not None and previous.is_word('VALUE'):
                frames[-1] = True
            elif word in _TABLE_STARTS:
                frames[-1] = True
            elif word in _TABLE_ENDS:
                frames[-1] = False
        if token.is_name():
            parts = _chain(tokens, i)
            if len(parts) > 1:
                follows = tokens[i + 2 * len(parts) - 1] if i + 2 * len(parts) - 1 < n else None
                at_table = (
                    frames[-1]
                    and previous is not None
                    and (
                        _is_punct(previous, ',')
                        or _is_punct(previous, '(')
                        or (previous.kind == 'word' and previous.text.upper() in _TABLE_PLACES)
                    )
                )
                call = _is_punct(follows, '(')
                if len(parts) > 3 or (len(parts) == 3 and (at_table or call)):
                    raise Unreadable('a name of more parts than a database object has')
                if len(parts) == 3 or at_table or call or not positional:
                    found.add(parts[0])
                previous = tokens[i + 2 * len(parts) - 2]
                i += 2 * len(parts) - 1
                continue
        previous = token
        i += 1


def _mysql(sql: str) -> Set[str]:
    """
    The databases MySQL or MariaDB text names, read with every setting of the modes that change quotes.

    Raises:
        Unreadable: Some reading cannot read it.
    """
    found: Set[str] = set()
    for backslash in (True, False):
        for ansi in (False, True):
            for statement in _statements(_mysql_tokens(sql, backslash, ansi)):
                _mysql_statement(statement, found)
    return found


def _postgres_statement(tokens: List[_Token]) -> None:
    """
    Refuse a PostgreSQL statement that reaches another database (through dblink, or a foreign server), or whose
    statements cannot be read: a ``DO`` block or a function or procedure body, held in a string.

    Raises:
        Unreadable: It does, or its statements cannot be read.
    """
    words = [token.text.upper() for token in tokens[:4] if token.kind == 'word']
    if words[:1] == ['DO'] or (words[:1] == ['CREATE'] and {'FUNCTION', 'PROCEDURE'} & set(words[1:4])):
        raise Unreadable('a procedural body runs statements held in a string')
    if words[:1] == ['IMPORT'] or (
        words[:1] in (['CREATE'], ['ALTER'], ['DROP']) and words[1:2] in (['SERVER'], ['FOREIGN'], ['USER'])
    ):
        raise Unreadable('a foreign server reaches a database named in its options')
    for i, token in enumerate(tokens[:-1]):
        if token.is_name() and token.text.lower().startswith('dblink') and _is_punct(tokens[i + 1], '('):
            raise Unreadable('dblink reaches a database named in a string')


def _postgres(sql: str) -> Set[str]:
    """
    The databases PostgreSQL text names besides its own: none, since PostgreSQL reaches no other by name.

    Raises:
        Unreadable: Some reading cannot read it, or it reaches another database through dblink or a foreign server.
    """
    for backslash in (False, True):
        for statement in _statements(_postgres_tokens(sql, backslash)):
            _postgres_statement(statement)
    return set()


#: The reader for each dialect name (``conn.dialect.name``)
_READERS: Dict[str, Callable[[str], Set[str]]] = {
    'mysql': _mysql,
    'mariadb': _mysql,
    'postgresql': _postgres,
}


def databases_named(sql: str, dialect: str) -> List[str]:
    """
    The databases a statement names, read by its dialect's rules.

    Args:
        sql: The statement (or several, split at ``;``).
        dialect: The engine's dialect name: ``mysql``, ``mariadb`` or ``postgresql``.

    Returns:
        Each database named, sorted; a name is as written (a quoted one without its quotes).

    Raises:
        Unreadable: The statement cannot be read for its databases, or the dialect is not one read here.
    """
    reader = _READERS.get(dialect)
    if reader is None:
        raise Unreadable(f'statements of the {dialect} dialect are not read')
    return sorted(reader(sql))
