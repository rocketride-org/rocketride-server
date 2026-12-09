# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Atlas node builds one MongoClient per caller at start and closes it at the end.

The node's own IGlobal and Store run; only the MongoClient is stood in, spec'd
on the installed pymongo, so no server is needed.
"""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from nodes.store_atlas.IGlobal import IGlobal


def test_one_client_serves_every_store_and_closes_at_the_end(monkeypatch):
    """BeginGlobal builds the client once from the connection string; every store opens on it; endGlobal closes it."""
    pymongo = pytest.importorskip('pymongo')

    # The driver's requirements are installed in the engine; the check that installs them is not run here
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_atlas.atlas')

    client = MagicMock(spec=pymongo.MongoClient)
    mongo_client = MagicMock(name='MongoClient', return_value=client)
    monkeypatch.setattr(driver, 'MongoClient', mongo_client)
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(
        logicalType='mongodb+srv', connConfig={'host': ' mongodb://u:p@cluster/ ', 'database': 'db'}
    )
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    glb.beginGlobal()
    one = glb.store_for({'database': 'db', 'collection': 'one', 'score': 0.5})
    two = glb.store_for({'database': 'db', 'collection': 'two', 'score': 0.5})
    glb.endGlobal()

    mongo_client.assert_called_once_with('mongodb://u:p@cluster/')
    assert isinstance(one, driver.Store) and isinstance(two, driver.Store)
    assert one.client is client and two.client is client
    assert [call.args for call in client.__getitem__.call_args_list] == [('db',), ('db',)]
    assert [call.args for call in client.__getitem__.return_value.__getitem__.call_args_list] == [('one',), ('two',)]
    assert not any('host' in vars(store) for store in (one, two))
    client.close.assert_called_once_with()
    assert glb.client is None
