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
The trace level a run log names: the request's own on its rows, and on the run's chapter the highest of its own
and theirs.

The requests go through the server's own data path (``rrext_process``, ``submit``'s delivery) to an engine whose
answer is the test's: while it runs a request it emits flow rows, as the real one does at that request's level.
"""

import time
from unittest.mock import AsyncMock

import pytest
from rocketride import EVENT_TYPE

from ai.constants import CONST_BINDING_GRACE_SECONDS
from ai.modules.task import run_log
from ai.modules.task.task_engine import CONST_ENGINE_TRACE_BASE, TaskEngine
from ai.modules.task.task_server_facade import _InProcessConn
from ai.modules.task.types import TaskError

from . import run_log_helpers as helpers
from .run_log_helpers import flow, reader_of
from .test_task_engine_sharing import frame_written

catalog, engines, run = helpers.catalog, helpers.engines, helpers.run


# ==== The run's chapter =============================================================================================


@pytest.mark.parametrize(
    'started, asked, says',
    [
        (None, ['full'], 'full'),
        ('none', ['full'], 'full'),
        ('none', ['summary', 'metadata'], 'summary'),
        ('none', ['metadata', 'full', 'none'], 'full'),
        ('none', [None, 'none'], 'none'),
        ('full', ['none', 'metadata'], 'full'),
        ('metadata', [None], 'metadata'),
        ('metadata', [None, 'summary'], 'summary'),
    ],
)
async def test_a_run_says_its_own_level_or_a_higher_one_of_a_request(run, started, asked, says):
    this = await run(started)
    for level in asked:
        await this.call(level)
    assert await this.chapters() == [says]
    assert await this.writer.end_run('ok')
    run_log.WRITERS.clear()
    assert await this.chapters() == [says], 'the level did not survive the process'


async def test_a_refused_request_and_one_that_recorded_nothing_do_not_raise_it(run):
    this = await run('none')
    with pytest.raises(TaskError):
        await this.call('everything')
    await this.call('none')
    assert await this.chapters() == ['none'] and await this.rows() == []


async def test_the_next_run_starts_again_at_its_own_level(run):
    this = await run('none')
    await this.call('full')
    await this.writer.end_run('ok')
    await this.writer.open(trigger='manual', user='u', pipeline_hash='h', trace_level='none')
    assert await this.chapters() == ['full', 'none']
    await this.call('summary')
    assert await this.chapters() == ['full', 'summary']


async def test_the_level_is_in_the_catalog_a_crash_leaves(run, monkeypatch):
    """The catalog is stored when a segment fills: the rows in it and the level they were recorded at go together."""
    monkeypatch.setattr(run_log, 'CONST_LOG_SEGMENT_BYTES', 600)
    this = await run('none')
    for _ in range(4):
        await this.call('full')
    await this.writer._drain_uploads()
    run_log.WRITERS.clear()
    assert await this.chapters() == ['full']


@pytest.mark.parametrize('started', ['none', 'summary'])
async def test_the_first_row_keeps_the_level_the_run_started_with(run, started):
    this = await run(started)
    await this.call('full')
    events = (await reader_of(this.disk, this.spool, 'docBrain', 'webhook_1').read())['events']
    assert [e['body']['traceLevel'] for e in events if e['body'].get('action') == 'run-begin'] == [started]


# ==== A request's rows ==============================================================================================


async def test_each_row_says_the_level_its_own_request_ran_at(run):
    this = await run('metadata')
    for level in ('full', None, 'none', 'summary'):
        await this.call(level)
    ref = this.engine.trace_ref
    expected = [(ref(1), 'full'), (ref(2), 'metadata'), (ref(4), 'summary')]
    assert await this.rows() == expected
    assert [(body['traceId'], body['traceLevel']) for body in this.live()] == expected


async def test_an_open_pipe_and_a_tool_call_say_theirs(run):
    this = await run('metadata')
    await this.call('full', subcommand='open')
    await this.emit(1)
    # A tool call without a pipe takes the run's level: the server reads none from it
    await this.call('full', subcommand='tool')
    assert [level for _id, level in await this.rows()] == ['full', 'full', 'metadata']


async def _submit(this, level):
    conn = _InProcessConn(this.server)
    conn._account_info, conn._authenticated = this.conn._account_info, True
    asked = {'name': this.control.id, 'data': b'x', 'pipelineTraceLevel': level}
    await conn.on_rrext_submit(conn.build_request('rrext_submit', arguments=asked))


async def test_a_submit_says_its_own(run):
    this = await run('none')
    await _submit(this, 'full')
    await this.emit(1)
    assert [level for _id, level in await this.rows()] == ['full', 'full'] and await this.chapters() == ['full']


@pytest.mark.parametrize('how, says', [('submit', 'full'), ('process', 'full'), ('open', 'full'), ('tool', 'metadata')])
async def test_a_request_that_ran_under_another_id_says_its_own_there_too(run, monkeypatch, how, says):
    """The engine was started again before the frame reached it, and numbered the request itself."""
    this = await run('metadata')
    answer = {'pipeId': 1, 'traceId': this.engine.trace_ref(9)}

    async def send(engine, request, *, on_send=None):
        frame_written(on_send)
        return {'body': answer}

    monkeypatch.setattr(TaskEngine, '_send_data', send)
    await (_submit(this, 'full') if how == 'submit' else this.call('full', subcommand=how))
    await this.emit(9)
    assert [level for _id, level in await this.rows()] == [says]


async def test_a_late_row_says_its_level_while_its_request_is_known_and_none_after(run):
    this = await run('none')
    await this.call('full')
    await this.emit(1)
    assert this.live()[-1]['late'] is True and this.live()[-1]['traceLevel'] == 'full'
    owners = this.server.trace_owners
    owner, _at = owners._released[this.engine.trace_ref(1)]
    owners._released[this.engine.trace_ref(1)] = (owner, time.monotonic() - CONST_BINDING_GRACE_SECONDS - 1)
    await this.emit(1)
    assert this.engine._level_of_tree(this.engine.trace_ref(1)) is None
    assert [level for _id, level in await this.rows()][:2] == ['full', 'full']
    assert all(level is None for _id, level in (await this.rows())[2:])


@pytest.mark.parametrize('started, says', [('summary', 'summary'), (None, 'none')])
async def test_a_row_of_a_source_that_runs_by_itself_says_the_engines_level(run, started, says):
    this = await run(started, private=True)
    await this.emit(CONST_ENGINE_TRACE_BASE + 1)
    assert [level for _id, level in await this.rows()] == [says]


async def test_a_tree_a_shared_engine_started_itself_goes_to_ops_not_to_a_run_log(run):
    """On an engine callers share, a tree nobody's request started is nobody's run: the ops stream takes it."""
    this = await run('summary')
    assert this.engine.shared
    await this.emit(CONST_ENGINE_TRACE_BASE + 1)
    assert await this.rows() == [] and this.live() == []


async def test_a_run_that_keeps_no_log_still_says_the_level_live(run, monkeypatch):
    this = await run('none')
    monkeypatch.setattr(TaskEngine, '_run_log_for', AsyncMock(return_value=None))
    await this.call('full')
    assert [body['traceLevel'] for body in this.live()] == ['full']


async def test_a_row_cut_for_size_keeps_its_level(run):
    this = await run('none')
    await this.call('full')
    await this.emit(1, huge='x' * (run_log.CONST_LOG_EVENT_PAYLOAD_BYTES + 1))
    assert [level for _id, level in await this.rows()] == ['full', 'full']


async def test_an_event_of_no_request_names_none_and_raises_nothing(run):
    # Bare output reaches the run only on an engine of its own; a shared engine's goes to ops
    this = await run('none', private=True)
    await this.engine._forward_task_event(EVENT_TYPE.OUTPUT, {'event': 'output', 'body': {'output': 'x'}})
    this.writer.append(
        {'event': 'output', 'body': {'output': 'x', 'traceLevel': 'full', 'logSeq': 900, 'eventTime': 1}}
    )
    assert 'traceLevel' not in this.live()[-1] and await this.chapters() == ['none']


# ==== Levels nobody expects =========================================================================================


@pytest.mark.parametrize(
    'level, row, says',
    [
        ('FULL', 'summary', 'FULL'),
        ('Metadata', 'Summary', 'Summary'),
        ('verbose', 'none', 'verbose'),
        ('verbose', 'metadata', 'metadata'),
        ('none', 'verbose', 'none'),
        (None, 'none', None),
        (3, 'full', 'full'),
        ('none', ['full'], 'none'),
    ],
)
async def test_an_odd_level_never_costs_a_row(run, level, row, says):
    this = await run('none')
    this.writer._control['chapters'][-1]['traceLevel'] = level
    this.writer.append(flow('1.1.1', traceLevel=row, logSeq=900, eventTime=1.0))
    assert await this.rows() == [('1.1.1', row)] and await this.chapters() == [says]


async def test_a_run_started_at_an_odd_level_is_served(run):
    this = await run('Full')
    await this.call()
    assert [level for _id, level in await this.rows()] == ['Full'] and await this.chapters() == ['Full']


async def test_a_row_after_the_history_was_deleted_is_kept(run):
    this = await run('none')
    await reader_of(this.disk, this.spool, 'docBrain', 'webhook_1').delete(delete_all=True)
    await this.call('full')
    assert [level for _id, level in await this.rows()] == ['full'] and await this.chapters() == []


async def test_what_is_recorded_does_not_change(run):
    """The engine is told each request's level exactly as before: only the rows' new field is added."""
    this = await run('metadata')
    for level in ('full', None, 'none'):
        await this.call(level)
    events = (await reader_of(this.disk, this.spool, 'docBrain', 'webhook_1').read())['events']
    rows = [e['body'] for e in events if e['event'] == 'apaevt_flow']
    assert len(rows) == 2 and {name for row in rows for name in row} - {
        'id', 'op', 'pipes', 'traceId', 'project_id', 'source', 'runKind', 'teamId', 'userId', 'engineKey', 'controlId',
        'eventTime', 'logSeq', 'chain', 'component', 'team', 'address', 'owner', 'version', 'rung',
    } == {'traceLevel'}  # fmt: skip
