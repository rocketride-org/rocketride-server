# Copyright 2026 Aparavi Software AG. MIT License.
"""The tool layer as an app sees it: the five tools, the execute split, the asks, result shapes,
the call log, search, upload links and the ``Host`` and ``Origin`` check.

Every call goes through the real server with the official MCP Python client, in process. The
caller's SDK client is a fake, so nothing real runs.
"""

import asyncio
import json
import logging

import httpx
import mcp.types as types
import pytest
from mcp.client import Client
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.shared.exceptions import MCPError

from ai.modules.mcp import _transport_security, identity
from ai.modules.mcp.functions import GROUPS, load_functions
from ai.modules.mcp.handlers import RESULT_CHARS, UNTRUSTED_NOTICE, _result, build_mcp_server
from ai.modules.mcp.tooling import Outcome

from .conftest import EXPECTED_TOOL_NAMES

TABLE = load_functions()
TOOL_FOR = {'read': 'execute_read', 'write': 'execute_write', 'delete': 'execute_destructive'}
MODERN = '2026-07-28'


class _Anything:
    """Any SDK attribute or call: awaitable, and None-like once awaited."""

    def __getattr__(self, name):
        return _Anything()

    def __call__(self, *args, **kwargs):
        return _Anything()

    def __await__(self):
        return iter(())

    def get(self, key, default=None):
        return default


class FakeSDK(_Anything):
    """The caller's SDK client: a store of files, runs with audiences, and a record of what ran."""

    def __init__(self, files=None, runs=None):
        self.files = dict(files or {})
        self.runs = list(runs or [])
        self.ran = []

    def get_account_info(self):
        return {'userId': 'user-1', 'devTeam': 'team-1', 'organization': {'id': 'org-1'}}

    def get_connection_info(self):
        return {'uri': 'ws://127.0.0.1:5565/task/service'}

    async def get_tasks(self):
        return list(self.runs)

    async def fs_delete(self, path, if_version=None):
        self.ran.append(('fs_delete', path))
        self.files.pop(path, None)
        return {'deleted': path}

    async def fs_stat(self, path):
        return {'exists': path in self.files}

    async def fs_open(self, path, mode='r'):
        return {'handle': path, 'size': len(self.files[path])}

    async def fs_read(self, handle, offset=0, length=0):
        return self.files[handle][offset : offset + length]

    async def fs_close(self, handle, mode='r'):
        pass

    async def terminate(self, token):
        self.ran.append(('terminate', token))

    @property
    def deploy(self):
        sdk = self

        class Deploy(_Anything):
            async def deploy(self, project_id, version, team_id):
                sdk.ran.append(('deploy.deploy', team_id))
                return {'teamId': team_id}

        return Deploy()


class FakeEngine:
    def __init__(self, sdk):
        self.sdk = sdk

    async def with_sdk(self, call):
        return await call(self.sdk)


def _server(sdk, local_engine=True):
    return build_mcp_server(lambda: FakeEngine(sdk), local_engine=local_engine)


def _function(name, args=None):
    return {'kind': 'function', 'name': name, 'args': args or {}}


def _payload(result):
    return json.loads(result.content[0].text)


class _Answer:
    """An elicitation callback that answers ``action`` and remembers each question."""

    def __init__(self, action):
        self.action = action
        self.asked = []

    async def __call__(self, ctx, params):
        self.asked.append(params.message)
        return types.ElicitResult(action=self.action)


# ---- the five tools -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_only_the_five_tools_are_listed_and_an_old_name_points_to_search():
    async with Client(_server(FakeSDK())) as client:
        names = tuple(tool.name for tool in (await client.list_tools()).tools)
        old = await client.call_tool('run_pipeline', {'pipeline': {}})

    assert names == EXPECTED_TOOL_NAMES
    assert old.is_error and _payload(old)['error_type'] == 'UnknownTool'
    assert 'search' in _payload(old)['hint']


@pytest.mark.asyncio
async def test_every_function_runs_only_through_the_tool_for_its_kind():
    misses = []
    async with Client(_server(FakeSDK()), mode='legacy') as client:
        for function in TABLE.values():
            right = TOOL_FOR[function.kind]
            for tool in sorted(set(TOOL_FOR.values())):
                payload = _payload(await client.call_tool(tool, _function(function.name)))
                wrong = payload.get('error_type') == 'WrongTool'
                if tool != right and not (wrong and payload['tool'] == right and right in payload['hint']):
                    misses.append(f'{function.name} via {tool}: {payload}')
                if tool == right and wrong:
                    misses.append(f'{function.name} via {tool}: refused as the wrong tool')

    assert {function.kind for function in TABLE.values()} == set(TOOL_FOR)
    assert misses == []


@pytest.mark.asyncio
async def test_a_deployed_engine_does_not_offer_the_self_hosted_function():
    async with Client(_server(FakeSDK(), local_engine=False)) as client:
        payload = _payload(
            await client.call_tool('execute_write', _function('send_files', {'files': ['a'], 'token': 't'}))
        )

    assert payload['error_type'] == 'UnknownFunction' and 'search' in payload['hint']


@pytest.mark.asyncio
async def test_a_pipe_is_refused_as_not_available_yet():
    async with Client(_server(FakeSDK())) as client:
        payload = _payload(await client.call_tool('execute_read', {'kind': 'pipe', 'name': 'dev.echo', 'args': {}}))

    assert payload['error_type'] == 'NotAvailable' and payload['hint']


# ---- asking first ---------------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(('action', 'deleted'), [('decline', False), ('cancel', False), ('accept', True)])
async def test_a_delete_asks_first_and_runs_only_when_accepted(action, deleted):
    sdk = FakeSDK({'notes/a.txt': b'hi'})
    answer = _Answer(action)
    async with Client(_server(sdk), mode=MODERN, elicitation_callback=answer) as client:
        result = await client.call_tool('execute_destructive', _function('fs_delete', {'path': 'notes/a.txt'}))

    assert len(answer.asked) == 1 and 'fs_delete' in answer.asked[0]
    assert (('fs_delete', 'notes/a.txt') in sdk.ran) is deleted
    assert result.is_error is not deleted
    if not deleted:
        assert _payload(result)['error_type'] == 'Declined'


@pytest.mark.asyncio
async def test_a_client_that_cannot_ask_runs_the_call_unasked():
    sdk = FakeSDK({'notes/a.txt': b'hi'})
    async with Client(_server(sdk), mode='legacy') as client:
        result = await client.call_tool('execute_destructive', _function('fs_delete', {'path': 'notes/a.txt'}))

    assert not result.is_error and sdk.ran == [('fs_delete', 'notes/a.txt')]


@pytest.mark.asyncio
@pytest.mark.parametrize(('team_id', 'asks'), [('@org', True), ('@public', True), ('@me', False), ('@Alpha', False)])
async def test_a_change_that_reaches_org_or_public_asks_first(team_id, asks):
    sdk = FakeSDK()
    answer = _Answer('accept')
    args = {'project_id': 'p', 'version': 1, 'team_id': team_id}
    async with Client(_server(sdk), mode=MODERN, elicitation_callback=answer) as client:
        result = await client.call_tool('execute_write', _function('deploy.deploy', args))

    assert not result.is_error
    assert bool(answer.asked) is asks
    assert sdk.ran == [('deploy.deploy', team_id)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('name', 'args', 'asks'),
    [
        ('fs_mkdir', {'path': '@org/policies'}, True),
        ('fs_mkdir', {'path': 'notes'}, False),
        ('fs_rename', {'old_path': 'notes/x.txt', 'new_path': '@public/x.txt'}, True),
    ],
)
async def test_writing_a_store_file_shared_with_the_org_asks_first(name, args, asks):
    sdk = FakeSDK()
    answer = _Answer('decline')
    async with Client(_server(sdk), mode=MODERN, elicitation_callback=answer) as client:
        result = await client.call_tool('execute_write', _function(name, args))

    assert bool(answer.asked) is asks and result.is_error is asks


@pytest.mark.asyncio
async def test_a_call_the_engine_never_answers_returns_a_timeout_with_a_hint(monkeypatch):
    from ai.modules.mcp.tools import execute

    class Stuck(FakeSDK):
        async def fs_stat(self, path):
            await asyncio.sleep(60)

    monkeypatch.setattr(execute, 'CALL_SECONDS', 0.05)
    async with Client(_server(Stuck())) as client:
        result = _payload(await client.call_tool('execute_read', _function('fs_stat', {'path': 'a.txt'})))

    assert result['error_type'] == 'Timeout' and 'fs_stat' in result['message'] and result['hint']


@pytest.mark.asyncio
@pytest.mark.parametrize(('audience', 'asks'), [('@public', True), ('=team/t1', False)])
async def test_stopping_a_run_asks_first_when_the_run_serves_org_or_public(audience, asks):
    sdk = FakeSDK(runs=[{'token': 'c1', 'address': 'dev.pipe.src', 'audience': audience}])
    answer = _Answer('decline')
    async with Client(_server(sdk), mode=MODERN, elicitation_callback=answer) as client:
        result = await client.call_tool('execute_write', _function('terminate', {'token': 'c1'}))

    assert bool(answer.asked) is asks
    assert (sdk.ran == []) is asks and result.is_error is asks


@pytest.mark.asyncio
async def test_an_answer_counts_only_for_the_call_it_was_asked_about():
    sdk = FakeSDK({'a.txt': b'1', 'b.txt': b'2'})
    accept = {'confirm': types.ElicitResult(action='accept')}
    async with Client(_server(sdk), mode=MODERN, elicitation_callback=_Answer('decline')) as client:
        session = client.session
        asked = await session.call_tool(
            'execute_destructive', _function('fs_delete', {'path': 'a.txt'}), allow_input_required=True
        )
        assert isinstance(asked, types.InputRequiredResult)

        forged = (
            (_function('fs_delete', {'path': 'b.txt'}), asked.request_state),
            (_function('fs_delete', {'path': 'a.txt'}), asked.request_state[:-4] + 'AAAA'),
        )
        for arguments, state in forged:
            with pytest.raises(MCPError, match='requestState'):
                await session.call_tool(
                    'execute_destructive',
                    arguments,
                    input_responses=accept,
                    request_state=state,
                    allow_input_required=True,
                )
        assert sdk.ran == []

        done = await session.call_tool(
            'execute_destructive',
            _function('fs_delete', {'path': 'a.txt'}),
            input_responses=accept,
            request_state=asked.request_state,
            allow_input_required=True,
        )

    assert not done.is_error and sdk.ran == [('fs_delete', 'a.txt')]


# ---- result and error shapes ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_long_result_is_cut_with_how_to_get_the_rest_and_file_content_is_marked_as_data():
    sdk = FakeSDK({'big.txt': b'x' * 100_000, 'small.txt': b'hi'})
    async with Client(_server(sdk)) as client:
        big = await client.call_tool('execute_read', _function('fs_read', {'path': 'big.txt', 'length': 1_000_000}))
        small = await client.call_tool('execute_read', _function('fs_read', {'path': 'small.txt'}))
        stat = await client.call_tool('execute_read', _function('fs_stat', {'path': 'small.txt'}))

    cut = big.structured_content
    assert cut['ok'] is True and cut['truncated'] is True
    assert len(big.content[0].text) <= RESULT_CHARS and cut['total_chars'] > RESULT_CHARS
    assert len(_result(Outcome({'ok': True, 'result': '"' * 100_000})).content[0].text) <= RESULT_CHARS
    assert 'offset' in cut['hint'] and 'length' in cut['hint']
    assert [block.text for block in small.content[1:]] == [UNTRUSTED_NOTICE]
    assert _payload(small)['result']['content'] == 'hi'
    assert len(stat.content) == 1


@pytest.mark.asyncio
async def test_bad_arguments_carry_the_schema_and_a_hint_and_never_echo_the_value():
    async with Client(_server(FakeSDK())) as client:
        result = await client.call_tool('execute_read', _function('fs_stat', {'path': {'secret': 'zzz-secret-zzz'}}))

    payload = _payload(result)
    assert payload['error_type'] == 'InvalidArguments' and payload['hint']
    assert payload['schema'] == TABLE['fs_stat'].schema
    assert 'args.path' in payload['message']
    assert 'zzz-secret-zzz' not in result.content[0].text


@pytest.mark.asyncio
async def test_every_call_is_logged_with_user_team_tool_function_and_outcome(caplog):
    with caplog.at_level(logging.INFO, logger='ai.modules.mcp.calls'):
        async with Client(_server(FakeSDK({'a.txt': b'1'}))) as client:
            await client.call_tool('execute_read', _function('fs_stat', {'path': 'a.txt'}))
            await client.call_tool('execute_destructive', _function('fs_stat', {'path': 'a.txt'}))
            await client.call_tool('search', {'query': 'read a file'})

    lines = [
        json.loads(r.getMessage().removeprefix('MCP call ')) for r in caplog.records if r.name == 'ai.modules.mcp.calls'
    ]
    assert [(line['tool'], line['function'], line['outcome']) for line in lines] == [
        ('execute_read', 'fs_stat', 'ok'),
        ('execute_destructive', 'fs_stat', 'WrongTool'),
        ('search', None, 'ok'),
    ]
    assert all(line['user'] == 'user-1' and line['team'] == 'team-1' and line['org'] == 'org-1' for line in lines)


# ---- search and upload_file -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_maps_groups_lists_a_group_and_ranks_matches_with_how_to_call_them():
    async with Client(_server(FakeSDK())) as client:
        groups = _payload(await client.call_tool('search', {}))
        files = _payload(await client.call_tool('search', {'group': 'files'}))
        hits = _payload(await client.call_tool('search', {'query': 'delete a file', 'count': 2}))
        too_many = _payload(await client.call_tool('search', {'query': 'file', 'count': 21}))

    assert set(groups['groups']) == set(GROUPS)
    assert {f['name'] for f in files['functions']} == {n for n, f in TABLE.items() if f.group == 'files'}
    assert len(hits['results']) == 2
    top = hits['results'][0]
    assert (top['name'], top['tool'], top['asks_first']) == ('fs_delete', 'execute_destructive', 'always')
    assert top['schema'] == TABLE['fs_delete'].schema and top['kind'] == 'function'
    assert too_many['error_type'] == 'InvalidArguments'


@pytest.mark.asyncio
async def test_upload_file_gives_a_one_time_link_into_a_run_the_caller_can_see():
    sdk = FakeSDK(runs=[{'token': 'c1', 'address': 'dev.pipe.src', 'audience': ''}])
    token = identity.MCP_ORIGIN.set('http://127.0.0.1:5565')
    engine_token = identity.ENGINE_ORIGIN.set('http://127.0.0.1:5565')
    try:
        async with Client(_server(sdk)) as client:
            linked = _payload(await client.call_tool('upload_file', {'token': 'c1'}))
            missing = _payload(await client.call_tool('upload_file', {'token': 'c9'}))
    finally:
        identity.ENGINE_ORIGIN.reset(engine_token)
        identity.MCP_ORIGIN.reset(token)

    assert linked['ok'] and linked['token'] == 'c1'
    assert linked['upload_url'].startswith('http://127.0.0.1:5565/mcp/upload/')
    assert missing['error_type'] == 'NotFound' and 'run_dropper_pipe' in missing['hint']


# ---- Host and Origin ------------------------------------------------------------------------------

_INITIALIZE = {
    'jsonrpc': '2.0',
    'id': 1,
    'method': 'initialize',
    'params': {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('host', 'origin', 'status'),
    [
        ('evil.example.com', 'http://evil.example.com', 421),
        ('127.0.0.1:5565', 'http://evil.example.com', 403),
        ('127.0.0.1:41234', 'http://127.0.0.1:41234', 200),
        ('localhost:8080', None, 200),
        ('[::1]:5565', 'http://[::1]:5565', 200),
        ('mcp.example.com', 'https://mcp.example.com', 200),
    ],
)
async def test_a_local_engine_refuses_a_foreign_host_or_origin(host, origin, status):
    manager = StreamableHTTPSessionManager(
        app=_server(FakeSDK()),
        stateless=True,
        json_response=False,
        security_settings=_transport_security(True, 'https://mcp.example.com'),
    )
    headers = {'host': host, 'accept': 'application/json, text/event-stream', **({'origin': origin} if origin else {})}
    async with manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=manager.handle_request)) as http:
            response = await http.post(f'http://{host}/mcp', json=_INITIALIZE, headers=headers)

    assert response.status_code == status


def test_a_deployed_engine_leaves_host_and_origin_unchecked():
    assert _transport_security(False, 'https://api.example.com') is None
