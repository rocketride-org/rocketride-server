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
How each database reads SQL text: where its literals, quoted names and comments are, and where it reads a
``$n`` placeholder.

``is_sql_safe`` masks literals and comments with ``mask_postgres`` and ``mask_mysql`` before it checks a
statement. The ``execute`` tool binds ``$n`` where ``dollar_params`` finds them (``tx_registry.to_driver_sql``):
a ``$1`` inside a string or a name stays text. Each reader follows its database's own lexer: PostgreSQL
``scan.l``, MySQL ``sql_lex.cc`` and ClickHouse ``Lexer.cpp``.
"""

import re

# A PostgreSQL dollar-quote delimiter: $$ or $tag$; a tag may hold any non-ASCII character (scan.l dolq_start, dolq_cont)
_DOLLAR_TAG = re.compile(r'\$(?:[A-Za-z_\x80-\U0010ffff][A-Za-z0-9_\x80-\U0010ffff]*)?\$')

# MySQL block comments whose body the server runs: /*! version comments, MariaDB /*M!, and optimizer
# hints /*+ (a hint can lift the statement time limit)
_MYSQL_EXECUTED_COMMENTS = ('/*!', '/*M!', '/*+')


def _mask_quoted(sql: str, i: int, quote: str, backslash: bool, out: list[str]) -> int:
    """Copy a quoted region that starts at ``sql[i]`` to ``out``, its contents blanked.

    Args:
        sql: The statement text.
        i: Index of the opening quote.
        quote: The quote character; it closes the region, and doubled it is an escaped quote.
        backslash: Whether a backslash escapes the next character.
        out: Receives the quotes and a space for each character between them (line breaks kept).

    Returns:
        The index after the closing quote, or the end of ``sql`` when the region is not closed.
    """
    n = len(sql)
    out.append(quote)
    i += 1
    while i < n:
        c = sql[i]
        if backslash and c == '\\':
            out.append(' ' * min(2, n - i))
            i += 2
        elif c == quote and i + 1 < n and sql[i + 1] == quote:
            out.append('  ')
            i += 2
        elif c == quote:
            out.append(quote)
            return i + 1
        else:
            out.append(c if c in '\r\n' else ' ')
            i += 1
    return n


def _mask_to(sql: str, i: int, stop: int, out: list[str]) -> int:
    """Blank ``sql[i:stop]`` into ``out``, keeping line breaks.

    Args:
        sql: The statement text.
        i: Start of the region.
        stop: End of the region (exclusive).
        out: Receives the blanked text.

    Returns:
        ``stop``.
    """
    out.extend(c if c in '\r\n' else ' ' for c in sql[i:stop])
    return stop


def _line_end(sql: str, i: int, terminators: str) -> int:
    """Return where a line comment that starts at ``i`` ends.

    Args:
        sql: The statement text.
        i: Index of the comment start.
        terminators: The characters that end a line comment for this database.

    Returns:
        The index of the first terminator at or after ``i`` (not part of the comment), or the end of ``sql``.
    """
    ends = [k for k in (sql.find(t, i) for t in terminators) if k != -1]
    return min(ends) if ends else len(sql)


def _block_comment_end(sql: str, i: int) -> int:
    """Return where a PostgreSQL block comment that starts at ``i`` ends; PostgreSQL nests ``/* */``.

    Args:
        sql: The statement text.
        i: Index of the opening ``/*``.

    Returns:
        The index after the ``*/`` that closes it, or the end of ``sql`` when it is not closed.
    """
    depth, j = 1, i + 2
    while j < len(sql) and depth:
        if sql.startswith('/*', j):
            depth, j = depth + 1, j + 2
        elif sql.startswith('*/', j):
            depth, j = depth - 1, j + 2
        else:
            j += 1
    return j


def _mask_dollar_quoted(sql: str, i: int, tag: str, out: list[str]) -> int:
    """Copy a dollar-quoted string that starts at ``sql[i]`` to ``out``, its body blanked.

    Args:
        sql: The statement text.
        i: Index of the opening tag.
        tag: The tag, ``$$`` or ``$name$``; the same tag closes the string.
        out: Receives the tags and a space for each character between them (line breaks kept).

    Returns:
        The index after the closing tag, or the end of ``sql`` when the string is not closed.
    """
    body = i + len(tag)
    end = sql.find(tag, body)
    out.append(tag)
    if end == -1:
        return _mask_to(sql, body, len(sql), out)
    _mask_to(sql, body, end, out)
    out.append(tag)
    return end + len(tag)


def _pg_name_char(c: str) -> bool:
    """Return True if PostgreSQL reads ``c`` as part of a name that is already under way (scan.l ident_cont).

    Args:
        c: One character, or ``''`` at the start of the text.

    Returns:
        Whether ``c`` is an ASCII letter or digit, ``_``, ``$`` or any non-ASCII character.
    """
    return bool(c) and (c in '_$' or not c.isascii() or c.isalnum())


def mask_postgres(sql: str, backslash_strings: bool) -> str:
    """Blank literals, quoted identifiers and comments as PostgreSQL reads them.

    ``'...'`` (``''`` escape; an ``E'...'`` string also takes backslash escapes), ``"..."`` identifiers,
    ``$tag$...$tag$``, ``--`` to the end of the line (CR or LF), and nested ``/* */``. A ``$`` or an ``E``
    that continues a name (see ``_pg_name_char``) starts nothing. MySQL backtick identifiers are masked too.

    Args:
        sql: The statement text.
        backslash_strings: Whether every ``'...'`` string takes backslash escapes, as on a server with
            ``standard_conforming_strings`` off.

    Returns:
        Text of the same length with only the executable parts left.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        before = sql[i - 1] if i else ''
        dollar = _DOLLAR_TAG.match(sql, i) if ch == '$' and not _pg_name_char(before) else None
        if ch == "'":
            # E'...' (the E not ending a longer name) takes backslash escapes
            escape_string = backslash_strings or (before in ('e', 'E') and not (i > 1 and _pg_name_char(sql[i - 2])))
            i = _mask_quoted(sql, i, "'", escape_string, out)
        elif ch in ('"', '`'):
            # A backtick is an operator character to PostgreSQL, which ships no operator with one, so the statement
            # that holds it fails before any after it runs: masking a MySQL `identifier` here hides nothing it runs
            i = _mask_quoted(sql, i, ch, False, out)
        elif dollar:
            i = _mask_dollar_quoted(sql, i, dollar.group(0), out)
        elif sql.startswith('--', i):
            i = _mask_to(sql, i, _line_end(sql, i, '\r\n'), out)
        elif sql.startswith('/*', i):
            i = _mask_to(sql, i, _block_comment_end(sql, i), out)
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def _mysql_line_comment(sql: str, i: int) -> bool:
    """Return True if MySQL starts a comment that runs to the end of the line at ``sql[i]``.

    Args:
        sql: The statement text.
        i: Where a token starts.

    Returns:
        Whether ``sql[i]`` is ``#``, or ``--`` before an ASCII space or control character or the end of the text;
        a non-ASCII space starts no comment.
    """
    if not sql.startswith('--', i):
        return sql[i] == '#'
    after = sql[i + 2 : i + 3]
    return after <= ' ' or after == '\x7f'


def mask_mysql(sql: str) -> str | None:
    """Blank literals, quoted identifiers and comments as MySQL reads them.

    ``'...'`` and ``"..."`` (backslash and doubled-quote escapes), backtick identifiers, ``#`` and ``--``
    comments (``_mysql_line_comment``) up to the next LF, and ``/* */`` (not nested).

    Args:
        sql: The statement text.

    Returns:
        Text of the same length with only the executable parts left, or None when a block comment is one
        the server runs (``/*!``, ``/*M!``, ``/*+``), which masking would hide.
    """
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', '`'):
            i = _mask_quoted(sql, i, ch, ch != '`', out)
        elif _mysql_line_comment(sql, i):
            i = _mask_to(sql, i, _line_end(sql, i, '\n'), out)
        elif sql.startswith(_MYSQL_EXECUTED_COMMENTS, i):
            return None
        elif sql.startswith('/*', i):
            end = sql.find('*/', i + 2)
            i = _mask_to(sql, i, n if end == -1 else end + 2, out)
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


# ClickHouse comments that run to the end of the line (Lexer.cpp: '#' only before a space or '!')
_CLICKHOUSE_LINE_COMMENTS = ('--', '//', '# ', '#!')

# ClickHouse curly quotes: opening quote -> (closing quote, the ASCII quote the mask writes in their place)
_CLICKHOUSE_CURLY_QUOTES = {'\u2018': ('\u2019', "'"), '\u201c': ('\u201d', '"')}

# A ClickHouse heredoc tag: ASCII letters, digits and _, possibly empty
_CLICKHOUSE_TAG = re.compile(r'[A-Za-z0-9_]*')

# What ClickHouse's lexer skips as whitespace besides ASCII (skipWhitespacesUTF8). A regex \s misses U+180E, U+200B to
# U+200D, U+2060 and U+FEFF, so the ClickHouse mask writes a space for each of these characters.
_CLICKHOUSE_SPACES = frozenset(
    map(chr, (0x85, 0xA0, 0x180E, *range(0x2000, 0x200E), 0x2028, 0x2029, 0x202F, 0x205F, 0x2060, 0x3000, 0xFEFF))
)

# A ClickHouse number or bare word, as long as Lexer.cpp reads it: a number takes the sign of its exponent and
# any word characters after it but no $ (5col$1 is 5col and $1), a bare word takes $ after its first character,
# and one that starts with $ needs a word character next ($$1 is a $ and $1). Inside either, a '-' or a quote
# starts nothing.
_CLICKHOUSE_WORD = re.compile(
    r'0[xX][0-9A-Fa-f][0-9A-Fa-f_]*(?:\.[0-9A-Fa-f_]*)?(?:[pP][+-]?[0-9_]*)?[A-Za-z0-9_]*'
    r'|0[bB][01][0-9_]*(?:\.[0-9_]*)?(?:[eE][+-]?[0-9_]*)?[A-Za-z0-9_]*'
    r'|[0-9][0-9_]*(?:\.[0-9_]*)?(?:[eE][+-]?[0-9_]*)?[A-Za-z0-9_]*'
    r'|\$[A-Za-z0-9_][A-Za-z0-9_$]*'
    r'|[A-Za-z_][A-Za-z0-9_$]*'
)


def _clickhouse_tag_starts(sql: str) -> dict[str, list[int]]:
    """Return where each text that could open or close a ClickHouse heredoc occurs in ``sql``.

    A tag holds no ``$``, so it runs from one ``$`` to the next: the pairs of neighbouring ``$`` signs give every
    occurrence in one pass, and finding a closing tag never searches the rest of the text again.

    Args:
        sql: The statement text.

    Returns:
        ``{'$tag$': [start, ...]}`` with the starts in ascending order.
    """
    dollars = [i for i, c in enumerate(sql) if c == '$']
    starts: dict[str, list[int]] = {}
    for start, end in zip(dollars, dollars[1:]):
        if _CLICKHOUSE_TAG.fullmatch(sql, start + 1, end):
            starts.setdefault(sql[start : end + 1], []).append(start)
    return starts


def _clickhouse_heredoc_tag(sql: str, i: int, tag_starts: dict[str, list[int]]) -> str | None:
    """Return the heredoc tag that starts at ``sql[i]``, or None when ClickHouse reads no heredoc there.

    Args:
        sql: The statement text.
        i: Index of a ``$``.
        tag_starts: Where each tag occurs in ``sql``, from ``_clickhouse_tag_starts``.

    Returns:
        ``$tag$`` when the tag holds only ASCII letters, digits and ``_`` and the same tag appears again later
        to close it; otherwise None.
    """
    tag_end = sql.find('$', i + 1)
    if tag_end == -1 or not _CLICKHOUSE_TAG.fullmatch(sql, i + 1, tag_end):
        return None
    tag = sql[i : tag_end + 1]
    return tag if tag_starts[tag][-1] > tag_end else None


def _mask_curly_quoted(sql: str, i: int, out: list[str]) -> int:
    """Copy a ClickHouse ``‘...’`` string or ``“...”`` name that starts at ``sql[i]`` to ``out``, its contents blanked.

    The mask writes ``'`` and ``"`` for the curly quotes, so the clause checks read them as they read ASCII quotes.
    ClickHouse takes no escapes between curly quotes.

    Args:
        sql: The statement text.
        i: Index of the opening curly quote.
        out: Receives the quotes and a space for each character between them (line breaks kept).

    Returns:
        The index after the closing quote, or the end of ``sql`` when the quote is not closed.
    """
    close, ascii_quote = _CLICKHOUSE_CURLY_QUOTES[sql[i]]
    end = sql.find(close, i + 1)
    out.append(ascii_quote)
    if end == -1:
        return _mask_to(sql, i + 1, len(sql), out)
    _mask_to(sql, i + 1, end, out)
    out.append(ascii_quote)
    return end + 1


def _clickhouse_token(sql: str, i: int, out: list[str], tag_starts: dict[str, list[int]]) -> int:
    """Copy the ClickHouse token that starts at ``sql[i]`` to ``out``, blanked if it is a literal, quoted name or comment.

    Args:
        sql: The statement text.
        i: Where the token starts.
        out: Receives the token, or its blanked form.
        tag_starts: Where each heredoc tag occurs in ``sql``, from ``_clickhouse_tag_starts``.

    Returns:
        The index after the token.
    """
    ch = sql[i]
    if ch in ("'", '"', '`'):
        return _mask_quoted(sql, i, ch, True, out)
    if ch in _CLICKHOUSE_CURLY_QUOTES:
        return _mask_curly_quoted(sql, i, out)
    if sql.startswith(_CLICKHOUSE_LINE_COMMENTS, i):
        return _mask_to(sql, i, _line_end(sql, i, '\n'), out)
    if sql.startswith('/*', i):
        return _mask_to(sql, i, _block_comment_end(sql, i), out)
    tag = _clickhouse_heredoc_tag(sql, i, tag_starts) if ch == '$' else None
    if tag:
        return _mask_dollar_quoted(sql, i, tag, out)
    word = _CLICKHOUSE_WORD.match(sql, i)
    end = word.end() if word else i + 1
    out.append(' ' if ch in _CLICKHOUSE_SPACES else sql[i:end])
    return end


# ---------------------------------------------------------------------------
# Where each database reads a $n placeholder
# ---------------------------------------------------------------------------

# Whitespace to PostgreSQL's lexer (scan.l `space`)
_PG_SPACE = frozenset(' \t\n\r\f\v')

# A $ and digits: PostgreSQL's parameter token (scan.l `param`), and the whole of a placeholder in MySQL and ClickHouse
_DOLLAR_NUMBER = re.compile(r'\$([0-9]+)')

# A PostgreSQL number (scan.l, PostgreSQL 16): decimal with a '_' between digits, hex, octal or binary, a fraction
# and an exponent
_PG_NUMBER = re.compile(
    r'0[xX](?:_?[0-9A-Fa-f])+|0[oO](?:_?[0-7])+|0[bB](?:_?[01])+'
    r'|(?:[0-9](?:_?[0-9])*(?:\.(?:[0-9](?:_?[0-9])*)?)?|\.[0-9](?:_?[0-9])*)(?:[eE][+-]?[0-9](?:_?[0-9])*)?'
)

# A ClickHouse number that starts with a '.': digits and an exponent, nothing after them (Lexer.cpp)
_CLICKHOUSE_DOT_NUMBER = re.compile(r'\.[0-9]+(?:[eE][+-]?[0-9]*)?')

# The version number that may follow MySQL's /*! or MariaDB's /*M!
_MYSQL_VERSION = re.compile(r'[0-9]{0,6}')

# A MySQL number with a fraction or an exponent: it ends before a name character (1.5$1 is 1.5 and then $1), unlike
# an integer, which a name character turns into a name (1$1)
_MYSQL_DECIMAL = re.compile(r'(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[0-9]+[eE][+-]?[0-9]+')

# A MySQL variable: @ or @@ and its unquoted name, dots included (@a.$1 is the variable a.$1)
_MYSQL_VARIABLE = re.compile(r'@+[A-Za-z0-9._$\x80-\U0010ffff]*')


def _pg_name_start(c: str) -> bool:
    """Return True if PostgreSQL starts a name at ``c`` (scan.l ident_start).

    Args:
        c: One character.

    Returns:
        Whether ``c`` is an ASCII letter, ``_`` or any non-ASCII character.
    """
    return c == '_' or not c.isascii() or c.isalpha()


def _pg_name_end(sql: str, i: int) -> int:
    """Return where a PostgreSQL name that starts at ``sql[i]`` ends.

    Args:
        sql: The statement text.
        i: Index of the name's first character.

    Returns:
        The index after its last character (``_pg_name_char``).
    """
    n = len(sql)
    i += 1
    while i < n and _pg_name_char(sql[i]):
        i += 1
    return i


def _pg_dollar(sql: str, i: int, params: list[tuple[int, int, int]], sink: list[str]) -> int:
    """Read what PostgreSQL starts at a ``$`` that begins a token: a dollar-quoted string or a parameter.

    Args:
        sql: The statement text.
        i: Index of the ``$``.
        params: Receives ``(start, end, number)`` when the ``$`` starts a parameter.
        sink: Scratch list for the mask helpers.

    Returns:
        The index after what was read.
    """
    tag = _DOLLAR_TAG.match(sql, i)
    if tag:
        return _mask_dollar_quoted(sql, i, tag.group(0), sink)
    number = _DOLLAR_NUMBER.match(sql, i)
    if not number:
        return i + 1
    params.append((i, number.end(), int(number.group(1))))
    return number.end()


def _pg_token(sql: str, i: int, backslash_strings: bool, params: list[tuple[int, int, int]], sink: list[str]) -> int:
    """Read the PostgreSQL token that starts at ``sql[i]`` and return where it ends.

    Args:
        sql: The statement text.
        i: Where the token starts.
        backslash_strings: Whether ``'...'`` takes backslash escapes (``standard_conforming_strings`` off).
        params: Receives each parameter read.
        sink: Scratch list for the mask helpers.

    Returns:
        The index after the token.
    """
    c, nxt = sql[i], sql[i + 1 : i + 2]
    if sql.startswith('--', i):
        return _line_end(sql, i, '\r\n')
    if sql.startswith('/*', i):
        return _block_comment_end(sql, i)
    if c in ("'", '"'):
        return _mask_quoted(sql, i, c, backslash_strings and c == "'", sink)
    if c in 'eEbBxXnN' and nxt == "'":
        # E'...' takes backslash escapes; N'...' is a plain string; B'...' and X'...' take none
        return _mask_quoted(sql, i + 1, "'", c in 'eE' or (backslash_strings and c in 'nN'), sink)
    if c in 'uU' and nxt == '&' and sql[i + 2 : i + 3] in ("'", '"'):
        return _mask_quoted(sql, i + 2, sql[i + 2], False, sink)
    if c == '$':
        return _pg_dollar(sql, i, params, sink)
    if _pg_name_start(c):
        return _pg_name_end(sql, i)
    number = _PG_NUMBER.match(sql, i) if c.isdigit() or (c == '.' and nxt.isdigit()) else None
    if not number:
        return i + 1
    # A name right after a number is trailing junk (an error since PostgreSQL 15), read as one token with it
    end = number.end()
    return _pg_name_end(sql, end) if end < len(sql) and _pg_name_start(sql[end]) else end


def postgres_params(sql: str, backslash_strings: bool) -> list[tuple[int, int, int]]:
    """Return where PostgreSQL reads a parameter (``$1``, ``$2``, ...), following its lexer (``scan.l``).

    Strings (``'...'``, ``E'...'``, ``N'...'``, ``B'...'``, ``X'...'``, ``U&'...'``), quoted names, dollar quotes
    and comments hold none. A ``$`` that continues a name (``col$1``, ``a$$x$``) or a number's trailing junk is part
    of it; one right after a number (``1$1``) starts a parameter. Digits only: ``$1x`` is ``$1`` and then ``x``.

    Args:
        sql: The statement text.
        backslash_strings: Whether every ``'...'`` string takes backslash escapes, as on a server with
            ``standard_conforming_strings`` off.

    Returns:
        ``(start, end, number)`` for each parameter, in order.
    """
    params: list[tuple[int, int, int]] = []
    sink: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        i = i + 1 if sql[i] in _PG_SPACE else _pg_token(sql, i, backslash_strings, params, sink)
        sink.clear()
    return params


def _mysql_name_char(c: str) -> bool:
    """Return True if MySQL reads ``c`` as part of an unquoted name.

    Args:
        c: One character.

    Returns:
        Whether ``c`` is an ASCII letter or digit, ``$``, ``_`` or any non-ASCII character.
    """
    return c in '$_' or (c.isascii() and c.isalnum()) or not c.isascii()


def _mysql_comment_end(sql: str, i: int) -> int | None:
    """Return where a MySQL comment that starts at ``sql[i]`` ends, or None when no comment starts there.

    ``#`` and ``--`` (``_mysql_line_comment``) run to the next LF; ``/* */`` does not nest.

    Args:
        sql: The statement text.
        i: Where a token starts.

    Returns:
        The index after the comment, or None.
    """
    if _mysql_line_comment(sql, i):
        return _line_end(sql, i, '\n')
    if not sql.startswith('/*', i):
        return None
    end = sql.find('*/', i + 2)
    return len(sql) if end == -1 else end + 2


def _mysql_skipped_end(sql: str, i: int) -> int:
    """Return where a versioned comment that the server skips ends; a comment inside it is part of it, one level deep.

    Args:
        sql: The statement text.
        i: Where the comment's body starts.

    Returns:
        The index after the ``*/`` that closes it, or the end of ``sql`` when it is not closed.
    """
    n = len(sql)
    while i < n:
        if sql.startswith('*/', i):
            return i + 2
        if sql.startswith('/*', i):
            end = sql.find('*/', i + 2)
            i = n if end == -1 else end + 2
        else:
            i += 1
    return n


def _mysql_executed_opener(sql: str, i: int, server_version: tuple | None, mariadb: bool) -> tuple[bool, int] | None:
    """Read a ``/*!`` or ``/*M!`` comment that starts at ``sql[i]``: does this server run its body, and where does it start.

    MySQL runs the body of ``/*!`` and MariaDB that of ``/*M!`` too, unless a version number follows the opener
    (``/*!50110``: 5.1.10) that is newer than the server; then the whole comment is a comment. MariaDB also skips
    ``/*!50700`` to ``/*!99999``, the versions of MySQL whose syntax it does not share. ``/*M!`` is a plain comment
    to MySQL.

    Args:
        sql: The statement text.
        i: Where a token starts.
        server_version: The server's version, ``(major, minor, patch)``, or None when it is not known.
        mariadb: Whether the server is MariaDB.

    Returns:
        ``(runs, body_start)``, or None when no such comment starts at ``sql[i]``.
    """
    maria_only = sql.startswith('/*M!', i)
    if not sql.startswith('/*!', i) and not (maria_only and mariadb):
        return None
    start = i + (4 if maria_only else 3)
    digits = _MYSQL_VERSION.match(sql, start).group()
    if len(digits) < 5:
        return True, start
    needed, body = int(digits), start + len(digits)
    if mariadb and not maria_only and 50700 <= needed <= 99999:
        return False, body
    if server_version is None:
        return True, body
    major, minor, patch = (*server_version, 0, 0)[:3]
    return needed <= major * 10000 + minor * 100 + patch, body


def _mysql_token(
    sql: str, i: int, no_backslash_escapes: bool, ansi_quotes: bool, params: list[tuple[int, int, int]], sink: list[str]
) -> int:
    """Read the MySQL token that starts at ``sql[i]`` and return where it ends.

    Args:
        sql: The statement text.
        i: Where the token starts.
        no_backslash_escapes: Whether the server's ``sql_mode`` has ``NO_BACKSLASH_ESCAPES``.
        ansi_quotes: Whether it has ``ANSI_QUOTES``.
        params: Receives each name that is exactly ``$`` and digits.
        sink: Scratch list for the mask helpers.

    Returns:
        The index after the token.
    """
    c = sql[i]
    comment_end = _mysql_comment_end(sql, i)
    if comment_end is not None:
        return comment_end
    if c in ("'", '"', '`'):
        backslash = (c == "'" or (c == '"' and not ansi_quotes)) and not no_backslash_escapes
        return _mask_quoted(sql, i, c, backslash, sink)
    if c == '@':
        return _MYSQL_VARIABLE.match(sql, i).end()
    # After a name and a dot, what follows is a name even when it starts with digits (t.51$1, not t, .51, $1)
    if c == '.' and i and (_mysql_name_char(sql[i - 1]) or sql[i - 1] == '`'):
        return _mysql_name(sql, i + 1, params)
    decimal = _MYSQL_DECIMAL.match(sql, i) if c.isdigit() or c == '.' else None
    if decimal:
        return decimal.end()
    return _mysql_name(sql, i, params) if _mysql_name_char(c) else i + 1


def _mysql_name(sql: str, i: int, params: list[tuple[int, int, int]]) -> int:
    """Read the unquoted MySQL name that starts at ``sql[i]``, keeping it if it is exactly ``$`` and digits.

    Args:
        sql: The statement text.
        i: Where the name starts; with no name character there, nothing is read.
        params: Receives the name when it is exactly ``$`` and digits.

    Returns:
        The index after the name.
    """
    j, n = i, len(sql)
    while j < n and _mysql_name_char(sql[j]):
        j += 1
    if _DOLLAR_NUMBER.fullmatch(sql, i, j):
        params.append((i, j, int(sql[i + 1 : j])))
    return j


def mysql_params(
    sql: str,
    no_backslash_escapes: bool,
    ansi_quotes: bool,
    server_version: tuple | None = None,
    mariadb: bool = False,
) -> list[tuple[int, int, int]]:
    """Return where MySQL reads an unquoted name that is exactly ``$`` and digits, the placeholder there.

    MySQL has no ``$n`` parameters: ``$1`` is a name to it, and so are ``col$1``, ``$1x`` and ``1$1``. Strings,
    quoted names, variables (``@$1``) and comments hold none. The body of a ``/*! */`` (and on MariaDB ``/*M! */``)
    comment is code when this server runs it (``_mysql_executed_opener``): a value bound into a comment the server
    skips could end the comment. Such comments do not nest: the first ``*/`` ends the code of both.

    Args:
        sql: The statement text.
        no_backslash_escapes: Whether the server's ``sql_mode`` has ``NO_BACKSLASH_ESCAPES``.
        ansi_quotes: Whether it has ``ANSI_QUOTES``, which makes ``"..."`` a quoted name.
        server_version: The server's version, ``(major, minor, patch)``; None runs every versioned body.
        mariadb: Whether the server is MariaDB.

    Returns:
        ``(start, end, number)`` for each placeholder, in order.
    """
    params: list[tuple[int, int, int]] = []
    sink: list[str] = []
    executed = False
    i, n = 0, len(sql)
    while i < n:
        opener = _mysql_executed_opener(sql, i, server_version, mariadb)
        if executed and sql.startswith('*/', i):
            executed, i = False, i + 2
        elif opener and opener[0]:
            executed, i = True, opener[1]
        elif opener:
            i = _mysql_skipped_end(sql, opener[1])
        else:
            i = _mysql_token(sql, i, no_backslash_escapes, ansi_quotes, params, sink)
        sink.clear()
    return params


def _clickhouse_kind(sql: str, i: int, end: int) -> str:
    """Return what kind of ClickHouse token ``sql[i:end]`` is, as far as a ``.`` after it cares.

    Args:
        sql: The statement text.
        i: Where the token starts.
        end: Where it ends.

    Returns:
        ``''`` for whitespace or a comment (they leave the previous token in force), ``'name'`` for a word, a number,
        a quoted name or a closing bracket (a ``.`` after these is a dot), ``'other'`` for anything else.
    """
    c = sql[i]
    if c.isspace() or c in _CLICKHOUSE_SPACES or sql.startswith((*_CLICKHOUSE_LINE_COMMENTS, '/*'), i):
        return ''
    if c in '`"“)]' or c.isalnum() or c == '_' or (c == '.' and end - i > 1):
        return 'name'
    if c == '$' and _CLICKHOUSE_WORD.fullmatch(sql, i, end):
        return 'name'
    return 'other'


def clickhouse_params(sql: str) -> list[tuple[int, int, int]]:
    """Return where ClickHouse reads a bare word that is exactly ``$`` and digits, the placeholder there.

    ClickHouse reads ``$1`` as a bare word; ``$1x`` and ``$1$2`` are longer words, and ``$1$...$1$`` is a heredoc.
    Its lexer (``Lexer.cpp``, see ``_clickhouse_token``) decides where each token starts and ends. A ``.`` and digits
    after an operator or at the start is a number (``+.5_col$1`` is ``.5`` and the name ``_col$1``); after a name, a
    number or a closing bracket it is a dot (``x.5`` reads the fifth element).

    Args:
        sql: The statement text.

    Returns:
        ``(start, end, number)`` for each placeholder, in order.
    """
    params: list[tuple[int, int, int]] = []
    sink: list[str] = []
    tag_starts = _clickhouse_tag_starts(sql)
    previous = ''
    i, n = 0, len(sql)
    while i < n:
        number = _CLICKHOUSE_DOT_NUMBER.match(sql, i) if previous != 'name' else None
        end = number.end() if number else _clickhouse_token(sql, i, sink, tag_starts)
        if sql[i] == '$' and _DOLLAR_NUMBER.fullmatch(sql, i, end):
            params.append((i, end, int(sql[i + 1 : end])))
        previous = _clickhouse_kind(sql, i, end) or previous
        i = end
        sink.clear()
    return params


def dollar_params(
    sql: str,
    dialect: str,
    *,
    standard_conforming_strings: bool = True,
    no_backslash_escapes: bool = False,
    ansi_quotes: bool = False,
    server_version: tuple | None = None,
    mariadb: bool = False,
) -> list[tuple[int, int, int]]:
    """Return where the database behind ``dialect`` reads each ``$n`` placeholder.

    Args:
        sql: The statement text.
        dialect: The SQLAlchemy dialect name: ``postgresql``, ``mysql``, ``mariadb`` or ``clickhouse``; any other
            (the SQLite stand-in of the tests) is read by PostgreSQL's rules.
        standard_conforming_strings: PostgreSQL's setting of that name.
        no_backslash_escapes: Whether MySQL's ``sql_mode`` has ``NO_BACKSLASH_ESCAPES``.
        ansi_quotes: Whether MySQL's ``sql_mode`` has ``ANSI_QUOTES``.
        server_version: MySQL's or MariaDB's version, ``(major, minor, patch)``.
        mariadb: Whether the server is MariaDB.

    Returns:
        ``(start, end, number)`` for each placeholder, in order.
    """
    if dialect == 'clickhouse':
        return clickhouse_params(sql)
    if dialect in ('mysql', 'mariadb'):
        return mysql_params(sql, no_backslash_escapes, ansi_quotes, server_version, mariadb)
    return postgres_params(sql, backslash_strings=not standard_conforming_strings)
