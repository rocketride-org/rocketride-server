"""Call /mcp tools as a 2026-07-28 client that answers the server's questions, for the asks journeys.

The official MCP Python client (2.3.0) speaks the 2026-07-28 round trip: when a call answers
``input_required`` with a question, the client asks ``elicitation_callback`` and sends the call again
with the answer and the server's sealed ``requestState``. The TypeScript client the other journeys
use speaks 2025-11-25 only, and the stateless server has no way to ask it anything.

Usage: echo '<calls json>' | engine mrtr_call.py <mcp url> <key>
Each call is {"tool": name, "arguments": {...}, "answer": "accept" | "decline" | "cancel"}.
Prints one JSON object: {"results": [{"isError", "content", "structured", "asked"}], "wire": [...]}.
``asked`` holds each question the server sent and the answer given; ``wire`` holds every HTTP
request body sent (the retry carries ``inputResponses`` and ``requestState``) and each status.
"""

import asyncio
import json
import sys

import mcp.types as types
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

_HEADERS = ('mcp-protocol-version', 'mcp-method', 'mcp-name')


async def main() -> None:
    url, key = sys.argv[1], sys.argv[2]
    calls = json.loads(sys.stdin.read())
    wire, results, asked = [], [], []
    answer = {'action': 'decline'}

    async def on_request(request) -> None:
        body = request.content.decode('utf-8', 'replace') if request.content else ''
        try:
            body = json.loads(body)
        except ValueError:
            pass
        headers = {k: v for k, v in request.headers.items() if k.lower() in _HEADERS}
        wire.append({'dir': '->', 'method': request.method, 'headers': headers, 'body': body})

    async def on_response(response) -> None:
        wire.append({'dir': '<-', 'status': response.status_code, 'type': response.headers.get('content-type')})

    async def elicit(context, params) -> types.ElicitResult:
        asked.append({'message': params.message, 'answer': answer['action']})
        return types.ElicitResult(action=answer['action'])

    http = create_mcp_http_client(headers={'Authorization': f'Bearer {key}'})
    http.event_hooks = {'request': [on_request], 'response': [on_response]}
    async with Client(
        streamable_http_client(url, http_client=http), mode='2026-07-28', elicitation_callback=elicit
    ) as client:
        for call in calls:
            answer['action'] = call.get('answer', 'decline')
            asked.clear()
            try:
                result = await client.call_tool(call['tool'], call.get('arguments', {}))
                results.append(
                    {
                        'isError': bool(result.is_error),
                        'content': [getattr(block, 'text', None) for block in result.content],
                        'structured': result.structured_content,
                        'asked': list(asked),
                    }
                )
            except Exception as exc:  # each call reports its own failure
                results.append({'error': f'{type(exc).__name__}: {exc}', 'asked': list(asked)})
    print(json.dumps({'results': results, 'wire': wire}, default=str))


asyncio.run(main())
