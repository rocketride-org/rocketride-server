"""Publish a node to the caller's @me that sleeps, for the pipe journeys.

The node passes its text on after sleeping the seconds the text starts with (``sleep N ...``). Its
``services.json`` declares no ``permission``, and a node a user published counts as destructive
whatever it declares, so any pipe that uses it runs through ``execute_destructive``.

Usage: RRV_KEY=<key> engine sleep_node.py <engine url> <developerId> <name>
Prints ``RRV_NODE {"ok", "node", "version"}`` or ``RRV_NODE {"ok": false, "error"}``.
"""

import asyncio
import io
import json
import os
import sys
import zipfile

from rocketride import RocketRideClient

_INSTANCE = """import re
import time

from rocketlib import IInstanceBase


class IInstance(IInstanceBase):
    def writeText(self, text: str):
        match = re.match(r'\\s*sleep (\\d+)', text)
        if match:
            time.sleep(int(match.group(1)))
"""


def package(developer_id: str, name: str) -> bytes:
    module = f'{developer_id}__{name}'
    services = {
        'title': 'RRV sleep',
        'version': '1.0.0',
        'protocol': f'{developer_id}.{name}://',
        'classType': ['text'],
        'capabilities': [],
        'register': 'filter',
        'node': 'python',
        'path': f'nodes.{module}',
        'description': ['Sleeps the seconds its text starts with (sleep N), then passes the text on.'],
        'icon': 'sleep.svg',
        'lanes': {'text': ['text']},
        'properties': [],
    }
    files = {
        '.rrnode': json.dumps({'name': module, 'contract': 2}),
        'services.json': json.dumps(services),
        'sleep.svg': '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>',
        '__init__.py': '',
        'IGlobal.py': 'from rocketlib import IGlobalBase\n\n\nclass IGlobal(IGlobalBase):\n    pass\n',
        'IInstance.py': _INSTANCE,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for file, text in files.items():
            archive.writestr(f'{module}/{file}', text)
    return buffer.getvalue()


async def main() -> None:
    uri, developer_id, name = sys.argv[1:4]
    client = RocketRideClient(uri=uri, auth=os.environ['RRV_KEY'], env={})
    await client.connect()
    try:
        added = await client.deploy.add(
            None, kind='node', data=package(developer_id, name), comment='rrv sleep node', deploy_to='@me'
        )
        artifact = (added or {}).get('artifact') or {}
        print(
            'RRV_NODE ' + json.dumps({'ok': True, 'node': f'{developer_id}.{name}', 'version': artifact.get('version')})
        )
    except Exception as exc:  # the journey reports it
        print('RRV_NODE ' + json.dumps({'ok': False, 'error': f'{type(exc).__name__}: {exc}'}))
    finally:
        await client.disconnect()


asyncio.run(main())
