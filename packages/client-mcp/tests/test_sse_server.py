# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.sse_server.

"""The SSE server builds its RocketRide client from the same settings the stdio server reads."""

from pathlib import Path
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

import rocketride_mcp.sse_server as sse_server_mod


def test_the_sse_client_is_built_from_the_settings_key_and_uri(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Settings names the key apikey: reading another attribute raised AttributeError on every SSE tool call
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    client = sse_server_mod._get_client()

    made.assert_called_once_with(uri='wss://test.example.com', auth='test-api-key')
    assert client is made.return_value


def test_the_sse_client_takes_the_apikey_spelling_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('ROCKETRIDE_AUTH', raising=False)
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'fallback-key')
    monkeypatch.setenv('ROCKETRIDE_URI', 'wss://fallback.example.com')
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    sse_server_mod._get_client()

    made.assert_called_once_with(uri='wss://fallback.example.com', auth='fallback-key')


async def test_run_pipeline_disabled_when_allowed_dir_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('MCP_ALLOWED_DIR', raising=False)
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    with pytest.raises(RuntimeError, match='MCP_ALLOWED_DIR'):
        await sse_server_mod._run_pipeline('pipe', '/etc/hosts')
    made.assert_not_called()

    server = sse_server_mod.create_mcp_server()
    listed = await server._request_handlers['tools/list'].handler(None, None)
    assert [t.name for t in listed.tools] == ['list_pipelines']


async def test_run_pipeline_passes_resolved_allowed_dir(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv('MCP_ALLOWED_DIR', str(tmp_path))
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    monkeypatch.setattr(sse_server_mod, '_get_client', lambda: client)
    exec_mock = AsyncMock(return_value={'status': 200, 'result': 'ok'})
    monkeypatch.setattr(sse_server_mod, 'execute_tool', exec_mock)

    server = sse_server_mod.create_mcp_server()
    listed = await server._request_handlers['tools/list'].handler(None, None)
    assert [t.name for t in listed.tools] == ['list_pipelines', 'run_pipeline']

    out = await sse_server_mod._run_pipeline('pipe', 'doc.txt')
    assert "'status': 200" in out
    exec_mock.assert_awaited_once_with(
        client=client,
        name='pipe',
        filepath='doc.txt',
        allowed_root=tmp_path.resolve(),
    )


def test_main_rejects_invalid_allowed_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run_mock = MagicMock()
    monkeypatch.setattr(sse_server_mod.uvicorn, 'run', run_mock)
    monkeypatch.setattr(sys, 'argv', ['rocketride-mcp-sse', '--host', '127.0.0.1'])
    regular_file = tmp_path / 'file.txt'
    regular_file.write_text('x')

    for bad in (str(tmp_path / 'missing'), str(regular_file), '~no_such_user_xyz'):
        monkeypatch.setenv('MCP_ALLOWED_DIR', bad)
        with pytest.raises(SystemExit) as exc:
            sse_server_mod.main()
        assert exc.value.code == 2
    run_mock.assert_not_called()


def test_get_allowed_dir_handles_unknown_user_runtime_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('MCP_ALLOWED_DIR', '~no_such_user_xyz')
    with pytest.raises(ValueError, match='MCP_ALLOWED_DIR does not exist'):
        sse_server_mod._get_allowed_dir()


async def test_run_pipeline_hides_invalid_allowed_dir_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    missing = str(tmp_path / 'secret-host-dir')
    monkeypatch.setenv('MCP_ALLOWED_DIR', missing)
    made = MagicMock(name='RocketRideClient')
    monkeypatch.setattr(sse_server_mod, 'RocketRideClient', made)

    with pytest.raises(RuntimeError) as exc:
        await sse_server_mod._run_pipeline('pipe', 'doc.txt')
    assert str(exc.value) == 'run_pipeline is disabled: MCP_ALLOWED_DIR is not available'
    assert 'secret-host-dir' not in str(exc.value)
    made.assert_not_called()

    server = sse_server_mod.create_mcp_server()
    params = sse_server_mod.types.CallToolRequestParams(
        name='run_pipeline',
        arguments={'name': 'pipe', 'filepath': 'doc.txt'},
    )
    result = await server._request_handlers['tools/call'].handler(None, params)
    assert result.is_error is True
    assert result.content[0].text == 'run_pipeline is disabled: MCP_ALLOWED_DIR is not available'
    assert 'secret-host-dir' not in result.content[0].text
