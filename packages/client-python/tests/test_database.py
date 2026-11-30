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

import pytest

from rocketride.database import DatabaseApi, DatabaseTransaction


# =========================================================================
# FAKES
# =========================================================================


class FakePipe:
    """A data pipe that records the tool calls sent on it and its open and close."""

    def __init__(self, token, mime_type, fail=None):
        """
        Remember what the pipe was made for.

        Args:
            token: The token the pipe was made on.
            mime_type: The MIME type it opens with.
            fail: ``{tool: exception}``: tools whose call raises the exception.
        """
        self.token = token
        self.mime_type = mime_type
        self.tool_calls = []
        self.opened = False
        self.closes = 0
        self._fail = fail or {}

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

        # Step 2: a statement answers rows; begin, commit and rollback answer ok
        if tool == 'execute':
            return {'rows': [{'n': 1}], 'affected_rows': 0}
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

    def __init__(self, return_value=None, fail=None):
        """
        Set what the fakes answer.

        Args:
            return_value: What a standalone tool call returns.
            fail: Passed to every pipe made (``{tool: exception}``).
        """
        self.calls = []
        self.pipes = []
        self._return_value = return_value or {}
        self._fail = fail

    async def tool(self, **kwargs):
        """Record a standalone tool call and return the stub value."""
        self.calls.append(kwargs)
        return self._return_value

    async def pipe(self, token, objinfo=None, mime_type=None, **kwargs):
        """Make and record a pipe."""
        pipe = FakePipe(token, mime_type, fail=self._fail)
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


def make_api(return_value=None, fail=None):
    """Create a DatabaseApi backed by a FakeClient."""
    fake = FakeClient(return_value=return_value, fail=fail)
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
        """begin, commit and rollback send an empty input: the pipe is the transaction."""
        api, fake = make_api()
        tx = await api.transaction(token=TOKEN)
        await tx.rollback()
        assert [call['input'] for call in fake.pipes[0].tool_calls] == [{}, {}]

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
    async def test_a_failed_commit_closes_the_pipe_and_ends_the_transaction(self):
        """A refused commit closes the pipe; a later rollback answers ok without a call and raises nothing."""
        api, fake = make_api(fail={'commit': RuntimeError('commit refused: an earlier statement failed')})
        tx = await api.transaction(token=TOKEN)
        with pytest.raises(RuntimeError, match='commit refused'):
            await tx.commit()
        assert fake.pipes[0].closes == 1
        assert await tx.rollback() == {'ok': True}
        assert fake.pipes[0].tools == ['begin', 'commit']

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
