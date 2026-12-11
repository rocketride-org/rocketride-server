# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
graph_hydradb sends its connection's key over plain http:// only to a HydraDB on this machine.

Every request carries the connection's key as a Bearer header, readable by anyone on the path when the connection's
Custom endpoint is http://. The node refuses such an endpoint on another machine when the control starts, before its
httpx client is built; the refusal names the setting and never the key or the host. A HydraDB on this machine
(localhost, 127.0.0.1) and any https:// endpoint are reached as before. The connection's key is required, so there
is no connection without one to try. The control is begun on the test stand-in, its httpx client a stand-in, as the
connection tests begin it; nothing reaches a network.
"""

from __future__ import annotations

import pytest

from .test_graph_hydradb_connection import CONNECTION_KEY, _begun, _Client

#: A HydraDB deployment that is not this machine, which no refusal may name.
REMOTE_HOST = 'hydradb.remote.example'


def test_the_key_to_a_remote_http_endpoint_is_refused_before_a_client_is_built(monkeypatch):
    with pytest.raises(ValueError) as refused:
        _begun(monkeypatch, {'apikey': CONNECTION_KEY, 'customEndpoint': f'http://{REMOTE_HOST}/hydradb/'})
    message = str(refused.value)
    assert message.startswith('This HydraDB connection would send its API key in clear text')
    assert 'custom endpoint' in message
    assert CONNECTION_KEY not in message and REMOTE_HOST not in message
    assert _Client.built == []


@pytest.mark.parametrize('endpoint', ['http://localhost:8080/hydradb/', 'http://127.0.0.1:8080/hydradb/'])
def test_the_key_to_a_hydradb_on_this_machine_is_sent_over_http(monkeypatch, endpoint):
    iglobal, _server = _begun(monkeypatch, {'apikey': CONNECTION_KEY, 'customEndpoint': endpoint})
    (client,) = _Client.built
    assert client.kwargs['base_url'] == endpoint.rstrip('/')
    assert client.kwargs['headers'] == {'Authorization': f'Bearer {CONNECTION_KEY}'}
    iglobal.endGlobal()


def test_the_key_to_a_remote_https_endpoint_is_sent(monkeypatch):
    fields = {'apikey': CONNECTION_KEY, 'customEndpoint': f'https://{REMOTE_HOST}/hydradb/'}
    iglobal, _server = _begun(monkeypatch, fields)
    (client,) = _Client.built
    assert client.kwargs['base_url'] == f'https://{REMOTE_HOST}/hydradb'
    assert client.kwargs['headers'] == {'Authorization': f'Bearer {CONNECTION_KEY}'}
    iglobal.endGlobal()
