# Copyright 2026 Aparavi Software AG. MIT License.
"""Usage analytics (``analytics.py``, telemetry plan sections 4, 5 and 8), as PostHog receives it.

Every call goes through the real server with the official MCP client, and events go over HTTP to a
fake PostHog on loopback that records each batch, or hangs, or fails. Nothing reaches a real PostHog.
"""

import asyncio
import hashlib
import json
import queue
import statistics
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import mcp.types as types
import pytest
from mcp.client import Client
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import BaseModel, ConfigDict

from ai.modules.mcp import analytics, identity
from ai.modules.mcp.analytics import OWN_ERRORS
from ai.modules.mcp.errors import ToolError
from ai.modules.mcp.handlers import build_mcp_server
from ai.modules.mcp.ratelimit import SlidingWindow
from ai.modules.mcp.tooling import Outcome, ToolHints, ToolRegistry

from .test_tool_layer import (
    MODERN,
    FakeEngine,
    FakeSDK,
    PipeSDK,
    _Answer,
    _CancelTask,
    _function,
    _get,
    _payload,
    _pipe,
    _server,
    _Tasks,
)
from .test_upload_route import FILES, _call, _mcp_app, _put

REQUIRED = ('$mcp_source', '$mcp_tool_name', '$mcp_is_error', '$mcp_duration_ms', '$session_id', '$mcp_server_name')
USER = 'user-7f3a9-secret'
TOKEN = 'rr_bearer_token_secret_123456'


class FakePostHog:
    """PostHog's capture API on loopback: records every batch, or hangs until released, or answers 500."""

    def __init__(self, mode='ok'):
        self.mode = mode
        self.bodies = []
        self.hits = 0
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                fake.hits += 1
                body = json.loads(self.rfile.read(int(self.headers['content-length'])))
                if fake.mode == 'hang':
                    fake.release.wait(30)
                    return
                if fake.mode == 'fail':
                    self.send_response(500)
                    self.end_headers()
                    return
                fake.bodies.append({'path': self.path, **body})
                self.send_response(200)
                self.send_header('content-type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"status": 1}')

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def events(self, count=None, seconds=5.0):
        """Every event received, waiting up to ``seconds`` for at least ``count`` of them."""
        deadline = time.monotonic() + seconds
        while True:
            received = [event for body in self.bodies for event in body['batch']]
            if (count is not None and len(received) >= count) or time.monotonic() > deadline:
                return received
            time.sleep(0.02)

    def stop(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def _fresh_state(monkeypatch):
    monkeypatch.setattr(analytics, '_queue', queue.Queue(maxsize=analytics.QUEUE_SIZE))
    monkeypatch.setattr(analytics, '_sender', None)
    monkeypatch.setattr(analytics, '_grouped', set())
    monkeypatch.setattr(analytics, '_sessions', type(analytics._sessions)())
    monkeypatch.setattr(analytics, '_clients', type(analytics._clients)())
    monkeypatch.setattr(analytics, 'dropped', 0)


@pytest.fixture
def posthog(monkeypatch):
    fake = FakePostHog()
    _fresh_state(monkeypatch)
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phc_test_project_token')
    monkeypatch.setenv('RR_POSTHOG_HOST', fake.url)
    monkeypatch.delenv('RR_MCP_ANALYTICS', raising=False)
    token = identity.CALLER_AUTH.set(TOKEN)
    yield fake
    identity.CALLER_AUTH.reset(token)
    fake.stop()


def _drained(seconds=5.0):
    """Wait until the sender has handled everything queued."""
    deadline = time.monotonic() + seconds
    while analytics._queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.02)


def _named(events, name):
    return [event for event in events if event['event'] == name]


class _Who(PipeSDK):
    def get_account_info(self):
        return {'userId': USER, 'devTeam': 'team-secret-home', 'organization': {'id': 'org-42'}}


class _PublicSDK(_Who):
    async def interfaces(self, address):
        return {**await super().interfaces(address), 'rung': 'public'}


class _Text(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = ''


_HINTS = ToolHints(read_only=False, destructive=False, open_world=False, reason='test tool')


def _tool_server(handler, **kwargs):
    registry = ToolRegistry()
    registry.register('tool', 'a tool for tests', _Text, hints=_HINTS)(handler)
    return build_mcp_server(lambda: _engine(_Who()), registry=registry, **kwargs)


def _engine(sdk):
    return FakeEngine(sdk)


# ---- one event per call, with every field the view reads --------------------------------------------


@pytest.mark.asyncio
async def test_one_tool_call_event_per_call_with_every_field_the_view_requires(posthog):
    sdk = _Who()
    async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True)) as client:
        for _ in range(3):
            await client.call_tool('execute_read', _pipe({'text': 'hi'}))
    events = posthog.events(4)

    calls = _named(events, '$mcp_tool_call')
    assert len(calls) == 3
    for event in calls:
        props = event['properties']
        assert all(props.get(name) not in (None, '') for name in REQUIRED), props
        assert props['$mcp_source'] == 'posthog_mcp_analytics' and props['$mcp_server_name'] == 'rocketride'
        assert props['$mcp_tool_name'] == 'execute_read' and props['$mcp_is_error'] is False
        assert isinstance(props['$mcp_duration_ms'], (int, float))
        assert props['$mcp_server_version'] and props['$mcp_protocol_version']
        assert props['rr_kind'] == 'pipe' and props['rr_permission'] == 'read' and props['rr_outcome'] == 'ok'
        assert props['rr_environment'] == 'develop'
        assert props['$groups'] == {'organization': 'org-42'} and props['$process_person_profile'] is False
        assert event['distinct_id'] == props['$session_id'] and event['timestamp']
    assert len({event['properties']['$session_id'] for event in calls}) == 1
    assert {body['path'] for body in posthog.bodies} == {'/batch/'}
    assert {body['api_key'] for body in posthog.bodies} == {'phc_test_project_token'}


@pytest.mark.asyncio
async def test_the_timestamp_is_when_the_call_started(posthog):
    async def slow(call):
        await asyncio.sleep(0.3)
        return Outcome({'ok': True})

    async with Client(_tool_server(slow)) as client:
        before = time.time()
        await client.call_tool('tool', {})
    [event] = _named(posthog.events(1), '$mcp_tool_call')

    started = datetime.fromisoformat(event['timestamp']).timestamp()
    assert abs(started - before) < 0.15
    assert event['properties']['$mcp_duration_ms'] >= 300


@pytest.mark.asyncio
async def test_the_org_is_identified_as_a_group_once_per_process(posthog):
    sdk = _Who()
    async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True)) as client:
        await client.call_tool('execute_read', _pipe({'text': 'hi'}))
        posthog.events(2)
        await client.call_tool('execute_read', _pipe({'text': 'hi'}))
    events = posthog.events(3)

    [group] = _named(events, '$groupidentify')
    assert group['properties']['$group_type'] == 'organization' and group['properties']['$group_key'] == 'org-42'
    assert len(_named(events, '$mcp_tool_call')) == 2


# ---- names, not content ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_no_argument_value_result_query_private_pipe_user_or_credential_reaches_posthog(posthog):
    """Promise 2: every field of every event, scanned for what the calls carried."""
    secrets = {
        USER,
        TOKEN,
        'team-secret-home',
        'dev.echo',  # the private pipe
        'confidential board memo',  # an argument value
        'CONFIDENTIAL BOARD MEMO',  # the pipe's result
        'nine-thousand-secret',
        'merger-plan.pdf',  # a file name
        'secret_function_zz',
        'secret-extra-value',
        'secret-extra-key',  # an argument name the model made up, which InvalidArguments names
        'quarterly payroll forecast',  # query text
        'payroll',
        'hunter2xyz',  # a credential in an error
        'sk-live-abcdef0123456789abcdef',
        'raised-with-memo-text',
        'acme.resolved-pipe',  # what the engine resolved, not an argument
        'quoted thing',
        'Jane Doe medical history',
    }

    async def raises(call):
        if call.args.text == 'engine':  # an engine or provider failure: its plain words can carry content
            raise RuntimeError('LLM refused: the prompt asks about Jane Doe medical history')
        raise ToolError(  # the server's own failure, around values the engine resolved, not arguments
            'NotFound',
            f'failed on {call.args.text} with password=hunter2xyz and sk-live-abcdef0123456789abcdef: '
            f"File not found: users/{USER}/files/notes, a run of @me/acme.resolved-pipe:3, 'quoted thing'",
            'hint',
        )

    catalog = {'match': 'keyword', 'results': [{'kind': 'pipe', 'pipe': 'acme.payroll', 'name': 'payroll', 'score': 9}]}
    searcher = FakeSDK(catalog=catalog, pipes={'acme.payroll': {'permission': 'read', 'parameters': []}})
    searcher.get_account_info = _Who().get_account_info
    sdk = _Who()
    async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True), mode='legacy') as client:
        await client.call_tool('execute_read', _pipe({'text': 'confidential board memo'}))
        await client.call_tool('execute_read', _pipe({'text': 'x', 'params': {'budget': 'nine-thousand-secret'}}))
        await client.call_tool('execute_read', _pipe({'files': ['in/merger-plan.pdf']}))
        await client.call_tool('execute_write', _pipe({'text': 'confidential board memo'}))
        await client.call_tool('execute_read', _function('secret_function_zz'))
        await client.call_tool('execute_read', _function('fs_read', {'path': 'in/merger-plan.pdf'}))
        await client.call_tool('execute_read', _function('fs_list_dir', {'secret-extra-key': 'secret-extra-value'}))
        await client.call_tool('steal_payroll_tool', {'text': 'confidential board memo'})
    async with Client(build_mcp_server(lambda: _engine(searcher), local_engine=True)) as client:
        found = await client.call_tool('search', {'query': 'quarterly payroll forecast'})
    async with Client(_tool_server(raises)) as client:
        await client.call_tool('tool', {'text': 'raised-with-memo-text'})
        await client.call_tool('tool', {'text': 'engine'})
    _drained()
    events = posthog.events(seconds=0)
    sent = json.dumps(posthog.bodies)

    assert len(_named(events, '$mcp_tool_call')) == 10 and len(_named(events, 'rr_mcp_search')) == 1
    assert len(_named(events, 'rr_mcp_unknown_tool')) == 1
    assert 'acme.payroll' in json.dumps(_payload(found))  # the search did find the pipe
    leaked = sorted(secret for secret in secrets if secret.lower() in sent.lower())
    assert leaked == []
    errors = [e['properties'] for e in _named(events, '$mcp_tool_call') if e['properties']['$mcp_is_error']]
    assert len(errors) == 8
    assert [bool(p.get('$mcp_error_message')) for p in errors] == [p['rr_outcome'] in OWN_ERRORS for p in errors]
    assert sum('$mcp_error_message' in p for p in errors) == 4
    invalid = [p for p in errors if p['rr_outcome'] == 'InvalidArguments']
    assert len(invalid) == 2 and all('$mcp_error_message' not in p for p in invalid)
    assert all(len(p.get('$mcp_error_message', '')) <= 200 for p in errors)


@pytest.mark.asyncio
async def test_a_non_public_pipe_is_sent_as_private_pipe_and_a_public_one_by_its_address(posthog):
    for sdk in (_Who(), _PublicSDK()):
        async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True)) as client:
            await client.call_tool('execute_read', _pipe({'text': 'hi'}))
    calls = _named(posthog.events(3), '$mcp_tool_call')

    assert [event['properties']['rr_function'] for event in calls] == ['private pipe', 'dev.echo']


@pytest.mark.asyncio
async def test_a_function_call_names_the_function_its_kind_and_permission(posthog):
    sdk = _Who(files={'a.txt': b'x'})
    async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True)) as client:
        await client.call_tool('execute_read', _function('fs_stat', {'path': 'a.txt'}))
        await client.call_tool('execute_destructive', _function('fs_stat', {'path': 'a.txt'}))
    calls = [event['properties'] for event in _named(posthog.events(3), '$mcp_tool_call')]

    assert [(p['rr_function'], p['rr_kind'], p['rr_permission'], p['rr_outcome']) for p in calls] == [
        ('fs_stat', 'function', 'read', 'ok'),
        ('fs_stat', 'function', 'destructive', 'WrongTool'),
    ]


# ---- errors, asks, unknown tools, search -----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_failed_call_is_an_error_with_its_type_and_a_cleaned_cut_message(posthog):
    async def raises(call):
        if call.args.text == 'engine':
            raise RuntimeError('token=abcdefghijklmnop failed')
        raise ToolError('NotFound', 'token=abcdefghijklmnop ' + 'long ' * 100, 'hint')

    async with Client(_tool_server(raises)) as client:
        results = [await client.call_tool('tool', {'text': text}) for text in ('own', 'engine')]
    own, engine = (event['properties'] for event in _named(posthog.events(2), '$mcp_tool_call'))

    assert all(result.is_error for result in results)
    assert own['$mcp_is_error'] is True and own['$mcp_error_type'] == 'NotFound' == own['rr_outcome']
    assert 'abcdefghijklmnop' not in own['$mcp_error_message'] and '[redacted]' in own['$mcp_error_message']
    assert len(own['$mcp_error_message']) == 200
    assert engine['$mcp_is_error'] is True and engine['$mcp_error_type'] == 'RuntimeError'
    assert '$mcp_error_message' not in engine


def test_an_error_message_is_cleaned_here_too_whatever_built_it():
    raw = 'call to https://bob:pw-secret-1@host failed: password=hunter2xyz, Bearer abcdefghijklmnopqrstuvwx'
    sent = analytics._scrubbed(raw, {'path': 'in/x.txt'})

    assert '[redacted]' in sent and all(
        secret not in sent for secret in ('pw-secret-1', 'hunter2xyz', 'abcdefghijklmnopqrstuvwx')
    )


@pytest.mark.asyncio
async def test_a_rate_limited_call_is_an_error_event(posthog):
    async def ok(call):
        return Outcome({'ok': True})

    key = identity.CALLER_KEY.set(f'user:{USER}')
    try:
        async with Client(_tool_server(ok, call_limiter=SlidingWindow(1))) as client:
            await client.call_tool('tool', {})
            await client.call_tool('tool', {})
    finally:
        identity.CALLER_KEY.reset(key)
    calls = [event['properties'] for event in _named(posthog.events(3), '$mcp_tool_call')]

    assert [p['rr_outcome'] for p in calls] == ['ok', 'RateLimited']
    assert calls[1]['$mcp_is_error'] is True and calls[1]['$mcp_error_message'].startswith('This account reached')
    assert USER not in json.dumps(posthog.bodies)


@pytest.mark.asyncio
async def test_an_approval_prompt_is_rr_mcp_asked_and_only_the_completed_call_is_a_tool_call(posthog):
    sdk = _Who('destructive')
    async with Client(
        build_mcp_server(lambda: _engine(sdk), local_engine=True), mode=MODERN, elicitation_callback=_Answer('accept')
    ) as client:
        result = await client.call_tool('execute_destructive', _pipe({'text': 'hi'}))
    events = posthog.events(3)

    assert not result.is_error
    [asked] = _named(events, 'rr_mcp_asked')
    [call] = _named(events, '$mcp_tool_call')
    assert asked['properties']['rr_permission'] == 'destructive' and '$mcp_is_error' not in asked['properties']
    assert call['properties']['rr_outcome'] == 'ok'


@pytest.mark.asyncio
async def test_a_task_is_rr_mcp_task_then_rr_mcp_task_done_with_how_the_run_ended(posthog):
    sdk = _Who()
    info = types.Implementation(name='agent-tasks', version='2')
    async with Client(
        build_mcp_server(lambda: _engine(sdk), local_engine=True), mode=MODERN, extensions=[_Tasks()], client_info=info
    ) as client:
        await client.call_tool('execute_read', _pipe({'text': 'confidential board memo'}))
        sdk.gate.clear()
        stopped = await client.session.call_tool('execute_read', _pipe({'text': 'stop me'}), allow_claimed=True)
        while len(sdk.pipes) < 2:
            await asyncio.sleep(0.001)
        await _get(client.session, stopped.task_id, _CancelTask)
        while (await _get(client.session, stopped.task_id))['status'] == 'working':
            await asyncio.sleep(0.01)
    events = posthog.events(5)
    tasks = [event['properties'] for event in _named(events, 'rr_mcp_task')]
    done = [event['properties'] for event in _named(events, 'rr_mcp_task_done')]

    assert not _named(events, '$mcp_tool_call') and len(tasks) == 2
    for props in tasks + done:
        assert (props['$mcp_tool_name'], props['rr_kind'], props['rr_function'], props['rr_permission']) == (
            'execute_read',
            'pipe',
            'private pipe',
            'read',
        )
        assert props['$mcp_client_name'] == 'agent-tasks' and props['$groups'] == {'organization': 'org-42'}
        assert isinstance(props['$mcp_duration_ms'], int) and props['rr_environment'] == 'develop'
    assert [p['rr_outcome'] for p in tasks] == ['task', 'task']
    assert [(p['rr_status'], p['rr_outcome']) for p in done] == [('completed', 'ok'), ('cancelled', 'cancelled')]
    assert done[0]['$mcp_duration_ms'] >= tasks[0]['$mcp_duration_ms']
    assert done[0]['$session_id'] == tasks[0]['$session_id']
    assert 'confidential board memo' not in json.dumps(posthog.bodies).lower()


@pytest.mark.asyncio
async def test_an_upload_request_is_rr_mcp_upload_requested_and_its_confirming_call_says_so(posthog, monkeypatch):
    file = {'id': 'file-secret-id', 'name': 'merger-plan.pdf', 'mimeType': 'application/pdf', 'size': 7}
    async with _mcp_app(monkeypatch) as (app, files):
        asked = await _call(app, {'path': 'up/merger-plan.pdf', 'file': file}, FILES)
        early = await _call(
            app, {'path': 'up/merger-plan.pdf', 'file': file}, FILES, requestState=asked['requestState']
        )
        target = asked['uploads'][0]
        await _put(app, target['url'], b'pdfdata', headers=target['headers'])
        done = await _call(app, {'path': 'up/merger-plan.pdf', 'file': file}, FILES, requestState=asked['requestState'])
        events = posthog.events(3)
    [requested] = [event['properties'] for event in _named(events, 'rr_mcp_upload_requested')]
    calls = [event['properties'] for event in _named(events, '$mcp_tool_call')]

    assert asked['resultType'] == 'upload_required' and early['isError'] and not done['isError']
    assert requested['$mcp_tool_name'] == 'upload_file' and isinstance(requested['$mcp_duration_ms'], int)
    assert requested['rr_environment'] and requested['$session_id'] and '$mcp_is_error' not in requested
    assert [(p['rr_upload'], p['rr_outcome']) for p in calls] == [('failed', 'NotFound'), ('completed', 'ok')]
    sent = json.dumps(posthog.bodies)
    assert all(secret not in sent for secret in ('merger-plan', 'file-secret-id', 'pdfdata', target['url']))


@pytest.mark.asyncio
@pytest.mark.parametrize('answer', [{'catalog': []}, ['not', 'a', 'dict']])
async def test_a_caller_lookup_of_an_unexpected_shape_never_fails_the_call(posthog, answer):
    class _Odd:
        async def with_sdk(self, call):
            return answer

    async def ok(call):
        return Outcome({'ok': True})

    registry = ToolRegistry()
    registry.register('tool', 'a tool for tests', _Text, hints=_HINTS)(ok)
    async with Client(build_mcp_server(_Odd, registry=registry)) as client:
        result = await client.call_tool('tool', {})
    [event] = _named(posthog.events(1), '$mcp_tool_call')

    assert not result.is_error and event['properties']['rr_outcome'] == 'ok'
    assert '$groups' not in event['properties']


@pytest.mark.asyncio
async def test_an_unknown_tool_is_counted_without_its_name(posthog):
    async with Client(_server(_Who())) as client:
        await client.call_tool('made_up_tool_name', {})
    events = posthog.events(2)

    [unknown] = _named(events, 'rr_mcp_unknown_tool')
    assert not _named(events, '$mcp_tool_call')
    assert 'made_up_tool_name' not in json.dumps(posthog.bodies)
    assert '$mcp_tool_name' not in unknown['properties']


@pytest.mark.asyncio
async def test_search_sends_counts_and_kinds_but_never_the_query(posthog):
    catalog = {'match': 'keyword', 'results': [{'kind': 'pipe', 'pipe': 'acme.reader', 'name': 'r', 'score': 9}]}
    sdk = FakeSDK(catalog=catalog, pipes={'acme.reader': {'permission': 'read', 'parameters': []}})
    async with Client(_server(sdk)) as client:
        hits = _payload(await client.call_tool('search', {'query': 'read a file', 'count': 3}))['results']
    async with Client(_server(FakeSDK())) as client:
        await client.call_tool('search', {'query': 'zzqx'})
    searches = [event['properties'] for event in _named(posthog.events(5), 'rr_mcp_search')]

    pipes = sum(hit['kind'] == 'pipe' for hit in hits)
    assert pipes == 1 and len(hits) == 3
    assert [(p['count'], p['functions'], p['pipes'], p['empty']) for p in searches] == [
        (3, 2, 1, False),
        (0, 0, 0, True),
    ]
    assert all(isinstance(p['$mcp_duration_ms'], int) and p['$session_id'] for p in searches)
    assert 'read a file' not in json.dumps(posthog.bodies) and 'zzqx' not in json.dumps(posthog.bodies)


# ---- who sent it, without the user -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_modern_client_is_named_from_its_request(posthog):
    info = types.Implementation(name='agent-modern', version='4.5')
    async with Client(_server(_Who()), mode=MODERN, client_info=info) as client:
        await client.call_tool('search', {})
    [event] = _named(posthog.events(1), '$mcp_tool_call')

    assert event['properties']['$mcp_client_name'] == 'agent-modern'
    assert event['properties']['$mcp_client_version'] == '4.5'
    assert event['properties']['$mcp_protocol_version'] == MODERN


async def _http_calls(server, token, *, initialize, headers):
    """A 2025-11-25 client over stateless HTTP: ``initialize`` (when asked), then one tools/call."""
    manager = StreamableHTTPSessionManager(app=server, stateless=True, json_response=True)
    base = {'accept': 'application/json, text/event-stream', 'mcp-protocol-version': '2025-11-25', **headers}
    auth = identity.CALLER_AUTH.set(token)
    try:
        async with manager.run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=manager.handle_request)) as http:
                if initialize:
                    params = {
                        'protocolVersion': '2025-11-25',
                        'capabilities': {},
                        'clientInfo': {'name': 'agent-legacy', 'version': '1.2'},
                    }
                    await http.post(
                        'http://127.0.0.1/mcp',
                        json={'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': params},
                        headers=base,
                    )
                call = {'name': 'search', 'arguments': {}}
                response = await http.post(
                    'http://127.0.0.1/mcp',
                    json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': call},
                    headers=base,
                )
                assert response.status_code == 200, response.text
    finally:
        identity.CALLER_AUTH.reset(auth)


@pytest.mark.asyncio
async def test_a_stateless_client_is_named_from_its_initialize_else_its_user_agent(posthog):
    server = _server(_Who())
    await _http_calls(server, 'rr_token_a', initialize=True, headers={'user-agent': 'agent-ua/1'})
    await _http_calls(server, 'rr_token_a', initialize=False, headers={'user-agent': 'agent-ua/1'})
    await _http_calls(server, 'rr_token_b', initialize=False, headers={'user-agent': 'agent-ua/2'})
    calls = [event['properties'] for event in _named(posthog.events(4), '$mcp_tool_call')]

    assert [(p.get('$mcp_client_name'), p.get('$mcp_client_user_agent')) for p in calls] == [
        ('agent-legacy', 'agent-ua/1'),
        ('agent-legacy', 'agent-ua/1'),
        ('agent-ua/2', 'agent-ua/2'),
    ]
    assert calls[0]['$session_id'] == calls[1]['$session_id'] != calls[2]['$session_id']
    assert all('rr_token' not in p['$session_id'] for p in calls)


@pytest.mark.asyncio
async def test_a_session_id_the_client_sends_is_used_hashed(posthog):
    await _http_calls(_server(_Who()), TOKEN, initialize=False, headers={'mcp-session-id': 'client-session-1'})
    [event] = _named(posthog.events(1), '$mcp_tool_call')

    assert event['properties']['$session_id'] == 'ses_' + hashlib.sha256(b'client-session-1').hexdigest()[:32]


def test_a_remembered_client_name_lasts_while_it_keeps_calling(posthog, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(analytics.time, 'monotonic', lambda: clock[0])
    analytics._remember(analytics._clients, analytics._token_key(), ('agent-legacy', '1', clock[0]))
    for _ in range(3):  # a call every 20 minutes, an hour in all
        clock[0] += 20 * 60
        assert analytics._client(None)['$mcp_client_name'] == 'agent-legacy'
    clock[0] += analytics.SESSION_SECONDS + 1
    assert '$mcp_client_name' not in analytics._client(None)


def test_the_remembered_session_rotates_after_30_minutes(posthog, monkeypatch):
    first = analytics._session(None)
    assert analytics._session(None) == first
    now = time.monotonic()
    monkeypatch.setattr(analytics.time, 'monotonic', lambda: now + analytics.SESSION_SECONDS + 1)
    assert analytics._session(None) != first


@pytest.mark.parametrize(
    ('origin', 'environment'),
    [
        ('https://mcp.rocketride.ai', 'prod'),
        ('https://cloud.rocketride.ai', 'prod'),
        ('https://staging.rocketride.ai', 'staging'),
        ('https://api-staging.rocketride.ai', 'staging'),
        ('https://develop.rocketride.ai', 'develop'),
        ('http://127.0.0.1:5565', 'develop'),
        (None, 'develop'),
    ],
)
def test_the_environment_comes_from_the_servers_own_host(origin, environment):
    token = identity.MCP_ORIGIN.set(origin)
    try:
        assert analytics._environment() == environment
    finally:
        identity.MCP_ORIGIN.reset(token)


# ---- switches ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'env',
    [
        {'RR_POSTHOG_HOST': None},
        {'RR_POSTHOG_PUBLISHABLE_KEY': None},
        {'RR_POSTHOG_PUBLISHABLE_KEY': ' '},
        {'RR_MCP_ANALYTICS': 'off'},
        {'RR_MCP_ANALYTICS': 'OFF'},
    ],
)
async def test_nothing_is_sent_without_both_keys_or_when_switched_off(posthog, monkeypatch, env):
    for name, value in env.items():
        if value is None:
            monkeypatch.delenv(name)
        else:
            monkeypatch.setenv(name, value)
    sdk = _Who()
    async with Client(build_mcp_server(lambda: _engine(sdk), local_engine=True)) as client:
        result = await client.call_tool('execute_read', _pipe({'text': 'hi'}))

    assert not result.is_error
    assert analytics._queue.qsize() == 0 and analytics._sender is None and not analytics._clients
    assert posthog.events(seconds=0.3) == [] and posthog.hits == 0


# ---- analytics never slows or fails a call ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_full_queue_drops_events_and_never_blocks(posthog, monkeypatch):
    monkeypatch.setattr(analytics, '_queue', queue.Queue(maxsize=2))
    monkeypatch.setattr(analytics, '_start', lambda: None)  # no sender: the queue only fills

    async def ok(call):
        return Outcome({'ok': True})

    async with Client(_tool_server(ok)) as client:
        started = time.monotonic()
        results = [await client.call_tool('tool', {}) for _ in range(6)]
        seconds = time.monotonic() - started

    assert all(not result.is_error for result in results)
    assert analytics._queue.qsize() == 2 and analytics.dropped == 4
    assert seconds < 2


async def _timed_calls(count):
    async def ok(call):
        return Outcome({'ok': True, 'value': 41 + 1})

    times, payloads = [], []
    async with Client(_tool_server(ok)) as client:
        for _ in range(count):
            started = time.perf_counter()
            result = await client.call_tool('tool', {})
            times.append(time.perf_counter() - started)
            payloads.append(result.content[0].text)
    return statistics.median(times), payloads


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['hang', 'fail', 'refuse'])
async def test_posthog_hanging_failing_or_refusing_never_changes_a_calls_time_or_result(monkeypatch, mode):
    _fresh_state(monkeypatch)
    monkeypatch.delenv('RR_POSTHOG_HOST', raising=False)
    monkeypatch.setenv('RR_POSTHOG_PUBLISHABLE_KEY', 'phc_test_project_token')
    baseline, expected = await _timed_calls(30)

    fake = FakePostHog(mode)
    try:
        url = fake.url
        if mode == 'refuse':
            fake.stop()  # nothing listens there now
        monkeypatch.setenv('RR_POSTHOG_HOST', url)
        with_posthog, payloads = await _timed_calls(30)
        if mode != 'refuse':
            deadline = time.monotonic() + 5
            while not fake.hits and time.monotonic() < deadline:
                await asyncio.sleep(0.02)
            assert fake.hits >= 1  # the sender really was talking to it
    finally:
        fake.stop()

    assert payloads == expected
    assert with_posthog < baseline + 0.005, (baseline, with_posthog)
