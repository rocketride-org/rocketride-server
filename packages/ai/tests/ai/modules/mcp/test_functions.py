# Copyright 2026 Aparavi Software AG. MIT License.
"""The function table (`functions.py`): every entry loads with a schema, the helpers, and `monitor`."""

import asyncio
import base64
import dataclasses
import io
import json
import zipfile
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError
from rocketride.core.exceptions import CommandException

from ai.modules.mcp import functions

ASKS_ON_TARGET = {
    'deploy.add',
    'deploy.add_pipe',
    'deploy.deploy',
    'deploy.run',
    'deploy.enable',
    'deploy.disable',
    'deploy.remove',
    'deploy.set_schedule',
    'deploy.pause_schedule',
    'deploy.resume_schedule',
    'publish_app',
    'remove_app_publish',
    'disable_app_publish',
    'terminate',
    'fs_write',
    'fs_write_json_versioned',
    'fs_mkdir',
    'fs_rename',
}

ALWAYS_ASK = {
    'delete_template',
    'log.delete',
    'delete_log',
    'deploy.delete',
    'fs_delete',
    'fs_rmdir',
    'database.query',
    'database.transaction',
    'tool',
    'credentials.delete',
    'reply_app',
}


# A model never consents for its user, asks an admin to, or sets what a connection allows.
NEVER_OFFERED = {
    'consent.answer',
    'consent.request',
    'consent.refuse',
    'consent.revoke',
    'account.ask_for_app',
    'account.cancel_app_request',
    'account.decline_app_request',
    'credentials.create',
    'credentials.update',
}


class FakeStore:
    """The store calls the helpers make, over a dict of path to bytes."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.dirs = set()
        self.handles = {}

    async def fs_open(self, path, mode='r'):
        handle = f'h{len(self.handles)}'
        self.handles[handle] = (path, mode, bytearray())
        return {'handle': handle, 'size': len(self.files[path])} if mode == 'r' else {'handle': handle}

    async def fs_read(self, handle, offset=0, length=4_194_304):
        return self.files[self.handles[handle][0]][offset : offset + length]

    async def fs_write(self, handle, data):
        self.handles[handle][2].extend(data)
        return len(data)

    async def fs_close(self, handle, mode='r'):
        path, opened_mode, data = self.handles.pop(handle)
        if opened_mode == 'w':
            self.files[path] = bytes(data)

    async def fs_write_string(self, path, text):
        self.files[path] = text.encode('utf-8')

    async def fs_mkdir(self, path):
        self.dirs.add(path)

    async def fs_read_many(self, paths):
        return [{'path': p, 'ok': p in self.files, 'data': self.files.get(p)} for p in paths]

    def _children(self, folder):
        prefix = f'{folder}/' if folder else ''
        names = {}
        for path in [*self.files, *self.dirs]:
            if path.startswith(prefix):
                first, _, rest = path[len(prefix) :].partition('/')
                names.setdefault(first, 'dir' if rest or path in self.dirs else 'file')
        return names

    async def fs_stat(self, path):
        return {'exists': path in self.files or bool(self._children(path))}

    async def fs_list_dir(self, path=''):
        entries = []
        for name, kind in self._children(path).items():
            full = f'{path}/{name}' if path else name
            entries.append({'name': name, 'type': kind, 'size': len(self.files.get(full, b''))})
        return {'entries': entries, 'count': len(entries)}


class FakeDeploy:
    def __init__(self):
        self.added = []

    async def add(self, pipeline=None, *, kind='pipe', data=None, metadata=None, comment=None, deploy_to=None):
        self.added.append(
            {'pipeline': pipeline, 'kind': kind, 'data': data, 'metadata': metadata, 'deploy_to': deploy_to}
        )
        return {'artifact': {'version': len(self.added)}}


class FakeSdk(FakeStore):
    """A connected Python SDK client, as far as the helpers use one."""

    def __init__(self, files=None):
        super().__init__(files)
        self.deploy = FakeDeploy()
        self.listened = []
        self.status = {'state': 3, 'totalCount': 0, 'completedCount': 0, 'failedCount': 0}
        self.on_subscribe = []
        self.refuse_monitor = False

    async def use(self, **kwargs):
        return kwargs

    def get_account_info(self):
        return {'userToken': 'rr_durable_key', 'devTeam': '', 'organization': {'teams': []}}

    async def list_deployments(self, app_id):
        return [{'registryVersion': 1, 'buildStatus': 'building'}]

    async def wait_for_app_build(self, app_id, registry_version):
        await asyncio.sleep(60)

    def subscribe_events(self, listener):
        self.listened.append(listener)
        return lambda: self.listened.remove(listener)

    async def add_monitor(self, key, types):
        if self.refuse_monitor:
            raise CommandException({'message': 'Access denied: not your control, or it no longer exists'})
        for message in self.on_subscribe:
            asyncio.get_running_loop().call_later(0.01, self.emit, message)

    async def remove_monitor(self, key, types):
        pass

    async def get_task_status(self, token):
        return dict(self.status)

    def emit(self, message):
        for listener in list(self.listened):
            listener(message)


class FakeEngine:
    def __init__(self, sdk):
        self.sdk = sdk

    async def with_sdk(self, call):
        return await call(self.sdk)


async def call(name, sdk, args, table=None):
    """Check ``args`` against the function's schema, then run it on ``sdk`` as the execute tools do."""
    function = (table or functions.load_functions())[name]
    return await function.run(FakeEngine(sdk), None, function.check(args))


def status_event(token, **body):
    return {'event': 'apaevt_status_update', 'body': {'controlId': token, 'state': 3, **body}}


def zip_names(data):
    return zipfile.ZipFile(io.BytesIO(data)).namelist()


# ---- the table -------------------------------------------------------------------------------------


def test_every_entry_loads_with_a_schema():
    entries = yaml.safe_load(functions.table_path().read_text(encoding='utf-8'))
    table = functions.load_functions()

    assert list(table) == list(entries)
    for function in table.values():
        assert function.group in functions.GROUPS, function.name
        assert function.description, function.name
        assert function.schema['type'] == 'object', function.name
    assert {name for name, f in table.items() if f.kind == 'delete'} == ALWAYS_ASK
    assert {name for name, f in table.items() if f.local_engine_only} == set()
    assert {name for name, f in table.items() if f.targets} == ASKS_ON_TARGET
    assert all(set(f.targets) <= set(f.schema['properties']) for f in table.values())


def test_nothing_that_grants_or_answers_consent_is_offered():
    table = functions.load_functions()

    assert not NEVER_OFFERED & set(table)
    # Real SDK methods, so a renamed one fails here rather than going unnoticed
    assert all(functions._sdk_method(name) for name in NEVER_OFFERED)
    assert {name for name in table if name.startswith('consent.')} == {'consent.list'}
    # The shell marks a run an app sends; a caller here can't claim to be one
    assert all('sent_from' not in table[name].schema['properties'] for name in ('use', 'submit', 'restart'))


def test_no_function_offers_its_cancel_signal_to_a_model():
    table = functions.load_functions()

    # The SDK's request calls take a live asyncio.Event; the server gives it, a model never writes one
    assert all(name in table for name in ('send', 'chat', 'submit'))
    assert all('signal' not in f.schema['properties'] for f in table.values())


def test_a_parameter_with_no_json_schema_fails_loudly_naming_the_function_and_parameter():
    def method(self, token: str, lock: asyncio.Lock):
        """A method whose second parameter no model could pass."""

    with pytest.raises(ValueError, match=r"demo\.method: parameter 'lock'"):
        functions._params_model('demo.method', method)


class SignalSdk:
    """An SDK client whose ``send`` is a one-frame request, answering once its cancel signal is set."""

    def __init__(self):
        self.signal = None
        self.sent = asyncio.Event()
        self.answered = False

    async def send(self, token, data, objinfo=None, mimetype=None, on_sse=None, params=None, signal=None):
        from rocketride.mixins.data import cancelled_error

        self.signal = signal
        self.sent.set()
        if data == 'quick':
            return {'answers': []}
        # A call given no signal could only be dropped, never cancelled: it waits until its task ends
        await (signal or asyncio.Event()).wait()
        self.answered = True
        raise cancelled_error()


@pytest.mark.asyncio
async def test_a_cancelled_call_sets_the_sdk_signal_and_waits_for_the_requests_answer():
    sdk = SignalSdk()

    task = asyncio.ensure_future(call('send', sdk, {'token': '=control/a', 'data': 'slow'}))
    await sdk.sent.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert sdk.signal is not None and sdk.signal.is_set() and sdk.answered


class BlockedSdk:
    """An SDK client whose request never answers, its cancel signal set or not: a node blocked in a provider call."""

    def __init__(self):
        self.signal = None
        self.sent = asyncio.Event()
        self.stopped = False
        self.ended = asyncio.Event()

    async def send(self, token, data, objinfo=None, mimetype=None, on_sse=None, params=None, signal=None):
        self.signal = signal
        self.sent.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.stopped = True
            raise
        finally:
            self.ended.set()


@pytest.mark.asyncio
async def test_a_cancelled_call_whose_request_never_answers_ends_after_the_cancel_wait(monkeypatch):
    """The signal is set and the answer awaited for ``CANCEL_WAIT_SECONDS`` only; then the SDK's call is stopped."""
    monkeypatch.setattr(functions, 'CANCEL_WAIT_SECONDS', 0.05)
    sdk = BlockedSdk()

    task = asyncio.ensure_future(call('send', sdk, {'token': '=control/a', 'data': 'slow'}))
    await sdk.sent.wait()
    task.cancel()

    # Bounded here only so a regression fails instead of hanging the suite
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), 10)
    assert sdk.signal.is_set() and sdk.stopped


@pytest.mark.asyncio
async def test_a_call_cancelled_again_during_the_cancel_wait_still_stops_the_sdk_call(monkeypatch):
    """A second cancel (the peer's, a client that went away) ends the grace wait early; the SDK's call is stopped all the same."""
    monkeypatch.setattr(functions, 'CANCEL_WAIT_SECONDS', 60.0)
    sdk = BlockedSdk()

    task = asyncio.ensure_future(call('send', sdk, {'token': '=control/a', 'data': 'slow'}))
    await sdk.sent.wait()
    task.cancel()
    # The signal is set as the grace wait begins: the second cancel lands inside it
    await sdk.signal.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), 10)
    # Well short of the 60 s wait, so only the second cancel can have stopped the call
    ended, _ = await asyncio.wait({asyncio.ensure_future(sdk.ended.wait())}, timeout=5)
    assert ended, 'the SDK call was left running after the second cancel'
    assert sdk.stopped


@pytest.mark.asyncio
async def test_a_call_that_is_not_cancelled_leaves_its_signal_unset():
    sdk = SignalSdk()

    assert await call('send', sdk, {'token': '=control/a', 'data': 'quick'}) == {'answers': []}
    assert isinstance(sdk.signal, asyncio.Event) and not sdk.signal.is_set()


def test_a_target_that_is_not_an_argument_is_refused(tmp_path):
    table = tmp_path / 'operations.yaml'
    table.write_text('fs_stat:\n  description: d\n  group: files\n  kind: read\n  target: deploy_to\n')

    with pytest.raises(ValueError, match='target'):
        functions.load_functions(table)


@pytest.mark.asyncio
async def test_a_call_checks_its_arguments_then_runs_on_the_callers_sdk():
    sdk = FakeSdk({'notes/a.txt': b'hi'})
    table = functions.load_functions()
    pipeline = {'name': 'echo', 'project_id': 'p', 'components': []}

    listing = await call('fs_list_dir', sdk, {'path': 'notes'}, table)
    started = await call('use', sdk, {'pipeline': pipeline, 'ttl': 60}, table)

    assert [entry['name'] for entry in listing['entries']] == ['a.txt']
    assert started == {'pipeline': pipeline, 'ttl': 60}
    with pytest.raises(ValidationError):
        table['fs_list_dir'].check({'path': 'notes', 'recursive': True})


@pytest.mark.asyncio
async def test_get_tasks_leaves_out_each_pipeline():
    sdk = FakeSdk()
    row = {
        'token': '=control/a',
        'address': 'dev.p.chat_1',
        'pipeline': {'components': [{'config': {'key': 'SECRET'}}]},
    }

    async def rows():
        return [row]

    sdk.get_tasks = rows

    assert await call('get_tasks', sdk, {}) == [{'token': '=control/a', 'address': 'dev.p.chat_1'}]
    assert 'pipeline' in row


@pytest.mark.asyncio
async def test_get_account_info_leaves_out_the_durable_sign_in_key():
    info = await call('get_account_info', FakeSdk(), {})

    assert 'userToken' not in info and info['devTeam'] == ''


@pytest.mark.asyncio
async def test_wait_for_app_build_answers_with_the_build_still_going_at_its_limit():
    row = await functions.wait_for_app_build(FakeSdk(), 'notes', 1, timeout=0.05)

    assert row == {'registryVersion': 1, 'buildStatus': 'building'}


# ---- files and database, one call each -------------------------------------------------------------


@pytest.mark.asyncio
async def test_fs_write_then_fs_read_in_pieces_keeps_every_character():
    sdk = FakeSdk()
    text = 'café ünïcödé ' * 3

    await functions.fs_write(sdk, 'notes/t.txt', text)
    pieces, offset, eof = [], 0, False
    while not eof:
        part = await functions.fs_read(sdk, 'notes/t.txt', offset=offset, length=5)
        pieces.append(part['content'])
        offset, eof = part['next_offset'], part['eof']

    assert ''.join(pieces) == text


@pytest.mark.asyncio
async def test_fs_write_takes_base64_and_refuses_over_one_megabyte():
    sdk = FakeSdk()
    blob = bytes(range(256))

    await functions.fs_write(sdk, 'img.bin', base64.b64encode(blob).decode(), encoding='base64')
    read = await functions.fs_read(sdk, 'img.bin', length=1000, encoding='base64')

    assert base64.b64decode(read['content']) == blob
    with pytest.raises(ValueError, match='upload_file'):
        await functions.fs_write(sdk, 'big.txt', 'x' * (functions.FS_IO_MAX_BYTES + 1))


class FakeTransaction:
    def __init__(self, log, fail_on=None):
        self.log = log
        self.fail_on = fail_on

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.log.append('rollback' if exc_type else 'commit')
        return False

    async def query(self, *, sql, params=None):
        if sql == self.fail_on:
            raise RuntimeError('syntax error')
        self.log.append(sql)
        return {'rows': []}


@pytest.mark.asyncio
async def test_database_transaction_commits_all_or_rolls_back():
    log = []
    sdk = FakeSdk()

    async def transaction(token, node_id=''):
        return FakeTransaction(log, fail_on='BAD')

    sdk.database = type('Db', (), {'transaction': staticmethod(transaction)})()
    result = await call('database.transaction', sdk, {'token': 't', 'statements': [{'sql': 'A'}, {'sql': 'B'}]})
    assert result['committed'] and log == ['A', 'B', 'commit']

    log.clear()
    with pytest.raises(RuntimeError, match='statement 2 failed'):
        await call('database.transaction', sdk, {'token': 't', 'statements': [{'sql': 'A'}, {'sql': 'BAD'}]})
    assert log == ['A', 'rollback']


# ---- deploying from the store ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pipe_created_in_the_store_deploys_with_its_readme_and_images():
    sdk = FakeSdk()
    created = await functions.deploy_create_pipe(sdk, 'summarize', name='Summarize')
    folder = created['folder']
    sdk.files[f'{folder}/README.md'] = b'# Summarize\n\n![flow](assets/flow.png)\n'
    sdk.files[f'{folder}/assets/flow.png'] = b'\x89PNG'

    await functions.deploy_add_pipe(sdk, created['pipePath'], deploy_to='@me')

    [added] = sdk.deploy.added
    assert folder == '.projects/summarize'
    assert added['kind'] == 'pipe' and added['deploy_to'] == '@me'
    assert added['pipeline']['name'] == 'Summarize'
    assert zip_names(added['data']) == ['summarize.pipe', 'README.md', 'assets/flow.png']
    with pytest.raises(ValueError, match='already exists'):
        await functions.deploy_create_pipe(sdk, 'Summarize')


@pytest.mark.asyncio
async def test_an_app_created_in_the_store_verifies_and_deploys_from_its_root():
    sdk = FakeSdk()
    created = await functions.deploy_create_app(sdk, 'notes')
    folder = created['folder']
    sdk.files[f'{folder}/node_modules/x/index.js'] = b'skipped'

    report = await functions.deploy_verify_app(sdk, folder)
    await functions.deploy_add_app(sdk, folder, comment='first')

    assert folder == '.projects/.appdev/notes-ui'
    assert report.ok, [check for check in report.checks if not check.ok]
    [added] = sdk.deploy.added
    names = zip_names(added['data'])
    assert added['kind'] == 'app' and 'package.json' in names
    assert not any(name.startswith('node_modules/') for name in names)
    assert added['metadata']['projectId']


@pytest.mark.asyncio
async def test_an_app_with_an_env_file_is_refused():
    sdk = FakeSdk()
    created = await functions.deploy_create_app(sdk, 'secrets')
    sdk.files[f'{created["folder"]}/.env'] = b'KEY=1'

    report = await functions.deploy_verify_app(sdk, created['folder'])

    assert not report.ok
    with pytest.raises(ValueError, match='.env'):
        await functions.deploy_add_app(sdk, created['folder'])
    assert sdk.deploy.added == []


# ---- monitor ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'end',
    [
        status_event('run-1', state=5, completed=True),
        {'event': 'apaevt_task', 'body': {'action': 'end', 'controlId': 'run-1'}},
    ],
)
async def test_monitor_reports_a_run_that_ends_from_its_events(end):
    sdk = FakeSdk()
    sdk.on_subscribe = [{'event': 'apaevt_task', 'body': {'action': 'end', 'controlId': 'another-run'}}, end]

    answer = await functions.monitor(sdk, 'run-1', timeout=5)

    assert (answer['done'], answer['reason']) == (True, 'ended')
    assert sdk.listened == []


@pytest.mark.asyncio
async def test_monitor_counts_nothing_in_progress_as_done():
    sdk = FakeSdk()
    sdk.on_subscribe = [
        status_event('another-run', totalCount=1, completedCount=1),
        status_event('run-2', totalCount=1, completedCount=1),
    ]

    answer = await functions.monitor(sdk, 'run-2', timeout=5)

    assert (answer['done'], answer['reason'], answer['state']) == (True, 'idle', 'running')


@pytest.mark.asyncio
async def test_monitor_answers_at_once_for_a_run_already_idle_and_waits_while_a_request_is_open():
    sdk = FakeSdk()
    sdk.status = {'state': 3, 'totalCount': 1, 'completedCount': 1, 'inFlightCount': 0}
    assert (await functions.monitor(sdk, 'run-6', timeout=5))['reason'] == 'idle'

    sdk.status = {'state': 3, 'totalCount': 2, 'completedCount': 1, 'inFlightCount': 1}
    assert (await functions.monitor(sdk, 'run-6', timeout=0.05))['reason'] == 'timeout'


@pytest.mark.asyncio
async def test_monitor_waits_for_every_run_of_the_runner_on_a_token_and_knows_a_run_that_is_gone():
    sdk = FakeSdk()
    functions.run_signals.started('run-3')
    functions.run_signals.started('run-3')
    loop = asyncio.get_running_loop()
    loop.call_later(0.01, functions.run_signals.finished, 'run-3')
    loop.call_later(0.2, functions.run_signals.finished, 'run-3')

    started = loop.time()
    answer = await functions.monitor(sdk, 'run-3', timeout=5)
    assert (answer['reason'], answer['state']) == ('finished', 'running') and loop.time() - started >= 0.15
    assert (await functions.monitor(sdk, 'run-3', timeout=5))['reason'] == 'finished'
    functions.run_signals.started('run-3')
    assert (await functions.monitor(sdk, 'run-3', timeout=0.05))['reason'] == 'timeout'

    sdk.refuse_monitor = True
    assert (await functions.monitor(sdk, 'run-4', timeout=5))['reason'] == 'gone'


@pytest.mark.asyncio
async def test_monitor_answers_still_running_when_its_time_is_up():
    answer = await functions.monitor(FakeSdk(), 'run-5', timeout=0.05)

    assert (answer['done'], answer['reason']) == (False, 'timeout')


# ---- the helpers moved from today's tools ---------------------------------------------------------


class FakeTraceSession:
    def __init__(self):
        self.seeks = []
        self.closed = 0

    async def seek(self, position):
        self.seeks.append(position)

    async def get_traces(self, n):
        return {'open': [{'beginSeq': 9}], 'closed': [{'beginSeq': 1}][:n]}

    async def get_trace(self, begin_seq):
        if begin_seq != 1:
            raise KeyError(begin_seq)
        return {'summary': {'beginSeq': 1}, 'events': [{'seq': 1}]}

    def close_event_stream(self):
        self.closed += 1


class FakeLog:
    def __init__(self):
        self.session = FakeTraceSession()

    def open_event_stream(self, project_id, source, *, team_id=''):
        return self.session

    async def chapters(self, project_id, source, *, team_id=''):
        return {'chapters': [{'beginSeq': 5, 'endTime': 1700000000}, {'beginSeq': 6}]}


@pytest.mark.asyncio
async def test_log_traces_reads_a_past_run_at_its_end_and_always_closes_the_stream():
    sdk = FakeSdk()
    sdk.log = FakeLog()

    latest = await call('log_traces', sdk, {'project_id': 'p', 'source': 's'})
    past = await call('log_traces', sdk, {'project_id': 'p', 'source': 's', 'chapter_begin_seq': 5})

    assert latest == {'traces': [{'beginSeq': 1}], 'open': [{'beginSeq': 9}]}
    assert past['traces'] == [{'beginSeq': 1}]
    assert sdk.log.session.seeks == ['live', 1700000000] and sdk.log.session.closed == 2


@pytest.mark.asyncio
async def test_a_trace_or_run_that_is_gone_is_not_found_with_a_hint():
    from ai.modules.mcp.errors import ToolError

    sdk = FakeSdk()
    sdk.log = FakeLog()

    assert (await call('log_trace', sdk, {'project_id': 'p', 'source': 's', 'begin_seq': 1}))['events'] == [{'seq': 1}]
    for name, args in (('log_trace', {'begin_seq': 2}), ('log_traces', {'chapter_begin_seq': 7})):
        with pytest.raises(ToolError) as caught:
            await call(name, sdk, {'project_id': 'p', 'source': 's', **args})
        assert caught.value.error_type == 'NotFound' and caught.value.hint
    assert sdk.log.session.closed == 3


@pytest.mark.asyncio
async def test_log_traces_takes_at_most_50_the_sdk_limit():
    table = functions.load_functions()

    table['log_traces'].check({'project_id': 'p', 'source': 's', 'n': 50})
    with pytest.raises(ValidationError):
        table['log_traces'].check({'project_id': 'p', 'source': 's', 'n': 51})


@pytest.mark.asyncio
async def test_run_status_errors_are_cleaned_of_credentials():
    sdk = FakeSdk()
    sdk.status = {'state': 3, 'errors': ['connect postgresql://bob:pw@db failed'], 'exitMessage': 'Pwd=x;'}

    status = await call('get_task_status', sdk, {'token': 't'})
    answer = await call('monitor', sdk, {'token': 't', 'timeout': 0})

    for found in (status, answer['status']):
        assert found['errors'] == ['connect postgresql://[redacted]@db failed']
        assert found['exitMessage'] == 'Pwd=[redacted];'


# The caller's own OpenAI connection under the type's standard name, which their lookup finds.
_ACTIVE = {'id': 'c1', 'name': 'OpenAI', 'scope': 'user', 'type': 'openai', 'status': 'active', 'used': True}


class ConnectionSdk:
    """An engine with one node that runs on an OpenAI connection, and the caller's connections."""

    NODE = {
        'title': 'OpenAI',
        'classType': ['llm'],
        'description': 'd',
        'credentials': {'type': 'openai', 'label': 'OpenAI', 'scopes': [{'field': 'model'}]},
    }

    def __init__(self, records):
        async def types():
            return [{'type': 'openai', 'label': 'OpenAI'}]

        async def rows():
            return records

        self.credentials = SimpleNamespace(types=types, list=rows)

    async def get_services(self):
        return {'services': {'rocketride.llm_openai': self.NODE}}

    async def get_service(self, name):
        return self.NODE


@pytest.mark.asyncio
async def test_a_connection_node_is_listed_with_the_name_to_write_when_its_standard_name_finds_one():
    sdk, table = ConnectionSdk([_ACTIVE]), functions.load_functions()

    listed = (await call('list_components', sdk, {}, table))['components']
    described = (await call('describe_component', sdk, {'name': 'rocketride.llm_openai'}, table))['credentials']

    assert [(c['connectionType'], c['connectionName']) for c in listed] == [('openai', 'OpenAI')]
    assert (described['status'], described['connectionName']) == ('connected', 'OpenAI')
    assert described['setup']['connections'] == [{'id': 'c1', 'name': 'OpenAI', 'level': 'user', 'status': 'active'}]
    assert '"connection": "<name>"' in described['setup']['how']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'records',
    [[], [{**_ACTIVE, 'name': 'Mine'}], [{**_ACTIVE, 'used': False}], [{**_ACTIVE, 'status': 'disabled'}]],
    ids=['none', 'another name', 'not the one found', 'disabled'],
)
async def test_a_connection_node_whose_standard_name_finds_no_active_connection_waits(records):
    listed = await call('list_components', ConnectionSdk(records), {}, functions.load_functions())

    assert listed['components'] == [] and 'describe_component' in listed['note']


def test_team_id_text_reserves_omission_for_pipelines_sent_inline():
    """A personal (@me) publication's run is read by the audience its deploy.list row carries."""
    table = functions.load_functions()
    for name in ('log_traces', 'log_trace'):
        text = table[name].schema['properties']['team_id']['description']
        assert 'sent inline' in text and '=user/' in text and 'deploy.list' in text, name


@pytest.mark.asyncio
async def test_list_components_and_fs_list_dir_page_with_next_offset():
    sdk = FakeSdk({f'runs/{i:03}.json': b'{}' for i in range(7)})

    async def get_services():
        return {'services': {f'c{i:03}': {'classType': ['text'], 'description': 'd'} for i in range(120)}}

    sdk.get_services = get_services
    table = functions.load_functions()

    first = await call('list_components', sdk, {}, table)
    last = await call('list_components', sdk, {'offset': 100, 'limit': 50}, table)
    files = await call('fs_list_dir', sdk, {'path': 'runs', 'limit': 3}, table)
    more = await call('fs_list_dir', sdk, {'path': 'runs', 'offset': files['next_offset'], 'limit': 5}, table)

    assert [c['name'] for c in first['components']] == [f'c{i:03}' for i in range(50)]
    assert (first['total'], first['offset'], first['next_offset']) == (120, 0, 50)
    assert [c['name'] for c in last['components']] == [f'c{i:03}' for i in range(100, 120)]
    assert last['next_offset'] is None
    assert [e['name'] for e in files['entries']] == ['000.json', '001.json', '002.json']
    assert (files['count'], files['total'], files['next_offset']) == (3, 7, 3)
    assert [e['name'] for e in more['entries']] == [f'{i:03}.json' for i in range(3, 7)]
    assert more['next_offset'] is None
    for name, args in (('list_components', {'limit': 101}), ('fs_list_dir', {'limit': 501})):
        with pytest.raises(ValidationError):
            table[name].check(args)


class CatalogSdk:
    """The SDK's two catalogs: 140 services with icons, and 60 credential types, one of them over 30,000 characters."""

    SERVICES = {
        f'rocketride.n{i:03}': {
            'title': f'Node {i}',
            'classType': ['text'],
            'description': 'é' * 150,
            'icon': str(i % 7),
        }
        for i in range(140)
    }
    TYPES = [
        {'type': f't{i:02}', 'label': f'T{i}', 'standardName': f'T{i}', 'description': 'd', 'fields': []}
        for i in range(60)
    ]
    TYPES[29]['scopes'] = [{'field': 'model', 'kind': 'choice', 'choices': [{'value': 'v' * 30_500}]}]

    def __init__(self):
        async def types():
            return [dict(row) for row in self.TYPES]

        self.credentials = SimpleNamespace(types=types)

    async def get_services(self):
        return {
            'services': {name: dict(row) for name, row in self.SERVICES.items()},
            'icons': {'0': '<svg/>'},
            'version': 3,
        }


async def walk(name, key, args=None):
    """Every page of ``name`` from offset 0, passing each next_offset on: the rows in order, and the pages as sent."""
    from ai.modules.mcp.handlers import _result
    from ai.modules.mcp.tooling import Outcome

    table, sdk, rows, sent, offset = functions.load_functions(), CatalogSdk(), [], [], 0
    while offset is not None:
        page = await call(name, sdk, {**(args or {}), 'offset': offset}, table)
        sent.append(_result(Outcome({'ok': True, 'result': page})).structured_content)
        rows += list(page[key].items()) if key == 'services' else page[key]
        offset = page['next_offset']
        assert len(sent) <= len(CatalogSdk.SERVICES), 'the walk does not move on'
        assert page['total'] == (len(CatalogSdk.SERVICES) if key == 'services' else len(CatalogSdk.TYPES))
    return rows, sent


@pytest.mark.asyncio
@pytest.mark.parametrize('limit', [None, 100, 7])
async def test_get_services_pages_to_the_last_component_each_once_and_no_page_is_cut(limit):
    rows, sent = await walk('get_services', 'services', {} if limit is None else {'limit': limit})

    assert [name for name, _ in rows] == list(CatalogSdk.SERVICES)
    assert all(row == {k: v for k, v in CatalogSdk.SERVICES[name].items() if k != 'icon'} for name, row in rows)
    assert not any(page.get('truncated') for page in sent)
    assert all('icons' not in page['result'] for page in sent)
    sizes = [len(page['result']['services']) for page in sent]
    # 30,000 characters end a page before 50 rows (about 1,000 characters each); a limit of 7 ends it first
    assert max(sizes) == 7 if limit == 7 else max(sizes) < functions.COMPONENTS_DEFAULT


@pytest.mark.asyncio
async def test_credentials_types_pages_to_the_last_type_each_once_and_a_type_over_the_bound_comes_alone():
    rows, sent = await walk('credentials.types', 'types')

    assert rows == CatalogSdk.TYPES
    assert not any(page.get('truncated') for page in sent)
    assert [[row['type'] for row in page['result']['types']] for page in sent if len(page['result']['types']) == 1] == [
        ['t29']
    ]


@pytest.mark.asyncio
async def test_catalog_pages_refuse_a_limit_over_100_and_end_past_the_last_item():
    from ai.modules.mcp.tools.execute import _more

    table = functions.load_functions()
    for name, key in (('get_services', 'services'), ('credentials.types', 'types')):
        assert {'offset', 'limit'} <= set(table[name].schema['properties'])
        assert 'set offset, limit' in _more(table[name])
        for bad in ({'limit': 101}, {'limit': 0}, {'offset': -1}, {'filter': 'x'}):
            with pytest.raises(ValidationError):
                table[name].check(bad)
        past = await call(name, CatalogSdk(), {'offset': 500}, table)
        assert (len(past[key]), past['next_offset']) == (0, None)
        first = await call(name, CatalogSdk(), {}, table)
        assert first['offset'] == 0 and 'version' not in first and 'icons' not in first
        assert table[name].schema['properties']['limit']['default'] == 50


@pytest.mark.asyncio
async def test_a_full_catalog_page_stays_under_the_result_limit():
    from ai.modules.mcp.handlers import RESULT_CHARS, _result
    from ai.modules.mcp.tooling import Outcome

    sdk = CatalogSdk()

    async def types():
        # 100 rows of about 400 characters each, of non-ASCII text, which the result sends escaped
        return [{'type': f't{i:03}', 'description': 'é' * 64} for i in range(100)]

    sdk.credentials = SimpleNamespace(types=types)
    page = await call('credentials.types', sdk, {'limit': 100})
    sent = _result(Outcome({'ok': True, 'result': page})).structured_content

    assert 50 < len(page['types']) < 100 and page['next_offset'] == len(page['types'])
    assert not sent.get('truncated') and len(json.dumps(sent)) <= RESULT_CHARS


@pytest.mark.asyncio
async def test_scaffold_node_renders_files_checked_against_the_catalog():
    from ai.modules.mcp.errors import ToolError

    sdk = FakeSdk()

    async def get_services():
        return {'services': {'parse': {'classType': ['text'], 'lanes': {'text': ['text']}}}}

    sdk.get_services = get_services
    result = await call('scaffold_node', sdk, {'name': 'my_node'})

    assert sorted(result['files']) == [
        'nodes/my_node/IGlobal.py',
        'nodes/my_node/IInstance.py',
        'nodes/my_node/__init__.py',
        'nodes/my_node/requirements.txt',
        'nodes/my_node/services.json',
    ]
    with pytest.raises(ToolError, match='class_type'):
        await call('scaffold_node', sdk, {'name': 'my_node', 'class_type': 'nope'})


def test_encode_turns_bytes_and_records_into_json():
    @dataclasses.dataclass
    class Check:
        id: str
        ok: bool

    encoded = functions.encode({'data': b'\x00\xff', 'checks': [Check('a', True)], 'when': {1, 2}})

    assert encoded == {'data': {'base64': 'AP8='}, 'checks': [{'id': 'a', 'ok': True}], 'when': [1, 2]}
