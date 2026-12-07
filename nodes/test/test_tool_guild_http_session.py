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

"""tool_guild opens one HTTP session per caller in beginGlobal, every call rides it, and endGlobal closes it.

Engine-free at the top level: the node is imported inside the test, and the HTTP session is a stand-in, so
nothing reaches the network.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

_NODES_SRC = Path(__file__).resolve().parents[1] / 'src'


class _Response:
    """A finished Guild session, as GET /api/sessions/{id} answers it."""

    status_code = 200
    ok = True
    headers: dict = {}
    reason = 'OK'

    def json(self):
        return {'id': 'sess-1', 'root_task': {'status': 'DONE'}}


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
        self.auth = None
        self.calls = []
        self.closed = False
        _Session.built.append(self)

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return _Response()

    def close(self):
        self.closed = True


def test_one_http_session_serves_every_call_and_endglobal_closes_it(monkeypatch):
    import importlib

    monkeypatch.syspath_prepend(str(_NODES_SRC))
    gmod = importlib.import_module('nodes.tool_guild.IGlobal')
    imod = importlib.import_module('nodes.tool_guild.IInstance')

    # The node's HTTP client module builds its sessions from this stand-in, never a real one
    _Session.built = []
    fake_requests = SimpleNamespace(Session=_Session, RequestException=type('RequestException', (Exception,), {}))
    monkeypatch.setattr(gmod.guild_client, 'requests', fake_requests)

    # Start the caller: one session, Basic auth from the config, nothing read from the environment
    glb = gmod.IGlobal()
    glb.glb = SimpleNamespace(
        logicalType='tool_guild',
        connConfig={'apiKeyId': 'kid', 'apiKeySecret': 'ksec', 'owner': 'acme', 'workspace': 'ws'},
    )
    glb.beginGlobal()
    assert len(_Session.built) == 1
    http = _Session.built[0]
    assert http.auth == ('kid', 'ksec')
    assert http.trust_env is False
    assert http.cookies.policy.allowed_domains() == ()  # no cookie carries from one call to the next

    # Two tool calls on two requests ride the same session; none builds another
    class _Instance(imod.IInstance):
        settings = SimpleNamespace(verifyTls=True)

    for session_id in ('sess-1', 'sess-2'):
        inst = _Instance.__new__(_Instance)
        inst.IGlobal = glb
        assert inst.get_session({'session_id': session_id})['status'] == 'completed'
    assert len(_Session.built) == 1
    assert [url for _m, url, _k in http.calls] == [
        'https://app.guild.ai/api/sessions/sess-1',
        'https://app.guild.ai/api/sessions/sess-2',
    ]

    # Ending the caller closes the session and lets it go
    glb.endGlobal()
    assert http.closed is True
    assert glb.http is None
