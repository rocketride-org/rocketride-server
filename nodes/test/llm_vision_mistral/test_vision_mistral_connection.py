# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral Vision node fetches its ``mistral`` connection once, in beginGlobal, and builds its client."""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral'

#: The key of the node's Mistral connection, as the stand-in server serves it
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []


class _Client:
    """Stand-in for the Mistral SDK client: records its arguments and its close (it leaves its context)."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        # The configuration the node turns the SDK's telemetry off on
        self.sdk_configuration = SimpleNamespace()
        BUILT.append(self)

    def __exit__(self, *_):
        self.closed = True


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_vision_mistral_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.mistral_vision'), 'Mistral', _Client)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='image_vision_mistral', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'mistral': {'apikey': KEY}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == [('mistral', ())], 'one fetch, in beginGlobal'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]
    # The SDK's telemetry is off on the client the node built, whatever the environment says
    assert BUILT[0].sdk_configuration.telemetry is False

    glb.endGlobal()
    assert BUILT[0].closed, 'endGlobal closed the client'
    async_client = BUILT[0].kwargs['async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'the chat closed its own async client'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'mistral': {'apikey': KEY}})
    server.refuse('mistral', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.egress' not in source and 'egress_chat' not in source, path.name
