"""Call /mcp tools as a 2026-07-28 client that follows MCP tasks, for the long-run journey.

The official MCP Python client (2.3.0) has no tasks receiver, but its extension hooks let a client
declare ``io.modelcontextprotocol/tasks`` (SEP-2663) and claim the ``resultType: "task"`` answer. This
client does what a tasks app does with one: it polls ``tasks/get`` at the task's ``pollIntervalMs``
until the task ends, then takes the tool result from the task. It also answers the server's
questions with each call's ``answer``, as ``mrtr_call.py`` does.

Usage: echo '<calls json>' | engine tasks_call.py <mcp url> <key> [<other caller's key>]
Each call is {"tool": name, "arguments": {...}, "answer": "accept" | "decline" | "cancel"}.
With another caller's key, that caller tries ``tasks/get`` and ``tasks/cancel`` on each task too.
Prints one JSON object: {"results": [{"isError", "content", "structured", "asked", "task"}], "wire": [...]}.
``task`` holds the task the call was handed, every ``tasks/get`` answer with its time, and what the
other caller got.
"""

import asyncio
import json
import sys
import time
from typing import Literal, Optional

import mcp.types as types
from mcp import Client
from mcp.client.extension import ClientExtension, ResultClaim, advertise
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from pydantic import TypeAdapter

TASKS = 'io.modelcontextprotocol/tasks'
_HEADERS = ('mcp-protocol-version', 'mcp-method', 'mcp-name')
_ENDED = ('completed', 'failed', 'cancelled')


class TaskParams(types.RequestParams):
    task_id: str


class GetTask(types.Request[TaskParams, Literal['tasks/get']]):
    method: Literal['tasks/get'] = 'tasks/get'
    params: TaskParams


class CancelTask(types.Request[TaskParams, Literal['tasks/cancel']]):
    method: Literal['tasks/cancel'] = 'tasks/cancel'
    params: TaskParams


class Handed(types.Result):
    result_type: Literal['task']
    task_id: str
    status: str
    poll_interval_ms: Optional[int] = None


async def ask(session, request, task_id):
    return await session.send_request(request(params=TaskParams(task_id=task_id)), TypeAdapter(dict))


class Tasks(ClientExtension):
    """Follows each task the server hands back until it ends, recording every answer."""

    identifier = TASKS

    def __init__(self, url: str, other_key: Optional[str]) -> None:
        self.url, self.other_key, self.log = url, other_key, None

    def claims(self):
        return [ResultClaim(result_type='task', model=Handed, resolve=self.follow)]

    async def follow(self, handed: Handed, ctx) -> types.CallToolResult:
        started = time.time()
        log = self.log
        log['handed'] = handed.model_dump(by_alias=True, mode='json', exclude_none=True)
        if self.other_key:
            log['other'] = await self.other(handed.task_id)
        while True:
            got = await ask(ctx.session, GetTask, handed.task_id)
            log['polls'].append(
                {
                    's': round(time.time() - started, 1),
                    'status': got.get('status'),
                    'statusMessage': got.get('statusMessage'),
                }
            )
            if got.get('status') in _ENDED:
                log['final'] = {key: value for key, value in got.items() if key != 'result'}
                if got.get('status') == 'completed':
                    return types.CallToolResult.model_validate(got['result'])
                return types.CallToolResult(
                    content=[types.TextContent(type='text', text=json.dumps(got))], is_error=True
                )
            await asyncio.sleep((handed.poll_interval_ms or 5000) / 1000)

    async def other(self, task_id: str):
        http = create_mcp_http_client(headers={'Authorization': f'Bearer {self.other_key}'})
        out = {}
        async with Client(
            streamable_http_client(self.url, http_client=http), mode='2026-07-28', extensions=[advertise(TASKS)]
        ) as client:
            for name, request in (('get', GetTask), ('cancel', CancelTask)):
                try:
                    out[name] = {'answered': await ask(client.session, request, task_id)}
                except Exception as exc:  # the refusal is what the journey checks
                    out[name] = {'error': f'{type(exc).__name__}: {exc}'}
        return out


async def main() -> None:
    url, key = sys.argv[1], sys.argv[2]
    other_key = sys.argv[3] if len(sys.argv) > 3 else None
    calls = json.loads(sys.stdin.read())
    wire, results, asked = [], [], []
    answer = {'action': 'decline'}
    tasks = Tasks(url, other_key)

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
        streamable_http_client(url, http_client=http),
        mode='2026-07-28',
        elicitation_callback=elicit,
        extensions=[tasks],
    ) as client:
        for call in calls:
            answer['action'] = call.get('answer', 'decline')
            asked.clear()
            tasks.log = {'handed': None, 'polls': []}
            try:
                result = await client.call_tool(call['tool'], call.get('arguments', {}), read_timeout_seconds=300)
                results.append(
                    {
                        'isError': bool(result.is_error),
                        'content': [getattr(block, 'text', None) for block in result.content],
                        'structured': result.structured_content,
                        'asked': list(asked),
                        'task': tasks.log,
                    }
                )
            except Exception as exc:  # each call reports its own failure
                results.append({'error': f'{type(exc).__name__}: {exc}', 'asked': list(asked), 'task': tasks.log})
    print(json.dumps({'results': results, 'wire': wire}, default=str))


asyncio.run(main())
