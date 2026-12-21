# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Exa search node fetches its ``exa`` connection once, in beginGlobal, and builds its client from the key."""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'search_exa'

#: The key of the node's Exa connection, as the stand-in server serves it
KEY = 'exa-test-connection-key'  # gitleaks:allow


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_search_exa_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='search_1', name='search_1', logicalType='rocketride.search_exa', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'exa': {'apikey': KEY}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    client = glb.search._client
    assert server.fetches == [('exa', ())], 'one fetch, in beginGlobal'
    assert client.headers['x-api-key'] == KEY
    assert str(client.base_url).rstrip('/') == 'https://api.exa.ai'

    glb.endGlobal()
    assert client.is_closed, 'endGlobal closed the client'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'exa': {'apikey': KEY}})
    server.refuse('exa', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert glb.search is None


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name
