import re

from ai.web import exception, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import Receive, Scope, Send
from typing import Any, Dict, TYPE_CHECKING

if TYPE_CHECKING:
    from ai.web import WebServer

#: The route that mints the artifact-serving cookie (``ai.modules.shell.artifacts_session``).
ARTIFACT_SESSION_PATH = '/artifacts/session'

# The origin of a page inside a code editor's webview (VS Code and the editors
# built on it): the scheme, then the one host label the editor gives the webview.
_EDITOR_WEBVIEW_ORIGIN = re.compile(r'vscode-webview://[a-z0-9-]+')


def is_editor_webview_origin(origin: str) -> bool:
    """Whether an ``Origin`` header names a page inside a code editor's webview.

    Such a page is not served by this server, so every request it makes here is
    cross-site. A browser sets ``Origin`` itself and no website can send this
    scheme; a client that is not a browser can send anything, and by doing so
    changes only what it receives itself.

    Args:
        origin: The request's ``Origin`` header ('' when it has none).

    Returns:
        True for ``vscode-webview://<id>``.
    """
    return _EDITOR_WEBVIEW_ORIGIN.fullmatch(origin) is not None


class ArtifactSessionCORS:
    """CORS for an editor webview on the artifact-cookie route only, with credentials.

    The RocketRide extension's webviews load app bundles from this server with
    plain script tags, and the server serves a gated bundle only to a request
    that carries the artifact cookie. A webview therefore asks
    ``POST /artifacts/session`` for the cookie first, with its ``Authorization``
    header, and that request is cross-origin: without this its preflight is
    refused and the cookie is never set.

    Only a webview origin (``is_editor_webview_origin``) on that one route is
    answered here: the preflight, and ``Access-Control-Allow-Origin`` with
    ``Access-Control-Allow-Credentials`` on the response, which a browser
    requires before it keeps a cookie from a cross-origin response. Every other
    request passes through to the engine's own CORS unchanged. Added outside
    that CORS, so it answers before it does.
    """

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = dict(scope.get('headers') or []) if scope['type'] == 'http' else {}
        origin = headers.get(b'origin', b'').decode('latin-1')
        if (
            scope['type'] != 'http'
            or route_path(scope) != ARTIFACT_SESSION_PATH
            or not is_editor_webview_origin(origin)
        ):
            await self.app(scope, receive, send)
            return
        allow = [
            (b'access-control-allow-origin', origin.encode('latin-1')),
            (b'access-control-allow-credentials', b'true'),
            (b'vary', b'Origin'),
        ]
        if scope['method'] == 'OPTIONS' and b'access-control-request-method' in headers:
            preflight = [
                (b'access-control-allow-methods', b'POST'),
                (b'access-control-allow-headers', b'authorization'),
                (b'access-control-max-age', b'600'),
            ]
            await send({'type': 'http.response.start', 'status': 204, 'headers': allow + preflight})
            await send({'type': 'http.response.body', 'body': b''})
            return

        async def send_allowed(message: Dict[str, Any]) -> None:
            if message['type'] == 'http.response.start':
                kept = [(k, v) for k, v in message.get('headers', []) if not k.lower().startswith(b'access-control-')]
                message = {**message, 'headers': kept + allow}
            await send(message)

        await self.app(scope, receive, send_allowed)


def route_path(scope: Scope) -> str:
    """The path the router matches: ``scope['path']`` with ``root_path`` stripped.

    Must match Starlette's router (``starlette._utils.get_route_path``), or
    the auth decision and the route that serves the request see different paths.

    Args:
        scope: The ASGI scope of an HTTP or websocket request.

    Returns:
        The path below ``root_path``; ``''`` when the path is ``root_path``
        itself, and the full path when it is not under ``root_path``.
    """
    path: str = scope['path']
    root_path = scope.get('root_path', '')
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ''
    # '/api/x' is under root_path '/api'; '/apix' only shares its prefix.
    if path[len(root_path)] == '/':
        return path[len(root_path) :]
    return path


class AuthMiddleware(BaseHTTPMiddleware):
    """
    Middleware that setups account and apikey info.
    """

    async def dispatch(self, request: Request, call_next):
        try:
            # Save the server off, it is removed by /chat
            server: WebServer = request.app.state.server

            # If this is a public endpoint, just call it. Decide on the path the
            # router matches (root_path stripped, as Starlette's router does):
            # behind a proxy prefix the raw path would match no route at all.
            if server.is_public_route(route_path(request.scope)):
                # Call it
                return await call_next(request)

            # Get the authentication information - put the account
            # info into the request state
            error_response = await server.authenticate_request(request)

            # If we could not authenticate, return the error response
            if error_response:
                return error_response

            # Execute the request
            response = await call_next(request)

            # Return either the original response of the modified one
            return response

        except Exception as e:
            return exception(e)
