"""
Unit tests for ai.web.middleware.AuthMiddleware.

AuthMiddleware skips public routes, calls server.authenticate_request for
private ones, and converts any uncaught exception into the standardised
error envelope.

Tests mount the middleware on a minimal FastAPI app with two routes
(``/public`` and ``/private``), set ``app.state.server`` to a MagicMock
that exposes ``public_route_kind`` and ``authenticate_request``, and drive
the app via TestClient.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

middleware_mod = sys.modules.get('ai.web.middleware') or __import__('ai.web.middleware', fromlist=['_'])
AuthMiddleware = middleware_mod.AuthMiddleware


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(server) -> FastAPI:
    """
    Build a minimal FastAPI app with AuthMiddleware mounted.

    Routes:
        GET /public  — returns {'ok': 'public'}
        GET /private — returns {'ok': 'private'}

    Args:
        server: object stored at app.state.server; tests configure its
            ``public_route_kind`` and ``authenticate_request`` mocks.

    Returns:
        FastAPI: ready to be passed to TestClient.
    """
    app = FastAPI()
    app.state.server = server
    app.add_middleware(AuthMiddleware)

    @app.get('/public')
    def _public():
        """Public endpoint — should always reach the handler."""
        return {'ok': 'public'}

    @app.get('/private')
    def _private():
        """Private endpoint — should run only after authenticate_request returns None."""
        return {'ok': 'private'}

    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_public_route_bypasses_authentication():
    """When public_route_kind says the path is public, authenticate_request is not called."""
    server = MagicMock()
    server.public_route_kind.return_value = 'route'
    server.authenticate_request = AsyncMock()

    client = TestClient(_build_app(server))
    r = client.get('/public')

    assert r.status_code == 200
    assert r.json() == {'ok': 'public'}
    server.public_route_kind.assert_called_with('/public')
    server.authenticate_request.assert_not_called()


def test_private_route_calls_authenticate_request():
    """A non-public route triggers authenticate_request."""
    server = MagicMock()
    server.public_route_kind.return_value = None
    server.authenticate_request = AsyncMock(return_value=None)  # auth ok → continue

    client = TestClient(_build_app(server))
    r = client.get('/private')

    assert r.status_code == 200
    assert r.json() == {'ok': 'private'}
    server.authenticate_request.assert_awaited_once()


def test_authentication_failure_short_circuits_with_error_response():
    """When authenticate_request returns an error response, the route handler is skipped."""
    error_response = JSONResponse(content={'error': 'forbidden'}, status_code=403)
    server = MagicMock()
    server.public_route_kind.return_value = None
    server.authenticate_request = AsyncMock(return_value=error_response)

    client = TestClient(_build_app(server))
    r = client.get('/private')

    assert r.status_code == 403
    assert r.json() == {'error': 'forbidden'}


def test_unhandled_exception_in_handler_is_wrapped_in_error_envelope():
    """A handler that raises is converted to the standard error envelope by the middleware."""
    server = MagicMock()
    server.public_route_kind.return_value = 'route'

    app = FastAPI()
    app.state.server = server
    app.add_middleware(AuthMiddleware)

    @app.get('/explodes')
    def _explodes():
        """A handler that always raises — middleware must catch it."""
        raise RuntimeError('handler boom')

    client = TestClient(app, raise_server_exceptions=False)
    r = client.get('/explodes')
    assert r.status_code == 400
    body = r.json()
    assert body['status'] == 'Error'
    assert 'handler boom' in body['error']['message']


def test_exception_in_public_route_kind_is_caught():
    """Errors from server.public_route_kind itself land in the catch-all error envelope."""
    server = MagicMock()
    server.public_route_kind.side_effect = RuntimeError('cannot decide')

    client = TestClient(_build_app(server), raise_server_exceptions=False)
    r = client.get('/private')

    assert r.status_code == 400
    body = r.json()
    assert body['status'] == 'Error'
    assert 'cannot decide' in body['error']['message']


def test_public_route_check_gets_the_path_the_router_matches():
    """Behind a root_path (uvicorn --root-path), the check sees the route path, not the prefixed one."""
    server = MagicMock()
    server.public_route_kind.return_value = 'route'
    server.authenticate_request = AsyncMock()

    client = TestClient(_build_app(server), root_path='/api')
    r = client.get('/api/public')

    assert r.status_code == 200
    server.public_route_kind.assert_called_with('/public')


@pytest.mark.parametrize(
    'path,root_path',
    [
        ('/public', ''),
        ('/api/public', '/api'),
        ('/api', '/api'),
        ('/apix/public', '/api'),
        ('/other/public', '/api'),
        ('/api/', '/api'),
    ],
)
def test_route_path_is_the_path_starlettes_router_matches(path, root_path):
    """Pinned to Starlette's own computation, so an upgrade that changes it fails here."""
    from starlette._utils import get_route_path

    scope = {'type': 'http', 'path': path, 'root_path': root_path}
    assert middleware_mod.route_path(scope) == get_route_path(scope)


def test_the_router_serves_the_route_the_auth_check_was_asked_about():
    """Behind a root_path, the route that answers is the one whose path the check saw."""
    server = MagicMock()
    server.public_route_kind.return_value = 'route'
    server.authenticate_request = AsyncMock()
    app = _build_app(server)

    @app.get('/api/public')
    def _shadow():
        return {'ok': 'shadow'}

    client = TestClient(app, root_path='/api')
    for url, served in (('/api/public', 'public'), ('/api/api/public', 'shadow')):
        r = client.get(url)
        assert r.json() == {'ok': served}, url
        assert server.public_route_kind.call_args.args[0] == ('/public' if served == 'public' else '/api/public')
    # The verdict follows that path too: with only /public public, /api/public
    # is served without authentication and /api/api/public is refused.
    server.public_route_kind.side_effect = lambda path: 'route' if path == '/public' else None
    server.authenticate_request = AsyncMock(return_value=JSONResponse({'error': 'unauthorized'}, status_code=401))
    r = client.get('/api/public')
    assert r.status_code == 200 and r.json() == {'ok': 'public'}
    server.authenticate_request.assert_not_awaited()
    r = client.get('/api/api/public')
    assert r.status_code == 401 and r.json() == {'error': 'unauthorized'}
    server.authenticate_request.assert_awaited_once()


@pytest.mark.parametrize('kind,marked', [('predicate', True), ('route', False)])
def test_only_a_predicate_decision_marks_the_request(kind, marked):
    """A path public only through a predicate carries the mark to the router; a public route's does not."""
    server = MagicMock()
    server.public_route_kind.return_value = kind
    server.authenticate_request = AsyncMock()
    app = FastAPI()
    app.state.server = server
    app.add_middleware(AuthMiddleware)

    @app.get('/page')
    def _page(request: Request):
        return {'marked': request.scope.get(middleware_mod.PUBLIC_BY_PREDICATE, False)}

    r = TestClient(app).get('/page')

    assert r.status_code == 200
    assert r.json() == {'marked': marked}
    server.authenticate_request.assert_not_called()
