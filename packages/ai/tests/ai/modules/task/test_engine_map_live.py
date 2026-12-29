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
The engine map against a real server and a real engine.

A client subscribes to DASHBOARD on the wildcard and keeps a map from the one
snapshot and the updates that follow, exactly as the monitor does: rows
replaced by id, removed rows dropped. A run is started, sent one object and
stopped, and the client's map is checked at each step. At the end the map the
client built from events must equal a fresh snapshot.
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
_KINDS = ('controls', 'engines', 'globalSets')
_ROW_ID = {'controls': 'controlId', 'engines': 'id', 'globalSets': 'id'}

pytestmark = pytest.mark.skipif(
    not (_SERVER_DIR / 'ai' / 'eaas.py').is_file(), reason='needs the built server next to the engine'
)


def _pipeline() -> dict:
    """A pipeline of its own: a webhook source into a node with an IGlobal that does nothing with plain text."""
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
                'id': 'probe_1',
                'provider': 'rocketride.test_crash',
                'config': {},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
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
    """A real server with its own store."""
    workspace = tmp_path_factory.mktemp('engine-map')
    port = _free_port()
    args = [sys.executable, 'ai/eaas.py', f'--port={port}', f'--base_port={_free_port()}']
    env = dict(
        os.environ,
        RR_APIKEY=_APIKEY,
        RR_CRASHDB_DIR=str(workspace / 'crashdb'),
        RR_STORE_URL=f'filesystem://{workspace / "store"}',
    )
    with open(workspace / 'server.log', 'wb') as log:
        proc = subprocess.Popen(args, cwd=_SERVER_DIR, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            yield {'uri': f'http://127.0.0.1:{port}', 'log': workspace / 'server.log'}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


class _Map:
    """What a monitor keeps: the rows by id, from one snapshot and the updates after it."""

    def __init__(self) -> None:
        self.rows = {kind: {} for kind in _KINDS}
        self.seqs = []
        self.snapshots = 0

    async def on_event(self, message) -> None:
        """Apply one event as the monitor does."""
        if message.get('event') != 'apaevt_dashboard':
            return
        body = message.get('body') or {}
        if body.get('action') == 'engine_map':
            self.snapshots += 1
            self.seqs = [body['seq']]
            self.rows = {kind: {row[_ROW_ID[kind]]: row for row in body[kind]} for kind in _KINDS}
        elif body.get('action') == 'engine_map_update':
            self.seqs.append(body['seq'])
            for kind in _KINDS:
                for row in body[kind]:
                    self.rows[kind][row[_ROW_ID[kind]]] = row
                for row_id in body['removed'][kind]:
                    self.rows[kind].pop(row_id, None)

    async def until(self, what, describe: str, server) -> None:
        """Wait for ``what()`` to hold of the map."""
        deadline = time.monotonic() + 90
        while not what():
            assert time.monotonic() < deadline, (
                f'the map never showed {describe}: {self.rows}\n--- server log ---\n'
                + server['log'].read_text(errors='replace')[-4000:]
            )
            await asyncio.sleep(0.25)


async def _connect(uri: str, on_event) -> RocketRideClient:
    deadline = time.monotonic() + 120
    while True:
        client = RocketRideClient(auth=_APIKEY, uri=uri, on_event=on_event)
        try:
            await client.connect()
            return client
        except Exception:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(1)


@pytest.mark.asyncio
async def test_a_subscriber_follows_a_run_from_start_to_stop_through_events_alone(server):
    """One snapshot, then updates: the run appears with its engine, its IGlobal set is built, and both leave."""
    seen = _Map()
    client = await _connect(server['uri'], seen.on_event)
    try:
        # Step 1: subscribing answers with the snapshot
        await client.add_monitor({'token': '*'}, ['dashboard'])
        await seen.until(lambda: seen.snapshots == 1, 'a snapshot', server)

        # Step 2: a run of its own, on an engine of its own: its control points to that engine
        started = await client.use(pipeline=_pipeline(), args=['--isolated'])
        token = started['token']
        await seen.until(
            lambda: (seen.rows['controls'].get(token) or {}).get('state') == 'running', 'the run running', server
        )
        control = seen.rows['controls'][token]
        engine = seen.rows['engines'][control['engineId']]
        assert (control['source'], control['runKind']) == ('webhook_1', 'dev')
        assert engine['kind'] == 'private'
        assert engine['shape'][0] == 'rocketride.webhook'
        # The caller owns the engine, so its process figures are theirs to read
        assert isinstance(engine['pid'], int) and engine['holders'] == 1

        # Step 3: one object through the pipeline builds the node's IGlobal, and the control counts it
        await asyncio.wait_for(client.send(token, 'hello', {}, 'text/plain'), 60)
        await seen.until(
            lambda: any(row['controlId'] == token for row in seen.rows['globalSets'].values()),
            'the IGlobal set',
            server,
        )
        await seen.until(lambda: seen.rows['controls'][token]['stats']['completed'] >= 1, 'the completed count', server)
        built = next(row for row in seen.rows['globalSets'].values() if row['controlId'] == token)
        assert (built['engineId'], built['state'], built['current']) == (control['engineId'], 'ready', True)
        assert 'probe_1' in [node['id'] for node in built['nodes']]
        assert seen.rows['controls'][token]['failing'] is False

        # Step 4: what the client built from events is what a new subscriber is sent
        fresh = _Map()
        second = await _connect(server['uri'], fresh.on_event)
        try:
            await second.add_monitor({'token': '*'}, ['dashboard'])
            await fresh.until(lambda: fresh.snapshots == 1, 'a snapshot', server)
            # Let the first client's last update land before the two are compared
            await asyncio.sleep(1.5)
            assert seen.rows == fresh.rows
        finally:
            await second.disconnect()

        # Step 5: the run is stopped: its control, its set and its engine leave the map
        await client.terminate(token)
        await seen.until(lambda: token not in seen.rows['controls'], 'the run gone', server)
        await seen.until(lambda: control['engineId'] not in seen.rows['engines'], 'the engine gone', server)
        assert not any(row['controlId'] == token for row in seen.rows['globalSets'].values())

        # No update was lost on the way
        assert seen.seqs == list(range(len(seen.seqs)))
        assert seen.snapshots == 1
    finally:
        await client.disconnect()
