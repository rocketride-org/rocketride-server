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
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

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


def _ok_response() -> MagicMock:
    """A successful AQL response with one row."""
    resp = MagicMock()
    resp.json.return_value = {'status': 'OK', 'data': {'objects': [{'name': 'a'}], 'objectCount': 1}}
    return resp


def test_client_session_is_built_once_at_start_and_closed_at_end():
    """Two queries reuse the session beginGlobal opened; endGlobal closes it."""
    glb = _iglobal_module.IGlobal()
    glb.config = types.SimpleNamespace(url=' https://aql.example/ ', user='u', password='p')
    glb.beginGlobal()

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


def test_the_operators_outbound_ca_is_trusted_beside_the_system_store(tmp_path):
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
    glb = _iglobal_module.IGlobal()
    glb.config = types.SimpleNamespace(url='https://aql.example', user='u', password='p')
    try:
        glb.beginGlobal()
        adapter = glb.client._session.get_adapter('https://aql.example/')
        context = adapter.poolmanager.connection_pool_kw['ssl_context']
        held = [c for c in context.get_ca_certs() if dict(x[0] for x in c['subject']).get('commonName') == '127.0.0.1']
        assert held, "the operator's CA is not among the pool's roots"
    finally:
        set_current(None)
        glb.endGlobal()
