# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Tests for rocketride_mcp.server helpers.

import base64
import json
from unittest.mock import AsyncMock, MagicMock, patch

import mcp.types as types
import pytest

import rocketride_mcp.server as server_mod


def test_format_result_text_basic() -> None:
    from rocketride_mcp.server import format_result_text

    text = format_result_text('ToolName', '/path/to/file', {})
    assert 'ToolName' in text
    assert '/path/to/file' in text
    assert 'Sent data to pipeline' in text


def test_format_result_text_with_text_list() -> None:
    from rocketride_mcp.server import format_result_text

    text = format_result_text('T', 'f', {'text': ['a', 'b']})
    assert 'a' in text and 'b' in text


def test_format_result_text_with_text_str() -> None:
    from rocketride_mcp.server import format_result_text

    text = format_result_text('T', 'f', {'text': 'single'})
    assert 'single' in text


def test_format_result_text_non_dict_result() -> None:
    from rocketride_mcp.server import format_result_text

    text = format_result_text('T', 'f', {'text': 123})
    assert 'Sent data to pipeline' in text


async def test_dynamic_tools_raises_when_client_none() -> None:
    from rocketride_mcp.server import _dynamic_tools

    with patch.object(server_mod, '_client', None):
        with pytest.raises(RuntimeError, match='Client is not connected'):
            await _dynamic_tools()


async def test_handle_call_raises_when_client_none() -> None:
    from rocketride_mcp.server import _handle_call

    with patch.object(server_mod, '_client', None):
        with pytest.raises(RuntimeError, match='Client is not connected'):
            await _handle_call('ToolName', {})


async def test_handle_call_success() -> None:
    from rocketride_mcp.server import _handle_call

    mock_client = MagicMock()
    with patch.object(server_mod, '_client', mock_client):
        with patch('rocketride_mcp.server.execute_tool', new_callable=AsyncMock) as run:
            run.return_value = {'status': 200, 'result': {'text': 'ok'}}
            out = await _handle_call('MyTool', {'filepath': '/x/y'})
    assert out.get('isError') is False
    assert out['content'][0]['text']
    assert 'ok' in out['content'][0]['text']


async def test_handle_call_error_status() -> None:
    from rocketride_mcp.server import _handle_call

    mock_client = MagicMock()
    with patch.object(server_mod, '_client', mock_client):
        with patch('rocketride_mcp.server.execute_tool', new_callable=AsyncMock) as run:
            run.return_value = {'status': 404, 'result': None}
            out = await _handle_call('BadTool', {'filepath': '/x'})
    assert out.get('isError') is True
    assert 'Failed to send data' in out['content'][0]['text']


# A pipeline's answers, read through the SDK's one reader

PNG = base64.b64encode(b'\x89PNG' + b'\0' * 300).decode('ascii')
IMAGE = {
    'mimeType': 'image/png',
    'path': '.tmp/run-1/chart.png',
    'url': 'https://files.example/chart.png?sig=1',
    'urlExpires': '2026-12-24T18:00:00Z',
}
NEW_FORM = {
    'objectId': 'o-1',
    'answers': [
        {
            'answer': [
                {'type': 'text', 'value': 'Here is '},
                {'type': 'image', 'value': {**IMAGE, 'data': PNG}},
                {'type': 'toolCall', 'value': {'id': 'c1', 'name': 'memory.save', 'args': {}}},
                {'type': 'reasoning', 'value': {'text': 'I should chart it.'}},
                {'type': 'text', 'value': 'the chart.'},
            ],
            'expectJson': False,
            'tokens': None,
            'stopReason': 'end_turn',
        },
        {'answer': [{'type': 'audio', 'value': {'mimeType': 'audio/wav', 'data': PNG}}], 'stopReason': 'end_turn'},
    ],
}
ERROR_FORM = {
    'answers': [
        {
            'answer': [],
            'expectJson': False,
            'tokens': None,
            'error': {'code': 'provider_error', 'message': 'RateLimitError', 'reason': None},
        }
    ]
}


async def _called(result: object, links: bool = True) -> dict:
    """What _handle_call returns when the pipeline's result is ``result``."""
    from rocketride_mcp.server import _handle_call

    with patch.object(server_mod, '_client', MagicMock()):
        with patch('rocketride_mcp.server.execute_tool', new_callable=AsyncMock) as run:
            run.return_value = {'status': 200, 'result': result}
            return await _handle_call('Charts', {'filepath': '/x/y'}, links=links)


async def test_handle_call_gives_an_app_older_than_resource_links_the_link_as_text() -> None:
    from rocketride_mcp.answers import takes_links

    out = await _called(NEW_FORM, links=False)

    assert [block['type'] for block in out['content']] == ['text'] * 5
    assert json.loads(out['content'][2]['text']) == {'type': 'image', 'value': IMAGE}
    assert PNG[:40] not in json.dumps(out)
    assert takes_links(MagicMock(protocol_version='2025-03-26')) is False
    assert takes_links(MagicMock(protocol_version='2025-06-18')) is True


async def test_handle_call_gives_an_answers_items_in_order_with_media_by_link_and_no_bytes() -> None:
    out = await _called(NEW_FORM)

    assert out['isError'] is False
    blocks = types.CallToolResult.model_validate(
        {'content': out['content'], 'structuredContent': out['structuredContent'], 'isError': out['isError']}
    ).content
    assert [block.type for block in blocks] == ['text', 'text', 'resource_link', 'text', 'text']
    assert 'Sent data to pipeline: Charts' in blocks[0].text and 'o-1' in blocks[0].text
    assert blocks[1].text == 'Here is ' and blocks[3].text == 'the chart.'
    assert (blocks[2].uri, blocks[2].mime_type, blocks[2].name) == (IMAGE['url'], 'image/png', 'chart.png')
    assert IMAGE['path'] in blocks[2].description and IMAGE['urlExpires'] in blocks[2].description
    # returned only inline: described by its type and size, with no bytes
    assert json.loads(blocks[4].text) == {
        'type': 'audio',
        'value': {'mimeType': 'audio/wav', 'size': 304, 'inline': True},
    }
    assert out['structuredContent']['result']['answers'][0]['answer'][1] == {'type': 'image', 'value': IMAGE}
    assert PNG[:40] not in json.dumps(out)


async def test_only_a_web_link_becomes_a_link_block_and_only_a_store_path_is_named_in_it() -> None:
    items = [
        {'type': 'image', 'value': {'mimeType': 'image/png', 'url': 'javascript:alert(1)'}},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'url': 'file:///C:/Users/me/secrets.txt'}},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'url': 'http:no-host'}},
        {
            'type': 'image',
            'value': {'mimeType': 'image/png', 'url': 'https://files.example/x.png', 'path': '../../etc/x'},
        },
        {'type': 'image', 'value': IMAGE},
    ]

    out = await _called({'answers': [{'answer': items}]})

    links = [block for block in out['content'] if block['type'] == 'resource_link']
    assert [link['uri'] for link in links] == ['https://files.example/x.png', IMAGE['url']]
    assert links[0]['name'] == 'x.png' and '../../etc/x' not in links[0]['description']
    assert 'in your store' not in links[0]['description']
    assert links[1]['name'] == 'chart.png' and IMAGE['path'] in links[1]['description']


async def test_handle_call_reads_an_old_string_answer_and_a_json_one() -> None:
    out = await _called({'answers': ['hello', {'total': 5}]})

    assert out['isError'] is False
    assert [block['text'] for block in out['content'][1:]] == ['hello', '{"total": 5}']
    assert out['structuredContent']['result']['answers'][0] == {
        'answer': [{'type': 'text', 'value': 'hello'}],
        'stopReason': 'end_turn',
    }


async def test_handle_call_makes_an_answer_with_an_error_an_error_result() -> None:
    out = await _called(ERROR_FORM)

    assert out['isError'] is True
    assert len(out['content']) == 1
    assert 'Charts answered with an error' in out['content'][0]['text']
    assert 'provider_error: RateLimitError' in out['content'][0]['text']
