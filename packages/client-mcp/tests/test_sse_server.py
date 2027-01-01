# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.sse_server.

"""The SSE server builds its RocketRide client from the same settings the stdio server reads."""

import base64
import json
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
    assert len(out) == 1 and out[0]['type'] == 'text'
    assert 'Sent data to pipeline: pipe' in out[0]['text'] and 'ok' in out[0]['text']
    exec_mock.assert_awaited_once_with(
        client=client,
        name='pipe',
        filepath='doc.txt',
        allowed_root=tmp_path.resolve(),
    )


def _answering(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: object) -> None:
    """Point run_pipeline at a fake client whose pipeline answers ``result``."""
    monkeypatch.setenv('MCP_ALLOWED_DIR', str(tmp_path))
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    monkeypatch.setattr(sse_server_mod, '_get_client', lambda: client)
    monkeypatch.setattr(sse_server_mod, 'execute_tool', AsyncMock(return_value={'status': 200, 'result': result}))


async def test_run_pipeline_gives_an_answers_items_in_order_with_media_by_link_and_no_bytes(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    png = base64.b64encode(b'\x89PNG' + b'\0' * 300).decode('ascii')
    image = {'mimeType': 'image/png', 'path': '.tmp/r/chart.png', 'url': 'https://files.example/chart.png'}
    answer = {
        'answer': [
            {'type': 'text', 'value': 'Here is '},
            {'type': 'image', 'value': {**image, 'data': png}},
            {'type': 'text', 'value': 'the chart.'},
        ],
        'expectJson': False,
        'stopReason': 'end_turn',
    }
    _answering(monkeypatch, tmp_path, {'answers': [answer]})

    server = sse_server_mod.create_mcp_server()
    params = sse_server_mod.types.CallToolRequestParams(
        name='run_pipeline', arguments={'name': 'pipe', 'filepath': 'doc.txt'}
    )
    result = await server._request_handlers['tools/call'].handler(None, params)

    assert result.is_error is False
    assert [block.type for block in result.content] == ['text', 'text', 'resource_link', 'text']
    assert result.content[1].text == 'Here is ' and result.content[3].text == 'the chart.'
    assert result.content[2].uri == image['url'] and result.content[2].mime_type == 'image/png'
    assert png[:40] not in result.model_dump_json()


async def test_run_pipeline_gives_a_return_lane_media_as_a_link_with_no_bytes(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    png = base64.b64encode(b'\x89PNG' + b'\1' * 300).decode('ascii')
    _answering(
        monkeypatch, tmp_path, {'result_types': {'image': 'image'}, 'image': [{'mimeType': 'image/png', 'image': png}]}
    )
    stored: dict = {}

    async def fs_upload(path: str, file: bytes) -> dict:
        stored[path] = bytes(file)
        return {'path': path, 'size': len(file)}

    async def fs_get_url(path: str, expires_in: int = 3600, download_name: str | None = None) -> str:
        return f'https://files.example/{path[5:]}?sig=1'

    client = sse_server_mod._get_client()
    client.fs_upload, client.fs_get_url = fs_upload, fs_get_url

    server = sse_server_mod.create_mcp_server()
    params = sse_server_mod.types.CallToolRequestParams(
        name='run_pipeline', arguments={'name': 'pipe', 'filepath': 'doc.txt'}
    )
    result = await server._request_handlers['tools/call'].handler(None, params)

    assert png[:40] not in result.model_dump_json()
    (path,) = stored
    assert stored[path] == base64.b64decode(png) and path.startswith('.tmp/')
    assert result.is_error is False and [block.type for block in result.content] == ['text', 'resource_link']
    assert result.content[1].uri == f'https://files.example/{path[5:]}?sig=1'


# A result with a text output beside a Return lane, so the first block shows no lane: (case, links, the store refuses,
# a resource_link block expected, the text a lane block holds or None for no lane block).
LANE_BESIDE_TEXT = [
    ('an app before resource_link blocks', False, False, False, 'https://files.example/'),
    ('a store that refuses the file', True, True, False, 'could not be stored'),
    ('a linked entry, described once', True, False, True, None),
]


@pytest.mark.parametrize(
    ('case', 'links', 'refuse', 'linked', 'described'), LANE_BESIDE_TEXT, ids=[case[0] for case in LANE_BESIDE_TEXT]
)
async def test_run_pipeline_describes_a_lane_entry_with_no_link_block_when_its_text_hides_the_lanes(
    env_rocketride: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
    links: bool,
    refuse: bool,
    linked: bool,
    described: str | None,
) -> None:
    png = base64.b64encode(b'\x89PNG' + b'\1' * 300).decode('ascii')
    result = {'text': ['hello'], 'result_types': {'image': 'image'}, 'image': [{'mimeType': 'image/png', 'image': png}]}
    _answering(monkeypatch, tmp_path, result)

    async def fs_upload(path: str, file: bytes) -> dict:
        if refuse:
            raise RuntimeError('the store refused the write')
        return {'path': path, 'size': len(file)}

    async def fs_get_url(path: str, expires_in: int = 3600, download_name: str | None = None) -> str:
        return f'https://files.example/{path[5:]}?sig=1'

    client = sse_server_mod._get_client()
    client.fs_upload, client.fs_get_url = fs_upload, fs_get_url

    blocks = await sse_server_mod._run_pipeline('pipe', 'doc.txt', links=links)

    assert png[:40] not in json.dumps(blocks)
    assert blocks[0]['type'] == 'text' and 'hello' in blocks[0]['text'] and 'image/png' not in blocks[0]['text']
    assert [block['type'] for block in blocks[1:] if block['type'] == 'resource_link'] == (
        ['resource_link'] if linked else []
    )
    lane_texts = [block['text'] for block in blocks[1:] if block['type'] == 'text']
    if described is None:
        assert lane_texts == []
    else:
        assert len(lane_texts) == 1 and described in lane_texts[0] and '"image/png"' in lane_texts[0]


async def test_run_pipeline_does_not_read_an_older_servers_string_answer_as_one(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Failing first: the string was read as a text answer and sent on as one
    _answering(monkeypatch, tmp_path, {'answers': ['hello']})

    out = await sse_server_mod._run_pipeline('pipe', 'doc.txt')

    assert [block['text'] for block in out] == ['Sent data to pipeline: pipe (filepath: doc.txt)']


async def test_run_pipeline_reports_an_answer_with_an_error_as_an_error(
    env_rocketride: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    error = {'code': 'provider_error', 'message': 'RateLimitError'}
    _answering(monkeypatch, tmp_path, {'answers': [{'answer': [], 'expectJson': False, 'error': error}]})

    server = sse_server_mod.create_mcp_server()
    params = sse_server_mod.types.CallToolRequestParams(
        name='run_pipeline', arguments={'name': 'pipe', 'filepath': 'doc.txt'}
    )
    result = await server._request_handlers['tools/call'].handler(None, params)

    assert result.is_error is True
    assert result.content[0].text == 'Pipeline pipe answered with an error: provider_error: RateLimitError'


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
