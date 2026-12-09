# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LlamaParse sends its connection's key over plain http:// only to a LlamaCloud on this machine.

Every request a parse makes carries the connection's key as a Bearer header, readable by anyone on the path when the
connection's Custom endpoint is http://. The node refuses such an endpoint on another machine when the control
starts, before it keeps the key for any client to be built from (``IGlobal.parser_for`` builds each configuration's
client from what the start keeps, and each request runs on a copy of one); the refusal names the setting and never
the key or the host. A LlamaCloud on this machine (localhost, 127.0.0.1) and any https:// endpoint are reached as
before. The connection's key is required, so there is no connection without one to try. The IGlobal is begun on the
test stand-in server, as the node's connection tests begin it; nothing reaches a network.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest
from rocketlib.testing.credentials import StandInServer

#: The key of the node's LlamaParse connection, which no refusal may quote.
_KEY = 'llx-SECRET-connection-key'  # gitleaks:allow (a fixture)

#: A LlamaCloud that is not this machine, which no refusal may name.
REMOTE_HOST = 'llama.remote.example'


@pytest.fixture
def iglobal_for(monkeypatch):
    """Build the node's IGlobal on a stand-in serving a ``llamaparse`` connection (``depends`` a no-op)."""
    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    # The parser first, as the node's other start tests import it: it loads the engine's metrics, which must not
    # first load inside beginGlobal
    importlib.import_module('nodes.llamaparse.parser')
    iglobal_class = importlib.import_module('nodes.llamaparse.IGlobal').IGlobal

    def build(fields):
        server = StandInServer({'llamaparse': fields})
        # ``server`` is a property of the engine's base class: the node's own class shadows it
        monkeypatch.setattr(iglobal_class, 'server', server)
        return iglobal_class()

    return build


def test_the_key_to_a_remote_http_endpoint_is_refused_before_the_start_keeps_it(iglobal_for):
    iglobal = iglobal_for({'apikey': _KEY, 'customEndpoint': f'http://{REMOTE_HOST}/'})
    with pytest.raises(ValueError) as refused:
        iglobal.beginGlobal()
    message = str(refused.value)
    assert message.startswith('This LlamaParse connection would send its API key in clear text')
    assert 'custom endpoint' in message
    assert _KEY not in message and REMOTE_HOST not in message
    # Nothing a client could be built from was kept
    assert getattr(iglobal, '_apikey', None) is None and getattr(iglobal, '_base_url', None) is None
    assert getattr(iglobal, '_parsers', None) is None


@pytest.mark.parametrize('endpoint', ['http://localhost:8080/', 'http://127.0.0.1:8080/'])
def test_the_key_to_a_llamacloud_on_this_machine_is_sent_over_http(iglobal_for, endpoint):
    iglobal = iglobal_for({'apikey': _KEY, 'customEndpoint': endpoint})
    iglobal.beginGlobal()
    assert (iglobal._apikey, iglobal._base_url) == (_KEY, endpoint.rstrip('/'))
    iglobal.endGlobal()


def test_the_key_to_a_remote_https_endpoint_is_sent(iglobal_for):
    iglobal = iglobal_for({'apikey': _KEY, 'customEndpoint': f'https://{REMOTE_HOST}/'})
    iglobal.beginGlobal()
    assert (iglobal._apikey, iglobal._base_url) == (_KEY, f'https://{REMOTE_HOST}')
    iglobal.endGlobal()
