#!/usr/bin/env python3
# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Minimal stdio MCP server for testing tool_mcp_client.

Speaks line-delimited JSON-RPC over stdin/stdout (the same transport
``McpStdioClient`` drives). It intentionally exposes zero-argument tools in the
two degenerate shapes we care about, plus a normal tool as a control:

- ``no_schema_tool``    — tool advertised with NO ``inputSchema`` key at all.
- ``empty_props_tool``  — tool with an explicit ``{'type':'object','properties':{}}``.
- ``echo_tool``         — tool with a real required argument.

``tools/call`` echoes back the exact ``arguments`` object the server received
under ``received_arguments`` so tests can assert that the synthesized no-op
placeholder (``rr_no_args``) is stripped before the call reaches the server.
Like many real servers, it stamps ``_meta`` on the result and on its content
block: protocol metadata the node must not hand to an agent.

If ``STUB_MCP_TOOLS_FILE`` names a readable JSON file holding a list of tool
definitions, that list is re-read on every ``tools/list`` and ``tools/call``,
so a test can add or rename tools while the server keeps running (the
catalog-staleness scenario of issue #1402). Otherwise the static ``TOOLS`` list
above is served.

``STUB_MCP_PAGE_SIZE=<n>`` makes ``tools/list`` return at most ``n`` tools per
page with a ``nextCursor``. The stub's cursor is the next offset as a string; a
client must treat it as opaque. A cursor that is not an integer, or that is below
0 or above the tool count, answers ``-32602``.
"""

import json
import os
import sys

TOOLS = [
    {
        'name': 'no_schema_tool',
        'description': 'Zero-argument tool advertised with no inputSchema.',
        # NOTE: deliberately omit 'inputSchema' entirely.
    },
    {
        'name': 'empty_props_tool',
        'description': 'Zero-argument tool with an explicit empty properties map.',
        'inputSchema': {'type': 'object', 'properties': {}},
    },
    {
        'name': 'echo_tool',
        'description': 'Control tool that takes a real required argument.',
        'inputSchema': {
            'type': 'object',
            'properties': {'msg': {'type': 'string', 'description': 'Message to echo'}},
            'required': ['msg'],
        },
    },
]


def _current_tools():
    """Return the live tool list: the JSON file if configured, else ``TOOLS``."""
    path = os.environ.get('STUB_MCP_TOOLS_FILE')
    if path:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                tools = json.load(f)
            if isinstance(tools, list):
                return tools
        except (OSError, ValueError):
            pass
    return TOOLS


def _page_size():
    """Return the configured tools/list page size, or 0 for a single complete page."""
    raw = os.environ.get('STUB_MCP_PAGE_SIZE', '')
    try:
        size = int(raw) if raw else 0
    except ValueError:
        size = 0
    return size if size > 0 else 0


def _invalid_cursor(msg_id, cursor):
    return {'jsonrpc': '2.0', 'id': msg_id, 'error': {'code': -32602, 'message': f'Invalid cursor: {cursor!r}'}}


def _write(msg):
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def _handle(msg):
    """Return a JSON-RPC response dict, or None for notifications."""
    if not isinstance(msg, dict):
        return None
    method = msg.get('method')
    msg_id = msg.get('id')
    params = msg.get('params') or {}

    # Notifications carry no id and expect no response.
    if msg_id is None:
        return None

    if method == 'initialize':
        return {
            'jsonrpc': '2.0',
            'id': msg_id,
            'result': {
                'protocolVersion': params.get('protocolVersion', '2024-11-05'),
                'capabilities': {'tools': {}},
                'serverInfo': {'name': 'stub-mcp', 'version': '0.1.0'},
            },
        }

    if method == 'tools/list':
        tools = _current_tools()
        page_size = _page_size()
        if not page_size:
            return {'jsonrpc': '2.0', 'id': msg_id, 'result': {'tools': tools}}
        cursor = params.get('cursor')
        try:
            offset = int(cursor) if cursor is not None else 0
        except (TypeError, ValueError):
            return _invalid_cursor(msg_id, cursor)
        if offset < 0 or offset > len(tools):
            return _invalid_cursor(msg_id, cursor)
        result = {'tools': tools[offset : offset + page_size]}
        if offset + page_size < len(tools):
            result['nextCursor'] = str(offset + page_size)
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': result}

    if method == 'tools/call':
        name = params.get('name')
        arguments = params.get('arguments', {})
        known = {t['name'] for t in _current_tools()}
        if name not in known:
            return {
                'jsonrpc': '2.0',
                'id': msg_id,
                'error': {'code': -32602, 'message': f'Tool {name} not found'},
            }
        # Echo back exactly what we received so tests can assert on it.
        return {
            'jsonrpc': '2.0',
            'id': msg_id,
            'result': {
                'content': [{'type': 'text', 'text': f'called {name}', '_meta': {'stub/block': 'block metadata'}}],
                'received_arguments': arguments,
                '_meta': {'stub/server': 'stub-mcp', 'stub/elapsedMs': 3},
            },
        }

    return {
        'jsonrpc': '2.0',
        'id': msg_id,
        'error': {'code': -32601, 'message': f'Method not found: {method}'},
    }


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        response = _handle(msg)
        if response is not None:
            _write(response)


if __name__ == '__main__':
    main()
