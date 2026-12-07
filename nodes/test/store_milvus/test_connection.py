# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_milvus reaches Milvus on the caller's own connection, holding no address or key of its own.

``beginGlobal`` is served the caller's ``milvus`` connection and builds ONE
pymilvus client from its fields: the URI it names and its token where it has
one. Every store that caller opens sends on that client, and ``endGlobal``
closes it.

The node's IGlobal is loaded with the store base and the driver stood in, so
these run without the engine, without pymilvus and without Milvus: what is
checked is which values reach the client, not what Milvus answers.
"""

import importlib.util
import sys
import types

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from rocketlib.testing.credentials import CredentialRefused

from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_milvus'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_milvus_under_test'

#: A connection as the server serves it, by short field names.
FIELDS = {'url': 'https://in03-abc.api.gcp-us-west1.zillizcloud.com', 'apikey': 'the-token'}


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_milvus/services.json does not parse'
    return service


class _StoreGlobalBase:
    """The store base as the node's IGlobal uses it: it fetches the caller's connection and builds one client."""

    CREDENTIAL_TYPE = ''
    began = ended = 0

    def beginGlobal(self):
        self.began += 1
        self.client = self._build_client(self.server.credentials(self.CREDENTIAL_TYPE))

    def endGlobal(self):
        self.ended += 1
        client, self.client = self.client, None
        if client is not None:
            client.close()


def _failure(error, token):
    """The driver's connect-failure text, as the node's own writes it: the token never in it."""
    return f'Failed to connect to Milvus ({type(error).__name__}): {str(error).replace(token, "<scrubbed>")}'


def _load_iglobal(monkeypatch):
    """
    Load the node's IGlobal with the store base and the driver stood in.

    Returns:
        ``(IGlobal, driver)``: the class, and the driver module holding the recorders.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    driver = types.ModuleType(f'{PACKAGE}.milvus')
    driver.MilvusClient = MagicMock(name='MilvusClient')
    driver.Store = MagicMock(name='Store')
    driver.DEFAULT_TIMEOUT = 60
    driver.connect_failure = _failure
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    for name, module in {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        PACKAGE: package,
        f'{PACKAGE}.milvus': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.IGlobal, driver


def _begun(monkeypatch, fields=None, refuse=None):
    """An IGlobal past ``beginGlobal`` on a connection the server served: ``(iglobal, driver, server)``."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, driver = _load_iglobal(monkeypatch)
    server = StandInServer({'milvus': dict(FIELDS if fields is None else fields)})
    if refuse is not None:
        server.refuse('milvus', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = server
    iglobal.beginGlobal()
    return iglobal, driver, server


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_milvus_credential():
    """The node names the milvus type; its key and address are the connection's."""
    assert _service()['credentials']['type'] == 'milvus'


# =============================================================================
# The client, from the connection the server served
# =============================================================================


def test_begin_global_fetches_the_connection_once_and_builds_one_client_from_its_fields():
    """The URI and the token reach pymilvus, and the client is the caller's one."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, server = _begun(monkeypatch)

        assert server.fetches == [('milvus', ())]
        assert driver.MilvusClient.call_count == 1
        sent = driver.MilvusClient.call_args.kwargs
        assert sent['uri'] == FIELDS['url']
        assert sent['token'] == FIELDS['apikey']
        assert sent['timeout'] == driver.DEFAULT_TIMEOUT
        assert iglobal.client is driver.MilvusClient.return_value


def test_a_connection_without_a_key_sends_an_empty_token():
    """A Milvus that takes no key: the client is built with no token, as the node did before connections."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, driver, _server = _begun(monkeypatch, fields={'url': FIELDS['url']})

        assert driver.MilvusClient.call_args.kwargs['token'] == ''


def test_a_client_that_will_not_open_fails_without_quoting_the_token():
    """The driver quotes its connection settings in its errors, so the node's own text replaces the token."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        IGlobal, driver = _load_iglobal(monkeypatch)
        driver.MilvusClient.side_effect = RuntimeError(f'Fail connecting to server, token={FIELDS["apikey"]}')
        from rocketlib.testing.credentials import StandInServer

        iglobal = object.__new__(IGlobal)
        iglobal.server = StandInServer({'milvus': dict(FIELDS)})

        with pytest.raises(Exception) as problem:
            iglobal.beginGlobal()

        assert FIELDS['apikey'] not in str(problem.value)
        assert '<scrubbed>' in str(problem.value)


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure, and its code is kept."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No Milvus connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


# =============================================================================
# The stores on it, and the end
# =============================================================================


def test_a_store_is_opened_on_the_callers_client():
    """The store sends on the IGlobal's client: it builds none of its own."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _begun(monkeypatch)

        store = iglobal._open_store('milvus', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)

        assert store is driver.Store.return_value
        assert driver.Store.call_args.args[3] is iglobal.client


def test_end_global_closes_the_callers_client():
    """The client the caller's control opened is closed when it ends."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, _driver, _server = _begun(monkeypatch)
        client = iglobal.client

        iglobal.endGlobal()

        assert client.close.called
        assert iglobal.client is None
