# Copyright 2026 Aparavi Software AG. MIT License.
"""The one call path (`handlers.build_mcp_server`) and the resources it keeps.

Dispatch tests register small tools through the `registry=` seam, isolating the call path from
the five real tools (`test_list_tools_reflects_real_register_all` covers those against
`conftest.EXPECTED_TOOL_NAMES`, and test_tool_layer.py covers their behavior).
"""

import json

import pytest
from pydantic import BaseModel, ConfigDict

from mcp.client import Client
from mcp.shared.exceptions import MCPError

from ai.modules.mcp.handlers import build_mcp_server
from ai.modules.mcp.tooling import Outcome, ToolHints, ToolRegistry

_HINTS = ToolHints(read_only=True, destructive=False, open_world=False, reason='test tool')


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')


class _Named(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str


def _registry_with(name, handler, model=_NoArgs):
    registry = ToolRegistry()
    registry.register(name, f'{name} for tests', model, hints=_HINTS)(handler)
    return registry


@pytest.mark.asyncio
async def test_call_tool_dispatches_to_registered_handler(fake_engine):
    async def _handler(call):
        return Outcome({'ok': True, 'thing': call.args.name})

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('dummy_tool', _handler, _Named))
    async with Client(server) as client:
        result = await client.call_tool('dummy_tool', {'name': 'x'})

    assert result.is_error is False
    assert json.loads(result.content[0].text) == {'ok': True, 'thing': 'x'}


@pytest.mark.asyncio
async def test_call_tool_unknown_name_returns_error_result_not_crash(fake_engine):
    server = build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        result = await client.call_tool('nope', {})

    # A structured, self-correctable result -- not a crash. is_error mirrors
    # the in-band ok flag so hosts see the failure without parsing the body.
    assert result.is_error is True
    payload = json.loads(result.content[0].text)
    assert payload['ok'] is False
    assert payload['error_type'] == 'UnknownTool'


@pytest.mark.asyncio
async def test_arguments_off_the_tools_schema_are_refused_before_the_handler_runs(fake_engine):
    ran = []

    async def _handler(call):
        ran.append(call)
        return Outcome({'ok': True})

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('named', _handler, _Named))
    async with Client(server) as client:
        result = await client.call_tool('named', {'name': 5, 'extra': 'secret-value'})

    payload = result.structured_content
    assert result.is_error is True and ran == []
    assert payload['error_type'] == 'InvalidArguments'
    assert payload['schema'] == _Named.model_json_schema() and payload['hint']
    assert 'secret-value' not in result.content[0].text


@pytest.mark.asyncio
async def test_hard_error_surfaces_message_as_mcp_error(fake_engine):
    async def _boom(call):
        raise ConnectionError('engine unreachable')  # HARD_EXC_NAMES member

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('boom', _boom))

    # Catch inside the `async with` block: an MCPError propagating out of it makes
    # Client.__aexit__ tear down its task group mid-exception, which anyio re-wraps.
    caught = None
    async with Client(server) as client:
        try:
            await client.call_tool('boom', {})
        except MCPError as exc:
            caught = exc

    assert caught is not None
    assert 'engine unreachable' in str(caught)


@pytest.mark.asyncio
async def test_call_tool_normalizer_raised_harderror_still_maps_to_mcp_error(fake_engine):
    """A custom class NAMED ConnectionError (not a builtin subclass) is hard by its type name."""

    class ConnectionError(Exception):  # noqa: A001 - the name IS the test
        pass

    async def _drops(call):
        raise ConnectionError('engine went away')

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('drops', _drops))
    async with Client(server) as client:
        with pytest.raises(MCPError, match='engine went away'):
            await client.call_tool('drops', {})


@pytest.mark.asyncio
async def test_call_tool_soft_error_returns_normalized_result(fake_engine):
    """A plain RuntimeError from a handler is an in-band error with a hint, not an MCP error."""

    async def _soft(call):
        raise RuntimeError('bad field')

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('soft', _soft))
    async with Client(server) as client:
        result = await client.call_tool('soft', {})

    assert result.is_error is True
    payload = json.loads(result.content[0].text)
    assert payload['ok'] is False
    assert payload['error_type'] == 'RuntimeError'
    assert payload['message'] == 'bad field'
    assert payload['hint']


# ---- redaction: error text never hands the model a credential ---------------------------------------

_RR_KEY = 'rr_' + '0f' * 16
_JWT = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl'


@pytest.mark.parametrize(
    ('raw', 'cleaned'),
    [
        ('connect failed: postgresql://bob:s3cret@db:5432/app', 'connect failed: postgresql://[redacted]@db:5432/app'),
        (
            'Server=tcp:x;Database=d;User Id=sa;Password=Hunter2!;Encrypt=yes',
            'Server=tcp:x;Database=d;User Id=sa;Password=[redacted];Encrypt=yes',
        ),
        ('AccountName=a;AccountKey=abc+/de==;EndpointSuffix=x', 'AccountName=a;AccountKey=[redacted];EndpointSuffix=x'),
        ('host=db user=bob password=secret dbname=app', 'host=db user=bob password=[redacted] dbname=app'),
        ("bad config {'host': 'h', 'password': 'p w'}", "bad config {'host': 'h', 'password': [redacted]}"),
        ('{"api_key": "x", "model": "m"}', '{"api_key": [redacted], "model": "m"}'),
        ('connect(password="ab\\"c d", region="us")', 'connect(password=[redacted], region="us")'),
        (
            'GET https://u:pw@h.test/f?token=abc&page=2 failed',
            'GET https://[redacted]@h.test/f?token=[redacted]&page=2 failed',
        ),
        ('Authorization: Bearer abc.def.ghijklmnopqrstuv', 'Authorization: [redacted]'),
        (f'key {_RR_KEY} refused, token {_JWT}', 'key [redacted] refused, token [redacted]'),
        ('OpenAI: sk-proj-abcdefghijklmnopqrstuvwx; AWS AKIAIOSFODNN7EXAMPLE', 'OpenAI: [redacted]; AWS [redacted]'),
        ('-----BEGIN RSA PRIVATE KEY-----\nMIIab\n-----END RSA PRIVATE KEY-----', '[redacted]'),
        ('Server=x;Uid=sa;Pwd={abc;def};', 'Server=x;Uid=sa;Pwd=[redacted];'),
        ('Password=p@ss w0rd;Server=x', 'Password=[redacted];Server=x'),
        ('lost postgresql://bob:p@ss@db/app', 'lost postgresql://[redacted]@db/app'),
        ('GET /f?code=abc&state=xyz failed', 'GET /f?code=[redacted]&state=[redacted] failed'),
        ('Server=x;Password=p@ss w0rd', 'Server=x;Password=[redacted]'),
        ('Server=x; Password=p@ss w0rd', 'Server=x; Password=[redacted]'),
        (f'bad token-{_JWT}', 'bad token-[redacted]'),
        # A connection's stored name of a credential mode's field counts as its short name does.
        ("held {'user.grant': 'g-1', 'pat.pat': 'p-1'}", "held {'user.grant': [redacted], 'pat.pat': [redacted]}"),
        ('stdio.env=K1 streamableHttp.bearer=b-1', 'stdio.env=[redacted] streamableHttp.bearer=[redacted]'),
        # A plain dotted name stays, and one ending in a prose name counts only in a query, as that name does.
        ('serverlessAws.region=us-east-1 basic.username=bob', 'serverlessAws.region=us-east-1 basic.username=bob'),
        ('oauth.code=404; run.state=failed; row.key=k1', 'oauth.code=404; run.state=failed; row.key=k1'),
        ('GET /f?oauth.code=abc failed', 'GET /f?oauth.code=[redacted] failed'),
        # Prose and argument paths are left alone.
        ('task token=abc is not running; call use first', 'task token=[redacted] is not running; call use first'),
        ('GET /f?api_key=abc&q=1 failed; retry later', 'GET /f?api_key=[redacted]&q=1 failed; retry later'),
        ('status code=404; state=failed exit code=1', 'status code=404; state=failed exit code=1'),
        ("auth='oauth' is not supported; key='chat_1'", "auth='oauth' is not supported; key='chat_1'"),
        ('send needs a token: call use first', 'send needs a token: call use first'),
        ('args.token: Field required; Error code: 42', 'args.token: Field required; Error code: 42'),
    ],
)
def test_error_messages_are_cleaned_of_credentials(raw, cleaned):
    from ai.modules.mcp.errors import HardError, ToolError, normalize_error

    exc = RuntimeError('generic')
    exc.dap_result = {'success': False, 'message': raw}

    assert normalize_error(exc)['message'] == cleaned
    assert ToolError('Bad', raw, 'hint').envelope()['message'] == cleaned
    with pytest.raises(HardError) as hard:
        normalize_error(ConnectionError(raw))
    assert hard.value.message == cleaned == str(hard.value)


@pytest.mark.asyncio
async def test_an_error_result_is_cleaned_whichever_path_built_it(fake_engine):
    async def _leaky(call):
        return Outcome({'ok': False, 'error_type': 'X', 'message': f'as {_RR_KEY}', 'hint': 'password=hunter2'})

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('leaky', _leaky))
    async with Client(server) as client:
        result = await client.call_tool('leaky', {})

    assert result.structured_content['message'] == 'as [redacted]'
    assert result.structured_content['hint'] == 'password=[redacted]'
    assert _RR_KEY not in result.content[0].text and 'hunter2' not in result.content[0].text


def test_cleaning_stays_linear_on_long_hostile_text():
    import time

    from ai.modules.mcp.redact import clean_text

    for text in ('There is no tool named ' + 'a.' * 20000, 'a=' * 20000, 'eyJ-' * 10000, ';password=x ' * 3500):
        started = time.monotonic()
        clean_text(text)
        assert time.monotonic() - started < 2, text[:20]


# ---- the per-account call limit -------------------------------------------------------------------


def test_window_allows_up_to_the_limit_then_refuses_until_the_oldest_call_leaves():
    from ai.modules.mcp.ratelimit import SlidingWindow

    now = [1000.0]
    window = SlidingWindow(3, clock=lambda: now[0])
    for _ in range(3):
        assert window.check('a') is None
        now[0] += 10
    # The oldest counted call was at 1000 and it is now 1030: it leaves in 30 seconds.
    assert window.check('a') == 30
    assert window.check('b') is None
    now[0] += 29.5
    assert window.check('a') == 1  # a refusal is not counted, so the wait does not grow
    now[0] += 0.5
    assert window.check('a') is None
    assert [SlidingWindow(0).check('a') for _ in range(5)] == [None] * 5


@pytest.mark.parametrize(
    ('local_engine', 'env', 'expected'),
    [
        (False, {}, (3000, 600)),
        (True, {}, (0, 0)),
        (True, {'RR_MCP_RATE_LIMIT_REQUESTS_PER_MINUTE': '700', 'RR_MCP_RATE_LIMIT_CALLS_PER_MINUTE': ' 5 '}, (700, 5)),
        (False, {'RR_MCP_RATE_LIMIT_REQUESTS_PER_MINUTE': '0', 'RR_MCP_RATE_LIMIT_CALLS_PER_MINUTE': '-5'}, (0, 600)),
    ],
)
def test_limits_default_high_off_on_loopback_and_set_by_env(monkeypatch, local_engine, env, expected):
    from ai.modules.mcp import ratelimit

    monkeypatch.delenv(ratelimit.ENV_REQUESTS_PER_MINUTE, raising=False)
    monkeypatch.delenv(ratelimit.ENV_CALLS_PER_MINUTE, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert ratelimit.limits_from_env(local_engine) == ratelimit.Limits(*expected)


@pytest.mark.asyncio
async def test_a_call_over_the_account_limit_is_refused_before_any_engine_client(fake_engine):
    from ai.modules.mcp import identity
    from ai.modules.mcp.ratelimit import SlidingWindow

    ran, built = [], []

    async def _handler(call):
        ran.append(call)
        return Outcome({'ok': True})

    def _factory():
        built.append(1)
        return fake_engine

    server = build_mcp_server(_factory, registry=_registry_with('tool', _handler), call_limiter=SlidingWindow(2))

    async def _calls(user, n):
        token = identity.CALLER_KEY.set(user)
        try:
            async with Client(server) as client:
                return [await client.call_tool('tool', {}) for _ in range(n)]
        finally:
            identity.CALLER_KEY.reset(token)

    *allowed, refused = await _calls('user:u1', 3)
    [other] = await _calls('user:u2', 1)

    assert [r.is_error for r in allowed] == [False, False] and other.is_error is False
    assert len(ran) == 3 and len(built) == 3
    payload = refused.structured_content
    assert refused.is_error is True and payload['error_type'] == 'RateLimited'
    assert payload['message'].startswith('This account reached its limit of 2 tool calls a minute')
    assert 1 <= payload['retry_after'] <= 60 and str(payload['retry_after']) in payload['hint']


@pytest.mark.asyncio
async def test_list_tools_reflects_registry(fake_engine):
    async def _handler(call):
        return Outcome({'ok': True})

    server = build_mcp_server(lambda: fake_engine, registry=_registry_with('one_tool', _handler))
    async with Client(server) as client:
        result = await client.list_tools()

    assert {t.name for t in result.tools} == {'one_tool'}


@pytest.mark.asyncio
@pytest.mark.parametrize('local_engine', [True, False])
async def test_list_tools_reflects_real_register_all(fake_engine, local_engine):
    """Local and deployed engines list the same five tools."""
    from .conftest import EXPECTED_TOOL_NAMES

    server = build_mcp_server(lambda: fake_engine, local_engine=local_engine)
    async with Client(server) as client:
        result = await client.list_tools()

    assert tuple(t.name for t in result.tools) == EXPECTED_TOOL_NAMES


@pytest.mark.asyncio
async def test_list_resources_returns_exactly_status_and_pipelines(fake_engine, tmp_path):
    # Isolate from whatever MCP Apps widget bundles are built on disk (apps/dist):
    # this test is about the two JSON resources, not the ui:// widget surface.
    server = build_mcp_server(lambda: fake_engine, apps_dir=tmp_path)
    async with Client(server) as client:
        result = await client.list_resources()

    uris = {str(r.uri) for r in result.resources}
    assert uris == {'rocketride://status', 'rocketride://pipelines'}


@pytest.mark.asyncio
async def test_read_pipelines_resource_calls_deploy_list_through_the_sdk(fake_engine):
    server = build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        await client.read_resource('rocketride://pipelines')

    assert fake_engine.deploy_list_calls == 1


@pytest.mark.asyncio
async def test_read_status_resource_calls_get_tasks_through_the_sdk(fake_engine):
    server = build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        await client.read_resource('rocketride://status')

    assert fake_engine.list_tasks_calls == 1


@pytest.mark.asyncio
async def test_build_mcp_server_uses_passed_in_task_registry(fake_engine):
    from ai.modules.mcp.registry import TaskRegistry

    tasks = TaskRegistry()
    tasks.add('preexisting-token', instance='c1', pipeline_ref='/tmp/a.pipe')

    async def _probe(call):
        return Outcome({'ok': True, 'sees_preexisting': call.tasks.get('preexisting-token') is not None})

    server = build_mcp_server(lambda: fake_engine, task_registry=tasks, registry=_registry_with('probe', _probe))
    async with Client(server) as client:
        result = await client.call_tool('probe', {})

    assert json.loads(result.content[0].text) == {'ok': True, 'sees_preexisting': True}


# --- serverInfo version ----------------------------------------------------


def _fake_rocketlib(monkeypatch, get_version):
    """Install a stand-in `rocketlib` so the test needs no compiled engine."""
    import sys
    import types as pytypes

    monkeypatch.setitem(sys.modules, 'rocketlib', pytypes.SimpleNamespace(getVersion=get_version))


@pytest.mark.asyncio
async def test_server_info_reports_engine_version_from_dict(monkeypatch, fake_engine):
    import ai.modules.mcp.handlers as handlers_mod

    _fake_rocketlib(monkeypatch, lambda: {'version': '9.9.9.1', 'hash': '', 'stamp': ''})

    server = handlers_mod.build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        assert client.server_info.version == '9.9.9.1'


@pytest.mark.asyncio
async def test_server_info_version_falls_back_when_version_is_empty(monkeypatch, fake_engine):
    import ai.modules.mcp.handlers as handlers_mod

    _fake_rocketlib(monkeypatch, lambda: {'version': '', 'hash': '', 'stamp': ''})

    server = handlers_mod.build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        assert client.server_info.version == '0.0.0'


@pytest.mark.asyncio
async def test_server_info_version_falls_back_when_get_version_raises(monkeypatch, fake_engine, caplog):
    import ai.modules.mcp.handlers as handlers_mod

    def _boom():
        raise RuntimeError('engine not ready')

    _fake_rocketlib(monkeypatch, _boom)

    with caplog.at_level('DEBUG', logger=handlers_mod.logger.name):
        server = handlers_mod.build_mcp_server(lambda: fake_engine)
    async with Client(server) as client:
        assert client.server_info.version == '0.0.0'
    assert 'engine version unavailable' in caplog.text
