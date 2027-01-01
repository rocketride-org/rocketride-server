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

"""One pipe's connection to a relational database, and the statement helpers every SQL path shares.

A database node keeps no connection pool. Each pipe's instance of the node owns one ``PipeConnection``: it
connects on the instance's first database call and is closed by the instance's ``endInstance``, which the engine
runs when the pipe ends, however it ends (closed, cancelled, failed, reaped idle). Nothing of it lives on the
node's IGlobal, which several callers may share.

Outside a transaction every unit of work is committed when it succeeds and rolled back when it fails. ``begin``
opens a transaction that lasts across tool calls on the same pipe until ``commit`` or ``rollback``; a pipe that
ends with one still open has it rolled back. The node's own work while one is open (an insert lane) joins it
(``work``, ``discarded``): it sees the transaction's uncommitted writes, and runs in a savepoint so a failure of its
own rolls back only itself. A generated query, SQL a model wrote, never runs while one is open: ``generated``
refuses it, and its plan, before anything is sent.

A transaction that ends in a failure, without the caller's ``commit`` or ``rollback``, leaves the pipe in an
"ended by failure" state: the connection was lost under it, the database rolled the whole of it back under a failed
statement, or the pipe's owner ended it for a statement it stopped (``fail_transaction``). Every statement is then
refused (``TRANSACTION_ENDED_BY_FAILURE``), so the rest of a batch never runs outside the transaction it was
written for and is saved statement by statement. ``rollback`` acknowledges it and succeeds, ``commit`` acknowledges
it and is refused as rolled back, and ``begin`` acknowledges it and opens a new transaction.
"""

import json
import re
import threading
import weakref
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from sqlalchemy.engine import Connection, Engine, NestedTransaction
from sqlalchemy.exc import DBAPIError

from rocketlib import error, warning

from ai.common.utils.json_numbers import json_number

from . import statements
from . import statements_mysql_clickhouse as client_side
from .statements import StatementError

_SAVEPOINT_STMT = re.compile(
    # The savepoint statements the pipe manages itself (PipeConnection._savepoint), recognised only as one bare
    # statement, with an optional trailing semicolon, in these forms: SAVEPOINT x, RELEASE [SAVEPOINT] x, and
    # ROLLBACK [WORK | TRANSACTION] TO [SAVEPOINT] x, where x is a bare name or a double-quoted one ("" inside it
    # is one quote); both spellings of one name key one savepoint. Nothing more is read: any other text (a comment
    # inside the statement, a backtick-quoted name, a second statement) is sent as written, and the database
    # applies it inside the transaction like any SQL. The only loss is that the managed savepoints do not know of
    # it: a savepoint it takes is unknown to the forms above, and one of the pipe's it discards fails once when
    # the pipe next ends it (_savepoint).
    r'^\s*(?:(?P<sp>savepoint)|(?P<rel>release)(?:\s+savepoint)?'
    r'|(?P<rb>rollback)(?:\s+(?:work|transaction))?\s+to(?:\s+savepoint)?)'
    r'\s+(?:"(?P<quoted>(?:[^"]|"")+)"|(?P<name>[A-Za-z_][\w$]*))\s*;?\s*$',
    re.IGNORECASE,
)

# psycopg2/psycopg3 report an aborted transaction block as status 3 (INERROR).
_TRANSACTION_STATUS_INERROR = 3


#: ``exec_driver_sql``'s option that sends a statement with no parameters as ``cursor.execute(statement)``, the
#: collection left out (SQLAlchemy's ``do_execute_no_params``). Without it SQLAlchemy calls
#: ``cursor.execute(statement, {})``, and psycopg2, PyMySQL and clickhouse-driver %-format the text against that
#: empty collection: a ``%`` in a string literal fails the statement, and text whose values are already filled in
#: would be formatted a second time.
_SENT_AS_WRITTEN = {'no_parameters': True}


def exec_as_written(conn: Connection, text: str):
    """
    Send ``text`` exactly as written, binding nothing, with the connection's execution options reaching the driver.

    Every dialect but ClickHouse: ``_SENT_AS_WRITTEN`` (``cursor.execute(statement)``). ClickHouse cannot take
    that path: SQLAlchemy's ``do_execute_no_params`` calls ``cursor.execute(statement)`` WITHOUT the execution
    context, and clickhouse-sqlalchemy's native cursor reads its per-query ``settings`` (the ``readonly`` and
    ``max_execution_time`` ``read_only_connection`` sets) only from that context, so they never reached the
    server. ClickHouse's ``do_execute`` passes the context; with no values SQLAlchemy hands it an empty dict, and
    clickhouse-driver formats the text with ``%`` against it, so each literal ``%`` is doubled first and reaches
    the server as itself. A client with ``server_side_params`` formats nothing, so the doubled ``%`` would reach
    the server as written: the statement is refused there, as the bound path refuses that client
    (``_clickhouse_wire``).

    Args:
        conn: The connection.
        text: The statement, every value already in place (or none).

    Returns:
        The SQLAlchemy result.

    Raises:
        StatementError: A ClickHouse client that sends params to the server; nothing is sent.
    """
    if conn.dialect.name == 'clickhouse':
        if _clickhouse_server_side_params(conn):
            raise StatementError(_CLICKHOUSE_SERVER_SIDE_PARAMS)
        return conn.exec_driver_sql(text.replace('%', '%%'))
    return conn.exec_driver_sql(text, execution_options=_SENT_AS_WRITTEN)


#: The refusal of a ClickHouse client whose ``server_side_params`` is set, on every path that sends text.
_CLICKHOUSE_SERVER_SIDE_PARAMS = (
    'This ClickHouse client sends params to the server, which this check does not read: turn server_side_params off.'
)


def _clickhouse_server_side_params(conn: Connection) -> bool:
    """Whether the connection's clickhouse-driver Client sends params to the server instead of filling them in.

    clickhouse-sqlalchemy's native connector holds the Client as ``transport``; its ``server_side_params`` client
    setting makes ``substitute_params`` give the text back unformatted. A connector without that Client (none is
    read) answers False.

    Args:
        conn: The pipe's connection, on ClickHouse.

    Returns:
        True when the client's ``server_side_params`` is set.
    """
    client = getattr(conn.connection.dbapi_connection, 'transport', None)
    context = getattr(getattr(client, 'connection', None), 'context', None)
    settings = getattr(context, 'client_settings', None) or {}
    return bool(settings.get('server_side_params'))


def _db_failure(conn: Connection, failure: Exception, base: type, statement: str, params, invalidated: bool = False):
    """A driver error raised on the raw DBAPI connection, wrapped as SQLAlchemy wraps one it runs into.

    psycopg2's ``mogrify`` and PyMySQL's session read run out of SQLAlchemy's sight, so their errors arrive
    unwrapped: no ``.orig``, unknown to the node's ``_isDbFailure``, and the caller would read the driver's raw text
    instead of ``SQL execution failed: ...``. ``DBAPIError.instance`` makes the same exception SQLAlchemy's own
    execute would (a psycopg2 ``ProgrammingError`` becomes SQLAlchemy's ``ProgrammingError``, the driver's in
    ``.orig``), so it is formatted and logged as every other failure of the statement. A refusal of the check
    (``StatementError``) never comes here.

    Args:
        conn: The pipe's connection.
        failure: The driver's error, an instance of ``base``.
        base: The driver's ``Error`` class.
        statement: The text the failing call was given.
        params: Its values, or None.
        invalidated: Whether the connection was marked invalid for it.

    Returns:
        The wrapped exception, to raise.
    """
    hide = bool(getattr(getattr(conn, 'engine', None), 'hide_parameters', False))
    return DBAPIError.instance(
        statement, params, failure, base, hide_parameters=hide, connection_invalidated=invalidated
    )


#: PyMySQL's ``SERVER_STATUS_NO_BACKSLASH_ESCAPES`` (``pymysql/constants/SERVER_STATUS.py``): set in the server's
#: status flags while the session's sql_mode has NO_BACKSLASH_ESCAPES, and what PyMySQL's quoting follows.
_MYSQL_NO_BACKSLASH_ESCAPES = 512

#: The MySQL client charsets the check reads as the server does: UTF-8 (MySQL 8 names its 3-byte form utf8mb3 and
#: utf8), in which every byte of a multibyte character is 0x80 or more, so no backslash or quote byte is ever the
#: tail of one. In gbk, big5, sjis, cp932 or gb18030 one can be: the server reads E4 B8 | AD 5C ('中\'') as two
#: characters, the backslash PyMySQL wrote to escape a quote is eaten, and the quote ends the string.
_MYSQL_UTF8 = frozenset({'utf8mb4', 'utf8mb3', 'utf8'})

#: What the binding asks a MySQL or MariaDB session, on the statement's own connection, before it fills values in.
_MYSQL_SESSION_QUERY = 'SELECT @@SESSION.character_set_client, @@SESSION.sql_mode'

#: The attribute of a PyMySQL connection that keeps what the session read found (``_MySQLKept``), so the read is not
#: sent before every bound statement: it would be the statement before it, and ROW_COUNT() and the warnings
#: the node reads would describe the read.
_MYSQL_KEPT = '_rr_mysql_session'

#: The first keywords of a statement after which the session read stays kept: none of these statements can change
#: the session's character_set_client or sql_mode. A stored function or a trigger such a statement runs executes in
#: its own stored creation context, which MySQL and MariaDB set back when it returns (the routine's
#: character_set_client and sql_mode), so a SET NAMES or a SET sql_mode inside one does not outlive it. Any other
#: statement (SET, USE, CALL, EXECUTE, DO, a MariaDB SET STATEMENT, ...) drops what was kept.
_MYSQL_KEEPS = frozenset({'select', 'insert', 'update', 'delete', 'replace', 'with', 'show'})

#: The comment openers whose inside the server may run (a versioned or MariaDB comment, an optimizer hint): a
#: statement holding one drops what was kept, whatever its first keyword.
_MYSQL_CODE_COMMENTS = ('/*!', '/*m!', '/*+')


class _MySQLKept(NamedTuple):
    """What the session read found on a PyMySQL connection, and as of what.

    Attributes:
        result: A weak reference to the connection's result current when it was kept: PyMySQL makes a new result
            for every statement sent on the connection, by any path, so another one means something ran since that
            the binding did not vouch for.
        thread: The server's connection id then: a reconnect is another session.
        charset: PyMySQL's connection charset then.
        session: ``(backslash_escapes, ansi_quotes)``, as ``_mysql_session`` returns them.
    """

    result: Any
    thread: Any
    charset: str
    session: Tuple[bool, bool]


#: Whitespace in every dialect the binding reads; anything else between a value's tokens is a comment.
_WHITESPACE = ' \t\n\r\f\v'

#: The format key a single value is rendered under, to learn the driver's own text for it.
_ONE_VALUE = '%(v)s'


def _values_in_place(
    original: str,
    placeholders: Sequence[Tuple[int, int]],
    renders: Sequence[str],
    wire: str,
    pairs: Iterable[Tuple[Iterable[Tuple[int, int]], Iterable[Tuple[int, int]]]],
) -> None:
    """Refuse the text sent unless, outside its values, it reads token for token as the node's text.

    The driver writes each value into the text, and a value can join the text beside it: ``x-$1`` with ``-1`` is
    ``x--1``, and ``--`` starts a comment on ClickHouse (and PostgreSQL), so the rest of the line is gone while the
    text still reads as one statement with the same first keyword. So the text sent is read again and its tokens
    compared with the node's: every token outside the values must be the node's own, at the same place, and every
    token inside a value must lie wholly inside it, with only whitespace between them (no comment opens there).

    Args:
        original: The node's text, which ``placeholders`` and the original tokens index into.
        placeholders: Each placeholder's ``(start, end)`` in ``original``, in order.
        renders: The driver's own text for each placeholder's value (the value rendered alone), in the same order.
        wire: The text the driver made of the whole statement.
        pairs: For each way the server may read the text, the node's tokens (its placeholders left out) and the
            wire's tokens, each as ``(start, end)`` in order.

    Raises:
        StatementError: The driver's text is not the node's text with each value's own text in its place, or a
            reading of it differs from the node's outside the values, or a token or a comment crosses a value's edge.
    """
    # Step 1: the node's text with each value's own text in its place must be the driver's text exactly; then where
    # each value lies in it is known, and how far each later part of the node's text moved
    regions: List[Tuple[int, int]] = []
    moves: List[Tuple[int, int]] = []
    pieces: List[str] = []
    last = shift = 0
    for (start, end), render in zip(placeholders, renders):
        pieces.append(original[last:start])
        pieces.append(render)
        regions.append((start + shift, start + shift + len(render)))
        shift += len(render) - (end - start)
        moves.append((end, shift))
        last = end
    pieces.append(original[last:])
    if ''.join(pieces) != wire:
        raise StatementError(
            'The driver did not fill each value in as its own text, so where the values are in the statement it '
            'would send cannot be known: it was not sent.'
        )
    # Step 2: in every reading, the node's tokens where the driver's text puts them, and the wire's tokens
    for original_tokens, wire_tokens in pairs:
        expected: List[Tuple[int, int]] = []
        k = moved = 0
        for start, end in original_tokens:
            while k < len(moves) and moves[k][0] <= start:
                moved = moves[k][1]
                k += 1
            expected.append((start + moved, end + moved))
        _same_outside_values(wire, wire_tokens, expected, regions)


def _same_outside_values(
    wire: str, wire_tokens: Iterable[Tuple[int, int]], expected: List[Tuple[int, int]], regions: List[Tuple[int, int]]
) -> None:
    """Walk one reading of the wire: each token wholly inside one value, or exactly the node's next token.

    Args:
        wire: The text the driver made.
        wire_tokens: The reading's tokens, in order.
        expected: The node's tokens (no placeholders) where the wire should have them, in order.
        regions: Where each value lies in the wire, in order.

    Raises:
        StatementError: A token differs from the node's, one crosses a value's edge, or a value holds a comment.
    """
    joined = StatementError(
        'The statement with its params filled in reads differently from the statement written: a value joined the '
        'text beside it (a negative number after - makes --, a comment). Put a space or parentheses around the $n '
        'placeholder; nothing was sent.'
    )
    # Where the walk is: the next node token, the value the tokens have reached, and how far into it they read
    x = r = 0
    inside = regions[0][0] if regions else 0
    for start, end in wire_tokens:
        # Step 1: past the value being read: what is left of it after its last token is whitespace only
        while r < len(regions) and regions[r][1] <= start:
            if wire[inside : regions[r][1]].strip(_WHITESPACE):
                raise joined
            r += 1
            inside = regions[r][0] if r < len(regions) else 0
        # Step 2: a token in a value: wholly inside it, and only whitespace before it there
        if r < len(regions) and start < regions[r][1] and end > regions[r][0]:
            if start < regions[r][0] or end > regions[r][1] or wire[inside:start].strip(_WHITESPACE):
                raise joined
            inside = end
            continue
        # Step 3: any other token is the node's next one, exactly
        if x >= len(expected) or expected[x] != (start, end):
            raise joined
        x += 1
    # Step 4: every node token was read, and every value left holds whitespace only after its last token
    if x != len(expected):
        raise joined
    for index in range(r, len(regions)):
        if wire[inside if index == r else regions[index][0] : regions[index][1]].strip(_WHITESPACE):
            raise joined


def _placeholders_in_range(statement: 'statements.Statement', params: list) -> None:
    """Refuse a placeholder past the values given, in R10's own words, before the driver text is made.

    The shared scanner's driver_sql refuses it too, in the door's words; a node's execute tool has
    answered ``placeholder $n out of range for k param(s)`` since R10, on every dialect (the MySQL and
    ClickHouse scanner keeps those words), so that sentence stays.

    Args:
        statement: The node's statement, as the scanner read it.
        params: Its positional values.

    Raises:
        StatementError: A ``$0``, or a ``$n`` past the end of ``params``.
    """
    text = statement.text
    for index in range(len(statement)):
        if statement.kind(index) != statements.PARAM:
            continue
        start, end = statement.span(index)
        number = int(text[start + 1 : end])
        if number < 1 or number > len(params):
            raise StatementError(f'placeholder ${number} out of range for {len(params)} param(s)')


def _postgres_codec(raw) -> str:
    """The Python codec of a psycopg2 connection's client encoding, which ``mogrify``'s bytes are in.

    Args:
        raw: The psycopg2 connection.

    Returns:
        The codec's name.

    Raises:
        StatementError: An encoding psycopg2 has no codec for.
    """
    name = getattr(raw, 'encoding', None) or 'UTF8'
    try:
        from psycopg2.extensions import encodings
    except ImportError:
        encodings = {'UTF8': 'utf_8', 'UNICODE': 'utf_8'}
    codec = encodings.get(name)
    if codec is None:
        raise StatementError(f'The connection client encoding {name} is not one this check can read.')
    return codec


def _postgres_wire(conn: Connection, sql: str, params: list) -> str:
    """The PostgreSQL statement as psycopg2 sends it, its values filled in, checked as one statement.

    Args:
        conn: The pipe's connection, on psycopg2.
        sql: The node's statement.
        params: Its positional values for ``$1..$n``.

    Returns:
        The text to send, with no parameters.

    Raises:
        StatementError: The session does not read strings the way the check does, the text is not exactly one
            statement, or the text with its values filled in is not, or reads differently outside its values.
    """
    raw = conn.connection.dbapi_connection
    # Step 1: the scanner, and psycopg2's quoting of a value, read a backslash in '...' as an ordinary character,
    # which holds only while standard_conforming_strings is on; psycopg2 quotes by the setting it saw at connect,
    # and the server reports every change of it (ParameterStatus, which libpq applies as it reads each reply), so
    # the session's current value is read here for every statement, never kept
    if raw.get_parameter_status('standard_conforming_strings') != 'on':
        raise StatementError(
            'standard_conforming_strings is off on this session, so a backslash in a string is an escape and the '
            'statement cannot be checked: set it on, or send the statement without params.'
        )
    # Step 2: the one statement, and the driver's text: %(pN)s at its real $n tokens only, every other % doubled;
    # with no real $n at all, its text as it is and no values
    statement = statements.parse_statement(sql, 'postgresql')
    _placeholders_in_range(statement, params)
    text, values = statements.driver_sql(statement, params, 'postgresql')
    if values is None:
        statements.one_wire_statement(text, 'postgresql', statement.first_keyword, rules=False)
        return text
    # Step 3: the text exactly as psycopg2's execute would send it, and each value's own text, by the same cursor
    codec = _postgres_codec(raw)
    placeholders = [statement.span(i) for i in range(len(statement)) if statement.kind(i) == statements.PARAM]
    import psycopg2

    cursor = raw.cursor()
    try:
        sent = cursor.mogrify(text, values)
        own = {key: cursor.mogrify(_ONE_VALUE, {'v': value}) for key, value in values.items()}
    except psycopg2.Error as e:
        # A value psycopg2 cannot quote (no adapter for its type): the driver's error, as SQLAlchemy would raise it
        raise _db_failure(conn, e, psycopg2.Error, text, values) from e
    finally:
        cursor.close()
    wire = sent.decode(codec) if isinstance(sent, bytes) else sent
    own = {key: rendered.decode(codec) if isinstance(rendered, bytes) else rendered for key, rendered in own.items()}
    # Step 4: read again with the values in: one statement, the node's own; PostgreSQL alone runs a ;-chain
    statements.one_wire_statement(wire, 'postgresql', statement.first_keyword, rules=False)
    # Step 5: and outside its values, token for token the node's statement (a value cannot join the text beside it)
    renders = [own[f'p{int(statement.text[start + 1 : end])}'] for start, end in placeholders]
    original_tokens = [statement.span(i) for i in range(len(statement)) if statement.kind(i) != statements.PARAM]
    # The scanner's own token reader (statements.py is shared with the doors and keeps it private); no length limit
    wire_tokens = [(start, end) for _kind, start, end in statements._lex(wire, True)]
    _values_in_place(statement.text, placeholders, renders, wire, [(original_tokens, wire_tokens)])
    return wire


def _text(value) -> str:
    """A server variable's value as text (PyMySQL answers str; bytes are read as UTF-8)."""
    return value.decode('utf-8', 'replace') if isinstance(value, (bytes, bytearray)) else str(value or '')


def _mysql_session(raw) -> Tuple[bool, bool]:
    """Read the session's client charset and sql_mode on the statement's own connection, in one SELECT.

    The check reads the Python text; the server reads the bytes PyMySQL encodes it to, in the session's
    ``character_set_client``. The two read alike only when both are UTF-8 (``_MYSQL_UTF8``). A session can be
    moved off it after connecting (a ``SET NAMES gbk`` sent without params, a server that skips the client's
    charset handshake), so the charset is read on the connection itself; so is the sql_mode, whose
    ``NO_BACKSLASH_ESCAPES`` and ``ANSI_QUOTES`` decide how strings and quoted names end. What the read found is
    kept (``_mysql_kept``) while only statements that cannot change either ran on the connection since: a
    statement whose first keyword is one of ``_MYSQL_KEEPS``, sent through ``_run_statement``. Anything else
    drops it, so the next bound statement reads again: a SET, a USE, a CALL, a failed statement, a statement sent
    by any other path (PyMySQL's result changes), a reconnect, another connection charset. PyMySQL's status flag
    for NO_BACKSLASH_ESCAPES, which every server reply updates, is checked for every statement, kept or read.

    On MySQL, the first statement sent with parameters after a statement that dropped what was kept (and the first
    on a connection) is preceded by the session read, so it cannot see ROW_COUNT() or the warnings of the statement
    before it; any other statement, with parameters or without, sees them. Outside a transaction each statement is
    committed on its own, so no statement sees the previous call's ROW_COUNT(). The affected-row count the door
    returns for a statement is always that statement's own.

    Args:
        raw: The PyMySQL connection.

    Returns:
        ``(backslash_escapes, ansi_quotes)``: how the session reads backslashes and double quotes.

    Raises:
        StatementError: PyMySQL does not encode in UTF-8, the session's client charset is not UTF-8, or PyMySQL's
            own record of NO_BACKSLASH_ESCAPES (its status flag, which it quotes by) differs from the sql_mode.
    """
    # Step 1: the driver encodes the text in its connection charset
    charset = _text(getattr(raw, 'charset', '')).lower()
    if charset not in _MYSQL_UTF8:
        raise StatementError(
            f'This MySQL connection encodes in {charset or "an unknown charset"}; statements with params are checked '
            'only for UTF-8 (utf8mb4): set the charset, or send the statement without params.'
        )
    # Step 2: the session's own charset and sql_mode: kept from the last read while nothing that could change them
    # ran since, else read on this connection, now
    session = _mysql_kept(raw)
    if session is None:
        cursor = raw.cursor()
        try:
            cursor.execute(_MYSQL_SESSION_QUERY)
            row = cursor.fetchone()
        finally:
            cursor.close()
        client_charset, sql_mode = (_text(row[0]).lower(), _text(row[1])) if row else ('', '')
        if client_charset not in _MYSQL_UTF8:
            raise StatementError(
                f'This MySQL session reads statements in {client_charset or "an unknown charset"} '
                '(character_set_client), where a value quoted for UTF-8 can end its string early: statements with '
                'params need a UTF-8 session (SET NAMES utf8mb4), or send the statement without params.'
            )
        modes = {mode.strip().upper() for mode in sql_mode.split(',') if mode.strip()}
        session = ('NO_BACKSLASH_ESCAPES' not in modes, 'ANSI_QUOTES' in modes)
        _mysql_keep(raw, session)
    # Step 3: the sql_mode as the scan reads it; PyMySQL quotes by its status flag, which must say the same
    if session[0] != (not raw.server_status & _MYSQL_NO_BACKSLASH_ESCAPES):
        _mysql_keep(raw, None)
        raise StatementError(
            "The MySQL session's sql_mode and the driver disagree on NO_BACKSLASH_ESCAPES, so how a value is quoted "
            'cannot be known: send the statement without params.'
        )
    return session


def _mysql_kept(raw) -> Optional[Tuple[bool, bool]]:
    """What the last session read found on ``raw``, while it still holds; None when it must be read again.

    It holds while the result PyMySQL holds is the one it was kept with (nothing has been sent on the connection
    since that the binding did not vouch for: ``_mysql_after``), on the same server connection, in the same
    connection charset.

    Args:
        raw: The PyMySQL connection.

    Returns:
        ``(backslash_escapes, ansi_quotes)``, or None.
    """
    kept = getattr(raw, _MYSQL_KEPT, None)
    current = getattr(raw, '_result', None)
    if kept is None or current is None or kept.result() is not current:
        return None
    if getattr(raw, 'server_thread_id', None) != kept.thread:
        return None
    if _text(getattr(raw, 'charset', '')).lower() != kept.charset:
        return None
    return kept.session


def _mysql_keep(raw, session: Optional[Tuple[bool, bool]]) -> None:
    """Keep ``session`` as what ``raw``'s session reads, as of the result PyMySQL holds now; None drops it.

    Nothing is kept on a connection that holds no result (none sent yet, or its last statement failed), or one whose
    result cannot be weakly referenced: the session is then read for each bound statement, as before.

    Args:
        raw: The PyMySQL connection.
        session: ``(backslash_escapes, ansi_quotes)``, or None to drop what was kept.
    """
    current = getattr(raw, '_result', None)
    kept = None
    if session is not None and current is not None:
        try:
            result = weakref.ref(current)
        except TypeError:
            result = None
        if result is not None:
            thread = getattr(raw, 'server_thread_id', None)
            kept = _MySQLKept(result, thread, _text(getattr(raw, 'charset', '')).lower(), session)
    try:
        setattr(raw, _MYSQL_KEPT, kept)
    except AttributeError:
        # A connection that takes no attribute never keeps anything: its session is read for each bound statement
        pass


def _mysql_after(raw, sql: str, dialect: str, before: Optional[Tuple[bool, bool]]) -> None:
    """After a statement ``_run_statement`` sent on MySQL: keep the session read past it, or drop it.

    Kept only when it held right before the statement was sent (``before``) and the statement cannot have changed
    the session's charset or sql_mode: exactly one statement, its first keyword one of ``_MYSQL_KEEPS``, no comment
    the server may run code inside (``_MYSQL_CODE_COMMENTS``), read in the session's own sql_mode.

    Args:
        raw: The PyMySQL connection.
        sql: The node's statement, as it was given.
        dialect: ``mysql`` or ``mariadb``.
        before: What was kept right before the send, or None.
    """
    keep = before is not None and not any(opener in sql.lower() for opener in _MYSQL_CODE_COMMENTS)
    if keep:
        try:
            found = client_side.scan(sql, dialect, backslash_escapes=before[0], ansi_quotes=before[1])
            keep = found.statements == 1 and found.first_keyword in _MYSQL_KEEPS
        except Exception:
            keep = False
    _mysql_keep(raw, before if keep else None)


def _pymysql_of(conn: Connection) -> Any:
    """The PyMySQL connection under ``conn`` when it is MySQL or MariaDB through PyMySQL, else None."""
    dialect = getattr(conn, 'dialect', None)
    if getattr(dialect, 'name', '') not in ('mysql', 'mariadb') or getattr(dialect, 'driver', '') != 'pymysql':
        return None
    return conn.connection.dbapi_connection


def _as_mysql_reads(text: str, encoding: str) -> str:
    """The text as a UTF-8 MySQL session reads the bytes PyMySQL sends for it.

    PyMySQL before 1.2 writes a bytes value's bytes into the text as they are (``surrogateescape``) and encodes the
    query the same way, so a byte from 0x80 up goes out as itself. The server reads a byte that opens no valid UTF-8
    character as one character of its own, never a quote or a backslash (those are below 0x80, and PyMySQL escaped
    them); here it reads as U+FFFD. The rest of the text is UTF-8 and reads as itself. Every value's text starts and
    ends with an ASCII character (a quote, a parenthesis, a digit), so reading the values one by one gives the same
    text as reading the whole statement.

    Args:
        text: The text PyMySQL made.
        encoding: PyMySQL's connection encoding (UTF-8; ``_mysql_session`` refuses any other).

    Returns:
        The text the server reads.

    Raises:
        StatementError: The text holds a character PyMySQL cannot send (a lone surrogate that stands for no byte).
    """
    try:
        return text.encode(encoding, 'surrogateescape').decode('utf-8', 'replace')
    except UnicodeEncodeError:
        raise StatementError(
            'The SQL with its params filled in is not valid UTF-8 text (it holds a lone surrogate).'
        ) from None


def _mysql_wire(conn: Connection, sql: str, params: list) -> str:
    """The MySQL or MariaDB statement as PyMySQL sends it, its values filled in, checked as one statement.

    Args:
        conn: The pipe's connection, on PyMySQL.
        sql: The node's statement.
        params: Its positional values for ``$1..$n``.

    Returns:
        The text to send, with no parameters.

    Raises:
        StatementError: The session does not read the text as the check does (``_mysql_session``), the text is not
            exactly one statement in the session's sql_mode, or with its values filled in it is not, or reads
            differently outside its values.
    """
    # Step 1: the session's client charset and sql_mode, read on this connection for this statement
    dialect = conn.dialect.name
    raw = conn.connection.dbapi_connection
    try:
        backslash_escapes, ansi_quotes = _mysql_session(raw)
    except StatementError:
        # A refusal: the session works, it only reads text another way; the connection and its transaction stay
        raise
    except Exception as e:
        # The lookup runs on the raw PyMySQL cursor, so a driver error here never passes through SQLAlchemy, which
        # marks a lost connection invalid (the dialect's is_disconnect: MySQL 2006, 2013, ...) and wraps the error.
        # Both are done here: a lost connection is marked, so the pipe replaces it on its next call, or reports the
        # transaction it held as lost; any other error (a KILL QUERY's 1317) leaves the connection and its open
        # transaction as they are, as SQLAlchemy would
        import pymysql

        lost = conn.dialect.is_disconnect(e, raw, None)
        if lost:
            conn.invalidate(e)
        if isinstance(e, pymysql.err.Error):
            raise _db_failure(conn, e, pymysql.err.Error, _MYSQL_SESSION_QUERY, None, invalidated=lost) from e
        raise
    session = {'backslash_escapes': backslash_escapes, 'ansi_quotes': ansi_quotes}
    # Step 2: the driver's text, read in the session's sql_mode
    bound = client_side.driver_sql(sql, params, dialect, **session)
    if bound.binds is None:
        client_side.one_wire_statement(bound.text, dialect, bound.first_keyword, **session)
        return bound.text
    # Step 3: the text exactly as PyMySQL's execute would send it (execute calls the same mogrify), and each value's
    # own text, by the same cursor
    cursor = raw.cursor()
    try:
        wire = cursor.mogrify(bound.text, bound.binds)
        own = {key: cursor.mogrify(_ONE_VALUE, {'v': value}) for key, value in bound.binds.items()}
    finally:
        cursor.close()
    # Step 4: read again, as the server reads the bytes PyMySQL sends, in the session's sql_mode, which PyMySQL quoted
    # the values for: one statement, the node's own
    encoding = getattr(raw, 'encoding', None) or 'utf8'
    read = _as_mysql_reads(wire, encoding)
    client_side.one_wire_statement(read, dialect, bound.first_keyword, **session)
    # Step 5: and outside its values, token for token the node's text
    own_read = {key: _as_mysql_reads(text, encoding) for key, text in own.items()}
    _client_side_values_in_place(sql, read, own_read, dialect, session)
    return wire


def _clickhouse_wire(conn: Connection, sql: str, params: list) -> str:
    """The ClickHouse statement as clickhouse-driver sends it, its values filled in, checked as one statement.

    Args:
        conn: The pipe's connection, on clickhouse-sqlalchemy's native connector.
        sql: The node's statement.
        params: Its positional values for ``$1..$n``.

    Returns:
        The text to send, with no parameters.

    Raises:
        StatementError: The text is not exactly one statement, the driver sends values to the server instead of
            filling them in, or with its values filled in the text is not one statement, or reads differently
            outside its values.
    """
    # Step 1: the driver's text; with no values it is sent unformatted
    bound = client_side.driver_sql(sql, params, 'clickhouse')
    if bound.binds is None:
        client_side.one_wire_statement(bound.text, 'clickhouse', bound.first_keyword)
        return bound.text
    # Step 2: the connector's transport is clickhouse-driver's Client; its substitute_params is what its execute
    # runs on a query with params, unless the client sends them to the server, which this check does not read
    if _clickhouse_server_side_params(conn):
        raise StatementError(_CLICKHOUSE_SERVER_SIDE_PARAMS)
    client = conn.connection.dbapi_connection.transport
    context = client.connection.context
    wire = client.substitute_params(bound.text, bound.binds, context)
    own = {key: client.substitute_params(_ONE_VALUE, {'v': value}, context) for key, value in bound.binds.items()}
    # Step 3: read again with the values in: one statement, the node's own
    client_side.one_wire_statement(wire, 'clickhouse', bound.first_keyword)
    # Step 4: and outside its values, token for token the node's text: clickhouse-driver writes a number as it is,
    # so x-$1 with -1 is x--1, whose -- is a comment to the end of the line
    _client_side_values_in_place(sql, wire, own, 'clickhouse', {})
    return wire


def _client_side_values_in_place(sql: str, wire: str, own: dict, dialect: str, session: dict) -> None:
    """The token check of ``_values_in_place`` on MySQL, MariaDB or ClickHouse text, in every mode the session may be in.

    Args:
        sql: The node's text.
        wire: The text the driver made.
        own: Each bind's own text, by its key (``pN``).
        dialect: ``mysql``, ``mariadb`` or ``clickhouse``.
        session: MySQL: the session's sql_mode as ``backslash_escapes`` and ``ansi_quotes`` (``_mysql_session``);
            empty for ClickHouse.

    Raises:
        StatementError: As ``_values_in_place``, or a mode cannot read either text.
    """
    # Step 1: the node's text and the wire, read in the same modes, in the same order
    originals = client_side.readings(sql, dialect, find_placeholders=True, **session)
    wires = client_side.readings(wire, dialect, find_placeholders=False, **session)
    # Step 2: the placeholders every mode agreed on (driver_sql refused any disagreement), and each one's value
    placeholders = [(start, end) for start, end, _n in originals[0].placeholders]
    renders = [own[f'p{n}'] for _start, _end, n in originals[0].placeholders]
    # Step 3: compared mode by mode, the node's placeholders left out of its tokens
    pairs = []
    for original, sent in zip(originals, wires):
        at = {(start, end) for start, end, _n in original.placeholders}
        pairs.append(([span for span in original.tokens if span not in at], sent.tokens))
    _values_in_place(sql, placeholders, renders, wire, pairs)


#: The client-side drivers, by ``conn.dialect.name``: the driver each was checked against, and how its text is made.
_CLIENT_SIDE = {
    'postgresql': ('psycopg2', _postgres_wire),
    'mysql': ('pymysql', _mysql_wire),
    'mariadb': ('pymysql', _mysql_wire),
    'clickhouse': ('native', _clickhouse_wire),
}


def _execute_bound(conn: Connection, sql: str, params: list, before_send: Optional[Callable[[], None]] = None):
    """Send one statement with its ``$1..$n`` values, binding only at the real ``$n`` tokens of its dialect.

    The node's text never goes to SQLAlchemy's ``text()``, which reads every ``:name`` as a bind, inside string
    literals, quoted names and comments too.

    - SQLite: the driver binds (``?`` and a tuple), so no value is ever part of the text.
    - PostgreSQL (psycopg2), MySQL and MariaDB (PyMySQL), ClickHouse (clickhouse-driver): the driver fills the
      values into the text on the client. The text is made here exactly as the driver would send it, read again
      as exactly one statement whose tokens outside the values are the node's own (``_values_in_place``), and
      that text is sent with no parameters, so what was checked is what runs.
    - Any other dialect: refused.

    Args:
        conn: The pipe's connection.
        sql: The node's statement.
        params: Its positional values for ``$1..$n``; not empty.
        before_send: Called once the binding is done and checked, right before the statement is sent; not called
            when the binding fails (a refusal, or a MySQL session lookup that lost the connection).

    Returns:
        The SQLAlchemy result.

    Raises:
        StatementError: The statement cannot be bound for certain (the helpers above say why).
    """
    sending = before_send or (lambda: None)
    dialect = conn.dialect.name
    # Step 1: SQLite binds for real
    if dialect == 'sqlite':
        statement = statements.parse_statement(sql, 'sqlite')
        _placeholders_in_range(statement, params)
        text, values = statements.driver_sql(statement, params, 'sqlite')
        sending()
        if values is None:
            return exec_as_written(conn, text)
        return conn.exec_driver_sql(text, values)
    # Step 2: the client-side drivers: the checked text is sent as it is
    driver, wire_text = _CLIENT_SIDE.get(dialect, (None, None))
    if wire_text is None:
        raise StatementError(
            f'Statements with params are not supported on the {dialect} dialect: send the statement without params.'
        )
    if conn.dialect.driver != driver:
        raise StatementError(
            f'Statements with params on {dialect} are supported through {driver} only, not {conn.dialect.driver}: '
            'send the statement without params.'
        )
    wire = wire_text(conn, sql, params)
    sending()
    return exec_as_written(conn, wire)


def sanitize_value(val: Any) -> Any:
    """Convert a single database value to a JSON-serializable type.

    The tool layer's rule (``DatabaseInstanceBase._sanitize_value`` calls it), for what a tool hands a model. The
    database door never applies it: ``self.database`` rows carry their types (bytes, Decimal, dates,
    json, arrays) to the node, which sanitizes them here when a tool answers.

    Args:
        val: One value of a result row.

    Returns:
        The value as JSON can carry it.
    """
    if val is None or isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, (dict, list, tuple)):
        # psycopg2 parses json/jsonb into dict/list (and composites into
        # tuples); repr() is not JSON and silently corrupts ORM clients
        # that JSON.parse driver values.
        return json.dumps(val, default=str)
    if hasattr(val, '__float__') or hasattr(val, '__index__'):
        return json_number(val)
    if hasattr(val, 'isoformat'):
        return val.isoformat()
    if isinstance(val, (bytes, bytearray, memoryview)):
        # psycopg2 returns a bytea as a memoryview, whose str() is '<memory at 0x...>': the data lost and a heap
        # address shown; its bytes are decoded as any binary value is
        return bytes(val).decode('utf-8', errors='replace')
    return str(val)


def sanitize_row(row: Any) -> Any:
    """Ensure every value in a result row is JSON-serializable.

    ``DatabaseInstanceBase._sanitize_row`` calls it on every row a tool answers, so a tool's rows have one shape
    whichever side ran the statement: the node's own connection, or the database door (whose rows carry their types).

    Args:
        row: A row as a dict (``row_mode='object'``), a list or tuple (``'array'``), or a single value.

    Returns:
        The row in the same shape, every value JSON-serializable.
    """
    if isinstance(row, dict):
        return {k: sanitize_value(v) for k, v in row.items()}
    if isinstance(row, (list, tuple)):
        return [sanitize_value(v) for v in row]
    return sanitize_value(row)


def shape_execute_result(result, max_rows: int, row_mode: str = 'object') -> dict | None:
    """Shape a SQLAlchemy result into ``{'rows', 'affected_rows'}`` (or None).

    ``row_mode='array'`` returns each row as a positional list (column order =
    ``result.keys()``) instead of a dict — required by ORM clients (Drizzle)
    whose result mappers key columns by position, where dict rows would
    silently collapse duplicate column names in joins.

    Args:
        result: The SQLAlchemy result of one statement.
        max_rows: The most rows a result may carry.
        row_mode: ``'object'`` or ``'array'``.

    Returns:
        The shaped result, or None when it carries more than ``max_rows`` rows.
    """
    # A result set: one row past the cap is read, so an overflow is detected without reading it all
    if result.returns_rows:
        rows = result.fetchmany(max_rows + 1)
        if len(rows) > max_rows:
            return None
        if row_mode == 'array':
            return {'rows': [list(row) for row in rows], 'affected_rows': 0}
        cols = result.keys()
        return {'rows': [dict(zip(cols, row)) for row in rows], 'affected_rows': 0}
    # A statement without rows reports what it changed; drivers that cannot tell report -1
    rc = result.rowcount
    return {'rows': [], 'affected_rows': rc if isinstance(rc, int) and rc >= 0 else 0}


#: The code a failure carries when nothing of the pipe's transaction was committed, for certain: the commit was
#: refused before COMMIT reached the database (no transaction open, the transaction already aborted), or the
#: transaction was lost with its connection, and nothing was written in it. The engine's data path copies a string
#: ``code`` onto the error a client receives, and the SDKs end a transaction whose commit fails with it as rolled
#: back. Every other failure carries no code, and its outcome is unknown to the caller: once anything is written in
#: a transaction some of it may be in the database whatever happens next (a statement that commits by itself, a
#: table that does not roll back, a database without transactions), and once COMMIT is sent it may have been
#: applied (``PipeConnection.finish``)
TRANSACTION_NOT_COMMITTED = 'TRANSACTION_NOT_COMMITTED'


class TransactionNotCommittedError(RuntimeError):
    """The pipe's transaction is gone and nothing of it was committed; carries ``TRANSACTION_NOT_COMMITTED``."""

    code = TRANSACTION_NOT_COMMITTED


class TransactionLostError(RuntimeError):
    """The pipe's transaction ended without its commit, but some of its work may already be committed; no code."""


class NoTransactionOpenError(ValueError):
    """A commit or rollback found no transaction open on the pipe: nothing to commit, so nothing was committed."""

    code = TRANSACTION_NOT_COMMITTED


class TransactionAbortedError(RuntimeError):
    """A failed statement left the transaction unrecoverable: its commit, or work joining it, is refused."""


class AbortedCommitError(TransactionAbortedError, TransactionNotCommittedError):
    """A commit of a transaction an earlier statement aborted: it was rolled back instead, and nothing committed."""


class GeneratedQueryInTransactionError(ValueError):
    """A generated query, or the plan of one, was asked for while a transaction is open on the pipe."""


class ReadOnlyUnavailableError(PermissionError):
    """A statement that must run read only was sent in a transaction the database cannot make read only."""


#: The statement that makes a transaction READ ONLY, so the database itself refuses a write in it, by dialect. It
#: opens a unit of work, and a transaction ``begin`` opens on MySQL and MariaDB, which fix a transaction's access
#: mode when it starts and refuse to change it once it has. PostgreSQL takes it at any point of a transaction
#: (:data:`_READ_ONLY_AT_ANY_POINT`), so it is sent before each statement inside one. Every other dialect has none.
_READ_ONLY_OPENING = {
    'postgresql': 'SET TRANSACTION READ ONLY',
    'mysql': 'START TRANSACTION READ ONLY',
    'mariadb': 'START TRANSACTION READ ONLY',
}
_READ_ONLY_AT_ANY_POINT = frozenset({'postgresql'})


# What every generated-query path answers while the pipe's transaction is open: the tools, the questions lane, the
# plan and the query itself, on every database
GENERATED_QUERY_IN_TRANSACTION = (
    'A generated query cannot run inside a transaction: a transaction is open on this pipe. Run the SQL directly '
    'with the execute tool, or commit or roll back the transaction first.'
)


#: What ``begin`` answers while the pipe's transaction is open, on a node's own connection or through the door
TRANSACTION_ALREADY_OPEN = 'A transaction is already open on this pipe: commit or roll it back before beginning another'

#: The refusal of a commit or rollback with no transaction open while work sent since the last begin may be in the
#: database. It carries no code (unlike NoTransactionOpenError), and the database door raises the same words for its
#: own ``no_transaction_work`` kind (door_session.KIND_ERRORS).
NO_TRANSACTION_WORK = (
    'No transaction is open on this pipe, and work sent on it since its last begin may be in the database: the '
    'transaction was committed, its commit did not answer, the database kept work sent in it on its own, or it was '
    'ended by SQL and a statement sent after that was committed by itself. Check what is in the database before '
    'repeating that work, then send begin.'
)

#: The refusal of every statement on a pipe whose transaction ended in a failure, until a rollback, a commit or a
#: begin acknowledges it (``PipeConnection.ended_by_failure``). One sentence for every cause, so a caller can match
#: it; the database door answers it as its ``aborted`` kind.
TRANSACTION_ENDED_BY_FAILURE = (
    'The transaction on this pipe ended in a failure and was rolled back. No statement runs on this pipe until '
    'that is acknowledged: send rollback, or begin to open a new transaction.'
)

#: An EXECUTE result over its row cap, R10's words; the database door's ``overflow`` on execute is raised with them.
EXECUTE_OVERFLOW = 'EXECUTE query exceeded max_execute_rows={max_rows}'


def _transaction_aborted(conn: Connection) -> bool:
    """True when the backend reports the open transaction as unrecoverable.

    Postgres aborts the whole transaction on any failed statement: a later
    COMMIT silently degrades to ROLLBACK and the driver raises nothing, so the
    caller would be told the write succeeded when it was discarded. Drivers that
    don't expose a transaction status (MySQL, SQLite — where a failed statement
    leaves the transaction usable and committing the rest is legitimate) report
    False and commit normally.

    Args:
        conn: The connection the transaction is open on.

    Returns:
        Whether the database already rolled the transaction back in all but name.
    """
    # Only psycopg exposes the status; any other driver has no attribute to read
    try:
        info = conn.connection.dbapi_connection.info
    except Exception:
        return False
    return getattr(info, 'transaction_status', None) == _TRANSACTION_STATUS_INERROR


# psycopg2/psycopg3 report a session with no transaction block open as status 0 (IDLE), and a connection whose
# state cannot be read as 4 (UNKNOWN).
_TRANSACTION_STATUS_IDLE = 0
_TRANSACTION_STATUS_UNKNOWN = 4


def _database_in_transaction(conn: Connection) -> Optional[bool]:
    """Whether the driver's own record says a transaction is open on the session.

    The pipe's record of its transaction (``PipeConnection.in_transaction``) is SQLAlchemy's, which a database can
    leave behind: SQLite rolls the whole transaction back under ``INSERT OR ROLLBACK``, a trigger's
    ``RAISE(ROLLBACK)`` or a full disk, and a PostgreSQL procedure can end the one it was called in. The driver's
    record follows the database: sqlite3's ``in_transaction``, psycopg's ``info.transaction_status``. PyMySQL's
    status flag is not read: it is not set until a statement touches a transactional table, and DDL clears it
    with a commit, so it cannot tell a rollback from either.

    Args:
        conn: The pipe's connection.

    Returns:
        True or False as the driver says; None when it cannot say (another driver, a connection that is closed
        or invalidated, a driver that raises when asked). Never raises: it runs while a failed statement's error
        is on its way to the caller, and an error of its own would replace that one.
    """
    try:
        # Step 1: a connection SQLAlchemy closed or invalidated has no driver connection to ask, and asking for one
        # would make SQLAlchemy connect again
        if getattr(conn, 'invalidated', False) or getattr(conn, 'closed', False):
            return None
        raw = conn.connection.dbapi_connection
        name = getattr(getattr(conn, 'dialect', None), 'name', '')
        # Step 2: sqlite3 keeps a flag that follows SQLite's own autocommit state (and raises on a closed
        # connection, which Step 4 answers)
        if name == 'sqlite':
            state = getattr(raw, 'in_transaction', None)
            return state if isinstance(state, bool) else None
        # Step 3: psycopg reports libpq's transaction status: idle is no transaction, anything else but unknown is
        # one (active, in a transaction, or in an aborted one, which stays open until it is rolled back)
        if name == 'postgresql':
            status = getattr(getattr(raw, 'info', None), 'transaction_status', None)
            if isinstance(status, bool) or not isinstance(status, int) or status == _TRANSACTION_STATUS_UNKNOWN:
                return None
            return status != _TRANSACTION_STATUS_IDLE
        return None
    except Exception:
        # Step 4: a driver that cannot be asked (a closed connection, a connection SQLAlchemy cannot hand out)
        # cannot say
        return None


#: The driver error numbers with which a database rolls the whole transaction back, by ``conn.dialect.name``, for
#: the databases whose drivers keep no transaction state ``_database_in_transaction`` can read. InnoDB's deadlock
#: (1213) on MySQL and MariaDB, SQL Server's deadlock victim (1205). MySQL's 1205, a lock wait timeout, rolls back
#: only the statement unless the server runs with ``innodb_rollback_on_timeout``, so it is not one of them.
_ENDS_TRANSACTION_CODES: dict[str, frozenset] = {
    'mysql': frozenset((1213,)),
    'mariadb': frozenset((1213,)),
    'mssql': frozenset((1205,)),
}

# pyodbc's message for a SQL Server error ends with the server's error number in parentheses, before the ODBC call
# that raised it: "... Rerun the transaction. (1205) (SQLExecDirectW)"
_ODBC_NATIVE_CODE = re.compile(r'\((\d+)\)\s*\(SQL[A-Za-z]+\)')


def _driver_error_code(exc: BaseException) -> Optional[int]:
    """The database's own error number of a failure, as its driver reports it; None when it carries none.

    The driver's exception is SQLAlchemy's ``.orig`` (or the failure itself when it is not wrapped). PyMySQL,
    mysqlclient and pymssql put ``(number, message)`` in its ``args``; mysql-connector keeps the number on
    ``errno``; pyodbc puts ``(sqlstate, message)`` there, the message ending with SQL Server's number in
    parentheses (``_ODBC_NATIVE_CODE``). Never raises.

    Args:
        exc: The failure.

    Returns:
        The error number, or None.
    """
    try:
        orig = getattr(exc, 'orig', None) or exc
        # Step 1: a number in the first argument (PyMySQL, mysqlclient, pymssql); a bool is no error number
        args = getattr(orig, 'args', None)
        if isinstance(args, tuple) and args and isinstance(args[0], int) and not isinstance(args[0], bool):
            return args[0]
        # Step 2: mysql-connector's own attribute
        errno = getattr(orig, 'errno', None)
        if isinstance(errno, int) and not isinstance(errno, bool):
            return errno
        # Step 3: pyodbc's (sqlstate, message), the server's number at the end of the message
        if isinstance(args, tuple) and len(args) >= 2 and isinstance(args[1], str):
            found = _ODBC_NATIVE_CODE.search(args[1])
            if found:
                return int(found.group(1))
        return None
    except Exception:
        # A failure whose driver exception cannot be read carries no number the pipe can use
        return None


def _ended_transaction(conn: Connection, exc: BaseException) -> bool:
    """Whether a failure is one with which the database rolled the whole transaction back, by its error number.

    For the dialects in ``_ENDS_TRANSACTION_CODES``; any other dialect is read by ``_database_in_transaction``.
    Never raises.

    Args:
        conn: The pipe's connection.
        exc: The failure the block raised.

    Returns:
        True for a deadlock that ended the transaction; False otherwise.
    """
    # The dialect names the numbers that end a transaction on its database; the same number elsewhere means
    # something else
    codes = _ENDS_TRANSACTION_CODES.get(getattr(getattr(conn, 'dialect', None), 'name', ''), frozenset())
    return bool(codes) and _driver_error_code(exc) in codes


def _run_statement(
    conn: Connection,
    sql: str,
    params: list | None,
    row_mode: str,
    max_rows: int,
    before_send: Optional[Callable[[], None]] = None,
) -> dict:
    """Run one raw statement on ``conn`` and return its shaped result.

    With no values the statement is sent exactly as written, and the driver does no %-formatting of it
    (``exec_as_written``). With values it is bound only at its real ``$n`` tokens (``_execute_bound``).

    Args:
        conn: The pipe's connection, inside whatever transaction the caller arranged.
        sql: The statement.
        params: Its positional values for ``$1..$n``.
        row_mode: ``'object'`` or ``'array'``.
        max_rows: The most rows the result may carry.
        before_send: Called right before the caller's statement is sent, after any binding succeeded; a binding
            that is refused, or loses the connection, never calls it.

    Returns:
        ``{'rows': [...], 'affected_rows': N}``.

    Raises:
        StatementError: The statement has values and cannot be bound for certain, or a placeholder names a value
            past the end of ``params``; nothing is sent.
        RuntimeError: The result carries more than ``max_rows`` rows. Raised inside the caller's transaction, so a
            unit of its own rolls back and a write that overflowed (``INSERT ... RETURNING``) is not committed.
    """
    # Step 1: on MySQL through PyMySQL, what the session read still holds right before the send
    raw = _pymysql_of(conn)
    kept: List[Optional[Tuple[bool, bool]]] = [None]

    def sending() -> None:
        if raw is not None:
            kept[0] = _mysql_kept(raw)
        if before_send is not None:
            before_send()

    # Step 2: run the statement: as written when it has no values, bound at its real $n tokens when it has; a
    # failure drops what was kept of a MySQL session, and a statement that cannot change it keeps it
    try:
        if not params:
            sending()
            result = exec_as_written(conn, sql)
        else:
            result = _execute_bound(conn, sql, params, sending)
    except BaseException:
        if raw is not None:
            _mysql_keep(raw, None)
        raise
    if raw is not None:
        _mysql_after(raw, sql, conn.dialect.name, kept[0])
    # Step 3: an overflowing result fails the statement rather than coming back cut short
    shaped = shape_execute_result(result, max_rows, row_mode)
    if shaped is None:
        error(EXECUTE_OVERFLOW.format(max_rows=max_rows))
        raise RuntimeError(EXECUTE_OVERFLOW.format(max_rows=max_rows))
    return shaped


class PipeConnection:
    """The one database connection of one pipe's instance of a database node.

    It connects on the first call that needs the database and ``close`` ends it; the instance calls ``close`` from
    ``endInstance``, so the connection lives exactly as long as the pipe. Outside a transaction each unit of work
    (``unit``) is committed when it succeeds and rolled back when it fails. ``begin`` opens a transaction that
    lasts across tool calls on the same pipe until ``commit`` or ``rollback`` (``finish``). ``close`` issues no
    rollback of its own: SQLAlchemy's ``Connection.close`` ends a transaction still open with a rollback before
    the DBAPI connection closes, and a database ends the transaction of a session that goes away in any case.

    Every call takes the connection's lock, so tool calls that arrive on one pipe at the same time run one after
    the other, and ``close`` waits for a statement in flight to finish. ``held`` keeps the lock across several
    scopes, for work no other call may land in the middle of (an insert lane's batch).

    Work the node does for itself while a transaction is open (an insert lane's batch, and the reads it makes
    first) joins that transaction rather than waiting for it: ``work`` runs it in a savepoint released when it
    succeeds, ``discarded`` in one that is always rolled back. A failure inside either rolls back only that work, so
    the caller's earlier writes stay and, on PostgreSQL, the transaction stays usable. A generated query and its plan
    never join it: ``generated`` refuses them while a transaction is open.

    A transaction that ended in a failure (its connection lost, the database rolling the whole of it back under a
    failed statement, ``fail_transaction``) leaves the pipe refusing every statement (``ended_by_failure``) until
    ``finish`` or ``begin`` acknowledges it: no statement of the batch it belonged to is committed by itself.
    """

    def __init__(self, engine: Engine, *, transactional: bool = True) -> None:
        """Hold the engine; nothing connects until the first call that needs the database.

        Args:
            engine: The node's engine. It names the database and the dialect and holds no connection
                (``NullPool``), so connecting through it opens a connection of this pipe's own.
            transactional: Whether the database has transactions and savepoints. False for one that has none
                (ClickHouse): ``begin`` opens nothing there, so work after it is applied when it is sent and no
                savepoint is ever taken.
        """
        # The engine is the node's shared DSN and dialect; the connection below is this pipe's alone
        self._engine = engine
        self._conn: Optional[Connection] = None
        # Whether work joining a begin can take savepoints (False where the database has no transactions)
        self._transactional = transactional
        # The transaction begin opened, and the savepoints taken inside it, oldest first
        self._trans = None
        self._savepoints: List[Tuple[str, object]] = []
        # Whether work of the pipe's last transaction may be in the database: set once anything is written in it
        # (a statement sent through execute, an insert lane's batch) and when its COMMIT is sent. Only begin clears
        # it, so no refusal after the transaction's loss or end says nothing of it was committed
        self._may_be_durable = False
        # Whether the pipe's last transaction was ended by a COMMIT or ROLLBACK sent as SQL. Its caller may still be
        # sending as if inside it (an SDK transaction handle does), so a unit run after it sets the mark above;
        # only begin clears it
        self._ended_as_sql = False
        # Whether begin opened the pipe's transaction READ ONLY (``_READ_ONLY_OPENING``)
        self._read_only = False
        # Whether the pipe's last transaction ended in a failure the caller has not acknowledged: set where the
        # transaction is let go without the caller's commit or rollback, cleared by finish, begin and close
        self._ended = False
        # Reentrant: execute and finish run their work through connection() while holding it
        self._lock = threading.RLock()

    @property
    def is_open(self) -> bool:
        """Whether this pipe holds a connection to the database right now."""
        return self._conn is not None

    @property
    def in_transaction(self) -> bool:
        """Whether a transaction begin opened is still open on this pipe."""
        return self._trans is not None

    @property
    def ended_by_failure(self) -> bool:
        """Whether the pipe's last transaction ended in a failure no rollback, commit or begin has acknowledged.

        No transaction is open then (``in_transaction`` is False), and every statement is refused until one does.
        """
        return self._ended

    def parameter_status(self, name: str) -> Optional[str]:
        """The current value of a setting the server reports on this pipe's connection (its ParameterStatus).

        psycopg2 and psycopg apply each report as they read a reply, so a SET sent on the pipe shows at once.

        Args:
            name: The setting, such as ``standard_conforming_strings``.

        Returns:
            Its value; None when the pipe holds no connection or its driver reports no settings.
        """
        with self._lock:
            conn = self._conn
            if conn is None or conn.invalidated:
                return None
            try:
                return conn.connection.dbapi_connection.info.parameter_status(name)
            except Exception:
                return None

    @property
    def joins_transaction(self) -> bool:
        """Whether work on this pipe runs inside a database transaction now: begin opened one, on a database that has them."""
        return self._trans is not None and self._transactional

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        """Yield this pipe's connection under its lock, connecting on first use.

        Outside a transaction, whatever the block's statements began implicitly (SQLAlchemy begins a transaction on
        the first statement) is rolled back when the block ends, so no read holds a transaction open between calls
        and the next unit starts clean. Inside one, the block's work stays in it.

        A block that raises inside a transaction the database no longer has ends the pipe's transaction too, as
        ended by failure: the database rolled the whole of it back under the failed statement, as the driver's own
        record shows (SQLite, PostgreSQL), or as the error's number says (a deadlock on MySQL, MariaDB or SQL
        Server, whose drivers keep no record the pipe can read).

        Yields:
            The connection.

        Raises:
            TransactionAbortedError: The pipe's last transaction ended in a failure that no rollback, commit or begin
                has acknowledged (``TRANSACTION_ENDED_BY_FAILURE``); nothing is sent.
            TransactionNotCommittedError: The connection was lost while a transaction was open on it; the database
                rolled the transaction back.
            TransactionLostError: The same, after work was written in the transaction.
        """
        with self._lock:
            # Step 1: a transaction that ended in a failure takes no more work: a statement run now would be outside
            # the transaction its caller wrote it for, and committed by itself
            if self._ended:
                raise TransactionAbortedError(TRANSACTION_ENDED_BY_FAILURE)
            # Step 2: a connection SQLAlchemy invalidated (the database went away) is no use; a transaction that was
            # open on it is gone with it, and the caller has to be told rather than handed a fresh connection. The
            # statements that follow are refused (Step 1) until the caller acknowledges the loss
            if self._conn is not None and self._conn.invalidated:
                lost = self._trans is not None
                self._drop()
                if lost:
                    self._ended = True
                    raise self._lost_error('The connection to the database was lost')
            # Step 3: connect on the first call that needs the database
            if self._conn is None:
                self._conn = self._engine.connect()
            conn = self._conn
            # Step 4: whether the database itself holds the pipe's transaction open as the block starts, by the
            # driver's record; only a transaction it held can be one it ended under the block
            held = self._trans is not None and _database_in_transaction(conn) is True
            try:
                yield conn
            except BaseException as exc:
                # Step 5: the block failed, and the database no longer has the transaction: it rolled the whole of
                # it back, by the driver's record of a transaction it held, or by an error number that always ends
                # one (a deadlock). The pipe lets its own go as well, or the next statement would run in a fresh
                # implicit transaction and the caller's commit would save only what followed the failure
                if self._trans is not None and (
                    (held and _database_in_transaction(conn) is False) or _ended_transaction(conn, exc)
                ):
                    self._end_by_failure()
                raise
            finally:
                # Step 6: outside a transaction, end what the block began implicitly so nothing is held open
                if self._trans is None:
                    self._end_implicit(conn)

    @contextmanager
    def unit(self) -> Iterator[Connection]:
        """Yield the connection for one unit of work, committed when the block ends and rolled back when it raises.

        Yields:
            The connection.

        Raises:
            RuntimeError: A transaction begin opened is open on this pipe; a unit must never commit it.
            Exception: The commit failed (a deferred constraint the database checks at commit); the connection is
                dropped and the pipe's next call connects anew.
        """
        with self.connection() as conn:
            # Step 1: work that may run while a transaction is open takes ``work``, which joins it; this keeps a
            # unit from committing the caller's transaction should a caller take the wrong one
            if self._trans is not None:
                raise RuntimeError('A transaction is open on this pipe; this work does not run inside it')
            # Step 2: after a transaction ended by SQL its caller may take this unit for work of that transaction, so
            # from here on no refusal says nothing since its begin was committed
            if self._ended_as_sql:
                self._may_be_durable = True
            # Step 3: the block is one transaction: rolled back when it raises, committed when it ends
            try:
                yield conn
            except BaseException:
                self._rollback_quietly(conn)
                raise
            # Step 4: a commit the database refuses leaves SQLAlchemy's transaction inactive but still on the
            # connection, which would refuse the pipe's next statement (PendingRollbackError), and on some databases
            # the transaction itself stays open; the connection goes, and the commit's own error is raised
            try:
                conn.commit()
            except BaseException:
                self._drop()
                raise

    @contextmanager
    def work(self) -> Iterator[Connection]:
        """Yield the connection for one all-or-nothing piece of work, joining the pipe's transaction when one is open.

        - No transaction: a unit of its own (``unit``), committed when the block ends, rolled back when it raises.
        - A transaction open: the block runs inside it, in a savepoint released when the block ends (its work is
          part of the transaction from then on) and rolled back when it raises, so a failure undoes only this work,
          as far as the database can roll it back: the caller's earlier writes stay, and on PostgreSQL the
          transaction is usable again.
        - ``begin`` on a database without transactions: the connection as it is; every statement is applied when
          it is sent, as it would be outside.

        Yields:
            The connection.

        Raises:
            TransactionAbortedError: The open transaction was already aborted by an earlier failed statement.
            RuntimeError: The connection was lost while the work ran or its savepoint ended, and the transaction
                with it.
        """
        with self._lock:
            # Step 1: no transaction: the work is a unit of its own
            if self._trans is None:
                with self.unit() as conn:
                    yield conn
                return
            with self.connection() as conn:
                # Step 2: the work writes in the transaction, and a write may be applied as it is sent (a table that
                # does not roll back, such as MySQL's MyISAM, or a database without transactions), so the transaction
                # can no longer say none of it was committed; on a database without transactions there is nothing
                # to join
                self._may_be_durable = True
                if not self._transactional:
                    yield conn
                    return
                # Step 3: inside the transaction, in a savepoint that keeps the work only if it all succeeds
                savepoint = self._join(conn)
                try:
                    yield conn
                except BaseException:
                    self._end_joined(conn, savepoint, keep=False)
                    raise
                self._end_joined(conn, savepoint, keep=True)
                # Step 4: work that succeeded on a connection that was lost meanwhile kept nothing: this call says so
                self._raise_if_lost(conn)

    @contextmanager
    def discarded(self) -> Iterator[Connection]:
        """Yield the connection for work whose effects never stay: a read, such as an insert lane's look at its table.

        - No transaction: the connection; whatever the block began implicitly is rolled back when it ends
          (``connection``).
        - A transaction open: the block runs inside it, so it sees the transaction's uncommitted writes, in a
          savepoint that is always rolled back, whether the block succeeds or fails: nothing it does stays, and a
          statement that fails leaves the transaction usable.
        - ``begin`` on a database without transactions: the connection as it is.

        Yields:
            The connection.

        Raises:
            TransactionAbortedError: The open transaction was already aborted by an earlier failed statement.
            RuntimeError: The block succeeded, but ending it lost the connection and the transaction with it (a
                session reset or a savepoint rollback that failed): its result came from a transaction the database
                no longer has.
        """
        with self._lock:
            with self.connection() as conn:
                # Step 1: outside a transaction, or on a database without them, the connection as it is
                if self._trans is None or not self._transactional:
                    yield conn
                    return
                # Step 2: inside the transaction, in a savepoint rolled back however the block ends; a block that
                # failed keeps its own error, whatever the rollback does
                savepoint = self._join(conn)
                try:
                    yield conn
                except BaseException:
                    self._end_joined(conn, savepoint, keep=False)
                    raise
                self._end_joined(conn, savepoint, keep=False)
                # Step 3: a block that succeeded fails when its cleanup lost the caller's transaction, instead of
                # returning a read of writes the database has just rolled back
                self._raise_if_lost(conn)

    @contextmanager
    def held(self) -> Iterator[None]:
        """Hold this pipe's connection across several scopes, so no other call on the pipe runs between them.

        The scopes the block opens (``work``, ``discarded``) take the same lock again, which is reentrant. A call
        from another thread (a ``begin``, a statement, a commit) waits for the block to end, so it lands before all
        of the block's work or after all of it. A block that takes the node's reflection lock takes it inside this
        one, never around it: ``refresh_schema`` holds that lock on a connection of its own and never waits for a
        pipe, so the two cannot wait on each other.

        Yields:
            Nothing: the block opens the scopes it needs.
        """
        # The lock alone: connecting and the transaction handling stay with the scopes the block opens
        with self._lock:
            yield

    @contextmanager
    def generated(self) -> Iterator[Connection]:
        """Yield the connection for a generated query or its plan; refused while a transaction is open on the pipe.

        SQL a model wrote never runs inside the caller's transaction, on any database: a transaction's statements
        have a known purpose and arrive already written, and inside one the database cannot always keep the query
        read-only (MySQL and MariaDB cannot change an open transaction's access mode). Outside one, whatever the
        block began implicitly is rolled back when it ends (``connection``), so nothing of it stays.

        Yields:
            The connection.

        Raises:
            GeneratedQueryInTransactionError: A transaction begin opened is open on this pipe; nothing is sent.
        """
        with self._lock:
            # Step 1: checked under the lock, so a begin on another thread cannot open a transaction between this
            # check and the block's first statement
            if self._trans is not None:
                raise GeneratedQueryInTransactionError(GENERATED_QUERY_IN_TRANSACTION)
            # Step 2: the connection outside any transaction; what the block begins ends with it
            with self.connection() as conn:
                yield conn

    def execute(self, sql: str, params: list | None, row_mode: str, max_rows: int, *, read_only: bool = False) -> dict:
        """Run one raw statement: in the open transaction, or as a unit of its own when none is open.

        Args:
            sql: The statement.
            params: Its positional values for ``$1..$n``.
            row_mode: ``'object'`` or ``'array'``.
            max_rows: The most rows the result may carry.
            read_only: Run it where the database refuses a write: a unit of its own opens READ ONLY, and so must
                the open transaction (``_READ_ONLY_OPENING``).

        Returns:
            ``{'rows': [...], 'affected_rows': N}``.

        Raises:
            ReadOnlyUnavailableError: ``read_only``, and the open transaction is one the database cannot make read
                only; nothing is sent.
        """
        with self._lock:
            # Step 1: no transaction: the statement commits when it succeeds, and rolls back when it fails or its
            # result overflows; read only, the unit opens READ ONLY where the dialect has it
            if self._trans is None:
                with self.unit() as conn:
                    opening = _READ_ONLY_OPENING.get(conn.dialect.name) if read_only else None
                    if opening is not None:
                        exec_as_written(conn, opening)
                    return _run_statement(conn, sql, params, row_mode, max_rows)
            with self.connection() as conn:
                # Step 2: read only, the open transaction must be one the database keeps read only: PostgreSQL's is
                # made so before the statement, a MySQL or MariaDB one only when begin opened it so
                dialect = conn.dialect.name if read_only else ''
                if read_only and dialect not in _READ_ONLY_AT_ANY_POINT and not self._read_only:
                    raise ReadOnlyUnavailableError(f'A transaction on {dialect} cannot be made read only')

                # Step 3: inside the transaction, a savepoint statement in a form the pipe recognises maps onto its
                # managed savepoints; anything else is sent as written below
                match = _SAVEPOINT_STMT.match(sql)
                if match:
                    self._savepoint(conn, match)
                    return {'rows': [], 'affected_rows': 0}
                if read_only and dialect in _READ_ONLY_AT_ANY_POINT:
                    exec_as_written(conn, _READ_ONLY_OPENING[dialect])

                # Step 4: any other statement marks the transaction right before it is sent: what SQL the caller
                # wrote commits by itself is not read from its text (a COMMIT sent as SQL, DDL on MySQL, which commits
                # even when the DDL then fails, a write to a table that does not roll back), so from then on no
                # refusal of the transaction says nothing of it was committed. Its binding comes first and marks
                # nothing: a refused binding sends nothing, and a MySQL session lookup that loses the connection
                # loses it before the caller's statement was sent
                def mark() -> None:
                    self._may_be_durable = True

                # Step 5: the statement runs in the transaction; a failure leaves it open for the caller
                return _run_statement(conn, sql, params, row_mode, max_rows, before_send=mark)

    def begin(self, *, read_only: bool = False) -> None:
        """Open a transaction on this pipe's connection; it lasts until ``finish`` or ``close``.

        A begin on a pipe whose last transaction ended in a failure acknowledges that and opens a new one; a begin
        that fails leaves the pipe as it was, still refusing statements.

        Args:
            read_only: Open it READ ONLY where the database fixes that when a transaction starts (MySQL, MariaDB:
                ``_READ_ONLY_OPENING``). PostgreSQL's is made read only before each statement instead
                (``execute``).

        Raises:
            ValueError: A transaction is already open on this pipe.
        """
        with self._lock:
            # Step 1: the begin acknowledges a transaction that ended in a failure, so the connection is handed
            # out again; should the begin fail, the pipe stays ended by failure (or as the failure left it)
            ended, self._ended = self._ended, False
            try:
                with self.connection() as conn:
                    # Step 2: one transaction per pipe at a time; a nested one is a savepoint, sent through execute
                    if self._trans is not None:
                        raise ValueError(TRANSACTION_ALREADY_OPEN)
                    # Step 3: connection() left nothing open after the pipe's last call, so the begin is the
                    # transaction's; nothing of a new transaction can be committed yet
                    self._trans = conn.begin()
                    durable, ended_as_sql = self._may_be_durable, self._ended_as_sql
                    self._may_be_durable = self._ended_as_sql = False
                    # Step 4: read only, a transaction whose access mode is fixed at its start opens READ ONLY; an
                    # opening the database refuses leaves no transaction open
                    dialect = conn.dialect.name if read_only else ''
                    opening = _READ_ONLY_OPENING.get(dialect)
                    self._read_only = False
                    if opening is not None and dialect not in _READ_ONLY_AT_ANY_POINT:
                        try:
                            exec_as_written(conn, opening)
                        except BaseException:
                            # No transaction opened, so what the last one may have left in the database still holds
                            self._trans = None
                            self._may_be_durable, self._ended_as_sql = durable, ended_as_sql
                            self._rollback_quietly(conn)
                            raise
                        self._read_only = True
            except BaseException:
                self._ended = self._ended or ended
                raise

    def finish(self, *, commit: bool, as_sql: bool = False) -> None:
        """Commit or roll back the transaction begin opened on this pipe; the pipe keeps its connection unless that fails.

        A commit that fails before COMMIT is sent says so with ``TRANSACTION_NOT_COMMITTED`` (no transaction open,
        the transaction lost with its connection, or already aborted) only when nothing of it can be in the
        database: nothing was written in it, and no COMMIT of it was sent. Once ``execute`` sent it a statement (a
        savepoint statement aside) or an insert lane's batch joined it, the same refusals carry no code, and so does
        a "no transaction open" until the next begin, after the transaction's loss, its commit, or a commit whose
        answer did not come. A failure of the COMMIT or ROLLBACK itself (the database refused it, or the connection
        went while it was answered) is raised as the database's own error, with no code: the server cannot always
        tell whether it was applied. The connection is discarded then, and the pipe's next call connects anew.

        On a pipe whose transaction ended in a failure, either call acknowledges it, and the pipe takes statements
        again: a rollback succeeds (the transaction is rolled back already), and a commit is refused as a commit of
        an aborted transaction is, since nothing of it can be committed. A caller that sends its commit again is then
        told no transaction is open; none of the three answers runs or saves anything.

        A transaction ended by SQL (``as_sql``) leaves a caller that may go on sending as if inside it: a statement
        or insert batch run after it, each a unit of its own, takes the code away from these refusals until the next
        begin, as work written in the transaction does.

        Args:
            commit: True to commit, False to roll back.
            as_sql: Whether the caller sent it as SQL (a COMMIT or ROLLBACK through execute), not as the tool.

        Raises:
            NoTransactionOpenError: No transaction is open on this pipe, and nothing since its last begin can be in
                the database.
            ValueError: No transaction is open, and work of the pipe's last one may be in the database.
            TransactionNotCommittedError: The connection, and the transaction with it, was lost before this call.
            AbortedCommitError: ``commit`` was asked of a transaction PostgreSQL had already aborted, or of one that
                ended in a failure; it has been rolled back.
            TransactionLostError: The transaction was lost after work was written in it.
            TransactionAbortedError: ``commit`` was asked of an aborted transaction, or of one that ended in a
                failure, after work was written in it; it has been rolled back.
        """
        with self._lock:
            # Step 0: a transaction that ended in a failure is rolled back already. Either call acknowledges it; a
            # rollback has nothing left to do, and a commit is refused, coded only when nothing was written in it
            if self._ended:
                self._ended = False
                self._ended_as_sql = self._ended_as_sql or as_sql
                if not commit:
                    return
                if self._may_be_durable:
                    raise TransactionAbortedError(
                        'commit refused: the transaction on this pipe had already ended in a failure and was rolled '
                        'back, but work sent in it may be in the database already (a statement that commits by '
                        'itself, a table that does not roll back): check what is in the database before repeating '
                        'it. The pipe stays open: begin again to retry.'
                    )
                raise AbortedCommitError(
                    'commit refused: the transaction on this pipe had already ended in a failure and was rolled '
                    'back; no changes were committed. The pipe stays open: begin again to retry.'
                )
            # Step 1: checked before connecting, so a commit with nothing to commit costs no connection; while work
            # of the last transaction may be in the database (it was written, committed, or its commit went
            # unanswered), the refusal says so, with no code
            if self._trans is None:
                if self._may_be_durable:
                    raise ValueError(NO_TRANSACTION_WORK)
                raise NoTransactionOpenError('No transaction is open on this pipe: send begin on it first')
            # Step 1b: this call ends the transaction however it goes, a connection lost before the end included; one
            # ended by SQL is marked so before anything can fail
            self._ended_as_sql = self._ended_as_sql or as_sql
            with self._acknowledging(), self.connection() as conn:
                # Step 2: the transaction leaves the pipe whatever happens below; the caller begins anew to retry,
                # and the mark stays until then
                trans = self._trans
                self._trans, self._savepoints = None, []
                # Step 3: a commit PostgreSQL would silently turn into a rollback is unwound as one, then refused
                aborted = commit and _transaction_aborted(conn)
                commit = commit and not aborted
                # Step 4: from the moment COMMIT is sent the work may be in the database, whatever its answer
                if commit:
                    self._may_be_durable = True
                try:
                    # Step 5: one COMMIT or ROLLBACK ends the transaction and every savepoint in it, and SQLAlchemy
                    # drops their handles with it; none is released first, since the database may already have ended
                    # a savepoint the pipe still lists (MySQL's implicit commit), and releasing that one would fail
                    # the commit of the work sent after it
                    trans.commit() if commit else trans.rollback()
                except BaseException:
                    # Step 6: a COMMIT or ROLLBACK that failed (a deferred constraint refused at COMMIT) leaves
                    # SQLAlchemy's transaction inactive, so no ROLLBACK follows it, while the database may still
                    # hold the transaction open (SQLite does after a refused COMMIT); the connection goes, which ends
                    # it, as unit() does, and the database's own error is raised
                    self._drop()
                    raise
                # Step 7: the refused commit, coded only when nothing was written in the transaction
                if aborted and self._may_be_durable:
                    raise TransactionAbortedError(
                        'commit refused: an earlier statement failed and aborted this transaction. It has been rolled '
                        'back, but work sent in it may be in the database already (a statement that commits by '
                        'itself, a table that does not roll back): check what is in the database before repeating '
                        'it. The pipe stays open: begin again to retry.'
                    )
                if aborted:
                    raise AbortedCommitError(
                        'commit refused: an earlier statement failed and aborted this transaction. '
                        'It has been rolled back; no changes were committed. The pipe stays open: begin again to retry.'
                    )

    def fail_transaction(self) -> None:
        """Roll back the transaction open on this pipe and leave the pipe ended by failure; never raises.

        For the pipe's owner, when a statement it stopped (one past its time limit) leaves the transaction in a state
        it cannot vouch for. The caller's next statements are refused until a rollback, a commit or a begin
        acknowledges the end (``connection``); left open, or let go silently, the transaction's later statements
        would run and be saved one by one. With no transaction open, nothing changes.
        """
        # Under the lock, so no statement lands between the rollback and the mark
        with self._lock:
            if self._trans is not None:
                self._end_by_failure()

    def _end_by_failure(self) -> None:
        """Let go of the pipe's open transaction as ended by failure, rolling back what the database still holds of it.

        Caller holds the lock, with a transaction open. Never raises: a rollback that fails costs the pipe its
        connection, which ends the transaction on the database as well.
        """
        # Step 1: the transaction leaves the pipe, marked, before anything is sent: whatever the rollback below
        # does, no later statement joins it or runs alone
        trans = self._trans
        self._trans, self._savepoints = None, []
        self._ended = True
        try:
            # Step 2: one ROLLBACK ends what the database still holds (PostgreSQL's aborted transaction and its
            # locks); where the database ended it already the driver sends nothing
            trans.rollback()
        except Exception as e:
            # Step 3: a rollback the connection could not take leaves it in no known state: it goes
            warning(f'Could not roll back a failed transaction on this pipe, discarding the connection: {e}')
            self._drop()

    @contextmanager
    def _acknowledging(self) -> Iterator[None]:
        """Run a commit or rollback, after which the pipe is not ended by failure whatever the block did.

        ``finish`` is the caller's own end of its transaction: a loss it meets on the way (``connection``) is
        answered to that very call, so it leaves nothing to acknowledge.

        Yields:
            Nothing.
        """
        try:
            yield
        finally:
            # The caller has its answer: the next statement on the pipe is a unit of its own
            self._ended = False

    def close(self) -> None:
        """Close this pipe's connection; a transaction still open on it is rolled back.

        Waits for a statement in flight on another thread, and never raises: it runs as the pipe ends.
        """
        # The lock makes the close wait for a call in flight instead of closing the connection under it; a pipe
        # that is closed has no transaction left to acknowledge
        with self._lock:
            self._drop()
            self._ended = False

    def _savepoint(self, conn: Connection, match: re.Match) -> None:
        """Map a savepoint statement the pipe recognises onto the savepoints it manages (SQLAlchemy nested transactions).

        Raw SAVEPOINT SQL cannot recover a connection after a DBAPI error
        (SQLAlchemy raises PendingRollbackError); ``begin_nested()`` is the
        supported path. Matches Postgres semantics: RELEASE destroys the target
        and every later savepoint; ROLLBACK TO destroys later savepoints but
        KEEPS the target re-rollbackable (the rolled-back SQLAlchemy object is
        inactive, so the savepoint the rollback left in place is released and the
        target taken again: repeated rollbacks to one name hold one savepoint).

        SQL sent as written can discard a savepoint the pipe still holds (a ROLLBACK TO a savepoint the pipe did not
        take, a COMMIT sent as SQL, DDL on MySQL). Ending that one fails in the database's words, as the same
        statement would on the database itself, and the pipe forgets it: a repeat is refused as unknown, and the
        failed end leaves nothing behind that refuses the pipe's next statement.

        Args:
            conn: The connection the transaction is open on.
            match: The ``_SAVEPOINT_STMT`` match of the statement.

        Raises:
            ValueError: RELEASE or ROLLBACK TO names a savepoint the pipe does not hold.
            TransactionAbortedError: RELEASE in a transaction PostgreSQL aborted; nothing is sent.
        """
        # Step 1: the savepoint's key, as the database names it: a quoted name as written (its doubled quotes made
        # one), a bare name folded to lower case, so SAVEPOINT x and ROLLBACK TO SAVEPOINT "x" are one savepoint
        quoted = match.group('quoted')
        name = quoted.replace('""', '"') if quoted is not None else match.group('name').lower()
        # Step 2: SAVEPOINT pushes a nested transaction
        if match.group('sp'):
            self._savepoints.append((name, conn.begin_nested()))
            return
        # Step 3: PostgreSQL refuses a RELEASE in an aborted transaction and keeps the savepoint for the ROLLBACK TO
        # that recovers it; the pipe refuses it before anything is sent, so it keeps the savepoint as well
        is_release = bool(match.group('rel'))
        if is_release and _transaction_aborted(conn):
            raise TransactionAbortedError(
                'An earlier statement aborted the transaction: roll back to a savepoint first.'
            )
        # Step 4: RELEASE / ROLLBACK TO end the target and every later savepoint, newest first. Each leaves the
        # stack before it is ended, so one whose end fails is forgotten, and the older ones stay for finish
        for i in range(len(self._savepoints) - 1, -1, -1):
            if self._savepoints[i][0] == name:
                while len(self._savepoints) > i:
                    savepoint = self._savepoints.pop()[1]
                    try:
                        savepoint.commit() if is_release else savepoint.rollback()
                    except BaseException:
                        # A failed RELEASE leaves SQLAlchemy holding the savepoint as the connection's current one,
                        # which refuses every later statement; a rollback of the now inactive handle sends nothing
                        # and lets go of it (a failed ROLLBACK TO lets go by itself)
                        if is_release:
                            savepoint.rollback()
                        raise
                # Step 5: ROLLBACK TO keeps its target: the savepoint the rollback left in place is released, and the
                # target taken again in its place
                if not is_release:
                    conn.dialect.do_release_savepoint(conn, savepoint._savepoint)
                    self._savepoints.append((name, conn.begin_nested()))
                return
        raise ValueError(f'unknown savepoint: {name}')

    def _join(self, conn: Connection) -> NestedTransaction:
        """Take a savepoint in the pipe's open transaction for the node's own work; caller holds the lock.

        Args:
            conn: The pipe's connection, with the transaction open on it.

        Returns:
            The savepoint.

        Raises:
            TransactionAbortedError: PostgreSQL already aborted the transaction (an earlier statement failed):
                nothing, a savepoint included, runs in it until the caller rolls it back.
        """
        # Step 1: an aborted transaction refuses every statement; the caller is told why in its own words
        if _transaction_aborted(conn):
            raise TransactionAbortedError(
                'An earlier statement failed and aborted the transaction on this pipe: roll it back (or roll back '
                'to a savepoint) before more work runs in it.'
            )
        # Step 2: a savepoint nested in the transaction, and in any savepoint the caller holds open
        return conn.begin_nested()

    def _end_joined(self, conn: Connection, savepoint: NestedTransaction, *, keep: bool) -> None:
        """Release a savepoint taken by ``_join`` to keep its work, or roll back to it and release it to undo it; caller holds the lock.

        A rollback to a savepoint leaves the savepoint in place on every database the nodes reach (PostgreSQL,
        MySQL, SQLite), and SQLAlchemy forgets it once rolled back; the node's own savepoints are released after
        the rollback, so work that joins a long transaction does not pile up one open savepoint per call. A
        savepoint the caller named (``SAVEPOINT x``) never comes here: ``_savepoint`` keeps it re-rollbackable.

        Args:
            conn: The pipe's connection.
            savepoint: The savepoint ``_join`` took.
            keep: True to release it (its work stays in the transaction), False to roll back to it.

        Raises:
            Exception: The release failed; the connection is discarded, and the transaction with it.
        """
        # Step 1: a savepoint already ended (the connection went away under it) has nothing left to end
        if not savepoint.is_active:
            return
        try:
            # Step 2: keep the work, or undo it and everything the block changed on the session's transaction,
            # then let go of the savepoint the rollback left behind (SQLAlchemy keeps its name on the handle)
            if keep:
                savepoint.commit()
            else:
                savepoint.rollback()
                if not conn.invalidated:
                    conn.dialect.do_release_savepoint(conn, savepoint._savepoint)
        except Exception as e:
            # Step 3: the transaction is in a state the pipe cannot tell: the connection goes, and the next call
            # reports the transaction lost (connection()); a release that failed fails the work it was to keep
            warning(f'Could not end a savepoint on this pipe, discarding the connection and its transaction: {e}')
            conn.invalidate()
            if keep:
                raise

    def _raise_if_lost(self, conn: Connection) -> None:
        """Fail the call whose work or cleanup lost the connection, and the pipe's transaction with it; caller holds the lock.

        The pipe's next call reports the loss as well (``connection``), and every call until a new begin says so.

        Args:
            conn: The pipe's connection.

        Raises:
            TransactionNotCommittedError: The connection was invalidated; the database rolled the transaction back.
            TransactionLostError: The same, after work was written in the transaction.
        """
        # An invalidated connection took the transaction with it
        if conn.invalidated:
            raise self._lost_error('The connection to the database was lost while this call ended its work')

    def _lost_error(self, cause: str) -> RuntimeError:
        """Build the error for the pipe's transaction lost with its connection; caller holds the lock.

        It carries ``TRANSACTION_NOT_COMMITTED`` only when nothing was written in the transaction. Once anything was
        (``_may_be_durable``), it says some of it may be in the database and carries no code: the caller must look
        before repeating the work.

        Args:
            cause: How the transaction was lost: the start of the message.

        Returns:
            The error to raise.
        """
        # Step 1: work that may already be in the database, which a retry would repeat
        if self._may_be_durable:
            return TransactionLostError(
                f'{cause}, so the database rolled back what was still open of the transaction on this pipe. Work '
                'sent in it may be in the database already (a statement that commits by itself, such as a COMMIT '
                'sent as SQL or DDL on MySQL, a table that does not roll back, a database without transactions): '
                'check what is in the database before repeating it, then begin again.'
            )
        # Step 2: otherwise the database rolled back all of it
        return TransactionNotCommittedError(
            f'{cause}, so the database rolled back the transaction that was open on this pipe; nothing of it was '
            'committed. Begin again.'
        )

    def _end_implicit(self, conn: Connection) -> None:
        """End what a block began implicitly outside a transaction; a connection that cannot is dropped.

        Args:
            conn: The pipe's connection.
        """
        try:
            # Step 1: an invalidated connection is replaced on the next call
            if conn.invalidated:
                self._drop()
            # Step 2: a read leaves SQLAlchemy's implicit transaction open; it is rolled back
            elif conn.in_transaction():
                conn.rollback()
        except Exception as e:
            # Step 3: a connection that cannot even roll back is of no use to the pipe's next call
            warning(f'Could not end a database transaction on this pipe, discarding the connection: {e}')
            self._drop()

    def _rollback_quietly(self, conn: Connection) -> None:
        """Roll back after a failure without hiding the failure behind a second one.

        Args:
            conn: The pipe's connection.
        """
        try:
            conn.rollback()
        except Exception as e:
            # The failure being raised is what the caller needs; this one only goes to the log
            warning(f'Could not roll back after a failed database call on this pipe: {e}')

    def _drop(self) -> None:
        """Close the connection and forget the transaction; caller holds the lock. Never raises."""
        # Step 1: the pipe forgets the connection first, so a failure below cannot leave it half-held
        conn, self._conn = self._conn, None
        self._trans, self._savepoints = None, []
        if conn is None:
            return
        try:
            # Step 2: SQLAlchemy rolls back an open transaction, then NullPool closes the DBAPI connection
            conn.close()
        except Exception as e:
            # Step 3: a close that failed (a dead socket) still must not leave the DBAPI connection behind
            warning(f'Could not close the database connection of this pipe cleanly, discarding it: {e}')
            try:
                conn.invalidate()
            except Exception:
                pass
