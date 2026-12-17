"""A real eaas.py validates, starts and serves a pipeline that holds a canvas note.

The canvas keeps a sticky note in a pipeline's components (provider ``annotation``). It is no node: no service
has that name. Validate named it an unknown provider and a start was refused with "The service annotation was
not found", so a pipeline could not be validated or run once it had a note on its canvas. The whole path is
exercised on a real server, since the refusals came from two layers (the engine's validate and the server's
start) that no stand-in for either would show.
"""

import asyncio
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from rocketride import RocketRideClient

_SERVER_DIR = Path(sys.executable).resolve().parent
_APIKEY = 'MYAPIKEY'

pytestmark = pytest.mark.skipif(
    not (_SERVER_DIR / 'ai' / 'eaas.py').is_file(), reason='needs the built server next to the engine'
)


def _pipeline() -> dict:
    """A webhook feeding a response, with a note beside them, as the canvas saves it; a project of its own."""
    return {
        'schema': 2,
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'name': 'Webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
            {
                'id': 'annotation_1',
                'provider': 'annotation',
                'config': {'content': 'why this pipeline exists'},
                'ui': {'nodeType': 'annotation', 'position': {'x': 40, 'y': 40}},
            },
        ],
        'source': 'webhook_1',
        'project_id': str(uuid.uuid4()),
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    """A real server with a store of its own; its log is in the test's workspace."""
    workspace = tmp_path_factory.mktemp('notes')
    port = _free_port()
    # Its own store: without RR_STORE_URL a server keeps everything under the user's home
    env = dict(os.environ, RR_APIKEY=_APIKEY, RR_STORE_URL=f'filesystem://{workspace / "store"}')
    # The server is this test's: no client variable of the runner's reaches it
    env.pop('ROCKETRIDE_URI', None)
    env.pop('ROCKETRIDE_APIKEY', None)
    with open(workspace / 'server.log', 'wb') as log:
        proc = subprocess.Popen(
            [sys.executable, 'ai/eaas.py', '--host=127.0.0.1', f'--port={port}', f'--base_port={_free_port()}'],
            cwd=_SERVER_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            yield f'http://127.0.0.1:{port}'
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


async def _connect(uri: str) -> RocketRideClient:
    deadline = time.monotonic() + 120
    while True:
        client = RocketRideClient(auth=_APIKEY, uri=uri)
        try:
            await client.connect()
            return client
        except Exception:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(1)


@pytest.mark.full
@pytest.mark.asyncio
async def test_a_pipeline_with_a_note_validates_starts_and_answers(server):
    """Validate names nothing, the reply keeps the note, the run starts, and a text sent comes back."""
    pipeline = _pipeline()
    client = await _connect(server)
    try:
        verdict = await client.validate(pipeline=pipeline)
        assert verdict.get('errors') == [], verdict.get('errors')
        # The document validate answers back is the caller's own: the canvas reads its notes from it
        assert 'annotation_1' in [component['id'] for component in verdict['pipeline']['components']]

        started = await client.use(pipeline=pipeline)
        assert started['converged'] == 'started', started
        try:
            answer = await asyncio.wait_for(client.send(started['token'], 'hello note', {}, 'text/plain'), 60)
            assert answer.get('text') == ['hello note\n\n'], answer
        finally:
            await client.terminate(started['token'])
    finally:
        await client.disconnect()
