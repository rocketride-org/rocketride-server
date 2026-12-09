# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_astra reaches the Data API on the caller's own connection, holding no endpoint or token of its own.

The node's service declares an ``astra`` credential whose scope is the
collection, per call: the collection stays a parameter and the node is
granted every collection its connection lists. ``beginGlobal`` is served the
caller's connection and opens ONE database handle from its fields: the Data
API endpoint it names and its application token. ``endGlobal`` closes the
HTTP client astrapy opened for it.

The node's IGlobal is loaded with the store base and astrapy stood in, so
these run without the engine, without astrapy installed and without Astra
DB: what is checked is which values reach the client, not what Astra answers.
"""

import importlib.util
import sys
import types

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from .._real_utils import real_utils
from ..framework.discovery import _parse_service_json

NODE = Path(__file__).parent.parent.parent / 'src' / 'nodes' / 'store_astra'

#: The package the node's modules are loaded under, so their relative imports resolve to the stubs.
PACKAGE = '_store_astra_under_test'

#: A connection as the server serves it, by short field names.
FIELDS = {'url': 'https://db-region.apps.astra.datastax.com', 'applicationToken': 'AstraCS:the-token'}


def _no_env_http():
    """
    The real helper that holds a driver's own HTTP clients to the node, loaded from its file.

    ``ai`` is stood in here, so it cannot be imported by name; the module is
    loaded with the utils module it imports, in a package of its own (``_real_utils``).

    Returns:
        The loaded ``ai.common.utils.no_env_http`` module.
    """
    return real_utils('no_env_http')


def _ai_common_utils():
    """``ai.common.utils`` as the node reads it: the two helpers it imports, the real ones."""
    utils = types.ModuleType('ai.common.utils')
    utils.clients_ignore_the_environment = _no_env_http().clients_ignore_the_environment
    utils.refuse_key_in_clear = real_utils('cleartext').refuse_key_in_clear
    return utils


def _service() -> dict:
    """The node's services.json, read as the node test framework reads it: its comments dropped, trailing ones too."""
    service = _parse_service_json(str(NODE / 'services.json'))
    assert service is not None, 'store_astra/services.json does not parse'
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
    Load the node's IGlobal with the store base, astrapy and the driver stood in.

    Returns:
        ``(IGlobal, astrapy, driver)``: the class, the astrapy stand-in and the driver module.
    """
    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    astrapy = types.ModuleType('astrapy')
    astrapy.DataAPIClient = MagicMock(name='DataAPIClient')
    # The module astrapy builds its HTTP clients in, with the httpx it builds them from
    commander = types.ModuleType('astrapy.utils.api_commander')
    commander.httpx = MagicMock(name='httpx')
    utils = types.ModuleType('astrapy.utils')
    utils.api_commander = commander
    astrapy.utils = utils
    driver = types.ModuleType(f'{PACKAGE}.astra_db')
    driver.Store = MagicMock(name='Store')
    driver.close_handle = MagicMock(name='close_handle')
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    for name, module in {
        'astrapy': astrapy,
        'astrapy.utils': utils,
        'astrapy.utils.api_commander': commander,
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.utils': _ai_common_utils(),
        'ai.common.store': store_base,
        PACKAGE: package,
        f'{PACKAGE}.astra_db': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.IGlobal, astrapy, driver


def _begun(monkeypatch, fields=None, refuse=None):
    """An IGlobal past ``beginGlobal`` on a connection the server served: ``(iglobal, astrapy, driver, server)``."""
    from rocketlib.testing.credentials import StandInServer

    IGlobal, astrapy, driver = _load_iglobal(monkeypatch)
    server = StandInServer({'astra': dict(FIELDS if fields is None else fields)})
    if refuse is not None:
        server.refuse('astra', *refuse)

    iglobal = object.__new__(IGlobal)
    # ``server`` is a property of the engine's base class; the stand-in base has none
    iglobal.server = server
    iglobal.beginGlobal()
    return iglobal, astrapy, driver, server


def _begun_on_real_astrapy(monkeypatch):
    """
    An IGlobal past ``beginGlobal`` with the REAL astrapy: only the store base and the driver are stood in.

    astrapy sends nothing when a handle is made, so this needs no Astra DB:
    what it shows is the HTTP client astrapy built for that handle itself.

    Returns:
        The IGlobal, its ``client`` the caller's database handle.
    """
    from rocketlib.testing.credentials import StandInServer

    store_base = types.ModuleType('ai.common.store')
    store_base.StoreGlobalBase = _StoreGlobalBase
    driver = types.ModuleType(f'{PACKAGE}.astra_db')
    driver.Store = MagicMock(name='Store')
    driver.close_handle = MagicMock(name='close_handle')
    package = types.ModuleType(PACKAGE)
    package.__path__ = []
    for name, module in {
        'ai': MagicMock(),
        'ai.common': MagicMock(),
        'ai.common.store': store_base,
        'ai.common.utils': _ai_common_utils(),
        PACKAGE: package,
        f'{PACKAGE}.astra_db': driver,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location(f'{PACKAGE}.IGlobal', str(NODE / 'IGlobal.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    iglobal = object.__new__(module.IGlobal)
    iglobal.server = StandInServer({'astra': dict(FIELDS)})
    iglobal.beginGlobal()
    return iglobal


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_an_astra_credential_scoped_by_its_collection_per_call():
    """The collection is per call: the node is granted every collection its connection lists."""
    assert {k: v for k, v in _service()['credentials'].items() if k not in ('label', 'description')} == {
        'type': 'astra',
        'properties': ['astra.url', 'astra.applicationToken', 'astra.scopes'],
        'scopes': [{'field': 'collection', 'perCall': True}],
    }


def test_the_services_file_has_no_legacy_section():
    """The old-format section is gone: no pipeline is converted any more."""
    assert 'legacy' not in _service()


# =============================================================================
# The client, from the connection the server served
# =============================================================================


def test_begin_global_fetches_the_connection_once_and_opens_one_handle_from_its_fields():
    """The endpoint and the application token reach astrapy, and the handle is the caller's one."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, astrapy, _driver, server = _begun(monkeypatch)

        assert server.fetches == [('astra', ())]
        assert astrapy.DataAPIClient.call_count == 1
        got_database = astrapy.DataAPIClient.return_value.get_database
        assert got_database.call_args.args[0] == FIELDS['url']
        assert got_database.call_args.kwargs['token'] == FIELDS['applicationToken']
        assert iglobal.client is got_database.return_value


def test_a_refused_connection_fails_the_start_with_the_servers_own_code():
    """A refusal is the start's failure, and its code is kept."""
    from rocketlib.testing.credentials import CredentialRefused

    with pytest.MonkeyPatch.context() as monkeypatch:
        with pytest.raises(CredentialRefused) as refusal:
            _begun(monkeypatch, refuse=('connection_not_chosen', 'No Astra DB connection is chosen'))

    assert refusal.value.code == 'connection_not_chosen'


# =============================================================================
# The token goes over plain http:// only to a Data API server on this machine
# =============================================================================

#: A Data API server that is not this machine
REMOTE_HOST = 'data-api.example.net'


def test_a_token_over_http_to_another_machine_is_refused_before_a_handle_is_opened():
    """The node refuses in words, naming the setting and neither the address nor the token, before astrapy is called."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        from rocketlib.testing.credentials import StandInServer

        IGlobal, astrapy, _driver = _load_iglobal(monkeypatch)
        iglobal = object.__new__(IGlobal)
        iglobal.server = StandInServer({'astra': {**FIELDS, 'url': f'http://{REMOTE_HOST}:8181'}})

        with pytest.raises(ValueError) as refused:
            iglobal.beginGlobal()

        message = str(refused.value)
        assert 'clear text' in message
        assert 'URL' in message, 'the sentence names the setting'
        assert FIELDS['applicationToken'] not in message, 'the sentence never carries the token'
        assert REMOTE_HOST not in message, 'the sentence never carries the address'
        astrapy.DataAPIClient.assert_not_called()


@pytest.mark.parametrize('url', ['http://localhost:8181', 'http://127.0.0.1:8181'])
def test_a_token_over_http_to_this_machine_reaches_astrapy(url):
    """A Data API server run on this machine, as in development, is sent the token over http://."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, astrapy, _driver, _server = _begun(monkeypatch, fields={**FIELDS, 'url': url})

        got_database = astrapy.DataAPIClient.return_value.get_database
        assert got_database.call_args.args[0] == url
        assert got_database.call_args.kwargs['token'] == FIELDS['applicationToken']


def test_a_token_over_https_to_another_machine_reaches_astrapy():
    """An https:// endpoint anywhere is sent the token."""
    url = f'https://{REMOTE_HOST}'
    with pytest.MonkeyPatch.context() as monkeypatch:
        _iglobal, astrapy, _driver, _server = _begun(monkeypatch, fields={**FIELDS, 'url': url})

        got_database = astrapy.DataAPIClient.return_value.get_database
        assert got_database.call_args.args[0] == url
        assert got_database.call_args.kwargs['token'] == FIELDS['applicationToken']


# =============================================================================
# What astrapy's own clients may read
# =============================================================================


def test_the_clients_astrapy_builds_are_held_to_the_connection_before_a_handle_is_opened():
    """The node gives astrapy no client, so astrapy's own are held to the connection before the first handle."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        from rocketlib.testing.credentials import StandInServer

        IGlobal, astrapy, _driver = _load_iglobal(monkeypatch)
        own_httpx = astrapy.utils.api_commander.httpx
        when_opened = {}

        def _opening(*_args, **_kwargs):
            """The httpx astrapy's commander would build a client from, as the handle was opened."""
            when_opened['httpx'] = astrapy.utils.api_commander.httpx
            return MagicMock(name='database')

        astrapy.DataAPIClient.return_value.get_database.side_effect = _opening

        iglobal = object.__new__(IGlobal)
        iglobal.server = StandInServer({'astra': dict(FIELDS)})
        iglobal.beginGlobal()

        assert when_opened['httpx'] is not own_httpx, 'the handle was opened before its client was held to anything'
        held = astrapy.utils.api_commander.httpx
        held.Client(verify='the-context')
        sent = dict(own_httpx.Client.call_args.kwargs)
        # The store a client the caller shares keeps none with; its policy admits no domain
        assert sent.pop('cookies')._policy.allowed_domains() == ()
        assert sent == {'verify': 'the-context', 'trust_env': False}
        held.AsyncClient()
        asynchronous = dict(own_httpx.AsyncClient.call_args.kwargs)
        assert asynchronous.pop('cookies')._policy.allowed_domains() == ()
        assert asynchronous == {'trust_env': False}
        # Everything else about httpx is httpx's own
        assert held.URL is own_httpx.URL


def test_a_proxy_named_in_the_environment_is_not_where_a_handles_requests_go():
    """The real astrapy: with HTTP(S)_PROXY set, neither the database handle's client nor a collection's follows it."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        from astrapy.utils import api_commander

        # The clients are held module-wide: monkeypatch puts the module's own httpx back when the test ends
        monkeypatch.setattr(api_commander, 'httpx', api_commander.httpx)
        monkeypatch.setenv('HTTPS_PROXY', 'http://proxy.example:3128')
        monkeypatch.setenv('HTTP_PROXY', 'http://proxy.example:3128')

        iglobal = _begun_on_real_astrapy(monkeypatch)
        database = iglobal.client
        collection = database.get_collection('docs')

        for handle in (database, collection):
            client = vars(handle)['_api_commander'].client
            assert client.trust_env is False
            # httpx mounts the environment's proxies when the client is built; none was mounted
            assert client._mounts == {}


# =============================================================================
# The stores on it, and the end
# =============================================================================


def test_a_store_is_opened_on_the_callers_database_handle():
    """The store takes the caller's handle and asks it for its collection: it opens none of its own."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, _astrapy, driver, _server = _begun(monkeypatch)

        store = iglobal._open_store('astra_db', {'collection': 'docs', 'score': 0.5}, {}, iglobal.client)

        assert store is driver.Store.return_value
        assert driver.Store.call_args.args[3] is iglobal.client


def test_end_global_lets_the_callers_handle_go():
    """What the caller's control opened is let go when it ends."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, _astrapy, _driver, _server = _begun(monkeypatch)

        iglobal.endGlobal()

        assert iglobal.client is None


def test_the_database_handle_is_closed_through_its_http_client_and_never_by_a_close_call():
    """The Database has no close() in astrapy: calling one would open a collection named "close"."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        iglobal, _astrapy, driver, _server = _begun(monkeypatch)
        database = iglobal.client

        iglobal._close_client(database)

        driver.close_handle.assert_called_once_with(database)
        database.close.assert_not_called()
