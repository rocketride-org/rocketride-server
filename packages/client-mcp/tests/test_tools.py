# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.tools.

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from rocketride_mcp import tools as tools_mod


def test_format_tools_empty() -> None:
    result = tools_mod.format_tools([])
    assert isinstance(result, list)
    names = [t['name'] for t in result]
    assert 'RocketRide_Document_Processor' in names
    for t in result:
        assert 'name' in t
        assert 'description' in t
        assert t.get('inputSchema', {}).get('properties', {}).get('filepath') is not None


def test_format_tools_from_tasks() -> None:
    tasks = [
        {'name': 'MyTask', 'description': 'My task description'},
    ]
    result = tools_mod.format_tools(tasks)
    by_name = {t['name']: t for t in result}
    assert 'MyTask' in by_name
    assert by_name['MyTask']['description'] == 'My task description'
    assert by_name['MyTask']['inputSchema']['required'] == ['filepath']


async def test_get_tools_empty_response(mock_rocketride_client: MagicMock) -> None:
    mock_rocketride_client.request = AsyncMock(return_value={})
    result = await tools_mod.get_tools(mock_rocketride_client)
    assert result == []


async def test_get_tools_body_empty(mock_rocketride_client: MagicMock) -> None:
    mock_rocketride_client.request = AsyncMock(return_value={'body': {}})
    result = await tools_mod.get_tools(mock_rocketride_client)
    assert result == []


async def test_get_tools_non_list_tasks(mock_rocketride_client: MagicMock) -> None:
    mock_rocketride_client.request = AsyncMock(return_value={'body': {'tasks': 'not-a-list'}})
    result = await tools_mod.get_tools(mock_rocketride_client)
    assert result == []


async def test_get_tools_success(mock_rocketride_client: MagicMock) -> None:
    result = await tools_mod.get_tools(mock_rocketride_client)
    assert len(result) == 2
    assert result[0]['name'] == 'Task1'
    assert result[1]['name'] == 'Task2'


async def test_get_tools_filters_non_dicts(mock_rocketride_client: MagicMock) -> None:
    mock_rocketride_client.request = AsyncMock(
        return_value={
            'body': {'tasks': [{'name': 'A'}, None, 'string', {'name': 'B'}]},
        }
    )
    result = await tools_mod.get_tools(mock_rocketride_client)
    assert len(result) == 2
    assert result[0]['name'] == 'A'
    assert result[1]['name'] == 'B'


async def test_execute_tool_missing_filepath(mock_rocketride_client: MagicMock) -> None:
    result = await tools_mod.execute_tool(
        client=mock_rocketride_client,
        filepath=None,
        name='SomeTool',
    )
    assert result.get('status') == 400
    assert 'filepath' in (result.get('error') or '').lower()


async def test_execute_tool_blank_filepath(mock_rocketride_client: MagicMock) -> None:
    result = await tools_mod.execute_tool(
        client=mock_rocketride_client,
        filepath='   ',
        name='SomeTool',
    )
    assert result.get('status') == 400


async def test_execute_tool_invalid_filepath(mock_rocketride_client: MagicMock) -> None:
    result = await tools_mod.execute_tool(
        client=mock_rocketride_client,
        filepath='/nonexistent/path/12345/file.txt',
        name='SomeTool',
    )
    assert result.get('status') == 400
    assert 'Invalid' in (result.get('error') or '')


async def test_execute_tool_path_not_file(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    # tmp_path is a directory
    result = await tools_mod.execute_tool(
        client=mock_rocketride_client,
        filepath=str(tmp_path),
        name='SomeTool',
    )
    assert result.get('status') == 400
    assert 'file' in (result.get('error') or '').lower()


async def test_execute_tool_tool_not_found(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    mock_rocketride_client.request = AsyncMock(return_value={'body': {'tasks': []}})
    (tmp_path / 'doc.txt').write_text('hello')
    result = await tools_mod.execute_tool(
        client=mock_rocketride_client,
        filepath=str(tmp_path / 'doc.txt'),
        name='NonExistentTool',
    )
    assert result.get('status') == 404
    assert 'not found' in (result.get('error') or '').lower()


def test_load_pipeline_json_found() -> None:
    out = tools_mod._load_pipeline_json('simpleparser.json')
    assert out is not None
    assert isinstance(out, dict)
    assert 'pipeline' in out or 'source' in str(out)


def test_load_pipeline_json_not_found() -> None:
    out = tools_mod._load_pipeline_json('does_not_exist_12345.json')
    assert out is None


def test_load_convenience_pipeline_unknown_tool() -> None:
    assert tools_mod._load_convenience_pipeline(None) is None
    assert tools_mod._load_convenience_pipeline('Unknown_Tool') is None


def test_load_convenience_pipeline_known_tool() -> None:
    out = tools_mod._load_convenience_pipeline('RocketRide_Document_Processor')
    assert out is not None
    assert isinstance(out, dict)


# -----------------------------------------------------------------------------
# Convenience tool one-shot cleanup: bounded, logged, never masks the send
# -----------------------------------------------------------------------------


def _one_shot_client(mock_rocketride_client: MagicMock) -> MagicMock:
    """A client whose task list is empty, so the convenience pipeline runs."""
    mock_rocketride_client.request = AsyncMock(return_value={'body': {'tasks': []}})
    mock_rocketride_client.use = AsyncMock(return_value={'token': 'acme.oneShot.parse_1'})
    mock_rocketride_client.send = AsyncMock(return_value={'ok': True})
    mock_rocketride_client.terminate = AsyncMock(return_value=None)
    return mock_rocketride_client


async def _run_convenience_tool(client: MagicMock, tmp_path: Path) -> dict[str, Any]:
    (tmp_path / 'doc.txt').write_text('hello')
    return await tools_mod.execute_tool(
        client=client,
        filepath=str(tmp_path / 'doc.txt'),
        name='RocketRide_Document_Processor',
    )


async def test_execute_tool_convenience_terminates_its_run(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    client = _one_shot_client(mock_rocketride_client)
    result = await _run_convenience_tool(client, tmp_path)
    assert result.get('status') == 200
    assert result.get('result') == {'ok': True}
    client.terminate.assert_awaited_once_with('acme.oneShot.parse_1')


async def test_execute_tool_sends_guessed_mimetype(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    """File uploads through execute_tool send an extension-based MIME type (text/plain for .txt)."""
    mock_rocketride_client.request = AsyncMock(
        return_value={'body': {'tasks': [{'name': 'Task1', 'token': 'tok-1', 'pipeline': {'source': 'webhook_1'}}]}}
    )
    mock_rocketride_client.send = AsyncMock(return_value={'ok': True})
    txt = tmp_path / 'note.txt'
    txt.write_text('hello')
    await tools_mod.execute_tool(client=mock_rocketride_client, filepath=str(txt), name='Task1')
    assert mock_rocketride_client.send.await_args.kwargs['mimetype'] == 'text/plain'

    raw = tmp_path / 'blob.unknownext999'
    raw.write_bytes(b'\x00\x01')
    await tools_mod.execute_tool(client=mock_rocketride_client, filepath=str(raw), name='Task1')
    assert mock_rocketride_client.send.await_args.kwargs['mimetype'] == 'application/octet-stream'

    gz = tmp_path / 'note.txt.gz'
    gz.write_bytes(b'\x1f\x8b\x08\x00')
    await tools_mod.execute_tool(client=mock_rocketride_client, filepath=str(gz), name='Task1')
    assert mock_rocketride_client.send.await_args.kwargs['mimetype'] == 'application/octet-stream'


async def test_execute_tool_convenience_terminate_error_keeps_the_result(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    client = _one_shot_client(mock_rocketride_client)
    client.terminate = AsyncMock(side_effect=RuntimeError('connection lost'))
    result = await _run_convenience_tool(client, tmp_path)
    assert result.get('status') == 200
    assert result.get('result') == {'ok': True}


async def test_execute_tool_convenience_terminate_timeout_keeps_the_result(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _one_shot_client(mock_rocketride_client)

    async def never_acknowledged(token: str) -> None:
        await asyncio.Event().wait()

    client.terminate = AsyncMock(side_effect=never_acknowledged)
    monkeypatch.setattr(tools_mod, 'ONE_SHOT_TERMINATE_TIMEOUT', 0.01)
    result = await asyncio.wait_for(_run_convenience_tool(client, tmp_path), timeout=5)
    assert result.get('status') == 200
    assert result.get('result') == {'ok': True}


async def test_execute_tool_convenience_send_error_survives_a_failing_terminate(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    client = _one_shot_client(mock_rocketride_client)
    client.send = AsyncMock(side_effect=RuntimeError('pipeline rejected the file'))
    client.terminate = AsyncMock(side_effect=RuntimeError('connection lost'))
    with pytest.raises(RuntimeError, match='pipeline rejected the file'):
        await _run_convenience_tool(client, tmp_path)
    client.terminate.assert_awaited_once()


# -----------------------------------------------------------------------------
# Path confinement (allowed_root)
# -----------------------------------------------------------------------------


async def test_execute_tool_allowed_root_accepts_files_inside(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    root = tmp_path / 'allowed'
    (root / 'sub').mkdir(parents=True)
    doc = root / 'sub' / 'doc.txt'
    doc.write_text('hello')
    internal_link = root / 'link.txt'
    internal_link.symlink_to(doc)

    for candidate in ('sub/doc.txt', str(doc), 'link.txt', doc.as_uri()):
        client = _one_shot_client(mock_rocketride_client)
        result = await tools_mod.execute_tool(
            client=client,
            filepath=candidate,
            name='RocketRide_Document_Processor',
            allowed_root=root,
        )
        assert result.get('status') == 200, candidate


async def test_execute_tool_file_uri_decodes_once(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    root = tmp_path / 'allowed'
    root.mkdir()
    literal_pct = root / 'report%20final.txt'
    literal_pct.write_bytes(b'percent-name')
    space_name = root / 'report final.txt'
    space_name.write_bytes(b'space-name')
    hash_name = root / 'doc#1.txt'
    hash_name.write_bytes(b'hash-name')

    client = _one_shot_client(mock_rocketride_client)
    res_pct = await tools_mod.execute_tool(
        client=client,
        filepath=literal_pct.as_uri(),
        name='RocketRide_Document_Processor',
        allowed_root=root,
    )
    assert res_pct.get('status') == 200
    assert client.send.await_args.args[1] == b'percent-name'

    client2 = _one_shot_client(mock_rocketride_client)
    res_hash = await tools_mod.execute_tool(
        client=client2,
        filepath=hash_name.as_uri(),
        name='RocketRide_Document_Processor',
        allowed_root=root,
    )
    assert res_hash.get('status') == 200
    assert client2.send.await_args.args[1] == b'hash-name'


async def test_execute_tool_allowed_root_rejects_escapes_without_oracle(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.parse

    root = tmp_path / 'allowed'
    root.mkdir()
    outside = tmp_path / 'outside.txt'
    outside.write_text('secret')
    sibling = tmp_path / 'allowed-evil'
    sibling.mkdir()
    sibling_file = sibling / 'secret.txt'
    sibling_file.write_text('secret')
    escape_link = root / 'escape.txt'
    escape_link.symlink_to(outside)
    dangling_link = root / 'dangling.txt'
    dangling_link.symlink_to(tmp_path / 'does-not-exist.txt')
    fake_home = tmp_path / 'home'
    fake_home.mkdir()
    (fake_home / 'dotrc').write_text('secret')
    monkeypatch.setenv('HOME', str(fake_home))

    cases = [
        str(outside),
        str(tmp_path / 'missing-outside.txt'),
        str(sibling_file),
        '../outside.txt',
        urllib.parse.quote(str(outside), safe=''),
        f'file://{outside}',
        outside.as_uri(),
        'file://C:\\outside.txt',
        'file://C:/outside.txt',
        'FILE://server/share/outside.txt',
        'file://',
        '~/dotrc',
        '~no_such_user_xyz/x',
        'escape.txt',
        'dangling.txt',
    ]
    for fp in cases:
        client = _one_shot_client(mock_rocketride_client)
        result = await tools_mod.execute_tool(
            client=client,
            filepath=fp,
            name='RocketRide_Document_Processor',
            allowed_root=root,
        )
        assert result == {'error': 'Filepath is outside the allowed directory', 'status': 403}, fp
        client.send.assert_not_awaited()


async def test_execute_tool_allowed_root_rejects_invalid_root(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / 'not-a-dir.txt'
    regular_file.write_text('x')
    for bad_root in (tmp_path / 'missing-dir', regular_file, Path('~no_such_user_xyz')):
        result = await tools_mod.execute_tool(
            client=mock_rocketride_client,
            filepath=str(regular_file),
            name='RocketRide_Document_Processor',
            allowed_root=bad_root,
        )
        assert result == {'error': 'Allowed directory is not available', 'status': 500}, bad_root


async def test_execute_tool_hides_host_path_on_unreadable_file(
    mock_rocketride_client: MagicMock,
    tmp_path: Path,
) -> None:
    doc = tmp_path / 'secret.txt'
    doc.write_text('x')
    client = _one_shot_client(mock_rocketride_client)
    real_open = open

    def deny_doc(path: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(path) == doc.resolve():
            raise PermissionError(13, 'Permission denied', str(doc.resolve()))
        return real_open(path, *args, **kwargs)

    with patch('builtins.open', side_effect=deny_doc):
        result = await tools_mod.execute_tool(
            client=client,
            filepath=str(doc),
            name='RocketRide_Document_Processor',
            allowed_root=tmp_path,
        )
    assert result == {'error': 'Unable to read filepath', 'status': 400}


# -----------------------------------------------------------------------------
# Integration tests (run when server is available; use real RocketRideClient)
# -----------------------------------------------------------------------------


@pytest.mark.requires_server
async def test_get_tools_live_client(client: Any) -> None:
    """When server is available, get_tools returns task list; format_tools shapes them."""
    tasks = await tools_mod.get_tools(client)
    formatted = tools_mod.format_tools(tasks)
    assert isinstance(formatted, list)
    for entry in formatted:
        assert 'name' in entry
        assert 'inputSchema' in entry
        assert entry['inputSchema'].get('properties', {}).get('filepath') is not None
