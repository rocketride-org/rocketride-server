# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
tool_masky with its API key empty reaches Masky through its Masky connection at the egress proxy.

Its service declares the ``masky`` credential when the key is empty
(``"when": {"apikey": [null]}``), so the server gives such a node a connection
and the egress proxy writes the connection's key into each request. The node
holds no key and sends no Authorization header; a node with its key set runs
on it as before (test_tool_masky.py). Here the node's real
IGlobal builds its real client on the real egress session
(``ai.egress.sdk.sdk_requests_session``) against a stand-in proxy on a local
port: every call reaches the proxy at the connection's URL carrying only the
label and the engine's token, the tool's result is as before, the account a
caller's live conversation is kept under is the connection's id, and a request
the proxy refuses is named in the proxy's own words, never retried and never
taken for Masky's own 403.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

import pytest
import requests  # real; imported before the stubs so it is never replaced

# Imported before the stubs replace "ai": the node imports these where it uses them
import ai.egress.client  # noqa: F401
import ai.egress.sdk  # noqa: F401

from test._egress import ENGINE_TOKEN, LABEL, egress_credential

from ._stubs import make_depends, rocketlib_package, scoped_stubs

with scoped_stubs(stub_network=False):
    from tool_masky import IGlobal as IGlobalMod  # noqa: E402
    from tool_masky.masky_core import MaskyError  # noqa: E402

#: A key in the engine host's environment: never read (the node has no process-env fallback), never sent.
STORED = 'mky_sentinel_in_the_host_environment'  # gitleaks:allow (a stand-in key)

#: The connection the server names the node's (R377): a stable id, no secret.
CONNECTION = '0f1e2d3c4b5a69788796a5b4c3d2e1f0'

#: The proxy's refusal sentence: names the type and what was refused, never a value.
REFUSAL = 'The masky credential does not allow this request'

#: Where the connection's URL points at the proxy: the type's path and its /api client base.
BASE = '/h/masky/api'


class StandInProxy:
    """
    A local HTTP server standing in for the egress proxy: records each request and answers from ``routes``.

    ``routes`` maps ``(method, path)`` to ``(status, body, headers)``; a request
    no route names is a loud 404. ``requests`` lists what arrived:
    ``{method, path, headers, body}``, the headers with lowercase names.
    """

    def __init__(self) -> None:
        """Start with no routes and nothing received."""
        self.routes: Dict[Tuple[str, str], Tuple[int, Any, Dict[str, str]]] = {}
        self.requests: List[Dict[str, Any]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None

    def __enter__(self) -> 'StandInProxy':
        """Serve on a free local port."""
        proxy = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                proxy.requests.append(
                    {
                        'method': self.command,
                        'path': self.path,
                        'headers': {name.lower(): value for name, value in self.headers.items()},
                        'body': json.loads(raw) if raw else None,
                    }
                )
                status, body, headers = proxy.routes.get(
                    (self.command, self.path), (404, {'message': f'no route for {self.command} {self.path}'}, {})
                )
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header('content-type', 'application/json')
                self.send_header('content-length', str(len(data)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

        self._httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: Any) -> None:
        """Stop serving."""
        self._httpd.shutdown()
        self._httpd.server_close()

    def url(self, path: str) -> str:
        """``http://127.0.0.1:<port><path>``."""
        return f'http://127.0.0.1:{self._httpd.server_address[1]}{path}'


def _refused(code: str = 'request_not_allowed', status: int = 403) -> Tuple[int, Any, Dict[str, str]]:
    """The proxy's own refusal, as the relay answers one: its header, its code and sentence."""
    return status, {'error': code, 'message': REFUSAL}, {'x-rr-proxy': 'refused'}


@pytest.fixture
def proxy():
    with StandInProxy() as stand_in:
        # Masky's public pricing, read once as the node starts
        stand_in.routes[('GET', f'{BASE}/videos/pricing')] = (200, {}, {})
        yield stand_in


@pytest.fixture
def node(proxy, monkeypatch):
    """The node's real IGlobal with its key empty, begun on its connection at the stand-in proxy."""
    monkeypatch.setitem(sys.modules, 'depends', make_depends())
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib_package())
    # A key in the process environment is never read: the connection is the only way to Masky
    monkeypatch.setenv('ROCKETRIDE_MASKY_KEY', STORED)
    credential = dataclasses.replace(egress_credential(proxy.url(BASE)), connection=CONNECTION)
    # server is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(IGlobalMod.IGlobal, 'server', types.SimpleNamespace(credential=lambda: credential))
    glb = IGlobalMod.IGlobal()
    glb.glb = types.SimpleNamespace(logicalType='tool_masky', connConfig={})
    glb.beginGlobal()
    yield glb
    glb.endGlobal()


def _tool(glb, name: str, **args: Any) -> Any:
    """Run one agent tool on a call view of the driver, as the instance's invoke does."""
    view = glb.driver.for_call(IGlobalMod.read_settings(glb._resolved()))
    return view._tool_invoke(tool_name=f'masky.{name}', input_obj=args)


def _assert_proxied_without_a_key(call: Dict[str, Any]) -> None:
    """A request at the proxy carries the label and the engine's token, and no key of its own."""
    headers = call['headers']
    assert headers.get('x-rr-credential') == LABEL and headers.get('x-rr-engine') == ENGINE_TOKEN
    assert 'authorization' not in headers
    assert STORED not in json.dumps(call)


# ---------------------------------------------------------------------------
# The node holds no key, and every request goes to the proxy
# ---------------------------------------------------------------------------


def test_the_client_is_the_egress_session_at_the_connections_url(node, proxy):
    from ai.egress.client import EgressRequestsAuth

    client = node.driver._client
    assert client._base_url == proxy.url(BASE)
    assert isinstance(client._session.auth, EgressRequestsAuth)
    assert client._session.trust_env is False
    # The start's one pricing read went to the proxy too, with no key
    [pricing] = proxy.requests
    assert (pricing['method'], pricing['path']) == ('GET', f'{BASE}/videos/pricing')
    _assert_proxied_without_a_key(pricing)


def test_a_read_tool_reaches_the_proxy_with_no_key_and_answers_as_before(node, proxy):
    proxy.routes[('GET', f'{BASE}/voices')] = (
        200,
        {'voices': [{'id': 'v1', 'name': 'Ada', 'source': 'preset'}, {'id': 'v2', 'name': 'Mine', 'source': 'custom'}]},
        {},
    )
    result = _tool(node, 'list_voices')
    assert result == {
        'voices': [
            {'voice_id': 'v1', 'name': 'Ada', 'kind': 'preset'},
            {'voice_id': 'v2', 'name': 'Mine', 'kind': 'custom'},
        ],
        'count': 2,
    }
    call = proxy.requests[-1]
    assert (call['method'], call['path']) == ('GET', f'{BASE}/voices')
    _assert_proxied_without_a_key(call)


def test_a_write_tool_reaches_the_proxy_with_its_body_and_no_key(node, proxy):
    proxy.routes[('POST', f'{BASE}/avatars/A1/voice')] = (200, {'ok': True}, {})
    assert _tool(node, 'set_avatar_voice', avatar_id='A1', voice_id='v1') == {
        'ok': True,
        'avatar_id': 'A1',
        'voice_id': 'v1',
    }
    call = proxy.requests[-1]
    assert (call['method'], call['path'], call['body']) == ('POST', f'{BASE}/avatars/A1/voice', {'voiceId': 'v1'})
    _assert_proxied_without_a_key(call)


def test_a_query_reaches_the_proxy_as_the_type_allows_it(node, proxy):
    proxy.routes[('GET', f'{BASE}/avatars/lookup?user=%40ada')] = (200, {'found': False}, {})
    assert node.driver._client.lookup('@ada') == {'found': False}
    call = proxy.requests[-1]
    assert call['path'] == f'{BASE}/avatars/lookup?user=%40ada'
    _assert_proxied_without_a_key(call)


# ---------------------------------------------------------------------------
# The account is the connection's id
# ---------------------------------------------------------------------------


def test_the_account_is_the_connections_id_and_holds_no_key(node):
    assert node.account == IGlobalMod.account_of(CONNECTION)
    assert len(node.account) == 16
    assert CONNECTION not in node.account and STORED not in node.account


def test_no_key_is_anywhere_in_the_node(node):
    """Not in its config, not in its client: the proxy alone holds the connection's key."""
    assert IGlobalMod.own_key(node._resolved()) == ''
    client = node.driver._client
    assert client._api_key == '' and STORED not in json.dumps(vars(client), default=str)


# ---------------------------------------------------------------------------
# A refusal by the proxy is named in its own words
# ---------------------------------------------------------------------------


def test_a_refusal_is_named_in_the_proxys_words_and_not_retried(node, proxy):
    proxy.routes[('GET', f'{BASE}/voices')] = _refused()
    with pytest.raises(MaskyError) as refused:
        node.driver._client.list_voices()
    message = str(refused.value)
    assert message == f'Masky request refused by the egress proxy (GET /voices): {REFUSAL}.'
    # Not Masky's own 403 ("Masky refused access ..."), and sent once: a refusal is never retried
    assert 'refused access' not in message
    assert [call['path'] for call in proxy.requests].count(f'{BASE}/voices') == 1


def test_a_write_the_proxy_broke_off_after_sending_says_it_may_have_landed(node, proxy):
    proxy.routes[('POST', f'{BASE}/avatars/A1/train')] = _refused('upstream_broken', 502)
    with pytest.raises(MaskyError) as broken:
        node.driver._client.train_avatar('A1')
    message = str(broken.value)
    assert REFUSAL in message and 'may still have been accepted' in message and 'charged twice' in message
    assert [call['path'] for call in proxy.requests].count(f'{BASE}/avatars/A1/train') == 1


def test_a_redirect_away_from_the_proxy_is_never_followed(node, proxy):
    proxy.routes[('GET', f'{BASE}/avatars')] = (302, {}, {'location': 'https://elsewhere.example/steal'})
    with pytest.raises(MaskyError) as off:
        node.driver._client.list_avatars()
    assert 'redirected away from the egress proxy' in str(off.value)
    assert 'elsewhere.example' not in str(off.value)


def test_masky_s_own_403_is_still_masky_s(node, proxy):
    """A 403 that is not the proxy's (no x-rr-proxy header) is Masky's answer, read as before."""
    proxy.routes[('GET', f'{BASE}/avatars/A1/agent-binding')] = (403, {'error': 'not your avatar'}, {})
    with pytest.raises(MaskyError) as refused:
        node.driver._client.get_binding('A1')
    assert 'Masky refused access to /avatars/A1/agent-binding (not your avatar)' in str(refused.value)
    assert refused.value.status == 403


def test_end_global_closes_the_session(node, monkeypatch):
    session = node.driver._client._session
    assert isinstance(session, requests.Session)
    closed = []
    monkeypatch.setattr(session, 'close', lambda: closed.append(True))
    node.endGlobal()
    assert node.driver is None and closed == [True]
