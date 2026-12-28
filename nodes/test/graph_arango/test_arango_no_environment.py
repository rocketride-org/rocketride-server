# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The ArangoDB node's client reads nothing from the engine's environment and keeps no cookie.

python-arango sends every call on a ``requests`` session it builds per host. A
plain session trusts the environment: it takes a proxy from ``HTTP_PROXY`` /
``HTTPS_PROXY``, a certificate bundle from ``REQUESTS_CA_BUNDLE``, and, for a
request that carries no login of its own, the engine user's ``.netrc`` login.
With a token login the token goes in a header, so requests would take the
``.netrc`` login for the endpoint's host, and its Basic header would replace
the bearer token on the way to whatever endpoint the connection names.

These tests start the node through ``IGlobal.beginGlobal`` with the real
python-arango and requests. Every request is answered in the process by
``HTTPAdapter.send``, which python-arango's adapter inherits: nothing is sent
over a network, and a socket connect fails the test.
"""

from __future__ import annotations

import base64
import importlib
import io
import json
import socket
import sys
import time
from http.client import HTTPMessage
from types import SimpleNamespace

import pytest
import requests
from requests.adapters import HTTPAdapter
from rocketlib.testing.credentials import StandInServer
from urllib3 import HTTPResponse

#: The connection's endpoint: the discard port on loopback, which nothing here connects to.
_ENDPOINT = 'http://127.0.0.1:9'

#: What the connection allows for the database: every one
ALL = {'arangodb': {'database': ['*']}}

#: Where an environment proxy would send the node's requests.
_PROXY = 'http://127.0.0.1:9'

#: One answer every call beginGlobal makes accepts: the ping, the probe's cursor, and the schema lists.
_ANSWER = {'error': False, 'code': 200, 'result': [], 'hasMore': False, 'graphs': []}

#: What the probe's cursor answers when the start is to fail after the ping logged in.
_NOT_FOUND = {'error': True, 'code': 404, 'errorNum': 1203, 'errorMessage': 'collection or view not found'}

#: ArangoDB's error number for each status the ping is refused with: not authorized, forbidden, database not found.
_PING_ERRORS = {401: 11, 403: 11, 404: 1228}


def _forbid(*_args, **_kwargs):
    """A connection leaving the process fails the test."""
    raise AssertionError('a test opened a network connection')


def _token(expired: bool = False) -> str:
    """A JWT python-arango accepts as a user token: issued by arangodb, signature unchecked; not expired unless asked."""
    import jwt

    now = int(time.time()) - 5
    exp = now - 3600 if expired else now + 3600
    return jwt.encode(
        {'iss': 'arangodb', 'iat': now - 7200 if expired else now, 'exp': exp}, 'k' * 32, algorithm='HS256'
    )


class _Wire:
    """The parts of http.client's response that urllib3 and requests read: its headers, and whether it is closed."""

    def __init__(self, headers: list) -> None:
        self.msg = HTTPMessage()
        for name, value in headers:
            self.msg[name] = value

    def isclosed(self) -> bool:
        """The body is read from memory, so the wire is done with."""
        return True

    def close(self) -> None:
        """Nothing to close."""


@pytest.fixture
def node(monkeypatch):
    """The node's IGlobal module, with the real python-arango and requests; its requirements are present."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args, **_kwargs: None))
    return importlib.import_module('nodes.graph_arango.IGlobal')


@pytest.fixture
def wire(monkeypatch):
    """Every request answered in the process, with what was sent, where it would go and on which session.

    ``set_cookie`` makes every answer set a cookie; ``fail_probe`` answers the probe's cursor with a 404.
    """
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)
    for name in ('NO_PROXY', 'no_proxy', 'REQUEST_METHOD'):
        monkeypatch.delenv(name, raising=False)

    state = SimpleNamespace(
        sent=[], sessions=[], closed=[], set_cookie=False, fail_probe=False, ping_status=None, unreachable=False
    )

    def _send(adapter, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        """Record the request and answer it as the server would, without a connection."""
        state.sent.append(SimpleNamespace(request=request, proxies=dict(proxies or {})))
        if state.unreachable:
            # As requests reports a refused connection: its text names the host and port
            raise requests.exceptions.ConnectionError(
                "HTTPConnectionPool(host='127.0.0.1', port=9): Max retries exceeded with url: /_api/collection"
            )
        body, status = _ANSWER, 200
        if state.fail_probe and request.path_url.endswith('/_api/cursor'):
            body, status = _NOT_FOUND, 404
        if state.ping_status and request.path_url.endswith('/_api/collection'):
            # The driver's ping (GET /_api/collection), refused as the server refuses it
            body = {
                'error': True,
                'code': state.ping_status,
                'errorNum': _PING_ERRORS[state.ping_status],
                'errorMessage': 'refused',
            }
            status = state.ping_status
        headers = [('Content-Type', 'application/json')]
        if state.set_cookie:
            headers.append(('Set-Cookie', 'sid=from-the-server; Path=/'))
        raw = HTTPResponse(
            body=io.BytesIO(json.dumps(body).encode('utf-8')),
            headers=dict(headers),
            status=status,
            reason='OK' if status == 200 else 'Not Found',
            preload_content=False,
            original_response=_Wire(headers),
        )
        return adapter.build_response(request, raw)

    session_send = requests.Session.send
    session_close = requests.Session.close

    def _session_send(session, request, **kwargs):
        """Note the session a request goes out on, then send as requests does."""
        state.sessions.append(session)
        return session_send(session, request, **kwargs)

    def _session_close(session):
        """Note the session closed, then close it as requests does."""
        state.closed.append(session)
        return session_close(session)

    monkeypatch.setattr(HTTPAdapter, 'send', _send)
    monkeypatch.setattr(requests.Session, 'send', _session_send)
    monkeypatch.setattr(requests.Session, 'close', _session_close)
    return state


@pytest.fixture
def operator_netrc(monkeypatch, tmp_path):
    """The engine user's home holds a ``.netrc`` login for the endpoint's host."""
    netrc = tmp_path / '.netrc'
    netrc.write_text('machine 127.0.0.1 login operator password secret\n', encoding='utf-8')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('NETRC', str(netrc))
    return netrc


def _unstarted(node, token: str):
    """The node's global on a connection that holds a token login to the endpoint, as the engine builds it."""
    served = StandInServer({'arangodb': {'endpoint': _ENDPOINT, 'token': token}}, scopes=ALL)
    node_class = type('_Node', (node.IGlobal,), {'server': served})
    glb = node_class.__new__(node_class)
    glb.glb = SimpleNamespace(
        logicalType='rocketride.db_arango', connConfig={'connection': 'ArangoDB', 'database': '_system'}
    )
    return glb


def _started(node, token: str):
    """The node's global, started on a token login to the endpoint."""
    glb = _unstarted(node, token)
    glb.beginGlobal()
    return glb


def test_requests_left_to_itself_takes_the_netrc_login(operator_netrc):
    """The control: a plain session puts the ``.netrc`` login on a request that carries none."""
    session = requests.Session()
    try:
        prepared = session.prepare_request(requests.Request('GET', f'{_ENDPOINT}/_api/version'))
    finally:
        session.close()

    expected = base64.b64encode(b'operator:secret').decode('ascii')
    assert prepared.headers['Authorization'] == f'Basic {expected}'


def test_a_token_login_sends_the_token_and_never_the_netrc_login(node, wire, operator_netrc):
    """Every request carries the connection's bearer token; the operator's ``.netrc`` login goes nowhere."""
    token = _token()
    glb = _started(node, token)
    try:
        assert wire.sent, 'beginGlobal sent nothing'
        for sent in wire.sent:
            authorization = sent.request.headers.get('Authorization', '')
            assert authorization == f'bearer {token}', sent.request.path_url
            assert not authorization.lower().startswith('basic')
    finally:
        glb.endGlobal()


def test_the_session_follows_no_proxy_the_environment_names(node, wire, monkeypatch):
    """With HTTP(S)_PROXY set, the session ignores the environment and no request is routed to the proxy."""
    from arango.http import DefaultHTTPAdapter

    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        monkeypatch.setenv(name, _PROXY)

    glb = _started(node, _token())
    try:
        assert wire.sent and wire.sessions
        for session in wire.sessions:
            assert session.trust_env is False
            # python-arango's adapter is the one sending: its retries and its pool are kept
            adapter = session.get_adapter(_ENDPOINT)
            assert isinstance(adapter, DefaultHTTPAdapter)
            assert adapter.max_retries.total == 3
        for sent in wire.sent:
            assert sent.proxies == {}, sent.request.path_url
    finally:
        glb.endGlobal()


def test_the_session_keeps_no_cookie_a_response_sets(node, wire):
    """Every answer sets a cookie; the session stores none and no later request sends one back."""
    wire.set_cookie = True

    glb = _started(node, _token())
    try:
        assert len(wire.sent) > 1, 'beginGlobal sent one request; a cookie needs a second to ride on'
        for session in wire.sessions:
            assert len(session.cookies) == 0
        for sent in wire.sent:
            assert 'Cookie' not in sent.request.headers, sent.request.path_url
    finally:
        glb.endGlobal()


def test_a_failed_start_closes_the_logged_in_session(node, wire):
    """The ping logs in, the probe fails: the engine calls no endGlobal, so the start closes the session itself."""
    wire.fail_probe = True
    glb = _unstarted(node, _token())

    with pytest.raises(ValueError, match='does not exist or this login cannot use it'):
        glb.beginGlobal()

    assert any(sent.request.path_url.endswith('/_api/cursor') for sent in wire.sent), 'the probe was not sent'
    assert wire.sessions
    for session in wire.sessions:
        assert session in wire.closed
    assert glb.client is None and glb.db is None


def test_a_failed_start_says_what_to_fix_in_one_sentence_and_logs_the_kind_only(node, wire, monkeypatch):
    """The probe is refused: the start's error names the Database to fix, unchained; the log names the kind and status."""
    logged = []
    monkeypatch.setattr(node, 'error', lambda message, *a, **kw: logged.append(str(message)))
    wire.fail_probe = True
    glb = _unstarted(node, _token())

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('ArangoDB: the database ') and "check the node's Database" in said, said
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True
    assert logged and all('(HTTP 404, error 1203)' in line for line in logged), logged
    # Neither names the endpoint nor quotes the server's answer
    for text in (said, *logged):
        assert 'http' not in text.lower().replace('(http 404, error 1203)', ''), text


@pytest.mark.parametrize(
    ('ping_status', 'sentence', 'older_kind'),
    [
        # A refused token (401, error 11): python-arango before 8.4 tries to refresh it, which a token login
        # cannot (JWTRefreshError, no status), and its verify wraps that in ArangoClientError. From 8.4 on it
        # raises ServerConnectionError with the status, as for the other two
        (
            401,
            'ArangoDB refused the login: check the user and password, or the token',
            'ArangoClientError from JWTRefreshError',
        ),
        (403, 'ArangoDB refused the login: check the user and password, or the token', None),
        (404, "ArangoDB: the database '_system' does not exist or this login cannot use it", None),
    ],
    ids=['ping-401', 'ping-403', 'ping-404'],
)
def test_a_ping_the_server_refuses_names_the_setting_to_fix_not_the_endpoint(
    node, wire, monkeypatch, ping_status, sentence, older_kind
):
    """python-arango raises ServerConnectionError WITH the ping's status: the status decides the sentence."""
    logged = []
    monkeypatch.setattr(node, 'error', lambda message, *a, **kw: logged.append(str(message)))
    wire.ping_status = ping_status
    glb = _unstarted(node, _token())

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    assert str(raised.value).startswith(sentence), str(raised.value)
    assert 'could not be reached' not in str(raised.value)
    # The log names the kind, the status and ArangoDB's error number, and no host
    kinds = {f'ServerConnectionError (HTTP {ping_status}, error {_PING_ERRORS[ping_status]})', older_kind}
    assert len(logged) == 1 and logged[0].removeprefix('ArangoDB connection failed: ') in kinds, logged
    assert glb.client is None


def test_an_expired_token_says_so(node, wire):
    """The driver refuses an expired token before any request (JWTExpiredError, no status): its own sentence."""
    glb = _unstarted(node, _token(expired=True))

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    assert str(raised.value).startswith('ArangoDB: the token has expired'), str(raised.value)


def test_an_unreachable_server_is_unreachable_and_names_no_host(node, wire, monkeypatch):
    """A refused connection is a requests error python-arango does not wrap: caught, one sentence, no host or port."""
    logged = []
    monkeypatch.setattr(node, 'error', lambda message, *a, **kw: logged.append(str(message)))
    wire.unreachable = True
    glb = _unstarted(node, _token())

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    said = str(raised.value)
    assert said.startswith('ArangoDB: the server could not be reached'), said
    assert raised.value.__cause__ is None and raised.value.__suppress_context__ is True
    for text in (said, *logged):
        assert '127.0.0.1' not in text and 'port' not in text.lower(), text
    assert len(logged) == 1 and logged[0].startswith('ArangoDB connection failed: '), logged
