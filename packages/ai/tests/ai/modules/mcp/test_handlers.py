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
