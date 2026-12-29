# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Database API namespace for the RocketRide Python SDK.

Exposes ``client.database.query(...)`` for issuing raw SQL or Cypher directly
against a database pipeline node via the ``execute`` tool function, bypassing
the LLM translation layer that the default ``client.chat(...)`` flow uses.

A statement sent with ``query`` is a standalone tool call: one unit that is
committed when it succeeds. A transaction belongs to one pipe:
``client.database.transaction(...)`` opens a pipe on the control, sends
``begin`` on it, runs each statement as a tool call on that pipe, and ends with
``commit`` or ``rollback`` and the pipe's close.

Usage:
    result = await client.database.query(token=t, sql='SELECT 1 AS one')

    async with await client.database.transaction(token=t, node_id='db_postgres_1') as tx:
        await tx.query(sql='INSERT INTO t (a) VALUES ($1)', params=[42])
    # committed here; rolled back if the block raised; the pipe is closed either way
"""

from __future__ import annotations

import asyncio
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, NoReturn, Optional

from .core.exceptions import PipeException

if TYPE_CHECKING:
    from .client import RocketRideClient


# What every call that still uses a session id is answered with: the server keeps no session and refuses session_id
_SESSIONS_REMOVED = (
    'Database transactions no longer take a session_id: a transaction belongs to the one pipe it began on, and '
    'the server refuses session_id. Open one with client.database.transaction(token=..., node_id=...) and run its '
    'statements with tx.query(sql=...), then await tx.commit() or tx.rollback() (or write "async with await '
    'client.database.transaction(token=...) as tx:", which commits when the block ends and rolls back when it '
    'raises). Outside a transaction, client.database.query() runs one statement that is committed when it succeeds.'
)

# What a call on a transaction that has already ended is answered with
_TRANSACTION_ENDED = (
    'This transaction has ended (committed, rolled back or closed); open another with client.database.transaction().'
)

# What a statement in a transaction with named bind values is answered with: only SQL nodes hold transactions
_POSITIONAL_PARAMS_ONLY = (
    'params in a transaction must be a list or tuple of positional bind values ($1, $2, ...): only SQL nodes hold '
    'transactions, and they take no named parameters.'
)

# The MIME type a transaction's pipe opens with. The pipe carries no data, only tool calls; text is the type the
# sources a pipe opens on (chat, webhook, dropper) take
_TRANSACTION_PIPE_MIME = 'text/plain'

# The code a commit refusal carries only when the transaction wrote nothing, so nothing of it can be in the
# database. Once anything ran in it, every refusal carries none until the next begin: the outcome is unknown
_TRANSACTION_NOT_COMMITTED = 'TRANSACTION_NOT_COMMITTED'

# The code of a call on a pipe the server took back after it sat idle: the call did not run, and the transaction
# the pipe held was rolled back
_PIPE_RECLAIMED = 'PIPE_RECLAIMED'


class DatabaseDialect(str, Enum):
    """
    Underlying database engine a pipeline is connected to.

    Returned by ``client.database.dialect(...)`` so applications can branch on
    dialect-specific behavior (e.g. SQL syntax differences, type coercion) and
    detect when they're talking to a graph DB instead of a relational one.
    ``NEO4J`` and ``ARANGO`` (ArangoDB, a multi-model graph database queried
    with AQL rather than Cypher) are graph databases.
    """

    POSTGRES = 'postgres'
    MYSQL = 'mysql'
    NEO4J = 'neo4j'
    ARANGO = 'arango'


async def _close_quietly(pipe: Any) -> None:
    """
    Close a transaction's pipe without raising.

    It runs where another outcome is already being reported (a commit's
    result, a statement's error), so a failing close must not replace it.

    Args:
        pipe: The transaction's open ``DataPipe``.
    """
    try:
        await pipe.close()
    except Exception:
        # The server already let the pipe go (reaped idle, failed, the connection lost) or refused the close:
        # either way it rolled back what was not committed, and the caller's result or error is the story
        pass


class DatabaseTransaction:
    """
    One database transaction on a pipe of its own.

    Made by :meth:`DatabaseApi.transaction`, which opens the pipe and sends
    ``begin``; the database node holds the transaction on that pipe's
    connection. :meth:`query` runs a statement inside it; :meth:`commit` or
    :meth:`rollback` ends it and closes the pipe; :meth:`close` closes the
    pipe without a commit, which rolls the transaction back.

    Used as an async context manager (``async with await
    client.database.transaction(...) as tx:``) the transaction commits when
    the block ends and rolls back when it raises; the pipe is closed either way.

    A failed statement leaves the transaction open, as the node does: roll
    back, or ``ROLLBACK TO SAVEPOINT <name>`` after a ``SAVEPOINT <name>``,
    before sending more. On PostgreSQL the transaction stays aborted until
    then and ``commit`` is refused.

    A rollback undoes only what the database can roll back. Work a statement
    commits by itself (a COMMIT sent as SQL, DDL on MySQL and MariaDB) and
    writes to a table engine or database without transactions (MySQL's MyISAM,
    ClickHouse) stay committed: no rollback, close or reap undoes them, and a
    rollback still answers ``ok: True``.

    The server reaps a pipe that receives no call for 60 seconds and rolls its
    transaction back. The SDK sends no keepalive: keep a transaction's
    statements together, and do not hold one open across a wait for a person.
    After a reap the next statement or commit fails with the code
    ``PIPE_RECLAIMED`` and the transaction has ended: nothing of it is
    committed but what no rollback undoes (above), and ``rollback()`` answers
    ``ok: True``.
    """

    def __init__(self, pipe: Any, node_id: str) -> None:
        """
        Hold an open pipe on which ``begin`` has been sent.

        Args:
            pipe: The transaction's open ``DataPipe``.
            node_id: The database node every call targets ('' broadcasts).
        """
        self._pipe: Optional[Any] = pipe
        self._node_id = node_id
        # 'open' until commit, rollback or close; 'committed' only after a commit the server confirmed; 'ended'
        # once it ended without a commit (rolled back, closed, reaped idle, or a commit refused with
        # TRANSACTION_NOT_COMMITTED: nothing of it can have been committed); 'unknown' while a commit is unanswered,
        # and after any other commit failure: the server may have committed some or all of it
        self._state = 'open'
        # The PIPE_RECLAIMED error that ended the transaction, until the caller rolls back or closes it: a block that
        # caught it and went on must not end as if its work had been committed
        self._reclaimed: Optional[PipeException] = None
        # Set once the pipe has closed: a rollback of a transaction that ended without a commit waits for it, so a
        # rollback or close still under way is never reported done while the server may still hold the transaction
        self._closed = asyncio.Event()

    @property
    def is_open(self) -> bool:
        """Whether the transaction still takes statements (no commit, rollback or close yet)."""
        return self._state == 'open'

    async def query(self, *, sql: str, params: list | tuple | None = None) -> Dict[str, Any]:
        """
        Run one statement inside the transaction.

        Args:
            sql: Raw SQL statement to execute.
            params: Optional positional values bound to it, as a list or a
                tuple (``[7]`` or ``(7,)`` for ``$1``). Only SQL nodes hold
                transactions and they take no named parameters, so a dict is
                refused before anything is sent; named binds for graph
                (Cypher) nodes go through :meth:`DatabaseApi.query`.

        Returns:
            Dict with ``rows`` and ``affected_rows``.

        Raises:
            ValueError: If ``sql`` is empty or whitespace-only, or ``params`` is
                neither a list nor a tuple.
            RuntimeError: If the transaction has ended.
            PipeException: If the server refuses or fails the statement; the
                transaction stays open for a rollback. With ``code``
                ``PIPE_RECLAIMED`` the pipe was reaped idle and the
                transaction has ended, rolled back.
        """
        # Step 1: the statement, its bind values and the transaction's state, checked before anything is sent; only a
        # SQL node holds a transaction, and it binds positional values only. The annotation names the same two
        # forms; this check holds them for callers no type checker reads
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError('sql must be a non-empty string')
        if params is not None and not isinstance(params, (list, tuple)):
            raise ValueError(_POSITIONAL_PARAMS_ONLY)
        self._require_open()

        # Step 2: the tool input, without a params key when there is nothing to bind
        input_: Dict[str, Any] = {'sql': sql}
        if params:
            input_['params'] = params

        # Step 3: the statement runs on the transaction's pipe, so the node runs it inside the transaction
        try:
            return await self._pipe.tool(tool='execute', node_id=self._node_id, input=input_)
        except PipeException as e:
            # Step 4: the server had taken the pipe back and rolled the transaction back: it has ended
            if e.code == _PIPE_RECLAIMED:
                await self.close()
                self._reclaimed = e
            raise

    async def commit(self) -> Dict[str, Any]:
        """
        Commit the transaction and close its pipe.

        The pipe is closed whatever the commit answers. A refusal carries the
        code ``TRANSACTION_NOT_COMMITTED`` only when the transaction wrote
        nothing (no statement or insert batch ran in it, savepoint statements
        aside), so nothing of it can be in the database, and a later
        ``rollback()`` answers ``ok: True``. So does one after the code
        ``PIPE_RECLAIMED``: the pipe was reaped idle before the commit, which
        never ran (on MySQL a DDL statement in the transaction had already
        committed the work before it). Every other failure (any other
        refusal, the database failing the COMMIT, an answer that never comes)
        leaves the outcome unknown: some or all of it may have been committed,
        and a later ``rollback()`` says so (``ok: False``).

        Returns:
            Dict with ``ok: True`` on success.

        Raises:
            RuntimeError: If the transaction has ended.
            PipeException: If the server refuses or fails the commit. The
                commit surely did not happen only when ``code`` is ``TRANSACTION_NOT_COMMITTED``,
                which a refusal carries only when the transaction wrote
                nothing, or ``PIPE_RECLAIMED``; otherwise the outcome is unknown.
            Exception: Any other failure (``ConnectionError``, a timeout): the outcome is unknown.
        """
        # Step 1: only an open transaction commits
        self._require_open()

        # Step 2: from the moment the commit is sent its outcome is unknown, until the server answers it
        self._state = 'unknown'
        try:
            result = await self._pipe.tool(tool='commit', node_id=self._node_id, input={})
            self._state = 'committed'
            return result
        except PipeException as e:
            # Step 3: only a refusal the server marks as committing nothing of the transaction, or a pipe reaped before
            # the commit reached it, ended it without a commit; any other failure keeps the outcome unknown
            if e.code in (_TRANSACTION_NOT_COMMITTED, _PIPE_RECLAIMED):
                self._state = 'ended'
            if e.code == _PIPE_RECLAIMED:
                self._reclaimed = e
            raise
        finally:
            # Step 4: one pipe per transaction: it closes with the transaction
            await self._release()

    async def rollback(self) -> Dict[str, Any]:
        """
        Roll the transaction back and close its pipe.

        Once the transaction has ended it raises nothing, so a rollback in an
        error handler never replaces the error it handles: it answers
        ``ok: True`` only when the transaction certainly ended without a
        commit (rolled back, closed, reaped idle, or a commit refused with
        ``TRANSACTION_NOT_COMMITTED``), answered once the pipe has closed when
        another rollback or close is still under way; and ``ok: False`` when
        it committed or when a commit's outcome is unknown (any other commit
        failure, or an answer that never came or has not come yet): the server
        may have applied it, so do not repeat its work on ``ok: False``.
        ``ok`` speaks of the transaction's own end only: a rollback cannot undo
        work a statement committed by itself, or writes to a table engine or
        database without transactions (see the class docs), and still answers
        ``ok: True``.

        Returns:
            Dict with ``ok``.

        Raises:
            PipeException: If the server refuses or fails the rollback of an
                open transaction; the pipe is closed, which rolls it back.
                Not for a pipe reaped idle: that is ``ok: True``.
        """
        # Step 0: the caller gives the work up, so the end of the block has nothing left to report
        self._reclaimed = None

        # Step 1: an ended transaction has nothing to roll back: say how it ended instead of raising; only an end
        # known to be without a commit is ok, and only once the pipe has closed, so a rollback or close another
        # caller still has under way is never reported done while the server may hold the transaction
        if self._state != 'open':
            if self._state == 'ended':
                await self._closed.wait()
            return {'ok': self._state == 'ended'}

        # Step 2: roll back, and close the pipe whatever the rollback answers; the close rolls back in any case
        self._state = 'ended'
        try:
            return await self._pipe.tool(tool='rollback', node_id=self._node_id, input={})
        except PipeException as e:
            # The server reaped the idle pipe and rolled the transaction back already
            if e.code == _PIPE_RECLAIMED:
                return {'ok': True}
            raise
        finally:
            await self._release()

    async def close(self) -> None:
        """
        Close the transaction's pipe; a transaction not committed is rolled back by the server.

        Never raises, and does nothing once the pipe is closed.
        """
        # Step 1: closing without a commit ends the transaction: the node rolls it back with the pipe. The caller
        # gives the work up, so the end of the block has nothing left to report
        self._reclaimed = None
        if self._state == 'open':
            self._state = 'ended'

        # Step 2: let the pipe go
        await self._release()

    async def __aenter__(self) -> 'DatabaseTransaction':
        """Enter the block; the transaction is already begun."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> bool:
        """
        Commit when the block ends, roll back when it raises; the pipe is closed either way.

        Returns:
            False: an error the block raised is never swallowed.

        Raises:
            PipeException: The block ended normally, but the commit failed, or
                the block caught a ``PIPE_RECLAIMED`` and neither rolled back
                nor closed: its statements were rolled back, so that error is
                raised again.
        """
        # Step 1: the block finished: commit what it did, unless it already committed, rolled back or closed
        if exc_type is None:
            if self._state == 'open':
                await self.commit()
            elif self._reclaimed is not None:
                raise self._reclaimed
            return False

        # Step 2: the block raised: roll back; a rollback that fails (the connection was lost) must not replace the
        # block's error, and closing the pipe rolls back in any case
        try:
            await self.rollback()
        except Exception:
            await self.close()
        return False

    def _require_open(self) -> None:
        """
        Refuse a call on a transaction that has ended.

        Raises:
            RuntimeError: The transaction was committed, rolled back or closed.
        """
        if self._state != 'open':
            raise RuntimeError(_TRANSACTION_ENDED)

    async def _release(self) -> None:
        """Close the pipe once; later calls find nothing to close. The call that closes it sets ``_closed``."""
        # Step 1: the handle forgets the pipe first, so a close that fails cannot be retried into a second close
        pipe, self._pipe = self._pipe, None

        # Step 2: the pipe is closed, whatever its close answered (or the close was cut short), and a rollback
        # waiting for the end may say so
        if pipe is not None:
            try:
                await _close_quietly(pipe)
            finally:
                self._closed.set()


class DatabaseApi:
    """
    Direct database-query namespace on RocketRideClient.

    Accessed via ``client.database`` -- not instantiated directly. Statements
    submitted through this namespace bypass the LLM translation layer and
    safety checks, so the caller is responsible for the SQL/Cypher they pass.
    """

    def __init__(self, client: 'RocketRideClient') -> None:
        """
        Bind the namespace to its client.

        Args:
            client: The connected client every call goes through.
        """
        self._client = client

    async def query(
        self,
        *,
        token: str,
        sql: str,
        node_id: str = '',
        session_id: str = '',
        params: list | dict | None = None,
    ) -> Dict[str, Any]:
        """
        Execute a raw SQL or Cypher statement against a database pipeline node.

        Invokes the ``execute`` tool function on the target database node as a
        standalone tool call, bypassing LLM translation and SQL safety checks.
        The statement is committed when it succeeds and rolled back when it
        fails. To run statements inside one transaction, use
        :meth:`transaction`.

        Args:
            token: Pipeline token for authentication and resource access.
            sql: Raw SQL or Cypher statement to execute.
            node_id: Target database node ID.  When empty the call broadcasts
                to all tool-lane nodes; the first database node handles it.
            session_id: Removed. Transactions no longer have a session id: a
                non-empty value raises ``ValueError`` naming
                :meth:`transaction`.
            params: Optional parameters bound to the statement: a positional
                list for SQL nodes (e.g. ``[1, 'foo']`` for ``$1``, ``$2``), or a
                dict keyed by placeholder name for graph (Cypher) nodes (e.g.
                ``{'rows': [...]}`` for ``UNWIND $rows``).

        Returns:
            Dict with ``rows`` (list of row dicts) and ``affected_rows`` (int).
            ``graph_falkordb`` adds ``truncated: True`` when it saved a write but
            cut its rows, at ``max_execute_rows`` or at the server's
            ``RESULTSET_SIZE``.

        Raises:
            ValueError: If ``token`` or ``sql`` is empty or whitespace-only, or
                a ``session_id`` is given.
            RuntimeError: If the server signals failure.
        """
        # Step 1: the removed session id is refused here, before the server refuses it with less to go on
        if session_id:
            raise ValueError(_SESSIONS_REMOVED)

        # Step 2: the arguments the statement needs
        if not isinstance(token, str) or not token.strip():
            raise ValueError('token must be a non-empty string')
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError('sql must be a non-empty string')

        # Step 3: the tool input, without a params key when there is nothing to bind
        input_: Dict[str, Any] = {'sql': sql}
        if params:
            input_['params'] = params

        # Step 4: a standalone tool call: its own binding, one committed unit
        return await self._client.tool(
            token=token,
            tool='execute',
            node_id=node_id,
            input=input_,
        )

    async def transaction(self, *, token: str, node_id: str = '') -> DatabaseTransaction:
        """
        Begin a database transaction on a pipe of its own.

        Opens a pipe on the control ``token`` names and sends ``begin`` on it;
        the returned :class:`DatabaseTransaction` runs its statements on that
        pipe and closes it when the transaction ends. A refused ``begin``
        closes the pipe before the error is raised.

        Args:
            token: Pipeline token (control id or address) for the pipe.
            node_id: Target database node ID.  When empty, ``begin`` broadcasts
                to the pipe's tool-lane nodes and the first database node takes
                it; the transaction's later calls go to the node that answered
                (``begin`` names it), so no other node with an ``execute`` tool
                runs a statement outside the transaction. A server whose
                ``begin`` names no node leaves them broadcast: pin it then when
                the pipeline has more than one node with an ``execute`` tool.

        Returns:
            The begun transaction; an async context manager that commits when
            its block ends and rolls back when it raises.

        Raises:
            ValueError: If ``token`` is empty or whitespace-only.
            PipeException: If the pipe cannot be opened or ``begin`` is refused
                (e.g. the node does not allow raw SQL).
        """
        # Step 1: the control to open the pipe on
        if not isinstance(token, str) or not token.strip():
            raise ValueError('token must be a non-empty string')

        # Step 2: the transaction's own pipe: the node keeps the database connection and the transaction on it
        pipe = await self._client.pipe(token, mime_type=_TRANSACTION_PIPE_MIME)
        await pipe.open()

        # Step 3: begin on that pipe; a refused begin must not leave the pipe held until the server reaps it
        try:
            began = await pipe.tool(tool='begin', node_id=node_id, input={})
        except BaseException:
            await _close_quietly(pipe)
            raise

        # Step 4: every later call of the transaction goes to the node that holds it: the one asked, else the one
        # begin names, so a broadcast never lands a statement on another node outside the transaction
        held_by = began.get('nodeId') if isinstance(began, dict) else None
        return DatabaseTransaction(pipe, node_id or (held_by if isinstance(held_by, str) else ''))

    async def begin_transaction(self, *, token: str, node_id: str = '') -> NoReturn:
        """
        Removed: a transaction is no longer a session id.

        Always raises: the server keeps no session to begin. Use
        :meth:`transaction`, which returns the transaction itself.

        Args:
            token: Ignored.
            node_id: Ignored.

        Raises:
            ValueError: Always, naming :meth:`transaction`.
        """
        raise ValueError(_SESSIONS_REMOVED)

    async def commit(self, *, token: str, session_id: str, node_id: str = '') -> NoReturn:
        """
        Removed: commit the transaction itself with ``tx.commit()``.

        Always raises: a session id names no transaction any more.

        Args:
            token: Ignored.
            session_id: Ignored.
            node_id: Ignored.

        Raises:
            ValueError: Always, naming :meth:`transaction`.
        """
        raise ValueError(_SESSIONS_REMOVED)

    async def rollback(self, *, token: str, session_id: str, node_id: str = '') -> NoReturn:
        """
        Removed: roll the transaction itself back with ``tx.rollback()``.

        Always raises: a session id names no transaction any more.

        Args:
            token: Ignored.
            session_id: Ignored.
            node_id: Ignored.

        Raises:
            ValueError: Always, naming :meth:`transaction`.
        """
        raise ValueError(_SESSIONS_REMOVED)

    async def dialect(self, *, token: str, node_id: str = '') -> DatabaseDialect:
        """
        Discover the underlying database engine for a pipeline node.

        Invokes the ``dialect`` tool function on the target database node.

        Args:
            token: Pipeline token for authentication and resource access.
            node_id: Target database node ID.  When empty the call broadcasts
                to all tool-lane nodes; the first database node handles it.

        Returns:
            DatabaseDialect: The dialect reported by the node.

        Raises:
            ValueError: If ``token`` is empty/whitespace or the response is not
                a recognized dialect. A node that names a database this enum does
                not list is refused with a message that points to :meth:`dialect_name`.
            RuntimeError: If the server signals failure.
        """
        dialect_str = await self._ask_dialect(token, node_id)
        if not dialect_str:
            raise ValueError('Pipeline returned no dialect; is the endpoint a database node?')

        try:
            return DatabaseDialect(dialect_str)
        except ValueError:
            # A database this enum does not list; dialect_name() returns its identifier as the node wrote it
            raise ValueError(
                f'Unexpected dialect response from pipeline: {dialect_str!r}; call dialect_name() for the '
                'identifier of a database DatabaseDialect does not list'
            ) from None

    async def dialect_name(self, *, token: str, node_id: str = '') -> str:
        """
        The database a pipeline node reports, as the node names it.

        Invokes the same ``dialect`` tool function as :meth:`dialect`, but returns the
        node's identifier as a plain string rather than a :class:`DatabaseDialect`:
        ``'postgres'``, ``'mysql'``, ``'neo4j'``, ``'arango'``, or whatever identifier a
        later database node reports.

        Args:
            token: Pipeline token for authentication and resource access.
            node_id: Target database node ID.  When empty the call broadcasts
                to all tool-lane nodes; the first database node handles it.

        Returns:
            str: The identifier the node reported.

        Raises:
            ValueError: If ``token`` is empty/whitespace, or the node answered no
                identifier (an empty or non-string ``dialect``, as from a node that is
                not a database).
            RuntimeError: If the server signals failure.
        """
        name = await self._ask_dialect(token, node_id)
        if not name:
            raise ValueError('Pipeline returned no dialect; is the endpoint a database node?')
        return name

    async def _ask_dialect(self, token: str, node_id: str) -> str:
        """
        Call the node's ``dialect`` tool after checking the token, and return its identifier.

        Args:
            token: Pipeline token for authentication and resource access.
            node_id: Target database node ID, or empty to broadcast.

        Returns:
            The identifier the node answered, or ``''`` when it answered none: no
            ``dialect``, an empty or blank one, or one that is not a string.

        Raises:
            ValueError: If ``token`` is empty/whitespace.
        """
        if not isinstance(token, str) or not token.strip():
            raise ValueError('token must be a non-empty string')

        result = await self._client.tool(
            token=token,
            tool='dialect',
            node_id=node_id,
        )

        answer = result.get('dialect') if isinstance(result, dict) else None
        return answer if isinstance(answer, str) and answer.strip() else ''
