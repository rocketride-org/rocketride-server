# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_guild with both key fields empty reaches Guild through its connection at the egress proxy.

The node's service declares a ``guild`` credential that applies only when its
API Key ID and API Key Secret are both empty (a node with its own key runs as it
always has: test_tool_guild.py). Such a node holds no key, and
``IGlobal.beginGlobal`` builds one requests session on
``self.server.credential()`` (``ai.egress.sdk.sdk_requests_session``), and each
of the node's three calls goes to the connection's URL at the proxy, where the
proxy writes the connection's trigger API key as ``Authorization: Basic``. These
tests run the node's real session and real tools against a stand-in proxy on a
local port and check: each call's path under the connection's URL, the label and
the engine's token on every request, no Authorization of the node's own, the
tools' results as before, a refusal by the proxy named in its own words and
never retried, and a redirect off the proxy never followed. The ``guild`` type
itself is pinned by its declaration here and in ``packages/ai/tests/ai/egress``.
"""

from __future__ import annotations

import json
import threading
import types
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import pytest

from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER
from test._egress import ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json
from test.test_tool_guild import _gmod, _imod

_NODES = Path(__file__).resolve().parents[2] / 'src' / 'nodes'

#: The type's prefix on the proxy: the connection's URL is ``<proxy>/h/guild``.
_PREFIX = '/h/guild'

#: The proxy's refusal sentence: names the type and what was refused, never a value.
_REFUSAL = 'The guild credential does not allow this request'

#: Guild's answers to the node's three calls, as a live session gave them (test_tool_guild's fixtures).
_STARTED = {'id': 'sess-1', 'root_task': {'status': 'DISPATCHED'}}
_DONE = {'id': 'sess-1', 'root_task': {'status': 'DONE'}}
_EVENTS = {
    'items': [
        {'type': 'user_message', 'content': 'find the overdue invoices'},
        {'type': 'agent_notification_message', 'content': {'data': 'three are overdue', 'type': 'text'}},
    ],
    'pagination': {'has_more': False, 'limit': 100, 'offset': 0, 'total_count': 2},
}


class _StandInProxy:
    """A local HTTP server standing in for the egress proxy: Guild's answers as the relay hands them on.

    ``routes`` maps ``(method, path without its query)`` to ``(status, JSON body, headers)``;
    anything else is a 404. ``seen`` records each request: method, path with its query,
    headers (lowercase names) and JSON body.
    """

    def __init__(self) -> None:
        self.routes: dict = {}
        self.seen: list = []

    @contextmanager
    def running(self):
        """Serve on a free local port; yield the connection's URL there."""
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _serve(self, method: str) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                proxy.seen.append(
                    {
                        'method': method,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                status, body, headers = proxy.routes.get((method, urlsplit(self.path).path), (404, {}, {}))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._serve('GET')

            def do_POST(self) -> None:
                self._serve('POST')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_address[1]}{_PREFIX}'
        finally:
            server.shutdown()
            server.server_close()


@contextmanager
def _node_at(url: str, **settings):
    """The node's real IGlobal (beginGlobal on its connection at ``url``) under an IInstance with ``settings``."""
    glb = _gmod.IGlobal()
    glb.glb = types.SimpleNamespace(logicalType='tool_guild', connConfig={'owner': 'acme', 'workspace': 'ws'})
    server = types.SimpleNamespace(credential=lambda: egress_credential(url))
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    with patch.object(_gmod.IGlobal, 'server', server, create=True):
        glb.beginGlobal()
    inst = _imod.IInstance.__new__(_imod.IInstance)
    inst.IGlobal = glb
    inst.settings = types.SimpleNamespace(
        # verifyTls is a parameter with a default (true): a real call's settings always carry it
        **{
            'agent': 'invoices-bot',
            'resultMode': 'wait',
            'timeout': 30,
            'maxSessions': 10,
            'verifyTls': True,
            **settings,
        }
    )
    try:
        yield inst
    finally:
        glb.endGlobal()


def _assert_on_the_connection(request: dict) -> None:
    """One request to the proxy: the label and the engine's token, each with its value, and no key of the node's."""
    headers = request['headers']
    assert 'authorization' not in headers
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN


def _refusal(status: int = 403, code: str = 'request_not_allowed', message: str = _REFUSAL) -> tuple:
    """The egress proxy's own refusal, as the relay answers one: its header, its code and sentence."""
    return (status, {'error': code, 'message': message}, {'x-rr-proxy': 'refused'})


# =============================================================================
# The declaration
# =============================================================================


def test_the_node_declares_the_guild_connection_for_a_node_with_no_key():
    service = _parse_service_json(str(_NODES / 'tool_guild' / 'services.json'))
    assert service['credentials'] == {'type': 'guild', 'when': {'apiKeyId': [None], 'apiKeySecret': [None]}}


def test_a_keyless_node_holds_no_key_anywhere():
    """On the connection: the key fields empty, and nothing the node built carries a key."""
    with _node_at('http://127.0.0.1:9/h/guild') as inst:
        glb = inst.IGlobal
        assert (glb.key_id, glb.key_secret) == ('', '')
        session = glb.connection.session
        # The session's auth adds only the label and the engine's token; no key is in its state
        assert 'Basic' not in json.dumps({k: str(v) for k, v in vars(session).items()})
        assert session.headers.get('authorization') is None


def test_the_guild_type_writes_basic_and_allows_only_the_nodes_three_calls():
    guild = _parse_service_json(str(_NODES / 'core' / 'services.credentials.json'))['credentials']['guild']
    assert guild['origin'] == 'https://app.guild.ai'
    # The node's Guild Base URL before, and a private CA for a self-hosted Guild; never the check off
    assert (guild['customOrigin'], guild['tls']) == ('$customEndpoint', {'ca': '$caCertificate'})
    assert guild['auth'] == [
        {'type': 'header', 'name': 'authorization', 'basic': {'user': '$keyId', 'password': '$keySecret'}}
    ]
    assert guild['properties'] == ['guild.keyId', 'guild.keySecret', 'credential.customEndpoint', 'guild.caCertificate']
    assert guild['allow'] == [
        {'url': '^/api/workspaces/[^/]+/sessions$', 'method': 'POST'},
        {'url': '^/api/sessions/[^/]+$', 'method': 'GET'},
        {'url': '^/api/sessions/[^/]+/events$', 'method': 'GET', 'queryNames': '^(limit|offset)$'},
    ]
    # No connection Test: Guild has no "who am I" call
    assert 'test' not in guild


# =============================================================================
# The three calls, through the connection
# =============================================================================


def test_run_agent_starts_polls_and_reads_through_the_proxy_with_no_key():
    proxy = _StandInProxy()
    proxy.routes[('POST', f'{_PREFIX}/api/workspaces/acme~ws/sessions')] = (200, _STARTED, {})
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-1')] = (200, _DONE, {})
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-1/events')] = (200, _EVENTS, {})
    with proxy.running() as url, _node_at(url) as inst:
        result = inst.run_agent({'input': 'find the overdue invoices'})

    # The tool's result, as before the conversion
    assert result == {'success': True, 'session_id': 'sess-1', 'status': 'completed', 'output': 'three are overdue'}
    assert [(r['method'], urlsplit(r['path']).path) for r in proxy.seen] == [
        ('POST', f'{_PREFIX}/api/workspaces/acme~ws/sessions'),
        ('GET', f'{_PREFIX}/api/sessions/sess-1'),
        ('GET', f'{_PREFIX}/api/sessions/sess-1/events'),
    ]
    for request in proxy.seen:
        _assert_on_the_connection(request)
    start, _, events = proxy.seen
    assert start['body'] == {
        'session_type': 'api_trigger',
        'agent_input': {'text': 'find the overdue invoices'},
        'agent': 'invoices-bot',
    }
    # Only the query names the type's events rule allows
    assert dict(parse_qsl(urlsplit(events['path']).query)) == {'limit': '100', 'offset': '0'}


def test_get_session_and_its_events_go_to_the_proxy_with_no_key():
    proxy = _StandInProxy()
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-9')] = (200, _DONE, {})
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-9/events')] = (200, _EVENTS, {})
    with proxy.running() as url, _node_at(url) as inst:
        status = inst.get_session({'session_id': 'sess-9'})
        transcript = inst.get_session_events({'session_id': 'sess-9', 'limit': 5})

    assert status == {'success': True, 'session_id': 'sess-9', 'status': 'completed'}
    assert transcript['output'] == 'three are overdue' and len(transcript['events']) == 2
    assert [urlsplit(r['path']).path for r in proxy.seen] == [
        f'{_PREFIX}/api/sessions/sess-9',
        f'{_PREFIX}/api/sessions/sess-9/events',
    ]
    assert dict(parse_qsl(urlsplit(proxy.seen[1]['path']).query)) == {'limit': '5', 'offset': '0'}
    for request in proxy.seen:
        _assert_on_the_connection(request)


# =============================================================================
# Refusals
# =============================================================================


def test_a_session_start_the_proxy_refuses_is_named_and_sent_once():
    proxy = _StandInProxy()
    proxy.routes[('POST', f'{_PREFIX}/api/workspaces/acme~ws/sessions')] = _refusal()
    with proxy.running() as url, _node_at(url) as inst:
        with pytest.raises(RuntimeError) as raised:
            inst.run_agent({'input': 'hi'})

    assert str(raised.value) == f'Guild request refused by the egress proxy: {_REFUSAL}'
    # Not Guild's "unauthorized" (also a 403), and never the proxy's address
    assert 'unauthorized' not in str(raised.value) and '127.0.0.1' not in str(raised.value)
    assert len(proxy.seen) == 1


def test_a_read_the_proxy_refuses_is_named_and_not_retried():
    proxy = _StandInProxy()
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-9')] = _refusal(
        502, 'upstream_unreachable', 'guild could not be reached'
    )
    with proxy.running() as url, _node_at(url) as inst:
        with pytest.raises(RuntimeError) as raised:
            inst.get_session({'session_id': 'sess-9'})

    assert str(raised.value) == 'Guild request refused by the egress proxy: guild could not be reached'
    assert len(proxy.seen) == 1


def test_a_session_start_guild_broke_off_says_it_may_have_started():
    proxy = _StandInProxy()
    route = ('POST', f'{_PREFIX}/api/workspaces/acme~ws/sessions')
    proxy.routes[route] = _refusal(502, 'upstream_broken', 'Guild broke off the request: the connection was reset')
    with proxy.running() as url, _node_at(url) as inst:
        with pytest.raises(RuntimeError) as raised:
            inst.run_agent({'input': 'hi'})

    assert 'the session may have been started on Guild' in str(raised.value)
    assert len(proxy.seen) == 1


def test_a_redirect_off_the_proxy_is_not_followed():
    proxy = _StandInProxy()
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-9')] = (
        302,
        {},
        {'Location': 'https://elsewhere.example/api/sessions/sess-9'},
    )
    with proxy.running() as url, _node_at(url) as inst:
        with pytest.raises(RuntimeError) as raised:
            inst.get_session({'session_id': 'sess-9'})

    assert str(raised.value).startswith('Guild request not sent: it was redirected away from the egress proxy')
    assert 'elsewhere.example' not in str(raised.value)
    assert len(proxy.seen) == 1


def test_guilds_own_401_names_the_connection_not_the_proxy():
    proxy = _StandInProxy()
    proxy.routes[('GET', f'{_PREFIX}/api/sessions/sess-9')] = (401, {'message': 'bad key'}, {})
    with proxy.running() as url, _node_at(url) as inst:
        with pytest.raises(RuntimeError) as raised:
            inst.get_session({'session_id': 'sess-9'})

    assert 'Guild connection chosen for this node' in str(raised.value)
    assert 'egress proxy' not in str(raised.value)
    assert len(proxy.seen) == 1
