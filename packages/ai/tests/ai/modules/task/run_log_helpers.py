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

"""What the tests of run logs share: a disk that does or does not ignore case, a log's writer and reader, a live run."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from rocketride import EVENT_TYPE

from ai.account.store import StorageError, StorageNotFoundError
from ai.modules.task import run_log
from ai.modules.task.run_log import RunLogReader, RunLogWriter
from ai.modules.task.task_engine import TaskEngine

from . import test_event_routing as routing
from .test_event_routing import _data_conn, _frame, _pipeline, _server, _start
from .test_task_engine_sharing import frame_written
from .test_run_log import OWNER, make_stamp, output_event

catalog = routing.catalog
engines = routing.engines


class Disk:
    """The store calls a run log makes, over a dict: a disk that ignores case (``fold``) or tells it apart."""

    def __init__(self, fold):
        self.fold, self.files, self.broken, self.full = fold, {}, False, False

    def _find(self, path):
        if self.broken:
            raise StorageError('the disk is gone')
        if any(len(part) > 255 for part in path.split('/')):
            raise StorageError(f'File name too long: /srv/store/{path}')
        for name in self.files:
            if name == path or (self.fold and name.lower() == path.lower()):
                return name
        return None

    async def read(self, path):
        # A real store lets others run meanwhile
        await asyncio.sleep(0)
        name = self._find(path)
        if name is None:
            raise StorageNotFoundError(path)
        return self.files[name]

    async def put_bytes(self, path, data):
        await asyncio.sleep(0)
        if self.full:
            raise StorageError('no space left')
        # An existing file keeps the spelling it was made with
        self.files[self._find(path) or path] = bytes(data)

    async def delete(self, path):
        self.files.pop(self._find(path), None)
        await asyncio.sleep(0)

    async def stat(self, path):
        name = self._find(path)
        return {'exists': name is not None, 'size': len(self.files.get(name, b''))}

    async def list_dir(self, path, *, with_info=True):
        self._find(path)
        names = [name.rsplit('/', 1)[-1] for name in self.files if self._same(name.rsplit('/', 1)[0], path)]
        return {'entries': [{'name': name, 'type': 'file'} for name in names]}

    def _same(self, one, other):
        return one == other or (self.fold and one.lower() == other.lower())

    def names(self):
        """The log files held; a delete-all's tombstone (startup recovery's evidence) is none of them."""
        return sorted(name.split('.logs/', 1)[1] for name in self.files if not name.endswith('.deleted'))


def writer_of(store, spool, project, source='chat_1', *, kind='dev', version=None, owner=OWNER):
    stamp, floor, _ = make_stamp()
    writer = RunLogWriter(store, owner, project, source, kind, stamp, floor, version=version, spool_root=str(spool))
    writer.say = lambda text: writer.append(stamp(output_event(text)))
    return writer


async def start(store, spool, project, source='chat_1', *, level='none', **how):
    writer = writer_of(store, spool, project, source, **how)
    await writer.open(trigger='manual', user='u', pipeline_hash='h', trace_level=level)
    return writer


def reader_of(store, spool, project, source='chat_1', *, kind='dev', version=None, owner=OWNER):
    return RunLogReader(store, owner, project, source, kind, version=version, spool_root=str(spool))


def flow(trace_id, **body):
    return {'event': 'apaevt_flow', 'body': {'id': 1, 'op': 'enter', 'pipes': ['x'], 'traceId': trace_id, **body}}


class Run:
    """One live run: its control, the log it writes and the events its monitors get."""

    def __init__(self, control, conn, writer, delivered):
        self.control, self.conn, self.writer, self.delivered = control, conn, writer, delivered
        self.engine = control.task

    async def emit(self, trace_id, **body):
        await self.engine._forward_task_event(EVENT_TYPE.FLOW, flow(trace_id, **body))

    async def call(self, level=None, subcommand='process'):
        """One request, at its own level when it names one."""
        named = {} if level is None else {'pipelineTraceLevel': level}
        return await _frame(self.conn, subcommand=subcommand, object={'name': 'x'}, data=b'x', **named)

    def live(self):
        return [call.kwargs['event']['body'] for call in self.delivered.await_args_list]

    async def rows(self):
        """``(traceId, level)`` of each flow row in the log; a row without the field has None."""
        reader = reader_of(self.disk, self.spool, 'docBrain', 'webhook_1')
        events = (await reader.read())['events']
        return [(e['body']['traceId'], e['body'].get('traceLevel')) for e in events if e['event'] == 'apaevt_flow']

    async def chapters(self):
        reader = reader_of(self.disk, self.spool, 'docBrain', 'webhook_1')
        return [chapter['traceLevel'] for chapter in (await reader.chapters())['chapters']]


@pytest.fixture
async def run(catalog, engines, monkeypatch, tmp_path):
    """Start a run at a level; its engine emits one flow row for each request whose level asks for one."""
    monkeypatch.setattr(run_log, 'WRITERS', {})

    async def started(level=None, *, private=False):
        server, disk = _server(), Disk(fold=False)
        server.broadcast_task_event = AsyncMock()
        control = await _start(server, _pipeline(), **({} if level is None else {'pipelineTraceLevel': level}))
        if private:
            # A source that runs by itself has an engine of its own (keyed by its control), started at the run's
            # level; an engine callers share starts at 'none' (task_server ``_new_engine``)
            control.task.shared, control.task._pipelineTraceLevel = False, control.trace_level
        writer = await start(disk, tmp_path, 'docBrain', 'webhook_1', level=control.trace_level or 'none')
        this = Run(control, _data_conn(server, control), writer, server.broadcast_task_event)
        this.disk, this.spool, this.server = disk, tmp_path, server

        async def send(engine, request, *, on_send=None):
            frame_written(on_send)
            caller = request['arguments']['_caller']
            if caller['traceLevel'].lower() != 'none':
                await this.emit(caller['traceId'])
            return {'body': {'pipeId': 1, 'traceId': engine.trace_ref(caller['traceId'])}}

        monkeypatch.setattr(TaskEngine, '_send_data', send)
        monkeypatch.setattr(TaskEngine, 'wait_for_running', AsyncMock())
        monkeypatch.setattr(TaskEngine, '_run_log_for', AsyncMock(return_value=writer))
        return this

    return started
