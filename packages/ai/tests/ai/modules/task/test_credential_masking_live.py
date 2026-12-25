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
The loopback proof: a value a node fetched reaches no reader in the open, and the node's data arrives as written.

A real server, its own store and log, and the ``test_credentials`` node (it lives in ``nodes/test/test_nodes``, never
among the shipped nodes; the fixture lends it to the server for the run), which fetches an Exa connection holding a
fresh secret and writes the secret everywhere a node can write text: stdout and stderr at its IGlobal's build, at a
request and at its end, a warning, an error, a status message, and an exception a caller receives. It runs twice:

- on a private engine, an isolated dev run of the person's own pipeline (``--isolated``: a dev run without it
  shares its engine, whose node text goes to operators only);
- on the shared engine of a team's rung, held by two controls: one pipeline published under two project ids, each
  called by name (one shape on a published rung is one bare-keyed engine).

Afterwards every place a reader reaches is searched for the secret in every form the server masks it in
(``credential_scrub.FORMS``): the run logs and their spool, as written on disk; every event the client received; every
status the client read; the error reply; and the server's own log. None may hold it. The node also returns the secret
as its output text, which is pipeline data: it must arrive exactly as written, which also shows the search finds the
secret where it is.

The operations and dashboard streams are read by platform operators only, which a standalone server's person is not:
their masking is proven in process (``test_event_routing``), and the server's log here holds what the server itself
writes of the engine's lines.
"""

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

import pytest
from rocketride import RocketRideClient

from ai.account.store import Store
from ai.modules.task import credential_scrub

_SERVER_DIR = Path(sys.executable).resolve().parent
_APIKEY = 'MYAPIKEY'
_NODE_ID = 'leak_1'

#: Every per-run event kind a person's monitor may take (the operations and dashboard streams are an operator's)
_MONITOR_TYPES = ['debugger', 'detail', 'summary', 'output', 'flow', 'task', 'sse']

#: The connection's secret: fresh per run, so nothing an earlier run wrote can match it
SECRET = f'placeholder-{uuid.uuid4().hex}-masking'

pytestmark = pytest.mark.skipif(
    not (_SERVER_DIR / 'ai' / 'eaas.py').is_file(), reason='needs the built server next to the engine'
)


def _pipeline(project_id: str, connection: str) -> Dict[str, Any]:
    """A webhook feeds the test node, which names connection; the response returns its output text."""
    return {
        'schema': 2,
        'name': 'Credential masking',
        'project_id': project_id,
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': _NODE_ID,
                'provider': 'rocketride.test_credentials',
                'config': {'connection': connection},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': _NODE_ID}],
            },
        ],
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


#: This test's own tree, and the test node it lends the server for the run (it lives in the test tree, never among
#: the shipped nodes: it writes its connection's secret out on purpose)
_TREE = Path(__file__).resolve().parents[6]
_TEST_NODE = _TREE / 'nodes' / 'test' / 'test_nodes' / 'test_credentials'


@contextlib.contextmanager
def _lent_test_node():
    """
    The test node, copied into the node root of the engine this test starts, for the run only.

    Only an engine copy in this test's own tree runs it (dev mode: the engine serves the tree's ``nodes/src/nodes``);
    any other engine, a shared one among them, is skipped. A folder of the node's name already there is a crashed
    run's leftover (git ignores it): the run refuses and says how to remove it. The copy is removed at the end.
    """
    import shutil

    root = _TREE / 'nodes' / 'src' / 'nodes'
    if not _SERVER_DIR.is_relative_to(_TREE) or not root.is_dir():
        pytest.skip(f'needs an engine copy in this test tree ({_TREE}), never a shared one; this one is {_SERVER_DIR}')
    lent = root / _TEST_NODE.name
    if lent.exists():
        pytest.fail(f'{lent} is a leftover of a crashed run of this test: remove that folder, then run it again')
    shutil.copytree(_TEST_NODE, lent, ignore=shutil.ignore_patterns('__pycache__'))
    try:
        yield
    finally:
        shutil.rmtree(lent, ignore_errors=True)


@pytest.fixture
def server(tmp_path):
    """
    A real server on loopback, with its own store, spool, crash database and log.

    Its ports are ``RR_TEST_SERVER_PORT``, ``RR_TEST_BASE_PORT`` and ``RR_TEST_PORT_WINDOW`` when set (a run that is
    given its ports), else free ones and a window of 100.
    """
    port = int(os.getenv('RR_TEST_SERVER_PORT') or _free_port())
    base = int(os.getenv('RR_TEST_BASE_PORT') or _free_port())
    args = [sys.executable, 'ai/eaas.py', '--host=127.0.0.1', f'--port={port}', f'--base_port={base}']
    args += [f'--port_window={int(os.getenv("RR_TEST_PORT_WINDOW") or 100)}']
    store, spool = tmp_path / 'store', tmp_path / 'spool'
    spool.mkdir()
    env = dict(
        os.environ,
        RR_APIKEY=_APIKEY,
        RR_CRASHDB_DIR=str(tmp_path / 'crashdb'),
        RR_STORE_URL=f'filesystem://{store}',
        RR_LOG_SPOOL_ROOT=str(spool),
    )
    env.pop('RR_MOCK', None)
    # The store as the server will open it: inside the test's own folder, never a developer's
    with mock.patch.dict(os.environ, env, clear=True):
        opened = Store._expand_url_path(env['RR_STORE_URL'])
    assert Path(opened.split('://', 1)[1]).resolve().is_relative_to(tmp_path.resolve()), opened
    log = tmp_path / 'server.log'
    # The node is lent before the server starts: the engine reads its node root once, at its start
    with _lent_test_node(), open(log, 'wb') as out:
        proc = subprocess.Popen(args, cwd=_SERVER_DIR, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield {'uri': f'http://127.0.0.1:{port}', 'log': log, 'root': tmp_path, 'proc': proc}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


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


def _leak_forms() -> List[str]:
    """Every form the server masks the secret in: each must be absent wherever a reader looks."""
    return sorted(credential_scrub.forms_of(SECRET))


def _holding(text: str) -> List[str]:
    """The forms of the secret ``text`` holds."""
    return [form for form in _leak_forms() if form in text]


async def _send(client, token: str, text: str) -> Dict[str, Any]:
    """Send one text to the run; a failed request's error is returned as ``{'error': ...}``."""
    try:
        return await asyncio.wait_for(client.send(token, text, {}, 'text/plain'), 120)
    except Exception as e:  # noqa: BLE001 - the error a caller receives is itself searched
        return {'error': str(e)}


async def _private_run(client, seen: List[str]) -> None:
    """An isolated dev run of the person's own pipeline: a private engine, whose node text reaches their monitor."""
    project = str(uuid.uuid4())
    # The person's own connection, by a name no other connection of theirs has: the node names it
    name = f'masking-{project[:8]}'
    mine = await client.credentials.create(type='exa', scope='user', name=name, secret_fields={'apikey': SECRET})
    seen.append(('connection', mine['id']))
    seen.append(('connection name', name))
    pipeline = _pipeline(project, name)
    # Isolated, or the run's engine is a shared one: a shared engine sends a node's own text to operators only
    started = await client.use(pipeline=pipeline, args=['--isolated'])
    token = started['token']
    await client.add_monitor({'token': token}, _MONITOR_TYPES)
    seen.append(('reply', await _send(client, token, 'leak')))
    seen.append(('reply', await _send(client, token, 'raise')))
    seen.append(('status', await client.get_task_status(token)))
    await client.terminate(token)


async def _shared_run(client, seen: List[str], tmp: Path) -> None:
    """
    One pipeline published twice to the team's rung, under two project ids, and each called by name: one shape on a
    published rung is one bare-keyed engine, so its two controls are two holders of one shared engine.
    """
    info = client.get_account_info() or {}
    organization = info.get('organization') or {}
    team = (organization.get('teams') or [{}])[0].get('id')
    developer = organization.get('developerId')
    assert team and developer, info
    audience = f'=team/{team}'
    name = next(value for kind, value in seen if kind == 'connection name')
    names = []
    # A pipe goes live only with a real README (plan 5)
    (tmp / 'README.md').write_text('# Credential masking\n\nReturns what the test node fetched.\n', encoding='utf-8')
    for _ in range(2):
        project = str(uuid.uuid4())
        pipe = tmp / f'masking-{project[:8]}.pipe'
        pipe.write_text(json.dumps(_pipeline(project, name), indent=2), encoding='utf-8')
        added = await client.deploy.add_pipe(str(pipe), comment='credential masking test', deploy_to='@me')
        version = int(added['artifact']['version'])
        seen.append(('deployment', (project, version, audience)))
        await client.deploy.deploy(project, version, audience)
        # A caller's run looks the node's connection name up as the caller's own first
        names.append(f'{audience}/{developer}.{project}')
        # Watched before its first call: a monitor's catch-up replays only status and task snapshots, so a watch
        # taken after the call would miss the events the call itself sent
        seen.append(('shared project', project))
        await client.add_monitor({'project_id': project, 'source': 'webhook_1', 'team_id': team}, _MONITOR_TYPES)

    # Each holder fetches its connection and leaks it; the first then raises with it
    tokens = []
    for name, texts in ((names[0], ('leak', 'raise')), (names[1], ('leak',))):
        for text in texts:
            try:
                reply = await client.submit(name=name, data=text, mimetype='text/plain')
            except Exception as e:  # noqa: BLE001 - the error a caller receives is itself searched
                reply = {'error': str(e)}
            seen.append(('reply', reply))
            if reply.get('token') and reply['token'] not in tokens:
                tokens.append(reply['token'])
                await client.add_monitor({'token': reply['token']}, _MONITOR_TYPES)
    assert len(tokens) == 2, f'two controls, one per publication: {tokens}'
    for token in tokens:
        seen.append(('status', await client.get_task_status(token)))
    for token in tokens:
        await client.terminate(token)


async def _cleanup(client, seen) -> None:
    """Remove the deployments and the connection the run added."""
    for kind, value in seen:
        with contextlib.suppress(Exception):
            if kind == 'deployment':
                project, version, audience = value
                await client.deploy.remove(project, audience)
                await client.deploy.delete(project, version)
            elif kind == 'connection':
                await client.credentials.delete(value)


def _files_text(root: Path) -> Dict[str, str]:
    """Every file under ``root`` as text, by its path: the store's run logs and the spool, as written on disk."""
    texts = {}
    for path in root.rglob('*'):
        if path.is_file():
            texts[str(path)] = path.read_bytes().decode('utf-8', 'replace')
    return texts


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_value_a_node_fetched_reaches_no_reader_and_its_data_arrives_as_written(server):
    events: List[Dict[str, Any]] = []

    async def on_event(message):
        events.append(message)

    client = await _connect(server['uri'], on_event)
    seen: List[Any] = []
    try:
        await _private_run(client, seen)
        await _shared_run(client, seen, server['root'])
        # The runs end and their logs are written out before the server stops
        await asyncio.sleep(5)
    finally:
        await _cleanup(client, seen)
        await client.disconnect()
        server['proc'].terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            server['proc'].wait(timeout=30)

    replies = [value for kind, value in seen if kind == 'reply']
    statuses = [value for kind, value in seen if kind == 'status']
    errors = [reply['error'] for reply in replies if 'error' in reply]
    texts = [json.dumps(event, default=str) for event in events]

    # No reader's text holds the secret in any form: every reply (the output's included, which reaches the caller
    # masked), statuses, events, files, log. Searched first, so it runs whatever the checks below find
    places = {'replies': json.dumps(replies, default=str), 'statuses': json.dumps(statuses, default=str)}
    places['events'] = json.dumps(events, default=str)
    places['server log'] = server['log'].read_bytes().decode('utf-8', 'replace')
    for path, text in _files_text(server['root'] / 'store').items():
        places[f'store {path}'] = text
    for path, text in _files_text(server['root'] / 'spool').items():
        places[f'spool {path}'] = text
    leaks = {name: _holding(text) for name, text in places.items() if _holding(text)}
    assert leaks == {}, leaks
    assert any(name.startswith(('store', 'spool')) for name in places), 'no run log was written'

    # The node's output text is pipeline data: its answer reaches the caller masked, on both engines (the stored
    # run log keeps it sealed for replay, which the search above proves holds no value in the open)
    outputs = [text for reply in replies for text in (reply.get('text') or [])]
    assert sum('test_credentials data ***' in text for text in outputs) == 3, replies

    # The node's text reached the readers, masked: the search above looked at text that was there
    assert len(errors) == 2 and all('test_credentials raise ***' in error for error in errors), errors
    assert any('***' in text for text in texts), 'no masked text reached the client'

    # Each shared publication's holder was sent what a shared engine routes a holder: its own status and its task's
    # lifecycle (TaskEngine._route). The node's own lines on a shared engine carry no request tree, so they go to
    # the operations stream, so the search above covered every stream this holder is sent. The operations stream is
    # not visible to this test (its person is no platform operator); its masking is proven in process by
    # test_event_routing.test_on_a_shared_engine_with_two_holders_no_value_reaches_a_holder_a_run_log_or_the_operations_stream
    for project in [value for kind, value in seen if kind == 'shared project']:
        routed = {event.get('event') for event, text in zip(events, texts) if project in text}
        assert {'apaevt_status_update', 'apaevt_task'} <= routed, (project, routed)
