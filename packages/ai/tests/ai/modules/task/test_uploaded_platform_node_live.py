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
A node uploaded under the platform's own namespace runs: the server and the engine know it by one name.

A standalone server's developer id is ``rocketride``, the namespace of the nodes the platform ships, so a node its
person uploads is ``rocketride.<name>``. The engine registers it under that name, from its services file. While a
pipeline's ``rocketride.<type>`` was rewritten to ``<type>`` before the engine saw it, such an upload was asked for
as ``<name>`` and the engine answered that the service was not found.

A real server on loopback with its own store: the node is uploaded as a package, published to its person, and a
pipeline that names it by its full name is started and sent one text, which must come back as the node wrote it. A
pipeline that names the same node without its namespace is refused before any engine starts.
"""

import asyncio
import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict

import pytest
from rocketride import RocketRideClient

from ai.constants import CONST_NODES_CONTRACT

_SERVER_DIR = Path(sys.executable).resolve().parent
_APIKEY = 'MYAPIKEY'

#: The uploaded node: its id on the rail, in a pipeline and in the engine, and the folder a run unpacks it into
_NODE_ID = 'rocketride.shout_probe'
_MODULE = 'rocketride__shout_probe'

pytestmark = pytest.mark.skipif(
    not (_SERVER_DIR / 'ai' / 'eaas.py').is_file(), reason='needs the built server next to the engine'
)

_SERVICES = {
    'title': 'Shout probe',
    'protocol': f'{_NODE_ID}://',
    'classType': ['text'],
    'capabilities': ['experimental'],
    'register': 'filter',
    'node': 'python',
    'path': f'nodes.{_MODULE}',
    'prefix': 'shout_probe',
    'description': ['Writes the text it receives in upper case.'],
    'lanes': {'text': ['text']},
    'propertyDefinitions': {},
    'properties': [],
}

_IGLOBAL = '''"""Global handler of the shout probe: it holds nothing."""

from rocketlib import IGlobalBase


class IGlobal(IGlobalBase):
    """Nothing to build."""
'''

_IINSTANCE = '''"""Instance handler of the shout probe: the text it receives, in upper case."""

from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    """Writes each text on in upper case."""

    def writeText(self, text: str):
        """Write ``text`` on in upper case."""
        self.instance.writeText(text.upper())
'''


def _package() -> bytes:
    """The node as a ``.rrnode``: one folder named after its module, with its marker."""
    files = {
        '.rrnode': json.dumps({'name': _MODULE, 'contract': CONST_NODES_CONTRACT}),
        'services.json': json.dumps(_SERVICES, indent='\t'),
        '__init__.py': '',
        'IGlobal.py': _IGLOBAL,
        'IInstance.py': _IINSTANCE,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(f'{_MODULE}/{name}', text)
    return buffer.getvalue()


def _pipeline(provider: str) -> Dict[str, Any]:
    """A webhook feeds the node named ``provider``; the response returns its output text."""
    return {
        'schema': 2,
        'name': 'Uploaded platform node',
        'project_id': str(uuid.uuid4()),
        'source': 'webhook_1',
        'components': [
            {
                'id': 'webhook_1',
                'provider': 'rocketride.webhook',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
            },
            {
                'id': 'shout_1',
                'provider': provider,
                'config': {},
                'input': [{'lane': 'text', 'from': 'webhook_1'}],
            },
            {
                'id': 'response_1',
                'provider': 'rocketride.response',
                'config': {'lanes': []},
                'input': [{'lane': 'text', 'from': 'shout_1'}],
            },
        ],
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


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
    spool = tmp_path / 'spool'
    spool.mkdir()
    env = dict(
        os.environ,
        RR_APIKEY=_APIKEY,
        RR_CRASHDB_DIR=str(tmp_path / 'crashdb'),
        RR_STORE_URL=f'filesystem://{tmp_path / "store"}',
        RR_LOG_SPOOL_ROOT=str(spool),
    )
    env.pop('RR_MOCK', None)
    log = tmp_path / 'server.log'
    with open(log, 'wb') as out:
        proc = subprocess.Popen(args, cwd=_SERVER_DIR, env=env, stdout=out, stderr=subprocess.STDOUT)
        try:
            yield {'uri': f'http://127.0.0.1:{port}', 'log': log, 'proc': proc}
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


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_node_uploaded_under_the_platforms_namespace_runs_by_its_full_name(server):
    client = await _connect(server['uri'])
    token = None
    try:
        # The server's own person publishes under the platform's namespace
        organization = (client.get_account_info() or {}).get('organization') or {}
        assert organization.get('developerId') == 'rocketride', organization

        added = await client.deploy.add(None, kind='node', data=_package(), comment='full node names', deploy_to='@me')
        assert (added.get('deployment') or {}).get('projectId') == _NODE_ID, added

        # Named without its namespace, it is refused before any engine starts, with the name to write
        with pytest.raises(Exception, match='names its node "shout_probe" without its namespace'):
            await client.use(pipeline=_pipeline('shout_probe'))

        # Named in full, it starts, and the engine loads the upload: the text comes back as the node wrote it
        started = await client.use(pipeline=_pipeline(_NODE_ID))
        token = started['token']
        reply = await asyncio.wait_for(client.send(token, 'full names', {}, 'text/plain'), 120)
    finally:
        with contextlib.suppress(Exception):
            if token:
                await client.terminate(token)
        await client.disconnect()

    log = server['log'].read_bytes().decode('utf-8', 'replace')
    assert 'FULL NAMES' in json.dumps(reply, default=str), (reply, log[-2000:])
    assert 'was not found' not in log, log[-2000:]
