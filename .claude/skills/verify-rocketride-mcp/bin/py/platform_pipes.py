"""Deploy the MCP search pipelines to RocketRide's own org, as the engine's search key.

Usage: RRV_KEY=<key> engine platform_pipes.py <uri> <apps/mcp-search dir> <work dir>

Each of src/index.pipe and src/search.pipe goes live at @org of the platform org with the
app's README beside it (the README rule), copied into <work dir> so nothing in the SaaS
checkout is touched. Prints each pipe's address and version; never the key.
"""

import asyncio
import json
import os
import shutil
import sys

from rocketride import RocketRideClient


async def main() -> None:
    uri, app_dir, work = sys.argv[1:4]
    client = RocketRideClient(uri=uri, auth=os.environ['RRV_KEY'], env={})
    await client.connect()
    try:
        for name in ('index', 'search'):
            folder = os.path.join(work, name)
            os.makedirs(folder, exist_ok=True)
            pipe = shutil.copy(os.path.join(app_dir, 'src', f'{name}.pipe'), folder)
            shutil.copy(os.path.join(app_dir, 'README.md'), os.path.join(folder, 'README.md'))
            result = await client.deploy.add_pipe(pipe, deploy_to='@org', comment='rrv: MCP search pipelines')
            artifact = result.get('artifact') or {}
            print(
                json.dumps({'pipe': name, 'projectId': artifact.get('projectId'), 'version': artifact.get('version')})
            )
    finally:
        await client.disconnect()


asyncio.run(main())
