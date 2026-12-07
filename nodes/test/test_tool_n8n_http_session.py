# =============================================================================
# RocketRide Engine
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

"""tool_n8n opens one HTTP session per caller in beginGlobal, every call rides it, and endGlobal closes it.

Engine-free at the top level: the node is imported inside the test, and the HTTP session is a stand-in, so
nothing reaches the network.
"""

from __future__ import annotations

from types import SimpleNamespace


class _Response:
    """A JSON answer from n8n, to the API and the webhook alike."""

    status_code = 200
    ok = True
    reason = 'OK'
    text = ''
    content = b''
    headers = {'Content-Type': 'application/json'}

    def json(self):
        return {'data': []}


class _Jar:
    """A session's cookie jar stand-in: keeps the policy the node sets."""

    policy = None

    def set_policy(self, policy):
        self.policy = policy


class _Session:
    """A `requests.Session` stand-in that counts how many are built and records each call."""

    built: list = []

    def __init__(self):
        self.trust_env = True
        self.cookies = _Jar()
        self.calls = []
        self.closed = False
        _Session.built.append(self)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get('headers') or {}))
        return _Response()

    def get(self, url, **kwargs):
        return self.request('GET', url, **kwargs)

    def close(self):
        self.closed = True


def test_one_http_session_serves_every_call_and_endglobal_closes_it(monkeypatch):
    import importlib

    gmod = importlib.import_module('nodes.tool_n8n.IGlobal')
    imod = importlib.import_module('nodes.tool_n8n.IInstance')

    # The node's HTTP client module builds its sessions from this stand-in, never a real one
    _Session.built = []
    fake_requests = SimpleNamespace(Session=_Session, RequestException=type('RequestException', (Exception,), {}))
    monkeypatch.setattr(gmod.n8n_client, 'requests', fake_requests)

    # Start the caller: one session, nothing read from the environment
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(logicalType='tool_n8n', connConfig={'baseUrl': 'http://n8n.test:5678', 'apiKey': 'k'})
    glb.beginGlobal()
    assert len(_Session.built) == 1
    http = _Session.built[0]
    assert http.trust_env is False
    assert http.cookies.policy.allowed_domains() == ()  # no cookie carries from one call to the next

    # Two requests each trigger a webhook and list workflows; every call rides the one session
    for _ in range(2):
        inst = imod.IInstance.__new__(imod.IInstance)
        inst.IGlobal = glb
        inst.beginInstance()
        inst._call_options = SimpleNamespace(
            default_workflow='enrich',
            mode='sync',
            payload_mode='simple',
            sync_timeout=30,
            async_timeout=120,
            verify_tls=True,
            read_only=True,
        )
        assert inst.trigger_workflow({'workflow': 'enrich'})['success'] is True
        assert inst.list_workflows({})['success'] is True
    assert len(_Session.built) == 1
    assert [(method, url) for method, url, _h in http.calls] == [
        ('GET', 'http://n8n.test:5678/healthz'),
        ('POST', 'http://n8n.test:5678/webhook/enrich'),
        ('GET', 'http://n8n.test:5678/api/v1/workflows'),
    ] * 2

    # The API key rides the API calls only, never a webhook, as before
    for method, url, headers in http.calls:
        assert ('X-N8N-API-KEY' in headers) == ('/api/v1/' in url)

    # Ending the caller closes the session and lets it go
    glb.endGlobal()
    assert http.closed is True
    assert glb.http is None
