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
Unit tests for DatabaseApi: standalone statements, and transactions on a pipe.

A fake client records the standalone tool calls it is sent (``client.tool``)
and every pipe it opens (``client.pipe``); each fake pipe records the tool
calls sent on it and whether it was closed, so the tests assert the exact wire
payloads and that every transaction's pipe is closed on every path, without a
live server.
"""

import asyncio
import contextlib

import pytest

from rocketride.core.exceptions import PipeException
from rocketride.database import DatabaseApi, DatabaseDialect, DatabaseTransaction


# =========================================================================
# FAKES
# =========================================================================


class FakePipe:
    """A data pipe that records the tool calls sent on it and its open and close."""

    def __init__(self, token, mime_type, fail=None, begin_node=None):
        """
        Remember what the pipe was made for.

        Args:
            token: The token the pipe was made on.
            mime_type: The MIME type it opens with.
            fail: ``{tool: exception}``: tools whose call raises the exception.
            begin_node: The node id ``begin`` answers with, as a server that names it does; None for none.
        """
        self.token = token
        self.mime_type = mime_type
        self.tool_calls = []
        self.opened = False
        self.closes = 0
        self._fail = fail or {}
        self._begin_node = begin_node

    async def open(self):
        """Record the open."""
        self.opened = True
        return self

    async def tool(self, *, tool, node_id='', input=None):
        """Record one tool call on the pipe; raise for a tool set to fail, else answer as the node does."""
        # Step 1: every call is recorded, a failing one too
        self.tool_calls.append({'tool': tool, 'node_id': node_id, 'input': input})
        if tool in self._fail:
            raise self._fail[tool]

        # Step 2: a statement answers rows; begin (naming its node when set), commit and rollback answer ok
        if tool == 'execute':
            return {'rows': [{'n': 1}], 'affected_rows': 0}
        if tool == 'begin' and self._begin_node is not None:
            return {'ok': True, 'nodeId': self._begin_node}
        return {'ok': True}

    async def close(self):
        """Record the close."""
        self.closes += 1
        return {}

    @property
    def tools(self):
        """The names of the tools called on the pipe, in order."""
        return [call['tool'] for call in self.tool_calls]


class FakeClient:
    """A client whose standalone tool calls and pipes are recorded."""

    def __init__(self, return_value=None, fail=None, begin_node=None):
        """
        Set what the fakes answer.

        Args:
            return_value: What a standalone tool call returns.
            fail: Passed to every pipe made (``{tool: exception}``).
            begin_node: Passed to every pipe made: the node id its ``begin`` names.
        """
        self.calls = []
        self.pipes = []
        self._return_value = return_value or {}
        self._fail = fail
        self._begin_node = begin_node

    async def tool(self, **kwargs):
        """Record a standalone tool call and return the stub value."""
        self.calls.append(kwargs)
        return self._return_value

    async def pipe(self, token, objinfo=None, mime_type=None, **kwargs):
        """Make and record a pipe."""
        pipe = FakePipe(token, mime_type, fail=self._fail, begin_node=self._begin_node)
        self.pipes.append(pipe)
        return pipe

    @property
    def last_call(self):
        """Return the most recent standalone call's kwargs."""
        return self.calls[-1]


# =========================================================================
# HELPERS
# =========================================================================

TOKEN = 'acme.docBrain.parsePDF'
SESSION_ID = 'sess_abc123'


def make_api(return_value=None, fail=None, begin_node=None):
    """Create a DatabaseApi backed by a FakeClient."""
    fake = FakeClient(return_value=return_value, fail=fail, begin_node=begin_node)
    return DatabaseApi(fake), fake


# =========================================================================
# query: one standalone statement, no pipe
# =========================================================================


class TestQuery:
    """Tests for DatabaseApi.query, a standalone tool call."""

    @pytest.mark.asyncio
    async def test_plain_query_sends_only_sql_in_input(self):
        """Query without params sends input={'sql': ...} with no extra keys."""
        api, fake = make_api()
        await api.query(token=TOKEN, sql='SELECT 1')
        assert fake.last_call['input'] == {'sql': 'SELECT 1'}
        assert fake.last_call['tool'] == 'execute'

    @pytest.mark.asyncio
    async def test_a_query_outside_a_transaction_opens_no_pipe(self):
        """A standalone statement is one tool call: no pipe is opened for it."""
        api, fake = make_api()
        await api.query(token=TOKEN, sql='SELECT 1', node_id='db_node_1')
        assert fake.pipes == []
        assert fake.last_call['token'] == TOKEN
        assert fake.last_call['node_id'] == 'db_node_1'

    @pytest.mark.asyncio
    async def test_query_with_params_includes_them(self):
        """Query with params adds params to the input dict."""
        api, fake = make_api()
        await api.query(token=TOKEN, sql='SELECT $1', params=[42])
        assert fake.last_call['input'] == {'sql': 'SELECT $1', 'params': [42]}

    @pytest.mark.asyncio
    async def test_query_with_named_params_for_graph_nodes(self):
        """Query with a dict of named params (graph / Cypher nodes) forwards it as-is."""
        api, fake = make_api()
        rows = [{'id': 1, 'name': 'a "b"'}]
        await api.query(token=TOKEN, sql='UNWIND $rows AS r CREATE (:Item {id: r.id})', params={'rows': rows})
        assert fake.last_call['input'] == {
            'sql': 'UNWIND $rows AS r CREATE (:Item {id: r.id})',
            'params': {'rows': rows},
        }

    @pytest.mark.asyncio
    async def test_empty_session_id_is_no_session_id(self):
        """Query with session_id='' runs as a standalone statement and sends no session_id."""
        api, fake = make_api()
        await api.query(token=TOKEN, sql='SELECT 1', session_id='')
        assert 'session_id' not in fake.last_call['input']

    @pytest.mark.asyncio
    async def test_none_params_not_included_in_input(self):
        """Query with params=None (falsy) does not add params to input."""
        api, fake = make_api()
        await api.query(token=TOKEN, sql='SELECT 1', params=None)
        assert 'params' not in fake.last_call['input']


# =========================================================================
# dialect: which engine a database node is
# =========================================================================


class TestDialect:
    """Tests for DatabaseApi.dialect, a standalone ``dialect`` tool call."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'reported, member',
        [('postgres', 'POSTGRES'), ('mysql', 'MYSQL'), ('neo4j', 'NEO4J'), ('arango', 'ARANGO')],
    )
    async def test_the_reported_dialect_maps_to_its_member(self, reported, member):
        """Before: 'arango' raised ValueError (no member had that value), so the ArangoDB node could not be named."""
        api, fake = make_api(return_value={'dialect': reported})
        # The member is looked up by name after the call, so only the arango case fails on an enum without it
        assert await api.dialect(token=TOKEN, node_id='db_node_1') is DatabaseDialect[member]
        assert fake.last_call == {'token': TOKEN, 'tool': 'dialect', 'node_id': 'db_node_1'}

    @pytest.mark.asyncio
    async def test_an_unknown_dialect_is_refused_pointing_to_dialect_name(self):
        """A dialect no member names is refused rather than passed through, and the refusal names dialect_name()."""
        api, _fake = make_api(return_value={'dialect': 'oracle'})
        with pytest.raises(ValueError, match=r'call dialect_name\(\)'):
            await api.dialect(token=TOKEN)


class TestDialectName:
    """Tests for DatabaseApi.dialect_name: the node's identifier as a plain string."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize('reported', ['postgres', 'mysql', 'neo4j', 'arango'])
    async def test_the_reported_identifier_is_returned_as_written(self, reported):
        """Each identifier a database node reports comes back as that string, on the same dialect call."""
        api, fake = make_api(return_value={'dialect': reported})
        name = await api.dialect_name(token=TOKEN, node_id='db_node_1')
        assert name == reported and type(name) is str
        assert fake.last_call == {'token': TOKEN, 'tool': 'dialect', 'node_id': 'db_node_1'}

    @pytest.mark.asyncio
    async def test_an_identifier_no_member_names_is_passed_through(self):
        """A database a later node reports is returned, not refused."""
        api, _fake = make_api(return_value={'dialect': 'cockroach'})
        assert await api.dialect_name(token=TOKEN) == 'cockroach'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('answer', [{'dialect': ''}, {'dialect': '   '}, {'dialect': 7}, {'rows': []}, None])
    async def test_an_answer_with_no_identifier_is_refused(self, answer):
        """An empty, blank or non-string identifier, or none at all, says the endpoint may not be a database node."""
        api, _fake = make_api(return_value=answer)
        with pytest.raises(ValueError, match='database node'):
            await api.dialect_name(token=TOKEN)

    @pytest.mark.asyncio
    async def test_an_empty_token_is_refused_before_any_call(self):
        """The token is checked first, so nothing is sent."""
        api, fake = make_api(return_value={'dialect': 'arango'})
        with pytest.raises(ValueError, match='token'):
            await api.dialect_name(token=' ')
        assert fake.calls == []

    @pytest.mark.asyncio
    async def test_no_dialect_is_refused_naming_a_database_node(self):
        """An answer without a dialect says the endpoint may not be a database node."""
        api, _fake = make_api(return_value={'rows': []})
        with pytest.raises(ValueError, match='database node'):
            await api.dialect(token=TOKEN)


# =========================================================================
# The removed session API: refused client-side with the new way named
# =========================================================================


class TestSessionIdRefused:
    """Every call that still uses a session id is refused before anything is sent."""

    @pytest.mark.asyncio
    async def test_query_with_a_session_id_is_refused(self):
        """A query carrying a session_id raises ValueError naming transaction(), and sends nothing."""
        api, fake = make_api()
        with pytest.raises(ValueError, match=r'session_id.*client\.database\.transaction'):
            await api.query(token=TOKEN, sql='SELECT 1', session_id=SESSION_ID)
        assert fake.calls == [] and fake.pipes == []

    @pytest.mark.asyncio
    async def test_begin_transaction_is_refused(self):
        """begin_transaction raises ValueError naming transaction(), and opens nothing."""
        api, fake = make_api()
        with pytest.raises(ValueError, match=r'client\.database\.transaction'):
            await api.begin_transaction(token=TOKEN, node_id='db_node_1')
        assert fake.calls == [] and fake.pipes == []

    @pytest.mark.asyncio
    async def test_commit_with_a_session_id_is_refused(self):
        """commit(session_id=...) raises ValueError naming tx.commit(), and sends nothing."""
        api, fake = make_api()
        with pytest.raises(ValueError, match=r'tx\.commit\(\)'):
            await api.commit(token=TOKEN, session_id=SESSION_ID)
        assert fake.calls == [] and fake.pipes == []

    @pytest.mark.asyncio
    async def test_rollback_with_a_session_id_is_refused(self):
        """rollback(session_id=...) raises ValueError naming tx.rollback(), and sends nothing."""
        api, fake = make_api()
        with pytest.raises(ValueError, match=r'tx\.rollback\(\)'):
            await api.rollback(token=TOKEN, session_id=SESSION_ID)
        assert fake.calls == [] and fake.pipes == []


# =========================================================================
# transaction(): one pipe, begin, statements, commit or rollback, close
# =========================================================================


class TestTransaction:
    """Tests for DatabaseApi.transaction and DatabaseTransaction."""

    @pytest.mark.asyncio
    async def test_begin_and_commit_run_on_one_pipe_that_is_then_closed(self):
        """begin, the statement and commit are tool calls on the transaction's one pipe, closed after the commit."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN, node_id='db_node_1')
        assert isinstance(tx, DatabaseTransaction) and tx.is_open
        result = await tx.query(sql='INSERT INTO t (a) VALUES ($1)', params=[42])
        assert result == {'rows': [{'n': 1}], 'affected_rows': 0}
        assert await tx.commit() == {'ok': True}

        # One pipe, opened on the token as text, carrying all three calls, closed once; no standalone call
        assert len(fake.pipes) == 1
        pipe = fake.pipes[0]
        assert pipe.token == TOKEN and pipe.mime_type == 'text/plain' and pipe.opened
        assert pipe.tools == ['begin', 'execute', 'commit']
        assert all(call['node_id'] == 'db_node_1' for call in pipe.tool_calls)
        assert pipe.tool_calls[1]['input'] == {'sql': 'INSERT INTO t (a) VALUES ($1)', 'params': [42]}
        assert pipe.closes == 1
        assert fake.calls == []
        assert not tx.is_open

    @pytest.mark.asyncio
    async def test_begin_commit_and_rollback_send_no_session_id(self):
        """begin, commit and rollback each send an empty input, in a committed and a rolled-back transaction alike."""
        # One transaction committed, another rolled back, each on its own pipe
        api, fake = make_api()
        committed = await api.transaction(token=TOKEN)
        await committed.commit()
        rolled_back = await api.transaction(token=TOKEN)
        await rolled_back.rollback()
        assert [(call['tool'], call['input']) for call in fake.pipes[0].tool_calls] == [('begin', {}), ('commit', {})]
        assert [(call['tool'], call['input']) for call in fake.pipes[1].tool_calls] == [('begin', {}), ('rollback', {})]

    @pytest.mark.asyncio
    async def test_rollback_closes_the_pipe(self):
        """A rollback is sent on the pipe, which is then closed."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        assert await tx.rollback() == {'ok': True}
        assert fake.pipes[0].tools == ['begin', 'rollback']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    async def test_async_with_commits_when_the_block_ends(self):
        """A block that finishes commits, then the pipe is closed."""
        api, fake = make_api()
        async with await api.transaction(token=TOKEN) as tx:
            await tx.query(sql='INSERT INTO t VALUES (1)')
        assert fake.pipes[0].tools == ['begin', 'execute', 'commit']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    async def test_an_error_in_a_statement_rolls_back_and_closes(self):
        """A statement that fails inside the block rolls the transaction back, closes the pipe and re-raises."""
        api, fake = make_api(fail={'execute': RuntimeError('duplicate key value')})
        with pytest.raises(RuntimeError, match='duplicate key value'):
            async with await api.transaction(token=TOKEN) as tx:
                await tx.query(sql='INSERT INTO t VALUES (1)')
        assert fake.pipes[0].tools == ['begin', 'execute', 'rollback']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    async def test_a_failing_rollback_does_not_replace_the_blocks_error(self):
        """A reaped pipe's rollback fails; the block's own error is what the caller gets, and the pipe is closed."""
        api, fake = make_api(fail={'rollback': RuntimeError('Pipe 3 is not open')})
        with pytest.raises(ValueError, match='the block failed'):
            async with await api.transaction(token=TOKEN):
                raise ValueError('the block failed')
        assert fake.pipes[0].tools == ['begin', 'rollback']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    async def test_a_refused_begin_closes_the_pipe(self):
        """A begin the node refuses closes the pipe before the error is raised."""
        api, fake = make_api(fail={'begin': RuntimeError('execute tool is disabled for this node')})
        with pytest.raises(RuntimeError, match='execute tool is disabled'):
            await api.transaction(token=TOKEN)
        assert fake.pipes[0].tools == ['begin']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    async def test_a_commit_refused_before_the_database_applied_it_ends_the_transaction(self):
        """A refusal the server codes TRANSACTION_NOT_COMMITTED closes the pipe; a later rollback answers ok True."""
        # The server answers the commit with a refusal it made before COMMIT reached the database
        refused = PipeException(
            {'message': 'commit refused: an earlier statement failed', 'code': 'TRANSACTION_NOT_COMMITTED'}
        )
        api, fake = make_api(fail={'commit': refused})
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(PipeException, match='commit refused'):
            await tx.commit()
        assert fake.pipes[0].closes == 1
        assert await tx.rollback() == {'ok': True}
        assert fake.pipes[0].tools == ['begin', 'commit']

    @pytest.mark.asyncio
    @pytest.mark.parametrize('call', ['execute', 'commit', 'rollback'])
    async def test_a_transaction_whose_idle_pipe_was_reaped_ended_rolled_back(self, call):
        """The first call after a reap finds PIPE_RECLAIMED: the transaction is over, and a rollback answers ok True."""
        reaped = PipeException({'message': 'Tool pipe with id 1 not found', 'code': 'PIPE_RECLAIMED'})
        api, fake = make_api(fail={call: reaped})
        tx = await api.transaction(token=TOKEN)
        if call != 'rollback':
            with pytest.raises(PipeException, match='not found'):
                await (tx.query(sql='select 1') if call == 'execute' else tx.commit())
            assert tx.is_open is False
        assert await tx.rollback() == {'ok': True}
        assert tx.is_open is False
        assert fake.pipes[0].tools == ['begin', call]
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize('call', ['execute', 'commit'])
    async def test_a_block_that_swallows_the_reclaim_raises_it_at_its_end(self, call):
        """The block's earlier statements were rolled back, so a clean exit must not read as a commit."""
        reaped = PipeException({'message': 'Tool pipe with id 1 not found', 'code': 'PIPE_RECLAIMED'})
        api, fake = make_api(fail={call: reaped})
        after = []
        with pytest.raises(PipeException) as raised:
            async with await api.transaction(token=TOKEN) as tx:
                with contextlib.suppress(PipeException):
                    await (tx.query(sql='select 1') if call == 'execute' else tx.commit())
                after.append('went on')
        assert raised.value.code == 'PIPE_RECLAIMED'
        assert after == ['went on']
        assert fake.pipes[0].tools == ['begin', call]
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize('end', ['rollback', 'close'])
    async def test_a_block_that_gives_a_reclaimed_transaction_up_ends_quietly(self, end):
        """The block rolled back or closed after the reclaim: it knows its work is gone, and nothing is raised."""
        reaped = PipeException({'message': 'Tool pipe with id 1 not found', 'code': 'PIPE_RECLAIMED'})
        api, fake = make_api(fail={'execute': reaped})
        async with await api.transaction(token=TOKEN) as tx:
            with pytest.raises(PipeException):
                await tx.query(sql='select 1')
            await getattr(tx, end)()
        assert fake.pipes[0].tools == ['begin', 'execute']
        assert fake.pipes[0].closes == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize('code', [None, 'TASK_ENGINE_UNAVAILABLE'])
    async def test_any_other_commit_failure_the_server_reports_leaves_the_outcome_unknown(self, code):
        """The database failed the COMMIT itself (or the server failed it): it may have been applied, so ok False."""
        # A commit failure the server reports without the not-committed code: a lost acknowledgement looks like this
        packet = {'message': 'commit failed: server closed the connection unexpectedly'}
        if code is not None:
            packet['code'] = code
        api, fake = make_api(fail={'commit': PipeException(packet)})
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(PipeException, match='commit failed'):
            await tx.commit()

        # The pipe is closed, and the rollback says the commit may have been applied, sending nothing
        assert fake.pipes[0].closes == 1
        assert await tx.rollback() == {'ok': False}
        assert fake.pipes[0].tools == ['begin', 'commit']

    @pytest.mark.asyncio
    async def test_a_commit_whose_answer_never_came_is_never_reported_as_not_committed(self):
        """The connection drops during the commit: the server may have applied it, so rollback answers ok False."""
        # The commit's answer never arrives: a transport failure, not a refusal
        api, fake = make_api(fail={'commit': ConnectionError('connection lost')})
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(ConnectionError):
            await tx.commit()
        assert fake.pipes[0].closes == 1
        assert await tx.rollback() == {'ok': False}
        assert fake.pipes[0].tools == ['begin', 'commit']

    @pytest.mark.asyncio
    async def test_a_rollback_while_the_commit_awaits_its_answer_does_not_say_nothing_was_committed(self):
        """Another task's rollback during the commit's wait answers ok False without a call; the commit then completes."""
        # A transaction whose commit answer is held until released
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        answered = asyncio.Event()
        pipe = fake.pipes[0]
        answer = pipe.tool

        async def slow_commit(*, tool, node_id='', input=None):
            """The commit's answer arrives only once released."""
            if tool == 'commit':
                await answered.wait()
            return await answer(tool=tool, node_id=node_id, input=input)

        # The commit waits for its answer while the rollback runs; then the answer comes
        pipe.tool = slow_commit
        commit = asyncio.ensure_future(tx.commit())
        await asyncio.sleep(0)
        assert await tx.rollback() == {'ok': False}
        answered.set()
        assert await commit == {'ok': True}
        assert await tx.rollback() == {'ok': False}
        assert pipe.tools == ['begin', 'commit']

    @pytest.mark.asyncio
    async def test_a_rollback_while_another_rollback_awaits_its_answer_waits_for_it(self):
        """A second rollback says the transaction ended only once the first is answered and the pipe closed."""
        # A transaction whose rollback answer is held until released
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        answered = asyncio.Event()
        pipe = fake.pipes[0]
        answer = pipe.tool

        async def slow_rollback(*, tool, node_id='', input=None):
            """The rollback's answer arrives only once released."""
            if tool == 'rollback':
                await answered.wait()
            return await answer(tool=tool, node_id=node_id, input=input)

        # The first rollback waits for its answer; the second, called meanwhile, has not finished
        pipe.tool = slow_rollback
        first = asyncio.ensure_future(tx.rollback())
        await asyncio.sleep(0)
        second = asyncio.ensure_future(tx.rollback())
        for _ in range(5):
            await asyncio.sleep(0)
        assert not second.done()

        # Once the first is answered and the pipe closed, both say it ended without a commit; one rollback was sent
        answered.set()
        assert await first == {'ok': True}
        assert await second == {'ok': True}
        assert pipe.tools == ['begin', 'rollback']
        assert pipe.closes == 1

    @pytest.mark.asyncio
    async def test_a_rollback_while_a_close_is_under_way_waits_for_the_close(self):
        """A rollback called while the pipe is closing says the transaction ended only once the pipe has closed."""
        # A transaction whose pipe close is held until released
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        released = asyncio.Event()
        pipe = fake.pipes[0]
        close = pipe.close

        async def slow_close():
            """The pipe closes only once released."""
            await released.wait()
            return await close()

        # The close is under way; the rollback, called meanwhile, has not finished
        pipe.close = slow_close
        closing = asyncio.ensure_future(tx.close())
        await asyncio.sleep(0)
        rollback = asyncio.ensure_future(tx.rollback())
        for _ in range(5):
            await asyncio.sleep(0)
        assert not rollback.done()

        # Once the pipe has closed, the rollback says it ended without a commit, sending nothing
        released.set()
        await closing
        assert await rollback == {'ok': True}
        assert pipe.tools == ['begin']
        assert pipe.closes == 1

    @pytest.mark.asyncio
    async def test_named_params_are_refused_before_anything_is_sent(self):
        """Only SQL nodes hold transactions and they bind positionally: a dict of params raises, a list or tuple binds."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(ValueError, match='positional bind values'):
            await tx.query(sql='SELECT :id', params={'id': 7})
        assert fake.pipes[0].tools == ['begin']

        # Positional values still bind, as a list or a tuple (the two forms the annotation names), and the
        # transaction is still open
        await tx.query(sql='SELECT $1', params=[7])
        await tx.query(sql='SELECT $1, $2', params=(7, 8))
        assert fake.pipes[0].tool_calls[1]['input'] == {'sql': 'SELECT $1', 'params': [7]}
        assert fake.pipes[0].tool_calls[2]['input'] == {'sql': 'SELECT $1, $2', 'params': (7, 8)}
        assert tx.is_open
        await tx.close()

    @pytest.mark.asyncio
    async def test_a_transaction_without_a_node_goes_to_the_node_that_took_begin(self):
        """A begin sent to no node names the node that took it; every later call of the transaction targets that node."""
        # A server whose begin names its node, and a transaction opened without one
        api, fake = make_api(begin_node='db_postgres_1')
        tx = await api.transaction(token=TOKEN)
        await tx.query(sql='SELECT 1')
        await tx.commit()
        assert [(call['tool'], call['node_id']) for call in fake.pipes[0].tool_calls] == [
            ('begin', ''),
            ('execute', 'db_postgres_1'),
            ('commit', 'db_postgres_1'),
        ]

    @pytest.mark.asyncio
    async def test_a_node_the_caller_named_is_kept_whatever_begin_names(self):
        """A pinned node stays the target; a server that names no node leaves an unpinned transaction broadcast."""
        # A pinned transaction on a server that names a node, and an unpinned one on a server that names none
        api, fake = make_api(begin_node='db_postgres_1')
        pinned = await api.transaction(token=TOKEN, node_id='db_mysql_1')
        await pinned.query(sql='SELECT 1')
        api, fake_unnamed = make_api()
        unnamed = await api.transaction(token=TOKEN)
        await unnamed.query(sql='SELECT 1')
        assert [call['node_id'] for call in fake.pipes[0].tool_calls] == ['db_mysql_1', 'db_mysql_1']
        assert [call['node_id'] for call in fake_unnamed.pipes[0].tool_calls] == ['', '']

    @pytest.mark.asyncio
    async def test_close_without_commit_sends_nothing_and_closes_the_pipe(self):
        """close() ends the transaction by closing the pipe alone (the server rolls it back); it is idempotent."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        await tx.close()
        await tx.close()
        assert fake.pipes[0].tools == ['begin']
        assert fake.pipes[0].closes == 1
        assert not tx.is_open

    @pytest.mark.asyncio
    async def test_an_ended_transaction_refuses_statements_and_a_second_commit(self):
        """After commit, query and commit raise RuntimeError; rollback answers ok False (it committed)."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        await tx.commit()
        with pytest.raises(RuntimeError, match='has ended'):
            await tx.query(sql='SELECT 1')
        with pytest.raises(RuntimeError, match='has ended'):
            await tx.commit()
        assert await tx.rollback() == {'ok': False}
        assert fake.pipes[0].tools == ['begin', 'commit']

    @pytest.mark.asyncio
    async def test_each_transaction_has_a_pipe_of_its_own(self):
        """Two transactions open two pipes; a standalone query between them opens none."""
        api, fake = make_api()
        async with await api.transaction(token=TOKEN):
            pass
        await api.query(token=TOKEN, sql='SELECT 1')
        async with await api.transaction(token=TOKEN):
            pass
        assert len(fake.pipes) == 2
        assert [pipe.closes for pipe in fake.pipes] == [1, 1]
        assert len(fake.calls) == 1

    @pytest.mark.asyncio
    async def test_empty_token_raises_value_error(self):
        """transaction() raises ValueError for an empty token, before any pipe is opened."""
        api, fake = make_api()
        with pytest.raises(ValueError, match='token'):
            await api.transaction(token='   ')
        assert fake.pipes == []

    @pytest.mark.asyncio
    async def test_empty_sql_raises_value_error(self):
        """tx.query() raises ValueError for an empty statement, before anything is sent."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(ValueError, match='sql'):
            await tx.query(sql='')
        assert fake.pipes[0].tools == ['begin']
        await tx.close()
