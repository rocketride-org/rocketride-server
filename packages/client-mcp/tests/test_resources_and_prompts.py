# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.resources and rocketride_mcp.prompts.

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import mcp.types as types

from rocketride_mcp import resources as resources_mod
from rocketride_mcp import prompts as prompts_mod
from rocketride_mcp.resources import URI_PIPELINES, URI_STATUS, URI_NODES


# =============================================================================
# Resources -- list_resources
# =============================================================================


async def test_list_resources_contains_pipelines_uri() -> None:
    result = await resources_mod.list_resources(None)
    uris = [str(r.uri) for r in result]
    assert URI_PIPELINES in uris


# =============================================================================
# Resources -- read_resource (pipelines)
# =============================================================================


async def test_read_pipelines_with_connected_client(mock_rocketride_client: MagicMock) -> None:
    raw = await resources_mod.read_resource(mock_rocketride_client, URI_PIPELINES)
    data = json.loads(raw)
    assert len(data['pipelines']) == 2
    assert data['pipelines'][0]['name'] == 'Task1'
    assert data['pipelines'][1]['name'] == 'Task2'


async def test_read_pipelines_handles_exception() -> None:
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_tasks'})
    client.request = AsyncMock(side_effect=RuntimeError('connection lost'))
    raw = await resources_mod.read_resource(client, URI_PIPELINES)
    data = json.loads(raw)
    assert data['pipelines'] == []
    assert 'connection lost' in data['error']


# =============================================================================
# Resources -- read_resource (status)
# =============================================================================


async def test_read_status_with_connected_client(mock_rocketride_client: MagicMock) -> None:
    raw = await resources_mod.read_resource(mock_rocketride_client, URI_STATUS)
    data = json.loads(raw)
    assert data['connected'] is True
    assert data['pipeline_count'] == 2
    assert 'Task1' in data['pipelines']
    assert 'Task2' in data['pipelines']


async def test_read_status_handles_exception() -> None:
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_tasks'})
    client.request = AsyncMock(side_effect=RuntimeError('timeout'))
    raw = await resources_mod.read_resource(client, URI_STATUS)
    data = json.loads(raw)
    assert data['connected'] is False
    assert 'timeout' in data['error']


# =============================================================================
# Resources -- read_resource (nodes)
# =============================================================================


async def test_read_nodes_with_connected_client() -> None:
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_nodes'})
    client.request = AsyncMock(
        return_value={
            'body': {
                'nodes': [
                    {'name': 'llm-openai', 'type': 'processor'},
                    {'name': 'vector-write', 'type': 'sink'},
                ]
            }
        }
    )
    raw = await resources_mod.read_resource(client, URI_NODES)
    data = json.loads(raw)
    assert len(data['nodes']) == 2
    assert data['nodes'][0]['name'] == 'llm-openai'


async def test_read_nodes_non_list_response() -> None:
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_nodes'})
    client.request = AsyncMock(return_value={'body': {'nodes': 'not-a-list'}})
    raw = await resources_mod.read_resource(client, URI_NODES)
    data = json.loads(raw)
    assert data['nodes'] == []


async def test_read_nodes_handles_exception() -> None:
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_nodes'})
    client.request = AsyncMock(side_effect=RuntimeError('boom'))
    raw = await resources_mod.read_resource(client, URI_NODES)
    data = json.loads(raw)
    assert data['nodes'] == []
    assert 'boom' in data['error']


# =============================================================================
# Resources -- read_resource (unknown URI)
# =============================================================================


async def test_read_resource_unknown_uri_raises() -> None:
    with pytest.raises(ValueError, match='Unknown resource URI'):
        await resources_mod.read_resource(None, 'rocketride://unknown')


# =============================================================================
# Prompts -- list_prompts
# =============================================================================


def test_analyze_document_has_required_args() -> None:
    result = prompts_mod.list_prompts()
    prompt = next(p for p in result if p.name == 'analyze-document')
    arg_names = [a.name for a in (prompt.arguments or [])]
    assert 'pipeline' in arg_names
    assert 'query' in arg_names
    for a in prompt.arguments or []:
        assert a.required is True


def test_evaluate_pipeline_has_optional_expected_output() -> None:
    result = prompts_mod.list_prompts()
    prompt = next(p for p in result if p.name == 'evaluate-pipeline')
    expected_arg = next(a for a in (prompt.arguments or []) if a.name == 'expected_output')
    assert expected_arg.required is False


# =============================================================================
# Prompts -- get_prompt
# =============================================================================


def test_get_prompt_analyze_document() -> None:
    result = prompts_mod.get_prompt('analyze-document', {'pipeline': 'my-pipe', 'query': 'summarize'})
    assert isinstance(result, types.GetPromptResult)
    assert len(result.messages) == 1
    assert result.messages[0].role == 'user'
    text = result.messages[0].content.text
    assert 'my-pipe' in text
    assert 'summarize' in text


def test_get_prompt_chat_with_data() -> None:
    result = prompts_mod.get_prompt('chat-with-data', {'pipeline': 'rag-pipe', 'question': 'what is the revenue?'})
    text = result.messages[0].content.text
    assert 'rag-pipe' in text
    assert 'what is the revenue?' in text


def test_get_prompt_evaluate_pipeline_without_expected() -> None:
    result = prompts_mod.get_prompt('evaluate-pipeline', {'pipeline': 'eval-pipe', 'test_input': 'hello world'})
    text = result.messages[0].content.text
    assert 'eval-pipe' in text
    assert 'hello world' in text


def test_get_prompt_evaluate_pipeline_with_expected() -> None:
    result = prompts_mod.get_prompt(
        'evaluate-pipeline',
        {'pipeline': 'eval-pipe', 'test_input': 'hello world', 'expected_output': 'greeting'},
    )
    text = result.messages[0].content.text
    assert 'greeting' in text


def test_get_prompt_unknown_name_raises() -> None:
    with pytest.raises(ValueError, match='Unknown prompt'):
        prompts_mod.get_prompt('nonexistent', {})


def test_get_prompt_missing_required_arg_raises() -> None:
    with pytest.raises(ValueError, match='Missing required argument: pipeline'):
        prompts_mod.get_prompt('analyze-document', {'query': 'test'})


# =============================================================================
# Server handler registration (smoke tests)
# =============================================================================


async def test_server_registers_list_resources_handler(env_rocketride: None) -> None:
    """Verify list_resources handler is registered on the server."""
    import rocketride_mcp.server as server_mod

    mock_client = MagicMock()
    mock_client.connect = AsyncMock()
    mock_client.disconnect = AsyncMock()

    server_instance = None
    original_server_cls = server_mod.Server

    def capture_server(*args: Any, **kwargs: Any) -> Any:
        nonlocal server_instance
        server_instance = original_server_cls(*args, **kwargs)
        return server_instance

    with patch('rocketride_mcp.server.RocketRideClient', return_value=mock_client):
        with patch('rocketride_mcp.server.Server', side_effect=capture_server):
            with patch('rocketride_mcp.server.mcp.server.stdio.stdio_server') as mock_stdio:
                mock_stdio.side_effect = RuntimeError('stop')
                try:
                    await server_mod.run_server()
                except RuntimeError as e:
                    if 'stop' not in str(e):
                        raise

    assert server_instance is not None, 'Server was not instantiated'
    assert mock_stdio.called, 'stdio_server was never called — handler registration failed'
    # Verify handlers were registered on the actual Server instance
    assert server_instance.get_request_handler('resources/list') is not None, 'list_resources handler not registered'
    assert server_instance.get_request_handler('resources/read') is not None, 'read_resource handler not registered'


async def test_server_registers_list_prompts_handler(env_rocketride: None) -> None:
    """Verify list_prompts handler is registered on the server."""
    import rocketride_mcp.server as server_mod

    mock_client = MagicMock()
    mock_client.connect = AsyncMock()
    mock_client.disconnect = AsyncMock()

    server_instance = None
    original_server_cls = server_mod.Server

    def capture_server(*args: Any, **kwargs: Any) -> Any:
        nonlocal server_instance
        server_instance = original_server_cls(*args, **kwargs)
        return server_instance

    with patch('rocketride_mcp.server.RocketRideClient', return_value=mock_client):
        with patch('rocketride_mcp.server.Server', side_effect=capture_server):
            with patch('rocketride_mcp.server.mcp.server.stdio.stdio_server') as mock_stdio:
                mock_stdio.side_effect = RuntimeError('stop')
                try:
                    await server_mod.run_server()
                except RuntimeError as e:
                    if 'stop' not in str(e):
                        raise

    assert server_instance is not None, 'Server was not instantiated'
    assert mock_stdio.called, 'stdio_server was never called — handler registration failed'
    # Verify handlers were registered on the actual Server instance
    assert server_instance.get_request_handler('prompts/list') is not None, 'list_prompts handler not registered'
    assert server_instance.get_request_handler('prompts/get') is not None, 'get_prompt handler not registered'
