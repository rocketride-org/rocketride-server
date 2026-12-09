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

from types import SimpleNamespace

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from .._operator_ca import no_operator_ca, operator_ca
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
    """Stands in for the driver's formatter while the IGlobal is loaded; the real one is tested below."""
    return f'Failed to connect to Milvus ({type(error).__name__}): {str(error).replace(token, "<scrubbed>")}'


def _production_formatter(monkeypatch):
    """The driver's own ``connect_failure``, loaded from its file with the heavy imports stood in.

    The redaction contract is the node's, so it is checked against the
    function the node ships rather than a stand-in: a token must not reach a
    message a person reads, in any of the forms pymilvus puts it in.
    """
    for name in ('depends', 'numpy', 'pymilvus', 'engLib', 'ai', 'ai.common', 'ai.common.schema'):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    store = types.ModuleType('ai.common.store')
    store.DocumentStoreBase = object
    store.CONTROL_OBJECT_ID = 'control'
    monkeypatch.setitem(sys.modules, 'ai.common.store', store)
    spec = importlib.util.spec_from_file_location('_milvus_driver_under_test', str(NODE / 'milvus.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.connect_failure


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
    # The outbound helper the IGlobal imports: the real one, with no server CA (_begun sets one when asked)
    no_operator_ca(monkeypatch)
    return module.IGlobal, driver


def _begun(monkeypatch, fields=None, refuse=None, operator=''):
    """An IGlobal past ``beginGlobal`` on a connection the server served: ``(iglobal, driver, server)``."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, driver = _load_iglobal(monkeypatch)
    if operator:
        # The server's outbound CA, by this common name
        operator_ca(monkeypatch, operator)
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


def test_the_channel_follows_no_proxy_the_environment_names():
    """The channel turns off what gRPC otherwise reads: grpc_proxy, https_proxy and http_proxy."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
        _iglobal, driver, _server = _begun(monkeypatch)

        assert driver.MilvusClient.call_args.kwargs['grpc_options'] == {'grpc.enable_http_proxy': 0}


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
    from rocketlib.testing.credentials import CredentialRefused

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


# =============================================================================
# The formatter the node ships: a token never reaches a message a person reads
# =============================================================================


def test_the_production_formatter_keeps_the_token_out_of_a_plain_failure():
    with pytest.MonkeyPatch.context() as monkeypatch:
        connect_failure = _production_formatter(monkeypatch)

        said = connect_failure(RuntimeError(f'Fail connecting to server, token={FIELDS["apikey"]}'), FIELDS['apikey'])

    assert FIELDS['apikey'] not in said
    assert '<scrubbed>' in said and 'Failed to connect to Milvus' in said


def test_the_production_formatter_keeps_the_token_out_in_the_form_pymilvus_sends_it():
    """The SDK sends base64(token) as its authorization header, and quotes what it sent."""
    import base64

    token = FIELDS['apikey']
    sent = base64.b64encode(token.encode('utf-8')).decode('ascii')
    with pytest.MonkeyPatch.context() as monkeypatch:
        connect_failure = _production_formatter(monkeypatch)

        said = connect_failure(RuntimeError(f'UNAUTHENTICATED: authorization={sent}'), token)

    assert sent not in said and token not in said
    assert '<scrubbed>' in said


def test_the_production_formatter_reads_the_grpc_error_in_the_chain():
    """The SDK wraps the error that says why: its status and details are what a person needs."""

    class _Rpc(Exception):
        def code(self):
            return SimpleNamespace(name='UNAVAILABLE')

        def details(self):
            return 'failed to connect to all addresses'

    wrapped = RuntimeError('Fail connecting to server')
    wrapped.__cause__ = _Rpc()
    with pytest.MonkeyPatch.context() as monkeypatch:
        connect_failure = _production_formatter(monkeypatch)

        said = connect_failure(wrapped, FIELDS['apikey'])

    assert 'UNAVAILABLE' in said and 'failed to connect to all addresses' in said
