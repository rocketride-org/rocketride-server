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

"""What tool_mem0's session carries through a redirect, read with the real library on 127.0.0.1.

``test_tools.py`` builds the node against a stand-in ``requests``, which is right for what it
reads -- that every request goes through the one session the start opened -- but a stand-in cannot
answer this: what a redirect carries is decided inside the real library, which prepares every
request with a cookie store of its own under the DEFAULT policy. So this file imports the node
with the real library and nothing stubbed but the engine's own base class, and talks to a loopback
server, nothing further.
"""

from __future__ import annotations

import importlib
import runpy
import sys
import types
from pathlib import Path

import requests  # noqa: F401  (real; imported first so nothing replaces it)

from .._redirect import real_no_cookie_session, redirect_server

_NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mem0'
_CLEARTEXT_PATH = _NODE_DIR.parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils' / 'cleartext.py'


def _real_iglobal():
    """Import ``tool_mem0.IGlobal`` against the real library, restoring ``sys.modules`` after.

    Only two things stand in: ``rocketlib``, which is the engine, and the one function the node
    reads out of ``ai.common.utils``, which is bound to the REAL helper from its own file -- a
    stand-in for it would carry a cookie through a redirect, which is the defect this reads for.
    """
    names = ('rocketlib', 'ai', 'ai.common', 'ai.common.utils', 'tool_mem0', 'tool_mem0.IGlobal')
    saved = {name: sys.modules.get(name) for name in names}
    try:
        rocketlib = types.ModuleType('rocketlib')
        rocketlib.IGlobalBase = type('IGlobalBase', (), {})
        sys.modules['rocketlib'] = rocketlib
        for name in ('ai', 'ai.common'):
            sys.modules[name] = types.ModuleType(name)
            sys.modules[name].__path__ = []
        utils = types.ModuleType('ai.common.utils')
        utils.no_cookie_session = real_no_cookie_session()
        utils.normalize_tool_input = lambda value, **kwargs: value
        # The real clear-text rule from its own file: the node's start reads it beside the session helper
        utils.refuse_key_in_clear = runpy.run_path(str(_CLEARTEXT_PATH))['refuse_key_in_clear']
        utils.refuse_url_userinfo = runpy.run_path(str(_CLEARTEXT_PATH))['refuse_url_userinfo']
        sys.modules['ai.common.utils'] = utils

        package = types.ModuleType('tool_mem0')
        package.__path__ = [str(_NODE_DIR)]
        sys.modules['tool_mem0'] = package
        sys.modules.pop('tool_mem0.IGlobal', None)
        return importlib.import_module('tool_mem0.IGlobal')
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


def test_a_cookie_set_on_a_redirect_does_not_reach_the_host_it_redirects_to():
    """A 302's cookie reaches neither the host the redirect names nor a later call.

    The session's own policy never covered the hop: a 302's ``Set-Cookie`` was extracted into the
    store the library prepares for that request, under its default policy, and sent on to the
    redirect's target, while the session's own store stayed empty -- so the store being empty,
    which ``test_tools.py`` reads, never said anything about the hop. This session holds every
    store it makes to the refusing policy.
    """
    module = _real_iglobal()
    glb = module.IGlobal()
    glb.config = types.SimpleNamespace(api_key='m0_test', base_url='https://api.mem0.ai/')
    glb.beginGlobal()
    session = glb.session
    try:
        with redirect_server() as (base, seen):
            assert session.get(base + '/login', timeout=5).status_code == 200
        assert seen == [('/login', None), ('/home', None)]
        assert len(session.cookies) == 0
    finally:
        glb.endGlobal()


def test_the_pools_context_trusts_the_operators_ca_beside_the_system_store(monkeypatch):
    """A self-hosted Mem0 behind the operator's CA is verified: the system store, with that CA beside it."""
    from .._operator_ca import common_names, operator_ca

    module = _real_iglobal()
    operator_ca(monkeypatch, 'Mem0 test operator CA')
    adapter = module._SystemTrustAdapter()
    try:
        assert 'Mem0 test operator CA' in common_names(adapter.poolmanager.connection_pool_kw['ssl_context'])
    finally:
        adapter.close()


def test_the_proxy_pools_take_the_same_trust_as_the_direct_ones(monkeypatch):
    """Through the operator's proxy the Mem0 server is verified as directly; an https proxy's hop too."""
    from .._operator_ca import common_names, operator_ca

    module = _real_iglobal()
    operator_ca(monkeypatch, 'Mem0 test operator CA')
    adapter = module._SystemTrustAdapter()
    try:
        plain = adapter.proxy_manager_for('http://proxy.corp.example:3128')
        assert 'Mem0 test operator CA' in common_names(plain.connection_pool_kw['ssl_context'])
        secure = adapter.proxy_manager_for('https://proxy.corp.example:8443')
        assert 'Mem0 test operator CA' in common_names(secure.proxy_ssl_context)
    finally:
        adapter.close()
