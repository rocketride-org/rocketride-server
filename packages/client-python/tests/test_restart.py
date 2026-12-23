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
``restart()``: no environment values go with it (nor with ``use()`` or ``submit()``); the control keeps its id, so nothing is returned.

A control the restart moved off its engine says so in its status
(``awaitingRequestAfterRestart``) and in the end the task channel sends
(``reason: 'restart'``).
"""

import asyncio
import warnings

import pytest

from rocketride import RocketRideClient

CONTROL_ID = '=control/00000000000000000000000000000000'

# The restart reply body: the same control's stamps, its id unchanged
REPLY = {
    'id': 'acme.docBrain.webhook_1',
    'token': CONTROL_ID,
    'address': 'acme.docBrain.webhook_1',
    'projectId': 'docBrain',
    'source': 'webhook_1',
    'provider': 'rocketride.webhook',
    'engineKey': 'engine-1',
    'converged': 'none',
}

PIPELINE = {'schema': 2, 'project_id': 'docBrain', 'source': 'webhook_1', 'components': []}


def _client():
    """
    A client over a recorded request path that answers every command with the control's stamps.

    The environment is passed explicitly so the test never reads the
    process environment or a ``.env`` in the working directory.
    """
    # Step 1: a client whose environment holds ROCKETRIDE_* values and one other
    client = RocketRideClient(
        uri='http://localhost:1',
        auth='key',
        env={'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_MODEL': 'small', 'OTHER': 'x'},
    )

    # Step 2: record each request's command and arguments instead of sending it
    client.sent = []

    async def request(message, timeout=None):
        """Record the request and answer with the control's stamps."""
        client.sent.append((message['command'], message.get('arguments') or {}))
        return {'success': True, 'body': dict(REPLY)}

    client.request = request
    return client


def _restart(client, **kwargs):
    """Run one restart of the recorded client's control."""
    restart = client.restart(project_id='docBrain', source='webhook_1', pipeline=PIPELINE, token=CONTROL_ID, **kwargs)
    return asyncio.run(restart)


def test_no_start_or_restart_sends_the_clients_environment():
    """The client's environment is for its own connection: use(), submit() and restart() send no env."""
    client = _client()
    asyncio.run(client.use(pipeline=PIPELINE))
    asyncio.run(client.submit(pipeline=PIPELINE, data='x'))
    asyncio.run(client.submit(name='acme.docBrain', data='x'))
    _restart(client)
    _restart(client, team_id='team-1')

    assert [command for command, _ in client.sent] == ['execute', 'rrext_submit', 'rrext_submit', 'restart', 'restart']
    for _, arguments in client.sent:
        assert 'env' not in arguments
    assert client.sent[4][1]['teamId'] == 'team-1'


def test_use_accepts_an_env_and_sends_none():
    """use() kept its released env keyword: code passing one still runs, and nothing of it is sent."""
    client = _client()

    async def start():
        return await client.use(pipeline=PIPELINE, env={'ROCKETRIDE_MODEL': 'large'})

    with pytest.warns(FutureWarning, match='ignored') as told:
        result = asyncio.run(start())
    ((command, arguments),) = client.sent
    assert command == 'execute' and 'env' not in arguments
    # It names the caller's line, and the result lists the env
    (warning,) = told
    line = start.__code__.co_firstlineno + 1
    assert str(warning.message).startswith(f'{__file__}:{line}: use(env=...) is ignored')
    assert result['ignored'] == ['env']
    # Python prints the text of the line a warning is raised at, and here the env is on the caller's
    printed = warnings.formatwarning(warning.message, warning.category, warning.filename, warning.lineno)
    assert 'is ignored' in printed
    assert 'ROCKETRIDE_MODEL' not in printed and 'large' not in printed


@pytest.mark.parametrize('before, after, ignored', [({'A': 'b'}, {}, ['env']), ({}, {'A': 'b'}, None)])
def test_use_judges_the_env_as_it_was_passed(before, after, ignored):
    """The caller changes its dictionary while the server answers: the warning and the result still agree."""
    client, env = _client(), dict(before)
    real = client.call

    async def call(command, **arguments):
        env.clear()
        env.update(after)
        return await real(command, **arguments)

    client.call = call
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter('always')
        result = asyncio.run(client.use(pipeline=PIPELINE, env=env))
    assert len(told) == len(ignored or [])
    assert result.get('ignored') == ignored


def test_use_keeps_what_the_server_ignored():
    """The server's own list stays, with env after it."""
    client = _client()
    real = client.call

    async def call(command, **arguments):
        return {**await real(command, **arguments), 'ignored': ['threads']}

    client.call = call
    with pytest.warns(FutureWarning):
        result = asyncio.run(client.use(pipeline=PIPELINE, env={'A': 'b'}))
    assert result['ignored'] == ['threads', 'env']


@pytest.mark.parametrize('options', [{}, {'env': None}, {'env': {}}])
def test_use_without_an_env_warns_nothing(options):
    """No env, or an empty one: no warning, and the reply is the server's own."""
    client = _client()
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        result = asyncio.run(client.use(pipeline=PIPELINE, **options))
    assert 'ignored' not in result


def test_submit_and_restart_take_no_env():
    """The env keyword is gone from both: passing one is a TypeError before anything is sent."""
    client = _client()
    for call in (
        lambda: client.submit(name='acme.docBrain', data='x', env={'ROCKETRIDE_MODEL': 'large'}),
        lambda: _restart(client, env={'ROCKETRIDE_MODEL': 'large'}),
    ):
        try:
            coroutine = call()
            if asyncio.iscoroutine(coroutine):
                asyncio.run(coroutine)
        except TypeError as error:
            assert 'env' in str(error)
        else:
            raise AssertionError('expected a TypeError for env')
    assert client.sent == []


def test_a_restart_returns_nothing_the_control_keeps_its_id():
    """The server answers with the same control id: there is nothing for the caller to read back."""
    assert _restart(_client()) is None


def test_a_moved_controls_status_carries_the_restart_signal():
    """The status of a control a restart moved reads stopped and says it awaits its next request."""
    from rocketride import TASK_STATE, TASK_STATUS

    # The body the server answers for a moved control, parsed as the typed status
    status = TASK_STATUS(
        name='webhook_1',
        project_id='docBrain',
        source='webhook_1',
        completed=True,
        state=TASK_STATE.CANCELLED.value,
        status='Stopped',
        awaitingRequestAfterRestart=True,
    )

    assert status.awaitingRequestAfterRestart is True
    assert status.model_dump()['awaitingRequestAfterRestart'] is True


def test_every_other_status_leaves_the_restart_signal_out():
    """The server dumps this model for every status: an unset signal stays off the wire, as before."""
    from rocketride import TASK_STATUS

    status = TASK_STATUS(name='webhook_1', project_id='docBrain', source='webhook_1')

    assert status.awaitingRequestAfterRestart is None
    for optional in ('awaitingRequestAfterRestart', 'address', 'controlId', 'engine', 'engineState'):
        assert optional not in status.model_dump()
        assert optional not in status.model_dump(mode='json')
        assert optional not in status.model_dump_json()


def test_task_status_preserves_control_and_engine_fields():
    """TASK_STATUS declares and preserves address, controlId, engine, and engineState from rrext_get_task_status."""
    from rocketride import TASK_STATUS

    status = TASK_STATUS(
        name='webhook_1',
        project_id='docBrain',
        source='webhook_1',
        address='acme.docBrain.webhook_1',
        controlId='=control/0123456789abcdef0123456789abcdef',
        engine={'availability': 'stopped'},
        engineState='stopped',
    )
    dumped = status.model_dump()
    assert dumped['address'] == 'acme.docBrain.webhook_1'
    assert dumped['controlId'] == '=control/0123456789abcdef0123456789abcdef'
    assert dumped['engine'] == {'availability': 'stopped'}
    assert dumped['engineState'] == 'stopped'


def test_the_end_of_a_moved_control_names_its_reason():
    """The task channel's end for a moved control says a restart ended it; ``reason`` is optional on the type."""
    from rocketride.types.events import TASK_EVENT_END

    ended: TASK_EVENT_END = {
        'action': 'end',
        'name': 'webhook_1',
        'projectId': 'docBrain',
        'source': 'webhook_1',
        'reason': 'restart',
    }

    assert 'reason' in TASK_EVENT_END.__optional_keys__
    assert ended['reason'] == 'restart'
