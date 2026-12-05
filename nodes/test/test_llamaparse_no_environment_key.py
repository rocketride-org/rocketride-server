# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""llamaparse sends the node's API key and refuses a blank one, never LLAMA_CLOUD_API_KEY (R424).

``LlamaParse`` given no key reads LLAMA_CLOUD_API_KEY from the environment, so
the IGlobal refuses a blank key in the node's words before any client is built,
and a set key is the one the client gets. The LlamaParse SDK is a stand-in that
records its constructor arguments; no request leaves the process.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest

from .framework.controls import control_config

#: The component id ``control_config`` gives the node.
NODE_ID = 'node_1'


class _FakeLlamaParse:
    """Stands in for llama_parse.LlamaParse: records every client built and its arguments."""

    #: Every client built, in order.
    built: list = []

    def __init__(self, **kwargs):
        """Keep the constructor arguments."""
        self.kwargs = kwargs
        type(self).built.append(self)


def _stub_module(name, **attributes):
    """A stand-in module carrying the given attributes."""
    module = ModuleType(name)
    for key, value in attributes.items():
        setattr(module, key, value)
    return module


@pytest.fixture
def node(monkeypatch):
    """The node's modules imported fresh over a stand-in SDK and install, with LLAMA_CLOUD_* set."""
    # Step 1: what the environment offers in place of the node's key and endpoint
    monkeypatch.setenv('LLAMA_CLOUD_API_KEY', 'llx-from-environment')
    monkeypatch.setenv('LLAMA_CLOUD_BASE_URL', 'https://base-url-from-environment.example')

    # Step 2: the install and the SDK are stand-ins, and the node is imported fresh over them
    monkeypatch.setitem(sys.modules, 'depends', _stub_module('depends', depends=lambda *args, **kwargs: None))
    monkeypatch.setitem(sys.modules, 'llama_parse', _stub_module('llama_parse', LlamaParse=_FakeLlamaParse))
    for name in ('nodes.llamaparse.IGlobal', 'nodes.llamaparse.parser', 'nodes.llamaparse.IInstance'):
        monkeypatch.delitem(sys.modules, name, raising=False)
    _FakeLlamaParse.built = []
    return importlib.import_module('nodes.llamaparse.IGlobal')


def _begun(module, api_key):
    """An IGlobal over the engine-resolved config with ``api_key``, begun."""
    glb = module.IGlobal()
    glb._config_restricted = control_config('llamaparse', {'api_key': api_key})
    glb.beginGlobal()
    return glb


@pytest.mark.parametrize('api_key', ['   ', '\t'])
def test_a_blank_key_is_refused_before_any_client(node, api_key):
    """A key blank after strip stops the node in our words; the environment's key is never tried."""
    with pytest.raises(ValueError) as refused:
        _begun(node, api_key)

    assert str(refused.value) == "LlamaParse: no API key: set the node's API key."
    assert 'LLAMA_CLOUD' not in str(refused.value)
    assert _FakeLlamaParse.built == []


def test_the_nodes_key_is_the_one_the_client_gets(node):
    """The happy path: a set key reaches LlamaParse as given, the environment's ignored."""
    glb = _begun(node, 'node-key')
    instance = importlib.import_module('nodes.llamaparse.IInstance').IInstance()
    instance.IGlobal = glb
    instance._caller = {'userId': 'user-a', 'orgId': 'org-a', 'params': {NODE_ID: {}}}

    instance._parser()

    (client,) = _FakeLlamaParse.built
    assert client.kwargs['api_key'] == 'node-key'
    glb.endGlobal()
