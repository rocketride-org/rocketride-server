"""Deploy the MCP search pipelines to RocketRide's own org, then run the first re-index, as a deployment would.

Usage: RRV_KEY=<key> RRV_ADMIN_KEY=<key> engine platform_pipes.py <uri> <apps/mcp-search dir> <work dir>

Each of src/index.pipe and src/search.pipe goes live at @org of the platform org with the
app's README beside it (the README rule), copied into <work dir> so nothing in the SaaS
checkout is touched, as the engine's search key (RRV_KEY). Then the operator (RRV_ADMIN_KEY,
sys.admin) runs rrext_search_reindex, so the function rows and every pipe are in the index
before any journey searches. Prints each pipe's address and version and the re-index summary;
never a key.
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

    admin = RocketRideClient(uri=uri, auth=os.environ['RRV_ADMIN_KEY'], env={})
    await admin.connect()
    try:
        summary = await admin.call('rrext_search_reindex', timeout=600000)
        print(json.dumps({'reindex': summary}))
        if summary.get('failed'):
            sys.exit(f'the re-index failed for {summary["failed"]}')
    finally:
        await admin.disconnect()


asyncio.run(main())
