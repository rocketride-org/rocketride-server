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

r"""
Where a node's ``$n`` placeholders are in MySQL, MariaDB and ClickHouse SQL, and how many statements it holds.

``statements.py`` reads PostgreSQL and SQLite. The other two dialect families a database node reaches go through
drivers that fill the values in on the CLIENT, by Python %-formatting of the whole text (PyMySQL's
``Cursor.mogrify``, clickhouse-driver's ``Client.substitute_params``), so a value lands wherever a ``%(name)s`` is,
inside a string literal or a comment as readily as in code. This module finds the ``$n`` tokens that are code, by
each database's own lexical rules, so only those become ``%(pN)s`` and every other ``%`` is doubled; and it reads
the text with the values filled in again, so exactly one statement is sent. It FAILS CLOSED: what it cannot read
for certain is refused with a :class:`StatementError`, never guessed.

MySQL and MariaDB (``sql/sql_lex.cc``)
======================================

- Whitespace is space, tab, newline, carriage return, vertical tab and form feed.
- ``#`` starts a comment to the next newline (``\n`` only). ``--`` does too, but only when a space, a control
  character or the end of the text follows it: ``1--1`` is two minus signs.
- ``/* ... */`` is a comment that does not nest; one never closed is refused. ``/*!`` (MySQL's versioned code),
  ``/*M!`` (MariaDB's) and ``/*+`` (optimizer hints) are read by the server as code or hints, and whether it does
  depends on its version and the keyword before, so their inside must be inert: a quote, ``#``, ``--``, ``/*``,
  ``;`` or ``$n`` in one is refused. Reading it as code instead would be a guess about the server.
- ``'...'`` is a string, ``''`` inside it one quote, and a backslash escapes the next character unless the
  session's ``sql_mode`` has ``NO_BACKSLASH_ESCAPES``. ``"..."`` is a string the same way, or with ``ANSI_QUOTES`` a
  quoted name (``""`` doubling, no backslash escapes). `````...````` is a quoted name, `````` inside it one
  backtick, never a backslash escape.
- A name is ASCII letters, digits, ``_``, ``$`` and any character from U+0080 on, so ``a$1`` is one name. A name
  that is ``$`` and digits only is a placeholder; ``$`` and digits followed by more name characters (``$1a``) is
  refused, and so is a ``$n`` right after ``@`` (``@$1`` is a user variable). A word that holds a ``$`` and starts
  with a digit or right after a number's ``.`` is refused: the server reads ``1$1`` as one name, but ends a number
  at the ``$`` (``.5$1``, ``1e5$1`` and ``1.e5$1`` are a number and the name ``$1``), and this reading has no number
  token to tell them apart. Before a ``.`` only ASCII digits are a number: ``1a.e5$1`` and ``1_0.e5$1`` are qualified
  names.
- ``;`` outside all of these ends a statement; a statement with no token in it is no statement.

The session's ``sql_mode`` is not known when the text is read, so it is read four times, with and without
``NO_BACKSLASH_ESCAPES`` and ``ANSI_QUOTES``. Unless every reading finds the same placeholders and the same
statements, it is refused. Where the caller knows the session's sql_mode (the binding reads it on the statement's
own connection), it passes ``NO_BACKSLASH_ESCAPES`` and ``ANSI_QUOTES`` as they are, and only that one reading is
made.

The reading is of the Python text. The server reads bytes in its ``character_set_client``, so the text read here
is the text the server reads only when that charset is one in which no multibyte character holds a ``\`` or a
quote byte (UTF-8); the binding refuses any other before it sends values (``db_connection._mysql_session``).

ClickHouse (``src/Parsers/Lexer.cpp``)
======================================

- Whitespace is space, tab, newline, carriage return, form feed and vertical tab.
- ``--`` and ``//`` start a comment to the next newline (``\n`` only); ``#`` does when a space or ``!`` follows
  it, and any other ``#`` is refused (the server refuses it too).
- ``/* ... */`` comments nest on the servers of today. The text is read both with nesting and without, for a server
  that does not nest them, and refused unless both readings agree.
- ``'...'`` is a string, and ``"..."`` and `````...````` are quoted names; in all three ``\`` escapes the next
  character and the quote doubled is one quote.
- ``$tag$ ... $tag$`` and ``$$ ... $$`` are heredocs: a ``$``, the text to the next ``$``, and the same delimiter
  again later. A heredoc whose tag is anything but ASCII letters, digits and ``_`` is refused in a node's text, and
  so is any ``$`` that is neither a placeholder nor a heredoc.
- A name is ASCII letters, digits, ``_`` and ``$``; one that holds a ``$`` and starts with a digit or right after a
  number's ``.`` is refused (the server cuts it differently: ``1.e5$1``, ``1_0.e5$1`` and ``0x1F.a$1`` are a number
  and the name ``$1``, while ``1a.e5$1`` is a qualified name). A placeholder is ``$`` and digits at the start of a
  token, with no name character after it.
- A character from U+0080 on is refused outside strings, names, comments and heredocs: the server reads some as
  whitespace, some as quotes (U+2018, U+201C) and the rest as errors.

Both: a NUL character and text that is not valid Unicode are refused. Neither reading has a number token, so a
placeholder a value would join to a number (a ``.`` before or after it, ``1e-$1``) is refused too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from .statements import MAX_STATEMENT_CHARS, StatementError

# ==== Dialects ===============================================================

#: ``conn.dialect.name`` of a MySQL connection, and of a MariaDB one (a ``mariadb+`` URL).
MYSQL = 'mysql'
MARIADB = 'mariadb'
#: ``conn.dialect.name`` of a clickhouse-sqlalchemy connection.
CLICKHOUSE = 'clickhouse'
#: The dialects this module reads.
DIALECTS = (MYSQL, MARIADB, CLICKHOUSE)

# ==== Characters =============================================================

_SPACE = ' \t\n\r\f\v'
_DIGITS = '0123456789'
_ASCII_WORD = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_')
_ASCII_LOWER = {ord(c): ord(c) + 32 for c in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'}
_QUOTE_NAMES = {"'": "a '...' string", '"': 'a "..." string or name', '`': 'a `...` name'}
#: What may not stand inside a MySQL ``/*!``, ``/*M!`` or ``/*+`` comment (see the module docstring).
_NOT_INERT = ("'", '"', '`', '#', '--', '/*', ';')


def _mysql_name_char(c: str) -> bool:
    """A character of a MySQL unquoted name: ASCII letter, digit, ``_``, ``$``, or U+0080 and up."""
    return c in _ASCII_WORD or c == '$' or c >= '\x80'


def _clickhouse_name_char(c: str) -> bool:
    """A character of a ClickHouse bare word: ASCII letter, digit, ``_`` or ``$``."""
    return c in _ASCII_WORD or c == '$'


def _mysql_number(word: str) -> bool:
    """
    Whether MySQL reads a word before a ``.`` as a number: ASCII digits only (``1a`` and ``1_0`` are names).

    Args:
        word: The word before the ``.``.

    Returns:
        True for a number.
    """
    return all(c in _DIGITS for c in word)


#: A word ClickHouse reads as a number: decimal, hex after ``0x`` or binary after ``0b``, a single ``_`` between digits
_CLICKHOUSE_NUMBER = re.compile(r'(?:[0-9]+(?:_[0-9]+)*|0[xX][0-9a-fA-F]+(?:_[0-9a-fA-F]+)*|0[bB][01]+(?:_[01]+)*)\Z')


def _clickhouse_number(word: str) -> bool:
    """
    Whether ClickHouse reads a word before a ``.`` as a number (``1_0``, ``0x1F``; ``1a`` and ``1_`` are names).

    Args:
        word: The word before the ``.``.

    Returns:
        True for a number.
    """
    return _CLICKHOUSE_NUMBER.match(word) is not None


# ==== Modes ==================================================================


@dataclass(frozen=True)
class _Mode:
    """
    One way the server may read the text.

    Attributes:
        label: The mode's name, for a refusal's words.
        backslash: MySQL: a backslash escapes in a string (no ``NO_BACKSLASH_ESCAPES``).
        ansi_quotes: MySQL: ``"..."`` is a quoted name (``ANSI_QUOTES``).
        nested: ClickHouse: ``/* */`` comments nest.
    """

    label: str
    backslash: bool = True
    ansi_quotes: bool = False
    nested: bool = True


_MYSQL_MODES: Tuple[_Mode, ...] = (
    _Mode('the default sql_mode', backslash=True, ansi_quotes=False),
    _Mode('ANSI_QUOTES', backslash=True, ansi_quotes=True),
    _Mode('NO_BACKSLASH_ESCAPES', backslash=False, ansi_quotes=False),
    _Mode('ANSI_QUOTES and NO_BACKSLASH_ESCAPES', backslash=False, ansi_quotes=True),
)

_CLICKHOUSE_MODES: Tuple[_Mode, ...] = (
    _Mode('nested /* */ comments', nested=True),
    _Mode('unnested /* */ comments', nested=False),
)

# ==== Results ================================================================


@dataclass(frozen=True)
class Scan:
    """
    What one reading of the text found.

    Attributes:
        placeholders: Each ``$n`` that is code, as ``(start, end, n)``, in order.
        statements: How many non-empty statements the text holds.
        first_keyword: The first token of the text when it is a name, ASCII lower-cased; ``''`` otherwise.
        tokens: Every token as ``(start, end)``, in order: ``;`` and placeholders among them, whitespace and
            comments not. Not compared: two readings agree when their placeholders and statements do.
    """

    placeholders: Tuple[Tuple[int, int, int], ...]
    statements: int
    first_keyword: str
    tokens: Tuple[Tuple[int, int], ...] = field(default=(), compare=False)


class DriverSql(NamedTuple):
    """
    A node's statement as a pyformat driver takes it.

    Attributes:
        text: ``%(pN)s`` at each ``$n`` that is code, every other ``%`` doubled; with no placeholder, the node's
            text as it is.
        binds: ``{'pN': value}`` for each placeholder; None when there is none, and the caller sends the text with
            no parameters, so the driver leaves every ``%`` alone (as ``statements.driver_sql`` does).
        first_keyword: The statement's first keyword, ASCII lower-cased, for :func:`one_wire_statement`.
    """

    text: str
    binds: Optional[Dict[str, Any]]
    first_keyword: str


# ==== Shared lexing ==========================================================


def _check_text(sql: Any) -> None:
    """
    Refuse text no reading can take: not a string, a NUL, or not valid Unicode.

    Raises:
        StatementError: The text names which.
    """
    if not isinstance(sql, str):
        raise StatementError('The SQL must be text.')
    if '\x00' in sql:
        raise StatementError('The SQL holds a NUL character, which no statement may hold.')
    try:
        sql.encode('utf-8')
    except UnicodeEncodeError:
        raise StatementError('The SQL is not valid UTF-8 text (it holds a lone surrogate).') from None


def _quoted(sql: str, i: int, backslash: bool) -> int:
    """
    Skip the quoted run opening at ``i``: its quote doubled is one quote, and ``backslash`` makes ``\\`` an escape.

    Args:
        sql: The text.
        i: The opening quote.
        backslash: Whether a backslash escapes the next character.

    Returns:
        Where the run ends (after its closing quote).

    Raises:
        StatementError: It never closes.
    """
    quote, n, j = sql[i], len(sql), i + 1
    while j < n:
        c = sql[j]
        if backslash and c == '\\':
            j += 2
        elif c == quote:
            if j + 1 < n and sql[j + 1] == quote:
                j += 2
            else:
                return j + 1
        else:
            j += 1
    raise StatementError(f'The SQL has {_QUOTE_NAMES[quote]} that is never closed.')


def _line_end(sql: str, i: int) -> int:
    """Where a line comment at ``i`` ends: its ``\\n``, or the end of the text."""
    j = sql.find('\n', i)
    return len(sql) if j < 0 else j


class _Reader:
    """The running tally of one reading: placeholders, statements, the first keyword, and every token's span."""

    def __init__(self) -> None:
        """Nothing read yet."""
        self.placeholders: List[Tuple[int, int, int]] = []
        self.statements = 0
        self.in_statement = False
        self.first_keyword: Optional[str] = None
        self.tokens: List[Tuple[int, int]] = []

    def token(self, start: int, end: int, word: str = '') -> None:
        """
        Count a token: it opens a statement, and the text's first token sets the first keyword.

        Args:
            start: Where the token starts.
            end: Where it ends.
            word: The token's text when it is a name; ``''`` for any other token.
        """
        if self.first_keyword is None:
            self.first_keyword = word.translate(_ASCII_LOWER)
        self.in_statement = True
        self.tokens.append((start, end))

    def semicolon(self, i: int) -> None:
        """End the statement in progress, if a token opened one; the ``;`` at ``i`` is a token of its own."""
        if self.in_statement:
            self.statements += 1
        self.in_statement = False
        self.tokens.append((i, i + 1))

    def result(self) -> Scan:
        """The reading's result."""
        statements = self.statements + (1 if self.in_statement else 0)
        return Scan(tuple(self.placeholders), statements, self.first_keyword or '', tuple(self.tokens))


def _beside_a_number(sql: str, start: int, end: int, name_char: Callable[[str], bool]) -> None:
    """
    Refuse a ``$n`` at ``start..end`` that a value would join to a number: a ``.`` before or after it, or an exponent sign after one.

    Neither scanner reads numbers: ``1.$1`` with 5 is the tokens ``1 . 5`` here, where the server reads the one
    number ``1.5``; so are ``$1.5``, ``$1.$2`` and ``1e-$1`` (``1e-5``). No string or comment can open that way, but
    the text sent would not read token for token as the node's, so the placeholder is refused.

    Args:
        sql: The node's text.
        start: The placeholder's ``$``.
        end: Where its digits end.
        name_char: The dialect's name character test, to find the word an exponent ends.

    Raises:
        StatementError: The placeholder touches a number.
    """
    touches = (start > 0 and sql[start - 1] == '.') or (end < len(sql) and sql[end] == '.')
    if not touches and start >= 2 and sql[start - 1] in '+-' and sql[start - 2] in 'eE':
        # The word the e ends is a number's mantissa when it starts with a digit (1e, 15e, the 5e of .5e)
        word = start - 2
        while word > 0 and name_char(sql[word - 1]):
            word -= 1
        touches = sql[word] in _DIGITS
    if touches:
        raise StatementError(
            "The SQL has a $n placeholder beside a number's . or exponent (1.$1, $1.5, 1e-$1), where the value would "
            'join the number: put a space or parentheses around the placeholder.'
        )


def _refuse_a_dollar_in_a_number(
    sql: str, i: int, word: str, name_char: Callable[[str], bool], number: Callable[[str], bool]
) -> None:
    """
    Refuse a word at ``i`` that holds a ``$`` and starts with a digit or right after a number's ``.``.

    The server may end a number at the ``$``: ``.5$1``, ``1e5$1`` and ``1.e5$1`` are a number and the name ``$1``
    there, while neither reading here has a number token. ``t1.e5$1`` and ``1a.e5$1`` pass: the word before the
    ``.`` is a name. A word that starts with ``$`` after a ``.`` is left to the placeholder checks
    (``_beside_a_number``).

    Args:
        sql: The node's text.
        i: Where the word starts.
        word: The word.
        name_char: The dialect's name character test, to find the word before a ``.``.
        number: The dialect's test of whether that word is a number (``_mysql_number``, ``_clickhouse_number``).

    Raises:
        StatementError: The word may be read as a number and a name.
    """
    if '$' not in word:
        return
    after_a_number = False
    if word[0] != '$' and i >= 2 and sql[i - 1] == '.':
        start = i - 1
        while start > 0 and name_char(sql[start - 1]):
            start -= 1
        after_a_number = start < i - 1 and number(sql[start : i - 1])
    if word[0] in _DIGITS or after_a_number:
        raise StatementError("The SQL has a $ inside a word that starts with a digit or follows a number's '.'.")


# ==== MySQL and MariaDB ======================================================


def _mysql_block_comment(sql: str, i: int) -> int:
    """
    Skip the ``/* */`` comment opening at ``i``; a versioned, MariaDB or hint comment must be inert inside.

    Returns:
        Where the comment ends (after its ``*/``).

    Raises:
        StatementError: It never closes, or it is a ``/*!``, ``/*M!`` or ``/*+`` comment with something inside
            that the server could read as code.
    """
    end = sql.find('*/', i + 2)
    if end < 0:
        raise StatementError('The SQL has a /* comment that is never closed.')
    body = sql[i + 2 : end]
    if body.startswith(('!', '+', 'M!', 'm!')):
        has_placeholder = any(body[k] == '$' and body[k + 1] in _DIGITS for k in range(len(body) - 1))
        if has_placeholder or any(mark in body for mark in _NOT_INERT):
            raise StatementError(
                'The SQL has a /*!, /*M! or /*+ comment holding a quote, a comment, a ; or a $n placeholder. The '
                'server may read its inside as code, so where it ends cannot be known for certain: keep such '
                'comments to plain words.'
            )
    return end + 2


def _scan_mysql(sql: str, mode: _Mode, find_placeholders: bool) -> Scan:
    """
    Read MySQL or MariaDB text in one ``sql_mode``.

    Args:
        sql: The text, already checked by :func:`_check_text`.
        mode: The mode to read it in.
        find_placeholders: Whether ``$n`` is a placeholder (a node's text) or an ordinary name (the text sent).

    Returns:
        What the reading found.

    Raises:
        StatementError: Anything this reading does not fully understand.
    """
    reader, n, i = _Reader(), len(sql), 0
    while i < n:
        c = sql[i]
        # Step 1: whitespace and comments; -- is one only before a space, a control character or the end
        if c in _SPACE:
            i += 1
        elif c == '#' or (sql.startswith('--', i) and (i + 2 >= n or sql[i + 2] <= ' ' or sql[i + 2] == '\x7f')):
            i = _line_end(sql, i)
        elif sql.startswith('/*', i):
            i = _mysql_block_comment(sql, i)
        # Step 2: the end of a statement
        elif c == ';':
            reader.semicolon(i)
            i += 1
        # Step 3: strings and quoted names, read as the mode reads them
        elif c in '\'"`':
            # A backslash escapes in '...' by the mode, in "..." too unless ANSI_QUOTES makes it a name, never in `...`
            backslash = mode.backslash and (c == "'" or (c == '"' and not mode.ansi_quotes))
            j = _quoted(sql, i, backslash)
            reader.token(i, j)
            i = j
        # Step 4: names, a placeholder among them
        elif _mysql_name_char(c):
            j = i + 1
            while j < n and _mysql_name_char(sql[j]):
                j += 1
            word = sql[i:j]
            _refuse_a_dollar_in_a_number(sql, i, word, _mysql_name_char, _mysql_number)
            reader.token(i, j, word)
            if find_placeholders and c == '$' and j > i + 1 and sql[i + 1] in _DIGITS:
                digits = i + 1
                while digits < j and sql[digits] in _DIGITS:
                    digits += 1
                if digits < j:
                    raise StatementError('The SQL has letters, _ or $ directly after a $n placeholder.')
                if i > 0 and sql[i - 1] == '@':
                    raise StatementError('The SQL has a $n placeholder right after @, where it names a variable.')
                _beside_a_number(sql, i, j, _mysql_name_char)
                reader.placeholders.append((i, j, int(sql[i + 1 : j])))
            i = j
        # Step 5: any other character is punctuation or an operator
        else:
            reader.token(i, i + 1)
            i += 1
    return reader.result()


# ==== ClickHouse =============================================================


def _clickhouse_block_comment(sql: str, i: int, nested: bool) -> int:
    """
    Skip the ``/* */`` comment opening at ``i``.

    Args:
        sql: The text.
        i: The ``/*``.
        nested: Whether comments nest.

    Returns:
        Where the comment ends (after its ``*/``).

    Raises:
        StatementError: It never closes.
    """
    depth, j, n = 1, i + 2, len(sql)
    while j < n:
        if nested and sql.startswith('/*', j):
            depth, j = depth + 1, j + 2
        elif sql.startswith('*/', j):
            depth, j = depth - 1, j + 2
            if depth == 0:
                return j
        else:
            j += 1
    raise StatementError('The SQL has a /* comment that is never closed.')


def _clickhouse_dollar(sql: str, i: int, reader: _Reader, find_placeholders: bool) -> int:
    """
    Read the token at the ``$`` at ``i``: a placeholder, a heredoc, or (in the text sent) what the server makes of it.

    Args:
        sql: The text.
        i: The ``$``, at the start of a token.
        reader: The reading's tally; a placeholder is added to it.
        find_placeholders: Whether this is a node's text (placeholders found, odd forms refused) or the text sent.

    Returns:
        Where the token ends.

    Raises:
        StatementError: In a node's text, a ``$`` that is neither a placeholder nor a heredoc with a plain tag.
    """
    n = len(sql)
    # Step 1: a node's $n, whole: no name character may follow its digits
    if find_placeholders and i + 1 < n and sql[i + 1] in _DIGITS:
        j = i + 1
        while j < n and sql[j] in _DIGITS:
            j += 1
        # A heredoc whose tag starts with a digit ($123$...$123$) reads here as a $n placeholder: refused, never
        # guessed at, and the sentence names the fix
        if j < n and sql[j] == '$' and sql.find(sql[i : j + 1], j + 1) >= 0:
            raise StatementError(
                'The SQL has a $...$ heredoc whose tag starts with a digit, which reads as a $n placeholder: start '
                'the tag with a letter or _.'
            )
        if j < n and _clickhouse_name_char(sql[j]):
            raise StatementError('The SQL has letters, _ or $ directly after a $n placeholder.')
        _beside_a_number(sql, i, j, _clickhouse_name_char)
        reader.placeholders.append((i, j, int(sql[i + 1 : j])))
        return j
    # Step 2: the server's heredoc: the $ to the next $ is the delimiter, and it must come again later
    tag_end = sql.find('$', i + 1)
    if tag_end >= 0:
        delimiter = sql[i : tag_end + 1]
        close = sql.find(delimiter, tag_end + 1)
        if close >= 0:
            if find_placeholders and not all(c in _ASCII_WORD for c in delimiter[1:-1]):
                raise StatementError('The SQL has a $...$ heredoc whose tag is not ASCII letters, digits and _ only.')
            return close + len(delimiter)
    # Step 3: no heredoc: a node's text is refused; in the text sent, a lone $ or a bare word, as the server reads it
    if find_placeholders:
        raise StatementError('The SQL has a $ that opens neither a $n placeholder nor a $tag$ heredoc.')
    j = i + 1
    while j < n and _clickhouse_name_char(sql[j]):
        j += 1
    return j


def _scan_clickhouse(sql: str, mode: _Mode, find_placeholders: bool) -> Scan:
    """
    Read ClickHouse text with or without nested comments.

    Args:
        sql: The text, already checked by :func:`_check_text`.
        mode: Whether comments nest.
        find_placeholders: Whether ``$n`` is a placeholder (a node's text) or read as the server reads it (the
            text sent).

    Returns:
        What the reading found.

    Raises:
        StatementError: Anything this reading does not fully understand.
    """
    reader, n, i = _Reader(), len(sql), 0
    while i < n:
        c = sql[i]
        # Step 1: whitespace and comments; # is one only before a space or !
        if c in _SPACE:
            i += 1
        elif sql.startswith(('--', '//'), i):
            i = _line_end(sql, i)
        elif c == '#':
            if i + 1 < n and sql[i + 1] in ' !':
                i = _line_end(sql, i)
            else:
                raise StatementError('The SQL has a # that ClickHouse reads as no comment (# needs a space after it).')
        elif sql.startswith('/*', i):
            i = _clickhouse_block_comment(sql, i, mode.nested)
        # Step 2: the end of a statement
        elif c == ';':
            reader.semicolon(i)
            i += 1
        # Step 3: strings and quoted names; all three take backslash escapes and the doubled quote
        elif c in '\'"`':
            j = _quoted(sql, i, backslash=True)
            reader.token(i, j)
            i = j
        # Step 4: a placeholder or a heredoc
        elif c == '$':
            j = _clickhouse_dollar(sql, i, reader, find_placeholders)
            reader.token(i, j)
            i = j
        # Step 5: bare words and numbers
        elif c in _ASCII_WORD:
            j = i + 1
            while j < n and _clickhouse_name_char(sql[j]):
                j += 1
            word = sql[i:j]
            _refuse_a_dollar_in_a_number(sql, i, word, _clickhouse_name_char, _clickhouse_number)
            reader.token(i, j, word)
            i = j
        # Step 6: outside strings and comments the server reads non-ASCII text in ways this check does not
        elif c >= '\x80':
            raise StatementError(
                f'The SQL has a non-ASCII character (U+{ord(c):04X}) outside a string, a quoted name or a comment.'
            )
        else:
            reader.token(i, i + 1)
            i += 1
    return reader.result()


# ==== Readings ===============================================================


def _readings(dialect: str) -> Tuple[Callable[[str, _Mode, bool], Scan], Tuple[_Mode, ...], str]:
    """
    The reader, the modes and the refusal's words for a dialect.

    Raises:
        StatementError: A dialect this module does not read.
    """
    if dialect in (MYSQL, MARIADB):
        return (
            _scan_mysql,
            _MYSQL_MODES,
            "depending on the session's sql_mode (NO_BACKSLASH_ESCAPES, ANSI_QUOTES). Write it so it reads the same "
            'in every mode: double a quote inside a string instead of escaping it with a backslash, avoid '
            'backslashes in "..." strings, and quote names with backticks',
        )
    if dialect == CLICKHOUSE:
        return (
            _scan_clickhouse,
            _CLICKHOUSE_MODES,
            'on a server that nests /* */ comments and one that does not. Do not nest comments',
        )
    raise StatementError(f'The statement scanner does not read the {dialect} dialect.')


def _modes(dialect: str, backslash_escapes: Optional[bool], ansi_quotes: Optional[bool] = None) -> Tuple[_Mode, ...]:
    """
    The modes a session of the dialect may be in: on MySQL and MariaDB, only those its known sql_mode allows.

    Args:
        dialect: One of :data:`DIALECTS`.
        backslash_escapes: MySQL: whether the session reads backslash escapes (no ``NO_BACKSLASH_ESCAPES`` in its
            sql_mode); None when it is not known, and both are read.
        ansi_quotes: MySQL: whether the session's sql_mode has ``ANSI_QUOTES``; None when it is not known, and both
            are read.

    Returns:
        The modes, in the dialect's order.
    """
    _scan_one, modes, _words = _readings(dialect)
    if dialect in (MYSQL, MARIADB):
        if backslash_escapes is not None:
            modes = tuple(mode for mode in modes if mode.backslash == backslash_escapes)
        if ansi_quotes is not None:
            modes = tuple(mode for mode in modes if mode.ansi_quotes == ansi_quotes)
    return modes


def _agreed(sql: str, dialect: str, modes: Sequence[_Mode], find_placeholders: bool) -> Scan:
    """
    Read the text in every mode and return the one answer they all give.

    Args:
        sql: The text.
        dialect: One of :data:`DIALECTS`.
        modes: The modes to read it in.
        find_placeholders: Whether ``$n`` is a placeholder.

    Returns:
        The reading every mode gives.

    Raises:
        StatementError: Every mode refuses the text (the first mode's words), or the modes disagree: one refuses
            it, or two find different placeholders or statements.
    """
    _check_text(sql)
    scan_one, _all_modes, words = _readings(dialect)
    results: List[Scan] = []
    refusals: List[StatementError] = []
    for mode in modes:
        try:
            results.append(scan_one(sql, mode, find_placeholders))
        except StatementError as e:
            refusals.append(e)
    # Every reading refused it: the refusal is the text's own fault, said once
    if not results:
        raise refusals[0]
    # Some readings refused it, or the readings disagree: where the values go cannot be known for certain
    if refusals or any(result != results[0] for result in results[1:]):
        raise StatementError(
            f'The SQL reads differently {words}. Where its $n placeholders and statements are cannot be known for '
            'certain, so it was not sent.'
        )
    return results[0]


# ==== Public =================================================================


def scan(
    sql: str, dialect: str, *, backslash_escapes: Optional[bool] = None, ansi_quotes: Optional[bool] = None
) -> Scan:
    """
    Read a node's text: its ``$n`` placeholders that are code, its statement count and first keyword.

    Args:
        sql: The text, at most ``statements.MAX_STATEMENT_CHARS`` characters.
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.
        backslash_escapes: MySQL: whether the session reads backslash escapes, when that is known (the session's
            sql_mode, read on its connection); the text is then read only in the modes with that escaping, so a
            quote escaped with a backslash passes on a default session. None reads both.
        ansi_quotes: MySQL: whether the session's sql_mode has ``ANSI_QUOTES``, when known; None reads both.

    Returns:
        The reading every mode of the dialect agrees on.

    Raises:
        StatementError: Text that is too long or cannot be read for certain (see the module docstring).
    """
    # The same bound as statements.parse_statement: a node's text is read several times here, so it is limited
    if isinstance(sql, str) and len(sql) > MAX_STATEMENT_CHARS:
        raise StatementError(
            f'The SQL is {len(sql)} characters long; at most {MAX_STATEMENT_CHARS} (MAX_STATEMENT_CHARS) are read in '
            'one statement. Bind large values as $n parameters: they do not count.'
        )
    return _agreed(sql, dialect, _modes(dialect, backslash_escapes, ansi_quotes), find_placeholders=True)


def readings(
    text: str,
    dialect: str,
    *,
    find_placeholders: bool,
    backslash_escapes: Optional[bool] = None,
    ansi_quotes: Optional[bool] = None,
) -> Tuple[Scan, ...]:
    """
    Read the text once in each mode the session may be in, and return every reading, each with its tokens.

    The binding compares the node's text with the text sent token by token, mode by mode (``db_connection``); the
    readings come in the order of :func:`_modes`, so the same arguments pair them.

    Args:
        text: The node's text (``find_placeholders``) or the text sent.
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.
        find_placeholders: Whether ``$n`` is a placeholder (a node's text) or read as the server reads it.
        backslash_escapes: As :func:`scan`.
        ansi_quotes: As :func:`scan`.

    Returns:
        One reading per mode.

    Raises:
        StatementError: A mode cannot read the text.
    """
    _check_text(text)
    scan_one, _all_modes, _words = _readings(dialect)
    modes = _modes(dialect, backslash_escapes, ansi_quotes)
    return tuple(scan_one(text, mode, find_placeholders) for mode in modes)


def statement_count(sql: str, dialect: str) -> int:
    """
    How many non-empty statements a node's text holds, in every mode of the dialect.

    Args:
        sql: The text.
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.

    Returns:
        The count; 0 for text of only whitespace, comments and ``;``.

    Raises:
        StatementError: Text that cannot be read for certain.
    """
    return scan(sql, dialect).statements


def driver_sql(
    sql: str,
    params: Optional[Sequence[Any]],
    dialect: str,
    *,
    backslash_escapes: Optional[bool] = None,
    ansi_quotes: Optional[bool] = None,
) -> DriverSql:
    """
    Make a node's one statement into a pyformat driver's text and binds.

    Args:
        sql: The node's text, exactly one statement (a trailing ``;`` and comments are fine).
        params: The values ``$1..$n`` name, or None.
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.
        backslash_escapes: MySQL: whether the session reads backslash escapes, when known (as :func:`scan`).
        ansi_quotes: MySQL: whether the session's sql_mode has ``ANSI_QUOTES``, when known (as :func:`scan`).

    Returns:
        The text with ``%(pN)s`` at each placeholder and every other ``%`` doubled, the binds, and the first
        keyword; with no placeholder at all, the text as it is and None for the binds.

    Raises:
        StatementError: No statement, more than one, text that cannot be read for certain, or a placeholder that
            names a value past the end of ``params`` (in the words ``placeholder $n out of range for k param(s)``).
    """
    # Step 1: one statement, read the same in every mode the session may be in
    found = scan(sql, dialect, backslash_escapes=backslash_escapes, ansi_quotes=ansi_quotes)
    if found.statements == 0:
        raise StatementError('The SQL holds no statement.')
    if found.statements > 1:
        raise StatementError(
            f'The SQL holds {found.statements} statements; a statement sent with params must be exactly one (a '
            'trailing ; and comments are fine).'
        )
    # Step 2: no placeholder: the text as it is, sent with no parameters, so the driver formats nothing
    if not found.placeholders:
        return DriverSql(sql, None, found.first_keyword)
    # Step 3: each placeholder becomes its named bind; the driver's %-formatting reads every other % as %%
    values = list(params or [])
    parts: List[str] = []
    binds: Dict[str, Any] = {}
    position = 0
    for start, end, index in found.placeholders:
        if index < 1 or index > len(values):
            raise StatementError(f'placeholder ${index} out of range for {len(values)} param(s)')
        key = f'p{index}'
        binds[key] = values[index - 1]
        parts.append(sql[position:start].replace('%', '%%'))
        parts.append(f'%({key})s')
        position = end
    parts.append(sql[position:].replace('%', '%%'))
    return DriverSql(''.join(parts), binds, found.first_keyword)


def one_wire_statement(
    text: str,
    dialect: str,
    first_keyword: str,
    *,
    backslash_escapes: Optional[bool] = None,
    ansi_quotes: Optional[bool] = None,
) -> None:
    """
    Check the text as it will be sent, values filled in: exactly one statement, starting with the expected keyword.

    ``$n`` is no placeholder here: the values are in, and a ``$`` is read as the server reads it.

    Args:
        text: The text the driver would send.
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.
        first_keyword: The first keyword of the node's statement (:attr:`DriverSql.first_keyword`).
        backslash_escapes: MySQL: whether the session reads backslash escapes, as the driver that filled the values
            in knew it (PyMySQL quotes by the server's ``NO_BACKSLASH_ESCAPES`` status flag). None reads both.
        ansi_quotes: MySQL: whether the session's sql_mode has ``ANSI_QUOTES``, when known; None reads both.

    Raises:
        StatementError: The text is not one statement, starts otherwise, or cannot be read for certain.
    """
    # Step 1: the modes the session can be in; a MySQL driver that quoted the values knew which escapes it used
    found = _agreed(text, dialect, _modes(dialect, backslash_escapes, ansi_quotes), find_placeholders=False)
    # Step 2: one statement, the node's own
    if found.statements != 1:
        raise StatementError(
            f'The statement with its params filled in reads as {found.statements} statements, so it was not sent.'
        )
    if found.first_keyword != first_keyword:
        raise StatementError('The statement with its params filled in starts differently, so it was not sent.')


__all__ = [
    'CLICKHOUSE',
    'DIALECTS',
    'MARIADB',
    'MYSQL',
    'DriverSql',
    'Scan',
    'StatementError',
    'driver_sql',
    'one_wire_statement',
    'readings',
    'scan',
    'statement_count',
]
