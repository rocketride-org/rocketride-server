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
The server log line of a refused call (``refusal_log``): which calls leave one, and what it may say.

The connection, the control registry and the account are the server's own classes; a test that needs a refusal the
small server here cannot reach makes the handler raise it.
"""

import asyncio
import errno
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.account.base import OutOfCreditsError, SubscriptionRequiredError
from ai.modules.task import refusal_log
from ai.modules.task.task_conn import TaskConn
from ai.modules.task.task_server_facade import _InProcessConn, _InProcessTransport, start_server_task
from ai.modules.task.types import SessionChanged, TaskError, TaskPermissionDenied

from . import test_task_engine as engine_tests
from . import run_log_helpers as helpers
from .test_security_matrix_identity import _account, _control, _server

catalog, engines, run = helpers.catalog, helpers.engines, helpers.run

UUID = '1f0c9a52-7a39-4c5b-9b3f-2a64c1f5d7aa'
WHO = 'user user-a, org org-1, connection 7'

#: What a client can paste in a wrong place. None is real: each was typed for this test
KEYS = {
    'rocketride': 'rr_' + 'aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5bC7dE9f',
    'urlsafe with dashes': 'rr_aB3-dE5_fG7-hJ9_kL1-mN3_pQ5-rS7_tU9-vW1_xY3',
    'openai': 'sk-proj-' + 'T3BlbkFJ9aK2mQ8xV5nR7wE1' + '-_' + 'Zp4Yc6Hd',
    'anthropic': 'sk-ant-api03-' + 'k9Lm2Nq8Rt5Vx1Zb4Dg7Hj0' + '-AA',
    'github': 'ghp_' + 'a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8',
    'aws': 'AKIA' + 'Z7Q2M9X4T6B8N1V3',
    'slack': 'xoxb-' + '123456789012-1234567890123-aBcD1234eFgH5678iJkL9012',  # gitleaks:allow (a fixture)
    'hex': '9f86d081884c7d659a2feaa0c55ad015',
    'jwt': 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N',  # gitleaks:allow (a fixture)
    'sendgrid': 'SG.' + 'ngeVfQFYQlKU0ufo8x5d1A' + '.TwL2iGABf9DHoTf09kqeF8tAmbihYzrnopKc1s5cr',
    'license': 'ABCD-1234-EFGH-5678-IJKL-9012',
    'hex in groups': '9f86d081-884c7d65-9a2feaa0-c55ad015',
    'groups': 'TQ3K9_7H2P4_M8N6R',
    'card': '4111-1111-1111-1111',
    'behind a uuid': UUID + '-aB3dE5fG7hJ9kL1m',
    'a pass phrase': 'my password is hunter2',
    'a line break': 'x\nWarning: Refused: submit TASK_STOPPED, acme.paid',
}


@pytest.fixture
def lines(monkeypatch):
    """The lines written to the server's log."""
    written = []
    monkeypatch.setattr(refusal_log, 'warning', written.append)
    return written


def _conn(server=None, cls=TaskConn, **account):
    if cls is _InProcessConn:
        conn = cls(server or _server())
    else:
        conn = cls(7, server or _server(), _InProcessTransport())
    conn._authenticated, conn._account_info = True, _account(**account)
    return conn


async def _call(conn, command, arguments):
    """Send one request over the connection, as a client's socket does; the answer it gets."""
    await conn.on_receive({'type': 'request', 'seq': 3, 'command': command, 'arguments': arguments})
    return conn._transport.get_response()


def _refuse(monkeypatch, error, handler='on_rrext_submit'):
    async def handle(self, request):
        raise error

    monkeypatch.setattr(TaskConn, handler, handle)


def _not_found(address):
    return TaskError(TaskError.NOT_REGISTERED, f'Your pipeline is not running ({address!r})', address=address)


# ==== One line for each refused call ================================================================================

STARTS = [
    ('submit', 'rrext_submit', {}),
    ('open', 'rrext_process', {'subcommand': 'open'}),
    ('open', 'rrext_process', {'subcommand': 'open', 'pipeId': 3}),
    ('process', 'rrext_process', {'subcommand': 'process'}),
    ('tool', 'rrext_process', {'subcommand': 'tool'}),
    ('execute', 'execute', {}),
]


@pytest.mark.parametrize('called, command, arguments', STARTS)
async def test_each_call_that_starts_work_leaves_one_line(lines, monkeypatch, called, command, arguments):
    _refuse(monkeypatch, _not_found('acme.nosuch'), f'on_{command}')
    named = {'name' if command == 'rrext_submit' else 'token': 'acme.nosuch', 'data': 'hello'}
    answer = await _call(_conn(), command, {**arguments, **named})
    assert answer['code'] == 'TASK_NOT_REGISTERED'
    assert lines == [f'Refused: {called} TASK_NOT_REGISTERED, acme.nosuch, {WHO}']


@pytest.mark.parametrize(
    'error, word',
    [
        (TaskError(TaskError.PARAM_REJECTED, 'params rejected: zzbad'), 'TASK_PARAM_REJECTED'),
        (TaskError(TaskError.PAYLOAD_TOO_LARGE, 'too large', limit=1), 'TASK_PAYLOAD_TOO_LARGE'),
        (TaskPermissionDenied('Access denied'), 'TASK_PERMISSION_DENIED'),
        (PermissionError('Invalid account plan for pipeline'), 'permission'),
        (OutOfCreditsError('no credit'), 'OUT_OF_CREDITS'),
        (SubscriptionRequiredError('subscribe'), 'SUBSCRIPTION_REQUIRED'),
    ],
)
async def test_the_line_names_the_refusal(lines, monkeypatch, error, word):
    _refuse(monkeypatch, error)
    await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'})
    assert lines == [f'Refused: submit {word}, acme.docBrain, {WHO}']


async def test_the_line_says_what_the_caller_was_answered_with(lines, monkeypatch):
    """The last error the handler made an answer of, when it made more than one."""

    async def handle(self, request):
        self.build_exception(request, _not_found('acme.docBrain'))
        raise TaskPermissionDenied('Access denied')

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', handle)
    assert (await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'}))['code'] == 'TASK_PERMISSION_DENIED'
    assert lines == [f'Refused: submit TASK_PERMISSION_DENIED, acme.docBrain, {WHO}']


@pytest.mark.parametrize('arguments', [['acme.docBrain'], 'acme.docBrain', 12, None])
async def test_a_call_whose_arguments_are_no_object_leaves_a_line(lines, arguments):
    assert not (await _call(_conn(endpoints=['acme.docBrain.*']), 'execute', arguments))['success']
    assert lines == [f'Refused: execute permission, address not shown, {WHO}']


async def test_a_key_that_may_not_start_runs_leaves_a_line(lines):
    """A key bound to one address sends execute: refused before any handler, with no code."""
    conn = _conn(endpoints=['acme.docBrain.*'])
    answer = await _call(conn, 'execute', {'pipeline': {'project_id': 'docBrain', 'source': 'webhook_1'}})
    assert not answer['success'] and 'code' not in answer
    assert lines == [f'Refused: execute permission, pipeline docBrain.webhook_1, {WHO}']
    await _call(conn, 'rrext_account_me', {})
    assert len(lines) == 1


# ==== No other lines ================================================================================================


@pytest.mark.parametrize(
    'error',
    [
        TaskError(TaskError.CANCELLED, 'cancelled'),
        TaskError(TaskError.PARAM_REJECTED, 'a node said so', from_engine=True),
        TaskError('NODE_MADE_THIS_UP', 'a node said so'),
        RuntimeError('a node failed'),
        ValueError('a bad frame'),
        SessionChanged('the session changed'),
        PermissionError(errno.EACCES, 'the disk', '/srv/x'),
    ],
)
async def test_an_error_that_is_not_a_refusal_leaves_none(lines, monkeypatch, error):
    _refuse(monkeypatch, error)
    assert not (await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'}))['success']
    assert lines == []


@pytest.mark.parametrize('error', [OutOfCreditsError('no credit'), SubscriptionRequiredError('subscribe')])
async def test_a_bill_the_engine_reports_is_a_refusal(lines, monkeypatch, error):
    _refuse(monkeypatch, error, 'on_rrext_process')
    await _call(_conn(), 'rrext_process', {'subcommand': 'process', 'token': 'acme.docBrain'})
    assert [line.split(',')[0] for line in lines] == [f'Refused: process {error.code}']


async def test_an_error_the_engine_answered_is_marked_where_it_comes_in():
    engine = engine_tests._task(pipeline={'schema': 2, 'source': 'src-id', 'components': []})
    answer = {'success': False, 'code': TaskError.PARAM_REJECTED, 'message': 'a node said so'}
    engine._data_lock, engine._channel_signalled = asyncio.Lock(), False
    engine._data_client = SimpleNamespace(dap_request=AsyncMock(return_value=answer), did_fail=lambda r: True)
    with pytest.raises(TaskError) as raised:
        await engine._send_data({'command': 'rrext_process', 'arguments': {}})
    assert raised.value.code == TaskError.PARAM_REJECTED and raised.value.from_engine


@pytest.mark.parametrize(
    'command, arguments',
    [
        ('rrext_process', {'subcommand': 'write', 'pipeId': 4}),
        ('rrext_process', {'subcommand': 'close', 'pipeId': 4}),
        ('rrext_process', {'subcommand': 'tool', 'pipeId': 4}),
        ('rrext_process', {'subcommand': 'acme.secret'}),
        ('rrext_process', None),
        ('rrext_get_task_status', {'token': '=control/' + '0' * 32}),
        ('terminate', {'token': '=control/' + '0' * 32}),
        ('restart', {'token': '=control/' + '0' * 32, 'pipeline': {'project_id': 'docBrain'}}),
    ],
)
async def test_later_frames_and_questions_leave_none(lines, command, arguments):
    assert not (await _call(_conn(), command, arguments))['success']
    assert lines == []


async def test_a_stream_frame_leaves_none(lines):
    conn = _conn()
    body = {'pipeId': 4, 'token': '=control/' + '0' * 32}
    await conn.on_receive({'type': 'event', 'event': 'rrext_write_stream', 'seq': 9, 'body': body})
    assert lines == []


async def test_a_call_that_succeeds_leaves_none(lines, monkeypatch):
    async def handle(self, request):
        return self.build_response(request, body={})

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', handle)
    assert (await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'}))['success']
    assert lines == []


async def test_the_servers_own_connection_leaves_it_to_the_callers(lines, monkeypatch):
    """The first call of a published pipe starts it through an inner connection: one refusal, one line, the caller's."""
    server = _server()
    _refuse(monkeypatch, TaskError(TaskError.AUTH_REQUIRED, 'pick a key'), 'on_execute')

    async def submit(self, request):
        inner = _conn(server, _InProcessConn, user_id='the-publisher')
        await inner.request('execute', arguments={'pipeline': {'project_id': 'docBrain'}})

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', submit)
    assert (await _call(_conn(server), 'rrext_submit', {'name': 'acme.docBrain'}))['code'] == 'TASK_AUTH_REQUIRED'
    assert lines == [f'Refused: submit TASK_AUTH_REQUIRED, acme.docBrain, {WHO}']


async def test_the_servers_own_connection_leaves_a_key_that_may_not_start_runs_to_the_caller_too(lines):
    """The same refusal before any handler: raised to who asked for the start, and no line of the inner connection."""
    server = _server()
    server._server.authenticate_credential = AsyncMock(return_value=_account(endpoints=['acme.docBrain.*']))
    with pytest.raises(RuntimeError, match='not permitted for an API key with an endpoints scope'):
        await start_server_task(server, 'rr_key', {'project_id': 'docBrain', 'source': 'webhook_1'})
    assert lines == []


async def test_the_owner_of_the_pipe_called_sees_nothing_of_it(lines, run):
    """A refused call on a live run writes the server's line, and nothing to that run's log or its monitors."""
    this = await run('full')
    conn = _conn(this.server)
    conn._account_info = this.conn._account_info
    reader = helpers.reader_of(this.disk, this.spool, 'docBrain', 'webhook_1')
    before, sent = await reader.read(), this.delivered.await_count
    arguments = {'subcommand': 'process', 'token': this.control.key, 'pipelineTraceLevel': 'everything'}
    assert (await _call(conn, 'rrext_process', arguments))['code'] == 'TASK_INVALID_ARGUMENT'
    assert len(lines) == 1 and lines[0].startswith('Refused: process TASK_INVALID_ARGUMENT, ')
    assert await reader.read() == before and this.delivered.await_count == sent


# ==== What the line may say =========================================================================================


async def test_two_calls_at_once_each_answer_for_themselves(lines, monkeypatch):
    """A refused call that ends while another one runs: the other leaves no line, and not the first one's."""
    refused, conn = asyncio.Event(), _conn()

    async def handle(self, request):
        if request['arguments']['name'] == 'acme.nosuch':
            raise _not_found('acme.nosuch')
        await refused.wait()
        return self.build_response(request)

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', handle)
    good = asyncio.create_task(_call(conn, 'rrext_submit', {'name': 'acme.docBrain'}))
    await asyncio.sleep(0)
    await _call(_conn(), 'rrext_submit', {'name': 'acme.nosuch'})
    refused.set()
    assert (await good)['success']
    assert lines == [f'Refused: submit TASK_NOT_REGISTERED, acme.nosuch, {WHO}']


async def test_the_caller_is_who_sent_it_though_the_session_changed_since(lines, monkeypatch):
    """A refusal that was raised before the change is seen; one that only says the session changed leaves no line."""

    async def handle(self, request):
        self._account_info = _account(user_id='someone-else')
        self._session_epoch += 1
        raise _not_found('acme.docBrain')

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', handle)
    answer = await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'})
    assert 'session changed' in answer['message']
    assert lines == [f'Refused: submit TASK_NOT_REGISTERED, acme.docBrain, {WHO}']


@pytest.mark.parametrize(
    'name, shown',
    [
        ('acme.docBrain', 'acme.docBrain'),
        ('acme.docBrain.webhook_1:12', 'acme.docBrain.webhook_1:12'),
        (f'acme.{UUID}', f'acme.{UUID}'),
        ('acme.customer-support-chatbot-2', 'acme.customer-support-chatbot-2'),
        ('acme.test-2026-beta', 'acme.test-2026-beta'),
        ('acme.sales-notes-chats', 'acme.sales-notes-chats'),
        ('acme.customer-2024beta', 'acme.customer-2024beta'),
        ('@me/acme.docBrain', 'acme.docBrain'),
        ('@The Secret Merger/acme.docBrain', 'acme.docBrain'),
        ('=team/team-9/acme.docBrain:3', 'acme.docBrain:3'),
        ('acme.' + 'p' * 5000, 'acme.' + 'p' * 195),
        ('acme.docBrain:999999', 'acme.docBrain:999999'),
        ('acme.docBrain:4111111111111111', 'acme.docBrain'),
        ('acme.docBrain:' + '9' * 5000, 'address not shown'),
        ('acme.' + 'p' * 190 + KEYS['hex'], 'acme.(not shown)'),
        ('other.docBrain', 'address not shown'),
        ('other.live', 'other.live'),
        ('other.live.parsePDF', 'other.live.parsePDF'),
        ('a word', 'address not shown'),
        ('', 'address not shown'),
        (None, 'address not shown'),
        (12, 'address not shown'),
        (['acme.docBrain'], 'address not shown'),
    ],
)
async def test_how_an_address_is_written(lines, monkeypatch, name, shown):
    server = _server()
    _control(server, developer_id='other', project_id='live')
    _refuse(monkeypatch, _not_found(name))
    await _call(_conn(server), 'rrext_submit', {'name': name})
    assert lines == [f'Refused: submit TASK_NOT_REGISTERED, {shown}, {WHO}']


async def test_the_callers_own_developer_id_is_shown_whatever_its_form(lines, monkeypatch):
    """It is the server's word for who called, not something a caller pasted."""
    conn, own = _conn(), KEYS['hex']
    conn._account_info.organization['developerId'] = own
    _refuse(monkeypatch, _not_found(f'{own}.docBrain'))
    await _call(conn, 'rrext_submit', {'name': f'{own}.docBrain'})
    assert lines[0].split(', ')[1] == f'{own}.docBrain'


async def test_the_address_the_server_found_is_shown(lines, monkeypatch):
    """A pipe of another developer, found in the store and refused for want of a subscription."""
    error = SubscriptionRequiredError('subscribe')
    for found, shown in (
        ('other.paid.webhook_1', 'other.paid.webhook_1'),
        ('other.' + 'p' * 300, 'other.' + 'p' * 194),
    ):
        error.address = found
        _refuse(monkeypatch, error)
        await _call(_conn(), 'rrext_submit', {'name': 'other.paid'})
        assert lines.pop() == f'Refused: submit SUBSCRIPTION_REQUIRED, {shown}, {WHO}'


async def test_a_run_named_by_its_id_shows_the_callers_own_run_only(lines):
    server = _server()
    mine = _control(server)
    other = _control(server, user_id='user-b', project_id='theirs', developer_id='other')
    conn = _conn(server, endpoints=['acme.elsewhere.*'])
    for control_id in (mine.control_id, other.control_id, '=control/' + '0' * 32):
        answer = await _call(conn, 'rrext_process', {'subcommand': 'open', 'token': control_id})
        assert not answer['success']
    shown = ['acme.docBrain.parsePDF', 'address not shown', 'address not shown']
    assert lines == [f'Refused: open TASK_PERMISSION_DENIED, {address}, {WHO}' for address in shown]


@pytest.mark.parametrize(
    'arguments, shown',
    [
        ({'pipeline': {'project_id': UUID, 'source': 'webhook_1'}}, f'pipeline {UUID}.webhook_1'),
        ({'pipeline': {'project_id': UUID, 'source': 'webhook_1'}, 'source': 'chat_1'}, f'pipeline {UUID}.chat_1'),
        ({'pipeline': {'project_id': 'docBrain'}}, 'pipeline docBrain.(none)'),
        ({'pipeline': {'project_id': 'a b', 'source': {'x': 1}}}, 'pipeline (not shown).(not shown)'),
        ({'pipeline': {'project_id': 'docBrain', 'source': 'chat_1', 'components': []}}, 'pipeline docBrain.chat_1'),
        ({'pipeline': 'not an object'}, 'address not shown'),
        ({'app': {'appId': 'acme.shop', 'pipe': 'checkout'}}, 'address not shown'),
    ],
)
async def test_how_a_pipeline_sent_along_is_written(lines, monkeypatch, arguments, shown):
    error = PermissionError('no')
    error.address = 'acme.the_word_sent_as_token.webhook_1'
    _refuse(monkeypatch, error if 'components' in str(arguments) or 'app' in arguments else PermissionError('no'))
    await _call(_conn(), 'rrext_submit', arguments)
    assert lines == [f'Refused: submit permission, {shown}, {WHO}']


SENT = {'project_id': 'docBrain', 'source': 'chat_1'}


@pytest.mark.parametrize(
    'command, arguments, shown',
    [
        # A frame names its pipe by the token alone
        ('rrext_process', {'token': 'acme.docBrain.parsePDF', 'source': 'other'}, 'acme.docBrain.parsePDF'),
        ('rrext_process', {'token': 'acme.docBrain.parsePDF', 'pipeline': {**SENT, 'project_id': 'other'}}, None),
        ('rrext_process', {'token': 'acme.docBrain.parsePDF', 'app': {'appId': 'acme.shop'}}, None),
        ('rrext_submit', {'name': 'acme.docBrain.parsePDF', 'source': 'other'}, 'acme.docBrain.other'),
        # A token sent with a pipeline takes its project id's place
        ('execute', {'pipeline': SENT, 'token': 'renamed'}, 'pipeline renamed.chat_1'),
        ('rrext_submit', {'pipeline': SENT, 'token': 'renamed', 'source': 'other'}, 'pipeline renamed.other'),
        ('execute', {'pipeline': SENT, 'token': KEYS['hex']}, 'pipeline (not shown).chat_1'),
    ],
)
async def test_the_line_names_what_the_command_calls(lines, monkeypatch, command, arguments, shown):
    _refuse(monkeypatch, PermissionError('no'), f'on_{command}')
    await _call(_conn(), command, {'subcommand': 'open', **arguments})
    assert lines[0].split(', ')[1] == (shown or arguments['token'])


@pytest.mark.parametrize('key', KEYS.values(), ids=KEYS)
async def test_a_key_in_any_place_stays_out_of_the_log(lines, monkeypatch, key):
    """Pasted as the address, the team, the pipe, the source, the version, or anywhere in a pipeline or a request."""
    names = [key, f'{key}.docBrain', f'acme.{key}', f'acme.docBrain.{key}', f'acme.docBrain:{key}', f'other.{key}']
    names += [f'@{key}/acme.docBrain', f'=team/{key}/acme.docBrain', f'=control/{key}', f'other.live.{key}']
    places = [{'name': name} for name in names]
    places += [{'name': 'acme.docBrain', field: key} for field in ('source', 'data', 'mimetype', 'team', 'zz', key)]
    places += [{'name': 'acme.docBrain', 'params': {key: key}, 'objinfo': {'name': key}}]
    places += [{'pipeline': {'project_id': a, 'source': b}} for a, b in ((key, 'chat_1'), ('docBrain', key))]
    places += [{'pipeline': {'project_id': 'docBrain', 'source': 'chat_1', 'components': [{'id': key}], key: key}}]
    places += [{'app': {'appId': key, 'pipe': key}}, {'name': 'acme.docBrain', 'pipeline': key}]
    server = _server()
    _control(server, developer_id='other', project_id='live')
    for command, handler in (('rrext_submit', 'on_rrext_submit'), ('rrext_process', 'on_rrext_process')):
        _refuse(monkeypatch, TaskError(TaskError.INVALID_ARGUMENT, f'{key!r} is not an address', field=key), handler)
        for place in places:
            lines.clear()
            place = {**place, 'subcommand': 'open', 'token': place.get('name')}
            await _call(_conn(server), command, place)
            assert len(lines) == 1 and '\n' not in lines[0]
            assert not [part for part in key.split('.') if len(part) > 3 and part in lines[0]], (place, lines)


@pytest.mark.parametrize('key', [key for name, key in KEYS.items() if '.' not in key], ids=lambda key: key[:6])
async def test_a_key_in_an_address_the_server_knows_stays_out_too(lines, monkeypatch, key):
    """A run or a pipe whose own ids hold what a caller sent: its address is found, and still checked part by part."""
    server = _server()
    if key.isascii() and all(letter.isalnum() or letter in '-_' for letter in key):
        ran = _control(server, project_id=key)
        _control(server, developer_id='other', project_id='live', source=key)
        _refuse(monkeypatch, PermissionError('no'), 'on_rrext_process')
        for token in (ran.control_id, f'acme.{key}', f'other.live.{key}'):
            await _call(_conn(server), 'rrext_process', {'subcommand': 'open', 'token': token})
        assert [line.split(', ')[1] for line in lines] == [
            'acme.(not shown).parsePDF',
            'acme.(not shown)',
            'other.live.(not shown)',
        ]
    for place in (f'acme.{key}.chat_1', f'acme.docBrain.{key}', f'{key}.docBrain'):
        error = TaskError(TaskError.PARAM_REJECTED, 'params rejected', address=place)
        _refuse(monkeypatch, error)
        for arguments in ({'name': 'acme.docBrain'}, {'pipeline': {'project_id': key}, 'token': key}):
            lines.clear()
            await _call(_conn(server), 'rrext_submit', arguments)
            assert len(lines) == 1 and '(not shown)' in lines[0] and key not in lines[0]


async def test_who_called_is_one_word_each(lines, monkeypatch):
    _refuse(monkeypatch, PermissionError('no'))
    conn = _conn(user_id='a\nb, org x')
    conn._account_info.organization['id'] = None
    await _call(conn, 'rrext_submit', {'name': 'acme.docBrain'})
    assert lines == ['Refused: submit permission, acme.docBrain, user a_b__org_x, org none, connection 7']


@pytest.mark.parametrize('broken', ['warning', '_address'])
async def test_a_line_that_cannot_be_written_changes_nothing(monkeypatch, broken):
    _refuse(monkeypatch, _not_found('acme.docBrain'))
    expected = await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'})

    def fail(*_args):
        raise OSError('the log is gone')

    written = []
    monkeypatch.setattr(refusal_log, 'warning', written.append)
    monkeypatch.setattr(refusal_log, broken, fail)
    assert await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'}) == expected
    # An address that cannot be read costs the address, not the line
    assert written == (
        [] if broken == 'warning' else [f'Refused: submit TASK_NOT_REGISTERED, address not shown, {WHO}']
    )


async def test_what_kept_a_line_from_being_written_is_not_quoted(monkeypatch):
    _refuse(monkeypatch, _not_found('acme.docBrain'))
    said = []
    monkeypatch.setattr(refusal_log, 'debug', said.append)
    monkeypatch.setattr(refusal_log, 'warning', lambda line: int(KEYS['github']))
    await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'})
    assert said == ['A refused call was not logged: ValueError']


async def test_a_refused_call_that_gets_no_answer_leaves_its_line(lines, monkeypatch):
    async def handle(self, request):
        self.build_exception(request, PermissionError('no'))

    monkeypatch.setattr(TaskConn, 'on_rrext_submit', handle)
    await _call(_conn(), 'rrext_submit', {'name': 'acme.docBrain'})
    assert lines == [f'Refused: submit permission, acme.docBrain, {WHO}']


async def test_every_code_of_the_server_is_on_the_list():
    codes = {value for name, value in vars(TaskError).items() if name.isupper() and isinstance(value, str)}
    assert codes - refusal_log.CODES == {TaskError.CANCELLED}
    assert refusal_log.CODES - codes == {'OUT_OF_CREDITS', 'SUBSCRIPTION_REQUIRED', 'masking_failed'}
