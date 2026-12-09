# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A Milvus connection's CA certificate reaches pymilvus, and its file never outlives the caller's control.

pymilvus reads a CA from a file, again whenever it rebuilds its channel, so
the IGlobal writes the connection's CA to a file, hands pymilvus its path, and
removes the file when the control ends, or at once when the client fails to
open (a failed start never reaches ``endGlobal``). The IGlobal is loaded as
``test_connection`` loads it, with the shared TLS module loaded for real.
"""

import importlib.util
import os
import sys
import types

from pathlib import Path

import pytest

from rocketlib.testing.credentials import StandInServer

from .._operator_ca import private_ca
from .test_connection import FIELDS, _begun, _load_iglobal

#: The shared module that writes a connection's PEM text to a file.
TLS_FILE = Path(__file__).parents[3] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'database' / 'tls.py'

#: A connection with a CA certificate, as the server serves it.
CA_FIELDS = {**FIELDS, 'caCertificate': '-----BEGIN CERTIFICATE-----\nMIIBthe-private-ca\n-----END CERTIFICATE-----'}


@pytest.fixture
def written(monkeypatch):
    """The real ``ai.common.database.tls`` where the IGlobal's import finds it; the paths it writes are recorded."""
    spec = importlib.util.spec_from_file_location('ai.common.database.tls', str(TLS_FILE))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    paths = []
    pem_file = module.pem_file

    def recording(pem, prefix='rr-pg-'):
        paths.append(pem_file(pem, prefix=prefix))
        return paths[-1]

    monkeypatch.setattr(module, 'pem_file', recording)
    package = types.ModuleType('ai.common.database')
    package.__path__ = []
    package.tls = module
    monkeypatch.setitem(sys.modules, 'ai.common.database', package)
    monkeypatch.setitem(sys.modules, 'ai.common.database.tls', module)
    return paths


def _usual() -> str:
    """The usual roots (certifi's), as the trust file opens with them."""
    import certifi

    with open(certifi.where(), encoding='ascii') as roots:
        return roots.read().strip()


def test_the_ca_reaches_pymilvus_as_a_file_that_end_global_removes(written, monkeypatch):
    iglobal, driver, _server = _begun(monkeypatch, fields=CA_FIELDS)

    [path] = written
    assert driver.MilvusClient.call_args.kwargs['server_pem_path'] == path
    # gRPC trusts the file INSTEAD of its own roots: a connection naming a CA stays pinned to it, no public root
    with open(path, encoding='utf-8') as ca:
        assert ca.read() == CA_FIELDS['caCertificate'] + '\n'

    iglobal.endGlobal()

    assert not os.path.exists(path)


def test_the_ca_file_is_removed_when_the_client_fails_to_open(written, monkeypatch):
    IGlobal, driver = _load_iglobal(monkeypatch)
    driver.MilvusClient.side_effect = ConnectionError('the handshake failed')
    iglobal = object.__new__(IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = StandInServer({'milvus': dict(CA_FIELDS)})

    with pytest.raises(Exception, match='Failed to connect to Milvus'):
        iglobal.beginGlobal()

    [path] = written
    assert not os.path.exists(path)


def test_a_pinned_connection_trusts_its_ca_and_the_servers_outbound_ca_and_no_public_root(written, monkeypatch):
    # Pinned to the connection's CA, with the server's CA (its outbound setting) beside it and no public root
    ca = private_ca('Milvus test connection CA')
    iglobal, driver, _server = _begun(
        monkeypatch, fields={**FIELDS, 'caCertificate': ca}, operator='Milvus test operator CA'
    )

    [path] = written
    with open(path, encoding='utf-8') as trust:
        text = trust.read()
    operator = sys.modules['ai.common.utils.outbound'].current().ca_pem
    assert text == '\n'.join([operator.strip(), ca.strip()]) + '\n'
    iglobal.endGlobal()


def test_the_servers_outbound_ca_is_trusted_for_a_connection_naming_none(written, monkeypatch):
    # A Milvus behind the operator's CA is reached with no CA on its connection
    iglobal, driver, _server = _begun(monkeypatch, operator='Milvus test operator CA')

    [path] = written
    assert driver.MilvusClient.call_args.kwargs['server_pem_path'] == path
    operator = sys.modules['ai.common.utils.outbound'].current().ca_pem
    with open(path, encoding='utf-8') as trust:
        assert trust.read() == _usual() + '\n' + operator.strip() + '\n'
    iglobal.endGlobal()
    assert not os.path.exists(path)


def test_a_connection_with_no_ca_names_no_ca_file(monkeypatch):
    # No CA on the connection and none on the server: gRPC keeps its own roots, as before
    _iglobal, driver, _server = _begun(monkeypatch)

    assert 'server_pem_path' not in driver.MilvusClient.call_args.kwargs
