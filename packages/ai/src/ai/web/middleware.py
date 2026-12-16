from ai.web import exception, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import Scope
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai.web import WebServer


# Scope key set on a request that skipped authentication only because a
# public-path predicate claimed its path. Such a request is meant for the
# catch-all (or a route registered public); WebServer guards every other
# route so it answers 401 for it, even when that route was added after the
# auth decision (rocketride-org/rocketride-server#3166).
PUBLIC_BY_PREDICATE = 'rr.public_by_predicate'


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
            public = server.public_route_kind(route_path(request.scope))
            if public:
                # A predicate judged this path on the route table as it is
                # now; the router matches it a few awaits later. Mark the
                # request so a private route added in between refuses it.
                if public == 'predicate':
                    request.scope[PUBLIC_BY_PREDICATE] = True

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
