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
A pipeline built in code that holds NaN, inf or -inf is refused before anything is sent.

``json.dumps`` writes the three as the literals ``NaN``, ``Infinity`` and ``-Infinity``, which are
not JSON, and the server's ``json.loads`` accepts them, so such a node setting would validate and
run. ``use``, ``submit``, ``validate``, ``restart`` and ``deploy.add`` refuse it with a ValueError
naming where the number sits (``components[0].config.threshold``), as the TypeScript client does.
"""

import asyncio
import json

import pytest

from rocketride import RocketRideClient

CONTROL_ID = '=control/00000000000000000000000000000000'

# One answer that satisfies every command under test: a control id for use(), the two lists for
# validate(), and a body for the others
REPLY = {'token': CONTROL_ID, 'errors': [], 'warnings': []}

# The three values JSON cannot carry
NON_FINITE = [float('nan'), float('inf'), float('-inf')]


def _client():
    """
    A client whose requests are recorded as the JSON text the transport would send, never sent.

    Returns:
        The client, with ``sent`` holding each request's serialized text.
    """
    # Step 1: an explicit environment, so the test never reads the process's or a .env
    client = RocketRideClient(uri='http://localhost:1', auth='key', env={})

    # Step 2: record what would go on the wire, serialized as the websocket transport does; a bytes
    # payload travels beside the JSON there, so here it stands as its length
    client.sent = []

    async def request(message, timeout=None):
        """Record the request's wire text and answer with the shared reply."""
        client.sent.append(json.dumps(message, default=lambda item: f'<{len(item)} bytes>'))
        return {'success': True, 'body': dict(REPLY)}

    client.request = request
    return client


def _pipeline(value):
    """
    A flat pipeline whose one node setting is ``value``, nested in a component's config.

    Args:
        value: The setting.

    Returns:
        The pipeline dict.
    """
    # The setting is added after the component is written: `threshold` is no setting of the webhook node, and
    # these tests never reach a server that would resolve it; only its place in the pipeline matters to them
    component = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {}}
    component['config']['threshold'] = value
    return {
        'schema': 2,
        'project_id': 'p1',
        'name': 'p',
        'source': 'webhook_1',
        'components': [component],
    }


# Each entry point, called with a pipeline built in code
ENTRY_POINTS = [
    ('use', lambda client, pipeline: client.use(pipeline=pipeline)),
    ('submit', lambda client, pipeline: client.submit(pipeline=pipeline, data='x')),
    ('validate', lambda client, pipeline: client.validate(pipeline=pipeline)),
    (
        'restart',
        lambda client, pipeline: client.restart(
            project_id='p1', source='webhook_1', pipeline=pipeline, token=CONTROL_ID
        ),
    ),
    ('deploy.add', lambda client, pipeline: client.deploy.add(pipeline)),
]


def _outcome(call, client, pipeline):
    """
    Run one entry point and return what it raised, or None when it returned.

    Args:
        call: The entry point, as in ``ENTRY_POINTS``.
        client: The recording client.
        pipeline: The pipeline to pass.

    Returns:
        The exception raised, or None.
    """
    # The exception is returned rather than raised, so each case asserts on it with its own words
    try:
        asyncio.run(call(client, pipeline))
    except Exception as error:  # noqa: BLE001 - the case reports whatever came back
        return error
    return None


@pytest.mark.parametrize('name,call', ENTRY_POINTS, ids=[name for name, _ in ENTRY_POINTS])
@pytest.mark.parametrize('value', NON_FINITE, ids=['nan', 'inf', '-inf'])
def test_a_non_finite_setting_is_refused_by_its_path_before_anything_is_sent(name, call, value):
    """Each entry point raises a ValueError naming the setting's path, and sends nothing."""
    client = _client()

    error = _outcome(call, client, _pipeline(value))

    assert client.sent == [], f'{name} sent a non-finite setting: {client.sent}'
    assert isinstance(error, ValueError), f'{name} raised {error!r}, not a ValueError'
    assert 'components[0].config.threshold' in str(error), str(error)


def test_use_refuses_a_non_finite_setting_inside_the_pipeline_wrapper():
    """use() unwraps ``{'pipeline': {...}}``; the path is inside the pipeline it sends."""
    client = _client()

    error = _outcome(ENTRY_POINTS[0][1], client, {'pipeline': _pipeline(float('nan'))})

    assert client.sent == [], client.sent
    assert isinstance(error, ValueError) and 'components[0].config.threshold' in str(error), repr(error)


def test_a_finite_pipeline_is_sent_unchanged():
    """A finite setting goes out as written, through every entry point."""
    for name, call in ENTRY_POINTS:
        client = _client()

        error = _outcome(call, client, _pipeline(0.5))

        assert error is None, f'{name} raised {error!r}'
        assert len(client.sent) == 1 and '"threshold": 0.5' in client.sent[0], (name, client.sent)


def test_a_reference_cycle_is_walked_once_and_a_non_finite_setting_beside_it_is_still_refused():
    """A pipeline that refers to itself does not recurse forever, and the walk still finds the NaN."""
    client = _client()
    pipeline = _pipeline(float('nan'))
    component = pipeline['components'][0]
    # The cycle comes BEFORE the NaN in the walk's order, so a walk without a guard never reaches it
    component['config'] = {'self': component, 'threshold': float('nan')}

    error = _outcome(ENTRY_POINTS[2][1], client, pipeline)

    assert client.sent == [], client.sent
    assert isinstance(error, ValueError) and 'components[0].config.threshold' in str(error), repr(error)
