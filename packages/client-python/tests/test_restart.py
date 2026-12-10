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
``restart()``: the environment ``use()`` sends; the control keeps its id, so nothing is returned.

A control the restart moved off its engine says so in its status
(``awaitingRequestAfterRestart``) and in the end the task channel sends
(``reason: 'restart'``).
"""

import asyncio

from rocketride import RocketRideClient

CONTROL_ID = '=control/00000000000000000000000000000000'

# The restart reply body: the same control's stamps, its id unchanged
REPLY = {
    'id': 'acme.docBrain.webhook_1',
    'token': CONTROL_ID,
    'address': 'acme.docBrain.webhook_1',
    'projectId': 'docBrain',
    'source': 'webhook_1',
    'provider': 'webhook',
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


def test_a_restart_sends_the_clients_rocketride_values_with_the_per_call_env_on_top():
    """Only ROCKETRIDE_* client values go; the per-call env is laid over them."""
    client = _client()
    _restart(client, env={'ROCKETRIDE_MODEL': 'large'})

    command, arguments = client.sent[0]
    assert command == 'restart'
    assert arguments['env'] == {'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_MODEL': 'large'}


def test_a_restart_without_env_sends_what_use_sends():
    """An omitted env sends the client's ROCKETRIDE_* values, exactly as use() does."""
    client = _client()
    asyncio.run(client.use(pipeline=PIPELINE))
    _restart(client)

    (use_command, use_arguments), (restart_command, restart_arguments) = client.sent
    assert (use_command, restart_command) == ('execute', 'restart')
    assert use_arguments['env'] == {'ROCKETRIDE_TONE': 'dry', 'ROCKETRIDE_MODEL': 'small'}
    assert restart_arguments['env'] == use_arguments['env']


def test_a_team_restart_sends_only_an_explicit_env():
    """A team's deployed run takes no caller environment: the client's values are not sent for it."""
    client = _client()
    _restart(client, team_id='team-1')
    _restart(client, team_id='team-1', env={'ROCKETRIDE_MODEL': 'large'})

    (_, without_env), (_, with_env) = client.sent
    assert without_env['teamId'] == 'team-1' and 'env' not in without_env
    assert with_env['env'] == {'ROCKETRIDE_MODEL': 'large'}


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
    assert 'awaitingRequestAfterRestart' not in status.model_dump()
    assert 'awaitingRequestAfterRestart' not in status.model_dump(mode='json')
    assert 'awaitingRequestAfterRestart' not in status.model_dump_json()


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
