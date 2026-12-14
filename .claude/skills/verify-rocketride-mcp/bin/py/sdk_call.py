"""Run Python SDK calls as one caller, for journey steps no MCP tool covers yet.

Usage: echo '<calls json>' | engine sdk_call.py <uri> <key>
Each call is {"command": "<dap command>", "args": {...}} or {"method": "<client method>", "args": [...], "kwargs": {...}}.
Prints one JSON list with {"ok", "result"} or {"ok": false, "error"} per call.
"""

import asyncio
import json
import sys

from rocketride import RocketRideClient


async def main() -> None:
    uri, key = sys.argv[1], sys.argv[2]
    calls = json.loads(sys.stdin.read())
    client = RocketRideClient(uri=uri, auth=key)
    await client.connect()
    out = []
    try:
        for call in calls:
            try:
                if 'command' in call:
                    result = await client.call(call['command'], **call.get('args', {}))
                else:
                    target = client
                    for part in call['method'].split('.'):
                        target = getattr(target, part)
                    result = await target(*call.get('args', []), **call.get('kwargs', {}))
                out.append({'ok': True, 'result': result})
            except Exception as exc:  # each call reports its own failure
                out.append({'ok': False, 'error': f'{type(exc).__name__}: {exc}'})
    finally:
        await client.disconnect()
    print(json.dumps(out, default=str))


asyncio.run(main())
