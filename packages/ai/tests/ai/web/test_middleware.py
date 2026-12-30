"""
Unit tests for ai.web.middleware.AuthMiddleware.

AuthMiddleware skips public routes, calls server.authenticate_request for
private ones, and converts any uncaught exception into the standardised
error envelope.

Tests mount the middleware on a minimal FastAPI app with two routes
(``/public`` and ``/private``), set ``app.state.server`` to a MagicMock
that exposes ``is_public_route`` and ``authenticate_request``, and drive
the app via TestClient.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from fastapi import FastAPI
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
            ``is_public_route`` and ``authenticate_request`` mocks.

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
    """When is_public_route returns True, authenticate_request is not called."""
    server = MagicMock()
    server.is_public_route.return_value = True
    server.authenticate_request = AsyncMock()

    client = TestClient(_build_app(server))
    r = client.get('/public')

    assert r.status_code == 200
    assert r.json() == {'ok': 'public'}
    server.is_public_route.assert_called_with('/public')
    server.authenticate_request.assert_not_called()


def test_private_route_calls_authenticate_request():
    """A non-public route triggers authenticate_request."""
    server = MagicMock()
    server.is_public_route.return_value = False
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
    server.is_public_route.return_value = False
    server.authenticate_request = AsyncMock(return_value=error_response)

    client = TestClient(_build_app(server))
    r = client.get('/private')

    assert r.status_code == 403
    assert r.json() == {'error': 'forbidden'}


def test_unhandled_exception_in_handler_is_wrapped_in_error_envelope():
    """A handler that raises is converted to the standard error envelope by the middleware."""
    server = MagicMock()
    server.is_public_route.return_value = True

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


def test_exception_in_is_public_route_is_caught():
    """Errors from server.is_public_route itself land in the catch-all error envelope."""
    server = MagicMock()
    server.is_public_route.side_effect = RuntimeError('cannot decide')

    client = TestClient(_build_app(server), raise_server_exceptions=False)
    r = client.get('/private')

    assert r.status_code == 400
    body = r.json()
    assert body['status'] == 'Error'
    assert 'cannot decide' in body['error']['message']


def test_public_route_check_gets_the_path_the_router_matches():
    """Behind a root_path (uvicorn --root-path), the check sees the route path, not the prefixed one."""
    server = MagicMock()
    server.is_public_route.return_value = True
    server.authenticate_request = AsyncMock()

    client = TestClient(_build_app(server), root_path='/api')
    r = client.get('/api/public')

    assert r.status_code == 200
    server.is_public_route.assert_called_with('/public')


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
    server.is_public_route.return_value = True
    server.authenticate_request = AsyncMock()
    app = _build_app(server)

    @app.get('/api/public')
    def _shadow():
        return {'ok': 'shadow'}

    client = TestClient(app, root_path='/api')
    for url, served in (('/api/public', 'public'), ('/api/api/public', 'shadow')):
        r = client.get(url)
        assert r.json() == {'ok': served}, url
        assert server.is_public_route.call_args.args[0] == ('/public' if served == 'public' else '/api/public')
    # The verdict follows that path too: with only /public public, /api/public
    # is served without authentication and /api/api/public is refused.
    server.is_public_route.side_effect = lambda path: path == '/public'
    server.authenticate_request = AsyncMock(return_value=JSONResponse({'error': 'unauthorized'}, status_code=401))
    r = client.get('/api/public')
    assert r.status_code == 200 and r.json() == {'ok': 'public'}
    server.authenticate_request.assert_not_awaited()
    r = client.get('/api/api/public')
    assert r.status_code == 401 and r.json() == {'error': 'unauthorized'}
    server.authenticate_request.assert_awaited_once()


# ---------------------------------------------------------------------------
# ArtifactSessionCORS: an editor webview may ask the artifact-cookie route
# ---------------------------------------------------------------------------

ArtifactSessionCORS = middleware_mod.ArtifactSessionCORS
is_editor_webview_origin = middleware_mod.is_editor_webview_origin

_WEBVIEW = 'vscode-webview://1icn81kir51gm7t9mab2sps0q2uli4i4nnhheoi9il060evc706u'
_PREFLIGHT = {'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'authorization'}


def _cors_app() -> TestClient:
    """The server's own CORS (the localhost rule) with ArtifactSessionCORS outside it, as WebServer adds them."""
    from fastapi.middleware.cors import CORSMiddleware

    app = FastAPI()

    @app.post('/artifacts/session')
    async def _session():
        response = JSONResponse({'ok': True})
        response.set_cookie('rr_apps_token', 'tok')
        return response

    @app.post('/other')
    async def _other():
        return JSONResponse({'ok': True})

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r'^https?://(localhost|127\.0\.0\.1)(:\d+)?$',
        allow_credentials=True,
        allow_methods=['*'],
        allow_headers=['*'],
    )
    app.add_middleware(ArtifactSessionCORS)
    return TestClient(app)


@pytest.mark.parametrize(
    ('origin', 'expected'),
    [
        (_WEBVIEW, True),
        ('vscode-webview://abc-123', True),
        ('', False),
        ('vscode-webview://', False),
        ('vscode-webview://abc/path', False),
        ('vscode-webview://abc.example.com', False),
        ('https://vscode-webview.example.com', False),
        ('http://localhost:5565', False),
        ('VSCODE-WEBVIEW://abc', False),
    ],
)
def test_only_an_editor_webview_origin_is_one(origin, expected):
    assert is_editor_webview_origin(origin) is expected


def test_an_editor_webviews_preflight_for_the_artifact_cookie_is_answered():
    resp = _cors_app().options('/artifacts/session', headers={'Origin': _WEBVIEW, **_PREFLIGHT})

    assert resp.status_code == 204
    assert resp.headers['access-control-allow-origin'] == _WEBVIEW
    assert resp.headers['access-control-allow-credentials'] == 'true'
    assert resp.headers['access-control-allow-methods'] == 'POST'
    assert resp.headers['access-control-allow-headers'] == 'authorization'


def test_an_editor_webviews_cookie_response_may_be_kept():
    resp = _cors_app().post('/artifacts/session', headers={'Origin': _WEBVIEW, 'Authorization': 'Bearer tok'})

    # A browser keeps a cookie from a cross-origin response only with both of these
    assert resp.status_code == 200 and 'set-cookie' in resp.headers
    assert resp.headers['access-control-allow-origin'] == _WEBVIEW
    assert resp.headers['access-control-allow-credentials'] == 'true'


def test_an_editor_webview_is_allowed_on_no_other_route():
    client = _cors_app()

    # The server's own CORS answers, and it does not know the origin
    assert client.options('/other', headers={'Origin': _WEBVIEW, **_PREFLIGHT}).status_code == 400
    assert 'access-control-allow-origin' not in client.post('/other', headers={'Origin': _WEBVIEW}).headers


def test_another_website_is_not_allowed_on_the_artifact_cookie_route():
    client = _cors_app()

    for origin in ('https://app.example.com', 'https://vscode-webview.example.com', 'vscode-webview://abc/path'):
        assert client.options('/artifacts/session', headers={'Origin': origin, **_PREFLIGHT}).status_code == 400, origin
        assert (
            'access-control-allow-origin' not in client.post('/artifacts/session', headers={'Origin': origin}).headers
        ), origin


def test_the_servers_own_cors_still_answers_its_own_origins_on_the_artifact_cookie_route():
    client = _cors_app()

    resp = client.options('/artifacts/session', headers={'Origin': 'http://localhost:5565', **_PREFLIGHT})
    assert resp.status_code == 200 and resp.headers['access-control-allow-origin'] == 'http://localhost:5565'
    # A same-origin request (no Origin header) is untouched
    assert 'access-control-allow-origin' not in client.post('/artifacts/session').headers
