# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The sentence-transformers embedding node closes its model when it ends, and when its begin fails.

With a model server, the node's ``SentenceTransformer`` facade holds a connection
to it. Dropping the facade left that connection open, so ``endGlobal`` now
closes it, and a ``beginGlobal`` that fails after connecting closes it too (the
engine calls no ``endGlobal`` after a failed ``beginGlobal``). In process, the
facade holds a use of the shared local weights, which ``endGlobal`` releases as
before.

The node's IGlobal, its embedding module and the shared facade are the real
ones; only the model-server client (``ModelClient``) is replaced, and in process
only the loader's ``load`` (no weights are read).
"""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'embedding_transformer'

#: The model the tests' control names: its own, so no other test's shared copy is touched
MODEL = 'test-only/end-global-probe'

#: The facade module whose model-server client and loader the tests replace
FACADE = 'ai.common.models.transformers.sentence_transformers'


def _model_client(metadata=None, refuse=False):
    """
    A stand-in for the model-server client, counting the closes of each one built.

    Args:
        metadata: The metadata the server answers the load with.
        refuse: Whether the server refuses the load (after the client connected).

    Returns:
        The class; ``built`` lists every client it made.
    """

    class _ModelClient:
        built = []

        def __init__(self, address):
            self.address = address
            self.metadata = {}
            self.disconnects = 0
            type(self).built.append(self)

        def load_model(self, model_name, model_type, loader_options=None):
            if refuse:
                raise ConnectionError('Model load failed: no sentence_transformer loader')
            self.metadata = metadata

        def disconnect(self):
            self.disconnects += 1

    return _ModelClient


def _iglobal(monkeypatch, server_address, client_cls):
    """
    The node's IGlobal, loaded as a package of its own, over a control naming ``MODEL``.

    Args:
        monkeypatch: The test's monkeypatch.
        server_address: The ``--modelserver`` address the facade sees (None: in process).
        client_cls: The model-server client the facade builds.

    Returns:
        The IGlobal, not yet begun.
    """
    # The embedding module checks its requirements on import; nothing is installed here
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    facade = importlib.import_module(FACADE)
    monkeypatch.setattr(facade, 'get_model_server_address', lambda: server_address)
    monkeypatch.setattr(facade, 'ModelClient', client_cls)

    package = f'_embedding_transformer_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    glb = importlib.import_module(f'{package}.IGlobal').IGlobal()
    glb.glb = SimpleNamespace(
        controlId='c1', id='embedding_1', name='embedding_1', logicalType='rocketride.embedding_transformer',
        physicalType='python', capabilities=0, connConfig={'profile': 'custom', 'custom': {'model': MODEL}},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_model_server_end_global_disconnects_once(monkeypatch):
    client_cls = _model_client(metadata={'embedding_dimension': 4, 'max_seq_length': 128})
    glb = _iglobal(monkeypatch, 'ms:5590', client_cls)

    glb.beginGlobal()
    [client] = client_cls.built
    assert glb.embedding.getVectorSize() == 4
    assert client.disconnects == 0, 'the connection stays open while the node runs'

    glb.endGlobal()
    assert client.disconnects == 1, 'endGlobal closed the model-server connection'
    assert glb.embedding is None

    # A second end finds nothing left to close
    glb.endGlobal()
    assert client.disconnects == 1
    assert glb.embedding is None


def test_model_server_refused_load_disconnects(monkeypatch):
    client_cls = _model_client(refuse=True)
    glb = _iglobal(monkeypatch, 'ms:5590', client_cls)

    with pytest.raises(ConnectionError, match='no sentence_transformer loader'):
        glb.beginGlobal()

    # The connection the refused load opened is closed, and no module is kept
    [client] = client_cls.built
    assert client.disconnects == 1
    assert glb.embedding is None


def test_model_server_failure_after_load_disconnects(monkeypatch):
    # The server answers the load with no metadata, so reading the vector size fails after the load
    client_cls = _model_client(metadata=None)
    glb = _iglobal(monkeypatch, 'ms:5590', client_cls)

    with pytest.raises(AttributeError):
        glb.beginGlobal()

    [client] = client_cls.built
    assert client.disconnects == 1
    assert glb.embedding is None


def test_local_end_global_releases_the_shared_copy(monkeypatch):
    facade = importlib.import_module(FACADE)
    shared = importlib.import_module('ai.common.models.shared')
    # No idle hold: a released copy is dropped at once, so the release is visible and no timer outlives the test
    monkeypatch.setattr(shared, 'CONST_MODEL_IDLE_SECONDS', 0)

    def load(model_name, device=None, **kwargs):
        model = SimpleNamespace(get_sentence_embedding_dimension=lambda: 8, max_seq_length=256)
        return model, {'embedding_dimension': 8, 'max_seq_length': 256}, -1

    monkeypatch.setattr(facade.SentenceTransformerLoader, 'load', staticmethod(load))
    client_cls = _model_client()
    glb = _iglobal(monkeypatch, None, client_cls)
    before = set(shared.loaded_models())

    glb.beginGlobal()
    [key] = set(shared.loaded_models()) - before
    assert shared.loaded_models()[key] == 1, 'the node uses the shared copy'
    assert glb.embedding.getVectorSize() == 8

    glb.endGlobal()
    assert key not in shared.loaded_models(), 'endGlobal released the shared copy'
    assert glb.embedding is None
    assert client_cls.built == [], 'in process, no model-server client is built'
