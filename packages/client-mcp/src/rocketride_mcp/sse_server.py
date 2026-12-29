# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
HTTP/SSE transport for the RocketRide MCP server.

Exposes the same MCP tools as the stdio server but over HTTP/SSE,
allowing remote clients (like Glama) to connect via network.

Requires ROCKETRIDE_URI and optionally ROCKETRIDE_AUTH env vars
to connect to a running RocketRide engine.

Set MCP_API_KEY env var to require Bearer token authentication.
Set MCP_ALLOWED_DIR env var to confine run_pipeline file reads to a directory;
when unset, run_pipeline is disabled.

Usage:
    ROCKETRIDE_URI=ws://engine:5565 python -m rocketride_mcp.sse_server
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
from typing import Any, Dict, List

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Mount, Route
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
import uvicorn

from mcp.server.lowlevel import Server
from mcp.server.sse import SseServerTransport
import mcp.types as types

from rocketride import RocketRideClient

from .answers import Held, answer_blocks, answer_failure, linked_result, store_held, takes_links
from .config import load_settings
from .server import format_result_text, shows_result_json
from .tools import get_tools, execute_tool

logger = logging.getLogger(__name__)

_API_KEY = os.environ.get('MCP_API_KEY', '')


class AuthMiddleware(BaseHTTPMiddleware):
    """Require Bearer token for all non-health endpoints."""

    async def dispatch(self, request: Request, call_next) -> Response:  # noqa: ANN001
        """Check Authorization header against MCP_API_KEY."""
        if request.url.path == '/health':
            return await call_next(request)
        if _API_KEY:
            auth = request.headers.get('authorization', '')
            if auth != f'Bearer {_API_KEY}':
                return JSONResponse({'error': 'unauthorized'}, status_code=401)
        return await call_next(request)


def _get_allowed_dir() -> Path | None:
    """Return the resolved MCP_ALLOWED_DIR directory, or None when unset."""
    raw = os.environ.get('MCP_ALLOWED_DIR', '').strip()
    if not raw:
        return None
    try:
        resolved = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f'MCP_ALLOWED_DIR does not exist: {raw}') from exc
    if not resolved.is_dir():
        raise ValueError(f'MCP_ALLOWED_DIR is not a directory: {raw}')
    return resolved


def _get_client() -> RocketRideClient:
    """Create a RocketRideClient from environment/settings."""
    settings = load_settings()
    # Settings names the key apikey (load_settings has already refused an empty one)
    return RocketRideClient(uri=settings.uri, auth=settings.apikey)


async def _list_pipelines() -> str:
    """List available RocketRide pipelines."""
    client = _get_client()
    try:
        await client.connect()
        tools = await get_tools(client)
        names = [t.get('name') or t.get('pipeline', '') for t in tools]
        names = [n for n in names if n]
        return f'Available pipelines: {", ".join(names)}' if names else 'No pipelines configured.'
    finally:
        await client.disconnect()


async def _run_pipeline(name: str, filepath: str, links: bool = True) -> List[Dict[str, Any]]:
    """
    Run a RocketRide pipeline on a file inside MCP_ALLOWED_DIR and return the tool result's content blocks.

    The blocks are what ran and its text output, then every answer's items in order and its Return
    lanes' links, read through the SDK's one reader (``answers.py``): all media by link, never by
    bytes, media that came by value stored in the caller's ``.tmp`` first (``links`` False: no
    ``resource_link`` blocks, for an app that predates them). An answer with an error raises, and the
    call reports it as an error.
    """
    try:
        allowed_dir = _get_allowed_dir()
    except ValueError as exc:
        raise RuntimeError('run_pipeline is disabled: MCP_ALLOWED_DIR is not available') from exc
    if allowed_dir is None:
        raise RuntimeError('run_pipeline is disabled: set MCP_ALLOWED_DIR to a directory clients may read from')
    client = _get_client()
    try:
        await client.connect()
        result = await execute_tool(client=client, name=name, filepath=filepath, allowed_root=allowed_dir)
        if isinstance(result, dict) and result.get('error'):
            raise RuntimeError(f'{result["error"]} (status {result.get("status", "unknown")})')
        held: Held = []
        answered = linked_result(result.get('result') if isinstance(result, dict) else result, held)
        await store_held(client, held)
        failure = answer_failure(answered)
        if failure:
            raise RuntimeError(f'Pipeline {name} answered with an error: {failure}')
        if isinstance(answered, dict):
            shown = answered
        else:
            shown = {} if answered is None else {'text': str(answered)}
        # No structuredContent here: with a text output the first block shows no lane, so a lane entry with no link
        # block is described as text
        blocks = answer_blocks(answered, links, lanes_shown=shows_result_json(shown))
        return [{'type': 'text', 'text': format_result_text(name, filepath, shown)}, *blocks]
    finally:
        await client.disconnect()


_TOOLS: list[types.Tool] = [
    types.Tool(
        name='list_pipelines',
        description='List available RocketRide pipelines.',
        input_schema={'type': 'object', 'properties': {}},
    ),
    types.Tool(
        name='run_pipeline',
        description='Run a RocketRide pipeline on a file.',
        input_schema={
            'type': 'object',
            'properties': {
                'name': {'type': 'string', 'description': 'Pipeline name to execute'},
                'filepath': {
                    'type': 'string',
                    'description': 'Path to the input file (must stay inside MCP_ALLOWED_DIR)',
                },
            },
            'required': ['name', 'filepath'],
        },
    ),
]


def create_mcp_server() -> Server:
    """Create and configure the MCP server with RocketRide tools."""

    async def on_list_tools(ctx, params: types.PaginatedRequestParams | None) -> types.ListToolsResult:
        try:
            allow_run = _get_allowed_dir() is not None
        except ValueError:
            allow_run = False
        tools = _TOOLS if allow_run else [t for t in _TOOLS if t.name != 'run_pipeline']
        return types.ListToolsResult(tools=tools)

    async def on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        arguments = dict(params.arguments or {})
        try:
            if params.name == 'list_pipelines':
                content = [{'type': 'text', 'text': await _list_pipelines()}]
            elif params.name == 'run_pipeline':
                content = await _run_pipeline(
                    str(arguments.get('name', '')), str(arguments.get('filepath', '')), links=takes_links(ctx)
                )
            else:
                raise RuntimeError(f'Unknown tool: {params.name}')
        except Exception as exc:
            return types.CallToolResult(
                content=[types.TextContent(type='text', text=str(exc))],
                is_error=True,
            )
        return types.CallToolResult.model_validate({'content': content})

    return Server('rocketride-mcp', on_list_tools=on_list_tools, on_call_tool=on_call_tool)


def create_app() -> Starlette:
    """Create the Starlette app with SSE transport and optional auth."""
    server = create_mcp_server()
    # Same URLs FastMCP's sse_app() used to expose: GET /sse for the event
    # stream, POST /messages/ for client->server messages.
    sse = SseServerTransport('/messages/')

    async def handle_sse(request: Request) -> Response:
        async with sse.connect_sse(request.scope, request.receive, request._send) as streams:
            await server.run(streams[0], streams[1], server.create_initialization_options())
        return Response()

    async def health(_request: Request) -> JSONResponse:
        """Return server health status and engine reachability."""
        status: dict = {'status': 'ok', 'server': 'rocketride-mcp'}
        try:
            client = _get_client()
            await client.connect()
            await client.disconnect()
        except Exception:
            status['status'] = 'degraded'
            status['engine'] = 'unreachable'
        return JSONResponse(status)

    middleware = [Middleware(AuthMiddleware)] if _API_KEY else []

    return Starlette(
        routes=[
            Route('/health', health),
            Route('/sse', endpoint=handle_sse, methods=['GET']),
            Mount('/messages/', app=sse.handle_post_message),
        ],
        middleware=middleware,
    )


def main():
    """Start the MCP SSE server."""
    logger.warning(
        'rocketride-mcp is deprecated: the RocketRide engine ships a built-in HTTP MCP server '
        'at https://api.rocketride.ai/mcp (self-hosted: http://<host>:5565/mcp). '
        'See https://docs.rocketride.ai/connect/mcp/http'
    )
    parser = argparse.ArgumentParser(description='RocketRide MCP SSE Server')
    parser.add_argument('--host', default='localhost', help='Bind host (use 0.0.0.0 for all interfaces)')
    parser.add_argument('--port', type=int, default=8080, help='Bind port')
    args = parser.parse_args()

    try:
        allowed_dir = _get_allowed_dir()
    except ValueError as exc:
        parser.error(str(exc))

    if allowed_dir is None:
        logger.warning('MCP_ALLOWED_DIR is not set — run_pipeline is disabled')
    else:
        logger.info('MCP SSE server confining run_pipeline file reads to %s', allowed_dir)

    if _API_KEY:
        logger.info('MCP SSE server starting with API key authentication')
    else:
        # run_pipeline uploads files from MCP_ALLOWED_DIR, so an
        # unauthenticated non-loopback bind exposes them remotely. Refuse to
        # start rather than warn-and-serve.
        if args.host not in ('localhost', '127.0.0.1', '::1'):
            parser.error(f'refusing to bind {args.host} without authentication — set MCP_API_KEY (or bind localhost)')
        logger.warning('MCP SSE server starting WITHOUT authentication — set MCP_API_KEY to secure')

    app = create_app()
    uvicorn.run(app, host=args.host, port=args.port, log_level='info')


if __name__ == '__main__':
    main()
