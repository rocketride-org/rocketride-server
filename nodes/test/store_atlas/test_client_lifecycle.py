# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Atlas node builds one MongoClient per caller at start and closes it at the end.

The node's own IGlobal and Store run; the server is rocketlib's stand-in,
serving the node's MongoDB Atlas connection, and the MongoClient is stood in,
spec'd on the installed pymongo, so no server is needed.
"""

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rocketlib.testing.credentials import StandInServer

from nodes.store_atlas.IGlobal import IGlobal


def _serve(monkeypatch, **fields) -> None:
    """Serve ``fields`` as the node's ``atlas`` connection (server is a read-only property, replaced on the class)."""
    monkeypatch.setattr(IGlobal, 'server', StandInServer({'atlas': fields}))


def test_one_client_serves_every_store_and_closes_at_the_end(monkeypatch):
    """BeginGlobal builds the client once from the connection string; every store opens on it; endGlobal closes it."""
    pymongo = pytest.importorskip('pymongo')

    # The driver's requirements are installed in the engine; the check that installs them is not run here
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_atlas.atlas')

    client = MagicMock(spec=pymongo.MongoClient)
    mongo_client = MagicMock(name='MongoClient', return_value=client)
    monkeypatch.setattr(driver, 'MongoClient', mongo_client)
    _serve(monkeypatch, host=' mongodb://u:p@cluster/ ')
    glb = IGlobal.__new__(IGlobal)
    glb.glb = SimpleNamespace(logicalType='rocketride.mongodb', connConfig={'database': 'db'})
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


def test_the_connections_ca_is_trusted_beside_the_machines_roots_and_its_file_removed_at_the_end(monkeypatch):
    """The connection's CA reaches pymongo as tlsCAFile beside the machine's roots; with none the client has no file."""
    import ssl
    from pathlib import Path

    from .._operator_ca import common_names, no_operator_ca, private_ca

    pymongo = pytest.importorskip('pymongo')
    no_operator_ca(monkeypatch)
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_atlas.atlas')
    mongo_client = MagicMock(name='MongoClient', return_value=MagicMock(spec=pymongo.MongoClient))
    monkeypatch.setattr(driver, 'MongoClient', mongo_client)
    uri = 'mongodb+srv://u:p@cluster0.abc12.mongodb.net/?retryWrites=true'
    glb = IGlobal.__new__(IGlobal)

    _serve(monkeypatch, host=uri, caCertificate=private_ca('MongoDB Atlas connection test CA'))
    glb.client = glb._build_client(None)
    path = mongo_client.call_args.kwargs['tlsCAFile']
    assert mongo_client.call_args.args == (uri,)
    # pymongo trusts the file in place of the machine's roots, so the file holds them with the CA
    assert 'MongoDB Atlas connection test CA' in common_names(ssl.create_default_context(cafile=path))
    glb.endGlobal()
    assert not Path(path).exists(), 'the CA file outlived the node'

    _serve(monkeypatch, host=uri)
    glb.client = glb._build_client(None)
    glb.endGlobal()
    mongo_client.assert_called_with(uri)


def test_the_servers_outbound_ca_is_trusted_without_a_ca_on_the_connection(monkeypatch):
    """With no CA on the connection the client trusts the operator's CA beside pymongo's roots."""
    import ssl
    from pathlib import Path

    from .._operator_ca import common_names, operator_ca

    pymongo = pytest.importorskip('pymongo')
    operator_ca(monkeypatch, 'Atlas test operator CA')
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_atlas.atlas')
    mongo_client = MagicMock(name='MongoClient', return_value=MagicMock(spec=pymongo.MongoClient))
    monkeypatch.setattr(driver, 'MongoClient', mongo_client)
    uri = 'mongodb+srv://u:p@cluster0.abc12.mongodb.net/?retryWrites=true'
    glb = IGlobal.__new__(IGlobal)

    _serve(monkeypatch, host=uri)
    glb.client = glb._build_client(None)
    path = mongo_client.call_args.kwargs.get('tlsCAFile')
    assert path, 'the client was built without the outbound CA'
    assert 'Atlas test operator CA' in common_names(ssl.create_default_context(cafile=path))
    glb.endGlobal()
    assert not Path(path).exists(), 'the CA file outlived the node'

    # The outbound CA never turns TLS on: a string that turns it off is connected as it says (pymongo refuses a
    # tlsCAFile beside tls=false), the last of a repeated tls option deciding as in pymongo (which warns of the
    # duplicate), its value percent-decoded
    for plain in (uri + '&tls=false', uri + '&tls=true&tls=false', uri + '&tls=%66alse'):
        _serve(monkeypatch, host=plain)
        glb.client = glb._build_client(None)
        glb.endGlobal()
        mongo_client.assert_called_with(plain)

    # tls and its older alias ssl set to values that disagree is a string pymongo itself refuses, whatever the node does
    from pymongo import uri_parser
    from pymongo.errors import InvalidURI

    with pytest.raises(InvalidURI, match='conflicting values'):
        uri_parser.parse_uri('mongodb://u:p@db.example.com:27017/?TLS=true&ssl=False')
