# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Accessibility Describe node fetches its ``google`` connection (API key mode) once, in beginGlobal, and builds its
client.
"""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'accessibility_describe'

#: The Gemini API key of the node's Google connection, as the stand-in server serves it
KEY = 'AIza-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []


class _Aio:
    """Stand-in for the client's async side (``Client.aio``), which closes on its own: records its close."""

    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


class _Client:
    """Stand-in for google-genai's Client: records its arguments and its close, and that of its async side."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.aio = _Aio()
        BUILT.append(self)

    def close(self):
        self.closed = True


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_accessibility_describe_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(
        importlib.import_module(f'{package}.accessibility_vision'), 'genai', SimpleNamespace(Client=_Client)
    )
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='describe_1', name='describe_1', logicalType='rocketride.accessibility_describe', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['google'], 'one fetch, in beginGlobal'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]

    glb.endGlobal()
    assert BUILT[0].closed, 'endGlobal closed the client'
    assert BUILT[0].aio.closed, 'and its async side, which the client does not close with itself'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': '*'}})
    server.refuse('google', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    """Nothing of the egress proxy; from ``egress_chat`` only the provider-message sanitizer."""
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source, path.name
        named = [line.strip() for line in source.splitlines() if 'egress_chat' in line]
        assert all(line == 'from ai.common.egress_chat import sanitize_provider_message' for line in named), path.name
