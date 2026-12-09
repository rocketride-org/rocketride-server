# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The xtrace_memory node sends its connection's key over plain http:// only to an xTrace on this machine.

``IGlobal.beginGlobal`` refuses, in words, a custom endpoint that is http:// to another machine before it builds the
client that holds the key. No server, no live xTrace: the connection comes from a stand-in server and no request is
made. The key is required by the connection, so there is no keyless case to allow.
"""

from __future__ import annotations

import importlib
import types

import httpx
import pytest

from rocketlib.testing.credentials import StandInServer

_LOGICAL_TYPE = 'tool_xtrace_memory'

#: The key and org id of the node's xTrace connection, as the stand-in server serves them
_KEY = 'xtk_test_connection_key'  # gitleaks:allow
_ORG = 'org_test'

_REMOTE_HOST = 'xtrace.example.com'

IGlobalMod = importlib.import_module('nodes.tool_xtrace_memory.IGlobal')
IGlobal = IGlobalMod.IGlobal


def _control(monkeypatch, endpoint):
    """A control whose xtrace connection has ``endpoint`` as its custom endpoint (beginGlobal not yet run)."""
    server = StandInServer({'xtrace': {'apikey': _KEY, 'orgId': _ORG, 'customEndpoint': endpoint}})
    # ``server`` is a property of the engine's base class: the node's own class shadows it
    monkeypatch.setattr(IGlobal, 'server', server)
    glb = IGlobal()
    glb.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'user_id': 'alice'})
    return glb


def _started(monkeypatch, endpoint):
    """A started control whose xtrace connection has ``endpoint`` as its custom endpoint."""
    glb = _control(monkeypatch, endpoint)
    glb.beginGlobal()
    return glb


@pytest.mark.parametrize('endpoint', [f'http://{_REMOTE_HOST}:8080', 'http://0.0.0.0:8080'])
def test_the_key_over_http_to_another_machine_is_refused_before_a_client_holds_it(monkeypatch, endpoint):
    glb = _control(monkeypatch, endpoint)
    with pytest.raises(ValueError) as caught:
        glb.beginGlobal()

    message = str(caught.value)
    assert 'clear text' in message
    assert 'custom endpoint' in message
    assert _KEY not in message and _ORG not in message
    assert _REMOTE_HOST not in message and '0.0.0.0' not in message
    assert glb.client is None


@pytest.mark.parametrize('endpoint', ['http://localhost:8080', 'http://127.0.0.1:8080', 'http://[::1]:8080'])
def test_the_key_over_http_to_this_machine_is_sent(monkeypatch, endpoint):
    """An xTrace on this machine (an emulator in development) still gets the key over http://."""
    glb = _started(monkeypatch, endpoint)
    try:
        assert isinstance(glb.client, httpx.Client)
        assert str(glb.client.base_url).rstrip('/') == endpoint
        assert (glb.client.headers['x-api-key'], glb.client.headers['x-org-id']) == (_KEY, _ORG)
    finally:
        glb.endGlobal()


def test_the_key_over_https_to_another_machine_is_sent(monkeypatch):
    glb = _started(monkeypatch, f'https://{_REMOTE_HOST}')
    try:
        assert str(glb.client.base_url).rstrip('/') == f'https://{_REMOTE_HOST}'
        assert glb.client.headers['x-api-key'] == _KEY
    finally:
        glb.endGlobal()
