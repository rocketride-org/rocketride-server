# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Hotdata sends its connection's key over plain http:// only to an API on this machine.

Every request carries the connection's key as a Bearer header, readable by anyone on the path when the connection's
Custom endpoint is http://. The node refuses such an endpoint on another machine when the control starts, before the
client holding the key is built; the refusal names the setting and never the key or the host. An API on this machine
(localhost, 127.0.0.1) and any https:// endpoint are reached as before. The connection's key is required, so there
is no connection without one to try. The IGlobal is begun on the test stand-in server, as the node's other tests
begin it; nothing reaches a network.
"""

from __future__ import annotations

import pytest

from ..test_db_hotdata import _KEY, _begun, _server

#: A Hotdata API that is not this machine, which no refusal may name.
REMOTE_HOST = 'hotdata.remote.example'


def test_the_key_to_a_remote_http_endpoint_is_refused_before_a_client_is_built():
    server = _server(customEndpoint=f'http://{REMOTE_HOST}/')
    with pytest.raises(ValueError) as refused:
        _begun(server=server)
    message = str(refused.value)
    assert message.startswith('This Hotdata connection would send its API key in clear text')
    assert 'custom endpoint' in message
    assert _KEY not in message and REMOTE_HOST not in message
    # The connection was fetched once, and the start ended there
    assert server.fetches == [('hotdata', ())]


@pytest.mark.parametrize('endpoint', ['http://localhost:8080/', 'http://127.0.0.1:8080/'])
def test_the_key_to_an_api_on_this_machine_is_sent_over_http(endpoint):
    g = _begun(server=_server(customEndpoint=endpoint))
    try:
        api = g.client.http
        assert str(api.base_url) == endpoint.rstrip('/')
        assert api.headers['authorization'] == f'Bearer {_KEY}'
    finally:
        g.endGlobal()


def test_the_key_to_a_remote_https_endpoint_is_sent():
    g = _begun(server=_server(customEndpoint=f'https://{REMOTE_HOST}/'))
    try:
        api = g.client.http
        assert str(api.base_url) == f'https://{REMOTE_HOST}'
        assert api.headers['authorization'] == f'Bearer {_KEY}'
    finally:
        g.endGlobal()
