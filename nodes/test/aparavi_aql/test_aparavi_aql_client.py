# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Network-free tests for the aparavi_aql node's HTTP client lifecycle.

The client opens one HTTP session in ``IGlobal.beginGlobal``, every query of
the caller goes through it, and ``IGlobal.endGlobal`` closes it.
"""

from __future__ import annotations

import importlib
import ssl
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

_NODES_DIR = str(Path(__file__).resolve().parents[2] / 'src' / 'nodes')
if _NODES_DIR not in sys.path:
    sys.path.insert(0, _NODES_DIR)

# Stub rocketlib just long enough to import the node, then restore it
_saved_rocketlib = sys.modules.get('rocketlib')
_rocketlib = types.ModuleType('rocketlib')
_rocketlib.IGlobalBase = object
sys.modules['rocketlib'] = _rocketlib
try:
    _iglobal_module = importlib.import_module('aparavi_aql.IGlobal')
finally:
    if _saved_rocketlib is None:
        sys.modules.pop('rocketlib', None)
    else:
        sys.modules['rocketlib'] = _saved_rocketlib


#: The Aparavi connection the server hands the node in these tests
CONNECTION = {'url': 'https://aql.connection.example/', 'user': 'conn-user', 'password': ' conn pass '}


def _ok_response() -> MagicMock:
    """A successful AQL response with one row."""
    resp = MagicMock()
    resp.json.return_value = {'status': 'OK', 'data': {'objects': [{'name': 'a'}], 'objectCount': 1}}
    return resp


def _serve(monkeypatch, fields=None, *, refusal=None) -> list:
    """
    Serve the node its Aparavi connection.

    Args:
        monkeypatch: The test's monkeypatch.
        fields: The connection's fields (``CONNECTION`` when omitted).
        refusal: An exception the server raises instead of answering.

    Returns:
        The connection types the node asked for, in order.
    """
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return types.SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    monkeypatch.setattr(
        _iglobal_module.IGlobal, 'server', types.SimpleNamespace(credentials=credentials), raising=False
    )
    return asked


def _started(monkeypatch, url: str) -> object:
    """A control started on an Aparavi connection to ``url`` with the login ``u`` / ``p``."""
    _serve(monkeypatch, {'url': url, 'user': 'u', 'password': 'p'})
    glb = _iglobal_module.IGlobal()
    glb.config = types.SimpleNamespace(db_description='')
    glb.beginGlobal()
    return glb


def test_client_session_is_built_once_at_start_and_closed_at_end(monkeypatch):
    """Two queries reuse the session beginGlobal opened; endGlobal closes it."""
    glb = _started(monkeypatch, ' https://aql.example/ ')

    session = glb.client._session
    assert isinstance(session, requests.Session)
    assert session.trust_env is False
    assert session.auth == ('u', 'p')
    # A cookie a response sets is not kept, so nothing of one call reaches the next
    sent = requests.Request('GET', 'https://aql.example/server/api/v3/database/query').prepare()
    cookie = requests.cookies.create_cookie('sid', 'one-caller', domain='aql.example')
    session.cookies.set_cookie_if_ok(cookie, requests.cookies.MockRequest(sent))
    assert len(session.cookies) == 0

    with patch.object(session, 'post', return_value=_ok_response()) as post:
        assert glb.client.execute('SELECT name')['count'] == 1
        assert glb.client.execute('SELECT name')['count'] == 1
    assert post.call_count == 2
    assert all('auth' not in call.kwargs for call in post.call_args_list)
    assert glb.client._session is session

    with patch.object(session, 'close') as close:
        glb.endGlobal()
    close.assert_called_once_with()
    assert glb.client is None


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to(monkeypatch):
    """The hop is the half a session's own policy never covered, and this reads the real hop.

    ``requests`` prepares every request with a cookie store of its own under the DEFAULT policy,
    so a 302's ``Set-Cookie`` was extracted into THAT store and sent on to the host the redirect
    named, while the session's own store stayed empty -- which is why the store being empty
    afterwards, asserted above, never said anything about the hop. The session this node builds
    now holds every store it makes to the refusing policy.
    """
    from .._redirect import redirect_server

    glb = _started(monkeypatch, 'http://127.0.0.1:1/')
    session = glb.client._session
    try:
        with redirect_server() as (base, seen):
            assert session.get(base + '/login', timeout=5).status_code == 200
        assert seen == [('/login', None), ('/home', None)]
        assert len(session.cookies) == 0
    finally:
        glb.endGlobal()


def test_the_server_is_checked_against_the_system_trust_store(monkeypatch):
    """A customer's own server: every HTTPS pool gets the system's default context, and no CA bundle is loaded into it."""
    made = []
    default_context = ssl.create_default_context

    def recording(*args, **kwargs):
        made.append((args, kwargs))
        return default_context(*args, **kwargs)

    monkeypatch.setattr(ssl, 'create_default_context', recording)
    glb = _started(monkeypatch, 'https://aql.example')
    try:
        adapter = glb.client._session.get_adapter('https://aql.example/')
        context = adapter.poolmanager.connection_pool_kw['ssl_context']

        assert made == [((), {})]
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True

        # requests would point the pool at its bundled roots; the adapter keeps checking on and loads none
        conn = types.SimpleNamespace(cert_reqs=None, ca_certs=None, ca_cert_dir=None)
        adapter.cert_verify(conn, 'https://aql.example/server/api/v3/database/query', True, None)
        assert (conn.cert_reqs, conn.ca_certs, conn.ca_cert_dir) == ('CERT_REQUIRED', None, None)
    finally:
        glb.endGlobal()


def test_the_operators_outbound_ca_is_trusted_beside_the_system_store(monkeypatch, tmp_path):
    """An install behind a TLS-inspecting gateway names its CA once on the server; the pools trust it too."""
    import importlib.util

    # The outbound module the node's own client code holds (a test elsewhere in a run may have reloaded the
    # package), reached through the function the adapter calls
    outbound = _iglobal_module.AqlClient.__init__.__globals__['ssl_context'].__globals__
    Outbound, set_current = outbound['Outbound'], outbound['set_current']

    helper = (
        Path(__file__).resolve().parents[3]
        / 'packages'
        / 'ai'
        / 'tests'
        / 'ai'
        / 'common'
        / 'utils'
        / 'tls_test_server.py'
    )
    spec = importlib.util.spec_from_file_location('aql_test_tls_server', helper)
    tls = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tls)
    cert, _key = tls.make_cert(tmp_path)
    pem = Path(cert).read_text(encoding='ascii')
    set_current(Outbound(ca_pem=pem))
    glb = None
    try:
        glb = _started(monkeypatch, 'https://aql.example')
        adapter = glb.client._session.get_adapter('https://aql.example/')
        context = adapter.poolmanager.connection_pool_kw['ssl_context']
        held = [c for c in context.get_ca_certs() if dict(x[0] for x in c['subject']).get('commonName') == '127.0.0.1']
        assert held, "the operator's CA is not among the pool's roots"
    finally:
        set_current(None)
        if glb is not None:
            glb.endGlobal()


def _http_error(status: int, url: str) -> requests.HTTPError:
    """The error ``raise_for_status`` raises: its text quotes the whole URL."""
    response = requests.Response()
    response.status_code = status
    response.reason = 'Unauthorized'
    response.url = url
    return requests.HTTPError(f'{status} Client Error: Unauthorized for url: {url}', response=response)


@pytest.mark.parametrize(
    'raised, said',
    [
        (
            _http_error(401, 'https://aql.example/server/api/v3/database/query'),
            "Aparavi API answered HTTP 401: check the login and server of the node's Aparavi connection",
        ),
        (
            requests.ConnectionError(
                "HTTPSConnectionPool(host='aql.example', port=443): Max retries exceeded with url: "
                '/server/api/v3/database/query'
            ),
            "Aparavi API could not be reached (ConnectionError): check the server of the node's Aparavi connection",
        ),
    ],
    ids=['http-error', 'unreachable'],
)
def test_a_failed_query_names_the_connection_never_its_address(monkeypatch, raised, said):
    """The error text reaches the LLM in the retry prompt and the tool's result: it names the connection only."""
    glb = _started(monkeypatch, 'https://aql.example')
    try:
        with patch.object(glb.client._session, 'post', side_effect=raised):
            with pytest.raises(RuntimeError) as failed:
                glb.client.execute('SELECT name')
        assert 'aql.example' not in str(failed.value)
        assert str(failed.value) == said
    finally:
        glb.endGlobal()
