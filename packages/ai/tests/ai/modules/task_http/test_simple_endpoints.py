"""
Unit tests for the simple ai.modules.task_http endpoints.

``task_Execute`` / ``task_Status`` / ``task_Cancel`` all follow the same
pattern: construct a ``RocketRideClient``, connect, call one method, return
``response(...)`` and ensure disconnect runs in a ``finally`` block.

Tests mount each endpoint on a minimal FastAPI app, patch
``RocketRideClient`` at the module level, and drive via TestClient.
``task_data.py`` is much larger and is not covered here; the simpler
three endpoints give the highest coverage-per-line ratio.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import ai.modules.task_http  # noqa: F401 (load the package)

task_status_mod = sys.modules['ai.modules.task_http.task_status']
task_cancel_mod = sys.modules['ai.modules.task_http.task_cancel']
task_exec_mod = sys.modules['ai.modules.task_http.task_exec']

#: The header every request presents
_AUTH = {'authorization': 'Bearer ak_test'}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_app(endpoint, port=12345, account_auth='ak_test', *, method='GET', path='/x', host='0.0.0.0'):
    """
    Build a FastAPI app with the endpoint mounted on `path`.

    Adds a middleware that injects ``request.state.account`` so the endpoints
    can read ``request.state.account.auth`` without going through the real
    AuthMiddleware.

    Args:
        endpoint: the async handler function.
        port: integer port that ``server.get_port()`` will return.
        account_auth: value placed on ``request.state.account.auth``.
        method: HTTP method to register.
        path: URL path.
        host: bind host placed on ``server.config``.

    Returns:
        FastAPI: ready for TestClient.
    """
    app = FastAPI()
    server = MagicMock()
    server.get_port = MagicMock(return_value=port)
    server.config = {'host': host}
    app.state.server = server

    @app.middleware('http')
    async def _inject_account(request, call_next):
        """Inject a fake account info onto request.state."""
        request.state.account = SimpleNamespace(auth=account_auth)
        return await call_next(request)

    if method.upper() == 'POST':
        app.post(path)(endpoint)
    elif method.upper() == 'PUT':
        app.put(path)(endpoint)
    else:
        app.get(path)(endpoint)
    return app


# ---------------------------------------------------------------------------
# task_Status
# ---------------------------------------------------------------------------


def test_task_status_returns_client_status(monkeypatch):
    """task_Status forwards to RocketRideClient.get_task_status and returns its body."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.get_task_status = AsyncMock(return_value={'state': 'RUNNING', 'name': 'task-1'})
    monkeypatch.setattr(task_status_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_status_mod.task_Status, path='/status')
    r = TestClient(app).get('/status?token=tk_x', headers={'authorization': 'Bearer ak_test'})

    assert r.status_code == 200
    body = r.json()
    assert body['status'] == 'OK'
    assert body['data'] == {'state': 'RUNNING', 'name': 'task-1'}
    client.get_task_status.assert_awaited_once_with('tk_x')
    client.disconnect.assert_awaited_once()


def test_task_status_returns_error_envelope_when_client_raises(monkeypatch):
    """If get_task_status raises, the endpoint returns the standard error envelope."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.get_task_status = AsyncMock(side_effect=RuntimeError('unknown token'))
    monkeypatch.setattr(task_status_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_status_mod.task_Status, path='/status')
    r = TestClient(app).get('/status?token=tk_bad', headers={'authorization': 'Bearer ak_test'})

    assert r.status_code == 400
    body = r.json()
    assert body['status'] == 'Error'
    assert 'unknown token' in body['error']['message']
    # disconnect is always called in finally
    client.disconnect.assert_awaited_once()


# ---------------------------------------------------------------------------
# task_Cancel
# ---------------------------------------------------------------------------


def test_task_cancel_terminates_and_returns_ok(monkeypatch):
    """task_Cancel calls RocketRideClient.terminate and returns an OK envelope."""
    client = MagicMock()
    client.connect = AsyncMock()
    # disconnect is called both inside the try and in finally — make it always succeed.
    client.disconnect = AsyncMock()
    client.terminate = AsyncMock()
    monkeypatch.setattr(task_cancel_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_cancel_mod.task_Cancel, path='/cancel')
    r = TestClient(app).get('/cancel?token=tk_x', headers={'authorization': 'Bearer ak_test'})

    assert r.status_code == 200
    assert r.json() == {'status': 'OK'}
    client.terminate.assert_awaited_once_with('tk_x')


def test_task_cancel_returns_error_when_terminate_raises(monkeypatch):
    """If terminate raises, the endpoint returns an error envelope."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.terminate = AsyncMock(side_effect=RuntimeError('cannot terminate'))
    monkeypatch.setattr(task_cancel_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_cancel_mod.task_Cancel, path='/cancel')
    r = TestClient(app).get('/cancel?token=tk_x', headers={'authorization': 'Bearer ak_test'})

    assert r.status_code == 400
    assert r.json()['status'] == 'Error'


# ---------------------------------------------------------------------------
# task_Execute
# ---------------------------------------------------------------------------


def test_task_execute_calls_client_use_and_returns_token(monkeypatch):
    """task_Execute forwards pipeline + threads to client.use() and returns the new token."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(return_value={'token': 'tk_new'})
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')
    pipeline = {'schema': 2, 'source': 'src', 'components': []}
    r = TestClient(app).post(
        '/exec?threads=8',
        json=pipeline,
        headers={'authorization': 'Bearer ak_test'},
    )

    assert r.status_code == 200
    assert r.json() == {'status': 'OK', 'data': {'token': 'tk_new'}}
    client.use.assert_awaited_once()
    kwargs = client.use.await_args.kwargs
    assert kwargs['pipeline'] == pipeline
    assert kwargs['threads'] == 8
    assert kwargs['args'] == []  # no trace flag


def test_task_execute_includes_address_when_returned(monkeypatch):
    """task_Execute forwards the run's stable address beside the ephemeral control id."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(
        return_value={
            'token': '=control/0123456789abcdef0123456789abcdef',
            'address': 'rocketride.demo.webhook_1',
        }
    )
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')
    r = TestClient(app).post(
        '/exec',
        json={'schema': 2, 'components': []},
        headers={'authorization': 'Bearer ak_test'},
    )

    assert r.status_code == 200
    assert r.json() == {
        'status': 'OK',
        'data': {
            'token': '=control/0123456789abcdef0123456789abcdef',
            'address': 'rocketride.demo.webhook_1',
        },
    }


def test_task_execute_forwards_trace_flag(monkeypatch):
    """A ``trace`` query parameter is converted to a ``--trace=...`` arg."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(return_value={'token': 'tk_new'})
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')
    r = TestClient(app).post(
        '/exec?trace=debugOut',
        json={'schema': 2, 'components': []},
        headers={'authorization': 'Bearer ak_test'},
    )
    assert r.status_code == 200
    assert client.use.await_args.kwargs['args'] == ['--trace=debugOut']


def test_task_execute_returns_error_envelope_on_client_failure(monkeypatch):
    """A client.use() exception becomes the standard error envelope."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(side_effect=RuntimeError('pipeline invalid'))
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')
    r = TestClient(app).post(
        '/exec',
        json={'schema': 2, 'components': []},
        headers={'authorization': 'Bearer ak_test'},
    )
    assert r.status_code == 400
    body = r.json()
    assert body['status'] == 'Error'
    assert 'pipeline invalid' in body['error']['message']


# ---------------------------------------------------------------------------
# task_Execute: caller env on deployed vs loopback-bound engines
#
# The engine applies a run's caller env over the org/team/user secrets, and
# an SDK client built without ``env`` forwards this process's ``ROCKETRIDE_*``
# vars as that caller env. A real SDK client is used (only its transport is
# stubbed) so the assertion is on what ``use()`` actually sends.
# ---------------------------------------------------------------------------


def _recording_client_factory(calls):
    """Return a RocketRideClient stand-in that records ctor kwargs and ``execute`` args."""
    from rocketride import RocketRideClient

    def _factory(**kwargs):
        calls['ctor'] = kwargs
        client = RocketRideClient(**kwargs)
        client.connect = AsyncMock()
        client.disconnect = AsyncMock()

        async def _call(command, **arguments):
            calls['execute'] = arguments
            return {'token': 'tk_new'}

        client.call = _call
        return client

    return _factory


def _execute_on_bind(monkeypatch, tmp_path, host):
    """POST a pipeline to task_Execute on an engine bound at ``host``; return the recorded calls."""
    monkeypatch.chdir(tmp_path)  # no stray ./.env
    monkeypatch.setenv('ROCKETRIDE_TEST_KEY', 'server-value')
    calls = {}
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', _recording_client_factory(calls))

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST', host=host)
    r = TestClient(app).post('/exec', json={'schema': 2, 'components': []}, headers={'authorization': 'Bearer ak_test'})
    assert r.status_code == 200
    return calls


def test_task_execute_on_deployed_engine_sends_no_server_env(monkeypatch, tmp_path):
    """A non-loopback bind builds the client with env={} so no server ROCKETRIDE_* var is sent."""
    calls = _execute_on_bind(monkeypatch, tmp_path, '0.0.0.0')

    assert calls['ctor']['env'] == {}
    assert 'env' not in calls['execute']


def test_task_execute_on_loopback_engine_sends_no_env(monkeypatch, tmp_path):
    """A loopback bind keeps the SDK's default environment for its connection; the SDK sends no env with a run."""
    calls = _execute_on_bind(monkeypatch, tmp_path, '127.0.0.1')

    assert calls['ctor'].get('env') is None
    assert 'env' not in calls['execute']


# ---------------------------------------------------------------------------
# initModule: the /task routes
# ---------------------------------------------------------------------------


def test_put_task_is_no_longer_routed():
    """``PUT /task`` is gone: the router refuses it while POST, GET and DELETE stay routed."""
    app = FastAPI()
    server = MagicMock()
    # Mount each route as WebServer.add_route does, on a real router
    server.add_route = MagicMock(
        side_effect=lambda path, handler, methods, **kw: app.router.add_api_route(path, handler, methods=methods)
    )
    ai.modules.task_http.initModule(server, {})

    # No registration names PUT, and the router answers PUT /task with 405 (the path has other methods)
    assert not any('PUT' in call.kwargs['methods'] for call in server.add_route.call_args_list)
    assert TestClient(app).put('/task', json={'schema': 2, 'components': []}).status_code == 405
    routed = {(route.path, method) for route in app.router.routes for method in getattr(route, 'methods', ())}
    assert {('/task', 'POST'), ('/task', 'GET'), ('/task', 'DELETE')} <= routed


def _hosted(monkeypatch, hosted):
    """Make the engine hosted, or not, as task_engine._is_saas_engine tells it."""
    import ai.modules.task.task_engine as engine

    monkeypatch.setattr(engine, '_is_saas_engine', lambda: hosted)


@pytest.mark.parametrize(
    ('trace', 'words'),
    [
        ('$ENV[ROCKETRIDE_OPENAI_KEY]', 'holds $ENV[...]'),
        ('x$env[HOME]', 'holds $ENV[...]'),
        # A %name% the engine substitutes, standing for text that completes the macro
        ('$%trace%[HOME]', 'holds $ENV[...]'),
        # Not the engine's trace level names: ENV would make %trace% the very text the macro needs
        ('ENV', "not one of the engine's trace levels"),
        ('%trace%', "not one of the engine's trace levels"),
        ('a;b', "not one of the engine's trace levels"),
        ('a b', "not one of the engine's trace levels"),
        ('a,b', "not one of the engine's trace levels"),
        ('debugOut, Dev', "not one of the engine's trace levels"),
    ],
)
def test_task_execute_on_a_hosted_engine_refuses_a_trace_that_is_no_trace_level(monkeypatch, trace, words):
    """Item 5: on a hosted engine a trace that could spell $ENV[ (any case, a %name% standing for any text), or
    that is not the engine's own trace level names, refuses the run in words naming which, never quoting it; a
    self-hosted engine refuses the first in the same words and forwards the second as before.
    """
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(return_value={'token': 'tk_new'})
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))
    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')

    _hosted(monkeypatch, True)
    r = TestClient(app).post('/exec', params={'trace': trace}, json={'schema': 2, 'components': []}, headers=_AUTH)
    assert r.status_code == 400
    assert words in r.text and 'OPENAI' not in r.text and 'HOME' not in r.text
    client.use.assert_not_awaited()

    _hosted(monkeypatch, False)
    r = TestClient(app).post('/exec', params={'trace': trace}, json={'schema': 2, 'components': []}, headers=_AUTH)
    if words == 'holds $ENV[...]':
        # No engine takes the macro, a self-hosted one included
        assert r.status_code == 400
        assert words in r.text and 'no engine takes one' in r.text and 'OPENAI' not in r.text and 'HOME' not in r.text
        client.use.assert_not_awaited()
    else:
        assert r.status_code == 200
        assert client.use.await_args.kwargs['args'] == [f'--trace={trace}']


@pytest.mark.parametrize('trace', ['debugOut', 'Dev', 'DEBUGOUT', 'debugOut,debugProtocol'])
def test_task_execute_on_a_hosted_engine_forwards_a_trace_level(monkeypatch, trace):
    """Item 5: the engine's trace level names, in any case, comma-separated, pass on a hosted engine."""
    client = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    client.use = AsyncMock(return_value={'token': 'tk_new'})
    monkeypatch.setattr(task_exec_mod, 'RocketRideClient', MagicMock(return_value=client))
    _hosted(monkeypatch, True)

    app = _build_app(task_exec_mod.task_Execute, path='/exec', method='POST')
    r = TestClient(app).post('/exec', params={'trace': trace}, json={'schema': 2, 'components': []}, headers=_AUTH)
    assert r.status_code == 200
    assert client.use.await_args.kwargs['args'] == [f'--trace={trace}']
