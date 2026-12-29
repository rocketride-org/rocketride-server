# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Weaviate opens one client per caller when the pipeline starts, every store uses it, and endGlobal closes it.

The IGlobal opens the client in ``_build_client`` from the caller's Weaviate
connection; the stores two calls open on different collections the connection
lists both send on it, and ``endGlobal`` closes it once.
The client reads nothing from the engine's environment: httpx's ``trust_env``
is off and the gRPC channel turns off the proxy variables. The weaviate
library is a stand-in, so nothing reaches a server. Nothing from the engine is
imported at module scope.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

#: The node's driver module, loaded from its file over the stand-ins.
_DRIVER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_weaviate' / 'weaviate.py'

#: What the driver imports from the weaviate library, and gRPC, all stood in for.
_STUBBED = (
    'depends',
    'grpc',
    'weaviate',
    'weaviate.client',
    'weaviate.classes',
    'weaviate.classes.init',
    'weaviate.classes.query',
    'weaviate.classes.config',
    'weaviate.collections',
    'weaviate.collections.collection',
    'weaviate.util',
    'weaviate.exceptions',
)


class _Config(dict):
    """The control's resolved config as the IGlobal reads it: keys, the node's identity and its per-call parameters."""

    node = SimpleNamespace(provider='rocketride.weaviate')
    param_keys = frozenset({'collection', 'score'})


def _load(monkeypatch):
    """Load the driver over the stand-ins where the IGlobal imports it from (restored after); return the weaviate stand-in."""
    from unittest.mock import MagicMock

    for name in _STUBBED:
        monkeypatch.setitem(sys.modules, name, MagicMock(name=name))
    spec = importlib.util.spec_from_file_location('nodes.store_weaviate.weaviate', _DRIVER)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    monkeypatch.setitem(sys.modules, 'nodes.store_weaviate.weaviate', driver)
    return sys.modules['weaviate'], sys.modules['weaviate.classes.init']


def test_one_client_serves_every_store_and_end_global_closes_it(monkeypatch):
    from rocketlib.testing.credentials import StandInServer

    weaviate, init = _load(monkeypatch)
    base = importlib.import_module('nodes.store_weaviate.IGlobal').IGlobal
    served = StandInServer(
        {'weaviate': {'credentialMode': 'own', 'url': 'http://localhost/'}},
        scopes={'weaviate': {'collection': ['ONE', 'TWO']}},
    )

    class _Global(base):
        """The node's IGlobal with the control's config, server and endpoint the engine would give it."""

        config = _Config(score=0.5, collection='ONE', serverName='weaviate')
        # ``server`` is a read-only property of the engine's base: a class attribute shadows it
        server = served
        IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb = _Global()
    glb.beginGlobal()

    # Two calls on two collections: two stores, one client opened once
    first = glb.store_for({'collection': 'ONE', 'score': 0.5})
    second = glb.store_for({'collection': 'TWO', 'score': 0.5})
    assert first is not second
    assert weaviate.connect_to_local.call_count == 1
    assert served.fetches == ['weaviate']
    client = weaviate.connect_to_local.return_value
    assert first.client is client and second.client is client
    assert weaviate.connect_to_local.call_args.kwargs['host'] == 'localhost'

    # Nothing from the environment: httpx's trust_env off, gRPC's proxy variables off
    config = init.AdditionalConfig.call_args.kwargs
    assert config['trust_env'] is False
    assert ('grpc.enable_http_proxy', 0) in init.GrpcConfig.call_args.kwargs['channel_options']
    client.close.assert_not_called()

    glb.endGlobal()
    client.close.assert_called_once_with()
    assert glb.client is None


def test_grpc_trusts_certifis_roots_with_the_operators_ca_beside_them(monkeypatch):
    """The secure channel's roots are certifi's bundle, then the operator's CA when the install names one."""
    import certifi

    from ai.common.utils import outbound

    from .._operator_ca import private_ca

    _weaviate, _init = _load(monkeypatch)
    driver = sys.modules['nodes.store_weaviate.weaviate']
    ca = private_ca('Weaviate test operator CA')
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=ca))
    driver._additional_config()
    roots = sys.modules['grpc'].ssl_channel_credentials.call_args.kwargs['root_certificates'].decode('ascii')
    certifis = Path(certifi.where()).read_text(encoding='ascii').strip()
    # certifi's bundle first (its leading blank line aside), then the operator's CA
    assert roots.lstrip().startswith(certifis[:200]) and ca.strip() in roots
    # With none, certifi's roots alone
    monkeypatch.setattr(outbound, '_current', None)
    driver._additional_config()
    roots = sys.modules['grpc'].ssl_channel_credentials.call_args.kwargs['root_certificates'].decode('ascii')
    assert roots.strip() == certifis
