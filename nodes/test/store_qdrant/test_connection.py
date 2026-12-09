# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_qdrant reaches Qdrant on the caller's own connection, holding no address or key of its own.

The node's service declares a ``qdrant`` credential whose scope is the
collection, per call: the collection stays a parameter and the node is
granted every collection its connection lists. ``beginGlobal`` is served the
caller's connection and builds ONE Qdrant client from its fields; every store
that caller opens shares it, and ``endGlobal`` closes it.

The node's IGlobal is loaded with the store base and the driver stood in, so
these run without the engine and without Qdrant: what is checked is which
values reach the driver's client, not what Qdrant answers.
"""

import importlib.util
import sys
import types

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from .._operator_ca import certifi_names, common_names, no_operator_ca, operator_ca, private_ca
from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_qdrant'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_qdrant_under_test'

#: A connection as the server serves it: the Data plane's URL and the key, by their short names.
FIELDS = {'url': 'https://q.example:6333', 'apikey': 'the-key'}


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_qdrant/services.json does not parse'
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


def _load_iglobal(monkeypatch):
    """
    Load the node's IGlobal with the store base and the driver stood in.

    Returns:
        ``(IGlobal, driver)``: the class, and the driver module holding the recorders.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    # The node's warnings land in rocketlib.warned
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.warned = []
    rocketlib.warning = rocketlib.warned.append
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    driver = types.ModuleType(f'{PACKAGE}.qdrant')
    driver.QdrantClient = MagicMock(name='QdrantClient')
    driver.Store = MagicMock(name='Store')
    for name, module in {
        'rocketlib': rocketlib,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        PACKAGE: package,
        f'{PACKAGE}.qdrant': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    driver.module = module
    return module.IGlobal, driver


def _begun(monkeypatch, fields=None, refuse=None):
    """An IGlobal past ``beginGlobal`` on a connection the server served: ``(iglobal, driver, server)``."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, driver = _load_iglobal(monkeypatch)
    server = StandInServer({'qdrant': dict(FIELDS if fields is None else fields)})
    if refuse is not None:
        server.refuse('qdrant', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` and ``process`` are properties of the engine's base class; the stand-in base has neither
    iglobal.server = server
    iglobal.process = MagicMock(name='process')
    iglobal.beginGlobal()
    return iglobal, driver, server


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_qdrant_credential_scoped_by_its_collection_per_call():
    """The collection is per call: the node is granted every collection its connection lists."""
    assert {k: v for k, v in _service()['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'qdrant',
        'properties': ['qdrant.url', 'qdrant.apikey', 'qdrant.scopes', 'qdrant.caCertificate'],
        'scopes': [{'field': 'collection', 'perCall': True}],
    }


def test_the_node_holds_no_address_or_key_of_its_own():
    """A saved pipeline's host, port and key are dropped: they are the connection's now."""
    legacy = _service()['legacy']
    assert set(legacy['dropped']) >= {'host', 'port', 'apikey'}


# =============================================================================
# The client, from the connection the server served
# =============================================================================


def test_begin_global_fetches_the_connection_once_and_builds_one_client_from_its_fields():
    """The URL and the key reach the driver's client; the SDK's own version check stays off."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, server = _begun(monkeypatch)

    assert server.fetches == [('qdrant', ())]
    assert driver.QdrantClient.call_count == 1
    sent = driver.QdrantClient.call_args.kwargs
    assert sent['url'] == FIELDS['url']
    assert sent['api_key'] == FIELDS['apikey']
    assert sent['prefer_grpc'] is False
    assert iglobal.client is driver.QdrantClient.return_value


def test_the_client_follows_no_proxy_the_environment_names_and_takes_no_roots_from_it():
    """qdrant_client passes what it does not take itself to httpx, which otherwise reads both."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
        _iglobal, driver, _server = _begun(monkeypatch)

        assert driver.QdrantClient.call_args.kwargs['trust_env'] is False


def test_the_sdks_version_check_is_never_started_with_the_environments_proxy_set():
    """
    The version check would send the connection's key on a request the node does not build.

    qdrant_client starts it on a thread of its own unless told not to, and sends it with a bare
    ``httpx.get``: the environment's proxy and CA bundle apply there, and the api-key header goes
    with it. The node's arguments are handed to the real client, its thread run in line so a
    check that starts is seen, and ``httpx.get`` stood in: nothing may call it.
    """
    from http.cookiejar import CookieJar

    pytest.importorskip('qdrant_client.qdrant_remote')
    import httpx
    from qdrant_client import QdrantClient
    from qdrant_client import qdrant_remote

    with pytest.MonkeyPatch.context() as monkeypatch:
        for name in ('HTTPS_PROXY', 'HTTP_PROXY'):
            # An address nothing answers on: a request through it fails
            monkeypatch.setenv(name, 'http://127.0.0.1:9')
        for name in ('REQUESTS_CA_BUNDLE', 'SSL_CERT_FILE'):
            monkeypatch.setenv(name, str(Path(__file__).parent / 'no-such-bundle.pem'))
        gets = []
        monkeypatch.setattr(httpx, 'get', lambda *args, **kwargs: gets.append((args, kwargs)))

        class _InLine:
            """The SDK's Thread, run where it is started so a version check cannot outlive the test."""

            def __init__(self, target, args=(), daemon=None):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        monkeypatch.setattr(qdrant_remote, 'Thread', _InLine)
        _iglobal, driver, _server = _begun(monkeypatch)
        sent = dict(driver.QdrantClient.call_args.kwargs)

        assert sent.get('check_compatibility', True) is False
        # The stand-in module of the shared helpers gave a stand-in jar; the real client takes a real one
        sent['cookies'] = CookieJar()
        client = QdrantClient(**sent)
        try:
            assert gets == [], 'the version check sent a request'
        finally:
            client.close()


def test_a_connection_without_a_key_sends_none():
    """A Qdrant that takes no key: the client is built with none, not with an empty one."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, driver, _server = _begun(monkeypatch, fields={'url': FIELDS['url']})

        assert driver.QdrantClient.call_args.kwargs['api_key'] is None


def test_a_key_is_never_sent_in_clear_to_another_machine():
    """The SDK only warns about this; a key readable in transit is refused before the client is built."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(Exception) as problem:
            _begun(monkeypatch, fields={'url': 'http://qdrant.example:6333', 'apikey': FIELDS['apikey']})

    assert 'clear text' in str(problem.value)
    assert FIELDS['apikey'] not in str(problem.value)


def test_a_qdrant_on_this_machine_may_take_a_key_over_plain_http():
    """Nothing leaves the host, and this is how the node has always been run in development."""
    for url in ('http://localhost:6333', 'http://127.0.0.1:6333'):
        with pytest.MonkeyPatch.context() as monkeypatch:
            _iglobal, driver, _server = _begun(monkeypatch, fields={'url': url, 'apikey': FIELDS['apikey']})

            assert driver.QdrantClient.call_args.kwargs['api_key'] == FIELDS['apikey']


def test_a_keyless_connection_over_plain_http_is_left_alone():
    """There is no key to leak, so the node says nothing about the scheme."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, driver, _server = _begun(monkeypatch, fields={'url': 'http://qdrant.example:6333'})

        assert driver.QdrantClient.call_args.kwargs['api_key'] is None


def test_a_connection_naming_no_ca_is_verified_against_the_usual_roots():
    """Verification is never turned off: with no CA of its own, and none on the server, httpx's own default (certifi's)."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        no_operator_ca(monkeypatch)
        _iglobal, driver, _server = _begun(monkeypatch)

        kwargs = driver.QdrantClient.call_args.kwargs
        # No context is needed, so none is passed: httpx then verifies against certifi's roots
        assert 'verify' not in kwargs and kwargs['trust_env'] is False and 'proxy' not in kwargs


def test_the_client_goes_through_the_servers_outbound_proxy_trusting_its_ca():
    """With the server's outbound setting, qdrant_client hands httpx the operator's proxy and its CA."""
    from .._real_utils import real_utils

    with pytest.MonkeyPatch.context() as monkeypatch:
        outbound = real_utils('outbound')
        monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
        ca = private_ca('Qdrant test operator CA')
        monkeypatch.setattr(outbound, '_current', outbound.Outbound(proxy='http://proxy.corp.example:3128', ca_pem=ca))
        _iglobal, driver, _server = _begun(monkeypatch)

        kwargs = driver.QdrantClient.call_args.kwargs
        assert kwargs['trust_env'] is False and kwargs['proxy'] == 'http://proxy.corp.example:3128'
        assert common_names(kwargs['verify']) == [*certifi_names(), 'Qdrant test operator CA']


def test_the_servers_outbound_ca_and_the_connections_own_are_trusted_beside_the_usual_roots():
    """The server's CA (its outbound setting) and the connection's are added to the usual roots, never in their place."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        operator_ca(monkeypatch, 'Qdrant test operator CA')
        fields = {**FIELDS, 'caCertificate': private_ca('Qdrant test connection CA')}
        _iglobal, driver, _server = _begun(monkeypatch, fields=fields)

        trusted = common_names(driver.QdrantClient.call_args.kwargs['verify'])
        assert trusted == [*certifi_names(), 'Qdrant test operator CA', 'Qdrant test connection CA']


def test_the_servers_outbound_ca_is_trusted_for_a_connection_naming_none():
    """A Qdrant behind the operator's CA is reached with no CA on its connection."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        operator_ca(monkeypatch, 'Qdrant test operator CA')
        _iglobal, driver, _server = _begun(monkeypatch)

        trusted = common_names(driver.QdrantClient.call_args.kwargs['verify'])
        assert trusted == [*certifi_names(), 'Qdrant test operator CA']


def test_a_connections_own_ca_is_what_the_client_checks_against():
    """A CA the connection names is loaded into the client's trust, so a bad one is refused at the start, not ignored."""
    import ssl

    with pytest.MonkeyPatch.context() as monkeypatch:
        no_operator_ca(monkeypatch)
        bad = {**FIELDS, 'caCertificate': '-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n'}
        with pytest.raises(ssl.SSLError):
            _begun(monkeypatch, fields=bad)


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure: no client is built, and the refusal's code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No Qdrant connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


# =============================================================================
# The stores on it, and the end
# =============================================================================


def test_a_store_is_opened_on_the_callers_client():
    """The store sends on the IGlobal's client: it holds no client of its own."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _begun(monkeypatch)

        store = iglobal._open_store('qdrant', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)

        assert store is driver.Store.return_value
        assert driver.Store.call_args.args[3] is iglobal.client


def test_end_global_closes_the_callers_client():
    """The client the caller's control opened is closed when it ends."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, driver, _server = _begun(monkeypatch)
        client = iglobal.client

        iglobal.endGlobal()

        assert client.close.called
        assert iglobal.client is None


def test_a_connection_naming_its_ca_refuses_a_public_certificate_with_the_sentence(tmp_path):
    """The client the node builds trusts only the connection's CA (and the operator's): a public one is refused, in words."""
    import httpx

    from .._operator_ca import public_stand_in_server
    from .._real_utils import real_utils

    with pytest.MonkeyPatch.context() as monkeypatch:
        no_operator_ca(monkeypatch)
        url, server = public_stand_in_server(monkeypatch, tmp_path)
        try:
            for ca, reached in ((private_ca('Qdrant connection CA'), False), ('', True)):
                fields = {**FIELDS, 'url': url, **({'caCertificate': ca} if ca else {})}
                _, driver, _ = _begun(monkeypatch, fields=fields)
                kwargs = driver.QdrantClient.call_args.kwargs
                # The keywords qdrant_client hands its httpx client, as the node built them
                sent = {
                    name: kwargs[name] for name in ('trust_env', 'transport', 'verify', 'cookies') if name in kwargs
                }
                with httpx.Client(**sent) as client:
                    if reached:
                        assert client.get(url).status_code == 200
                    else:
                        with pytest.raises(httpx.ConnectError) as refused:
                            client.get(url)
                        assert str(refused.value) == real_utils('outbound').PINNED_REFUSAL
        finally:
            server.shutdown()
