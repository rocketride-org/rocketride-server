"""
Unit tests for ai.common.store.store_global_base.StoreGlobalBase and
ai.common.store.store_instance_base.StoreInstanceBase.

The base is an ABC with one abstract driver hook (``_open_store``). Tests use a
concrete ``_TestableGlobal`` that supplies a fake store and drive the shared
lifecycle with a stubbed ``IEndpoint``/``glb``; a call's settings are the resolver's view with the call's
params overlaid, as ``IInstance.settings`` builds them. The config is the real
resolver's view of a converted definition registered with the engine: the
chroma node (its server and key a connection's, its tenant and database
configuration, no tool switches) and the RocketRide vector node (both tool
switches declared, off by default).

The behaviors pinned here are the ones a regression in this shared file could
silently break across all nine store nodes at once, including the lane
``store is None`` guards, which otherwise have no test.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from rocketlib.config import ConfigError

from ai.common.schema import Doc, DocMetadata
from ai.common.store.store_global_base import StoreGlobalBase
from rocketlib.credentials import CredentialRefused
from ai.common.store.store_instance_base import NO_STORE_MESSAGE, StoreInstanceBase


# ---------------------------------------------------------------------------
# Fakes / test subclasses
# ---------------------------------------------------------------------------


class _FakeStore:
    """Minimal stand-in for a DocumentStoreBase."""

    def __init__(self):
        self.host = 'Host'
        self.port = 5555
        self.collection = 'Coll'
        self.calls = []

    def dispatchSearch(self, instance, question):
        self.calls.append(('search', question))

    def addChunks(self, documents):
        self.calls.append(('add', documents))

    def render(self, objectId, callback):
        self.calls.append(('render', objectId))


class _TestableGlobal(StoreGlobalBase):
    """Concrete StoreGlobalBase: fake store, records what the hook received."""

    serverName = 'defaultname'

    def __init__(self, store):
        self._store_to_return = store
        self.opened = False
        self.opened_with = None

    def _open_store(self, logical_type, config, bag, client=None):
        self.opened = True
        self.opened_with = (logical_type, config, bag)
        self.opened_on = client
        return self._store_to_return


class _TestableInstance(StoreInstanceBase):
    """Concrete StoreInstanceBase with no per-driver overrides (the common case)."""


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _make(conn_config=None, logical_type='rocketride.chroma', cls=_TestableGlobal, store=None):
    """
    A global on the stored config ``conn_config`` of the converted node ``logical_type``.

    Chroma is the reference: a store whose collection is a per-call
    parameter and whose tenant and database are configuration (its server
    and key are its keyring connection's, as qdrant's and milvus's are).
    """
    g = cls(store=store if store is not None else _FakeStore())
    g.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={'bag': 1}))
    g.glb = SimpleNamespace(logicalType=logical_type, connConfig=dict(conn_config or {}))
    return g


# ---------------------------------------------------------------------------
# 1. beginGlobal opens nothing; store_for opens the driver on the call's settings
# ---------------------------------------------------------------------------


def _call(g, **params):
    """The settings of one call: the control's config with the call's params over it."""
    return g._resolved().overlay(params)


def test_begin_global_opens_no_store():
    """The collection is a parameter: nothing is opened before a call names one."""
    g = _make({})
    g.beginGlobal()
    assert g.opened is False
    assert len(g._stores) == 0


def test_store_for_hands_the_calls_settings_to_the_driver():
    """The hook receives the logical type, the call's settings (defaults applied, active branch flat) and the bag."""
    g = _make({'tenant': 't1', 'database': 'db1', 'collection': 'docs'})
    g.beginGlobal()

    store = g.store_for(_call(g))

    logical_type, config, bag = g.opened_with
    assert logical_type == 'rocketride.chroma'
    assert (config['tenant'], config['database'], config['collection']) == ('t1', 'db1', 'docs')
    assert 'apikey' not in config and 'host' not in config
    assert bag == {'bag': 1}
    assert store is g._store_to_return


class _CountingGlobal(_TestableGlobal):
    """Opens a new fake store per call of the hook, and counts them."""

    def _open_store(self, logical_type, config, bag, client=None):
        super()._open_store(logical_type, config, bag, client)
        store = _FakeStore()
        store.collection = config['collection']
        self.opened_count = getattr(self, 'opened_count', 0) + 1
        return store


def test_two_collections_on_one_control_without_rebuilding_the_global():
    """One control serves two calls that name two collections; a third call reuses the first store."""
    g = _make({}, cls=_CountingGlobal)
    g.beginGlobal()

    first = g.store_for(_call(g, collection='alpha'))
    second = g.store_for(_call(g, collection='beta'))
    again = g.store_for(_call(g, collection='alpha'))

    assert (first.collection, second.collection) == ('alpha', 'beta')
    assert again is first
    assert g.opened_count == 2


def test_the_tool_surface_settings_do_not_open_another_store():
    """The serverName setting only labels the tools: two calls that differ in it share one store."""
    g = _make({}, cls=_CountingGlobal)
    g.beginGlobal()

    first = g.store_for(_call(g, serverName='one'))
    second = g.store_for(_call(g, serverName='two'))

    assert first is second
    assert g.opened_count == 1


def test_the_store_cache_is_bounded():
    """Past STORE_CACHE_MAX collections the least recently used store is dropped and reopened on its next use."""
    from ai.common.store.store_global_base import STORE_CACHE_MAX

    g = _make({}, cls=_CountingGlobal)
    g.beginGlobal()
    for i in range(STORE_CACHE_MAX + 1):
        g.store_for(_call(g, collection=f'c{i}'))

    assert len(g._stores) == STORE_CACHE_MAX
    g.store_for(_call(g, collection='c0'))
    assert g.opened_count == STORE_CACHE_MAX + 2


@pytest.mark.parametrize('key', ['collection', 'score', 'serverName'])
def test_a_param_read_through_the_global_config_raises(key):
    """The IGlobal's view refuses a param: it is per call and lives in the instance's settings."""
    g = _make({})
    with pytest.raises(ConfigError):
        g.config[key]


def test_a_key_the_schema_does_not_declare_stops_the_start():
    """Resolving is validating: an unknown key is named and the driver never opens."""
    g = _make({'bogus': 1})
    with pytest.raises(ConfigError, match='bogus'):
        g.beginGlobal()
    assert g.opened is False


# ---------------------------------------------------------------------------
# 2. serverName is the call's: read by the tool mixin, not resolved at start
# ---------------------------------------------------------------------------


def _instance_on(g, **params):
    """An instance of one call on the control ``g``."""
    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = g
    inst._settings = _call(g, **params)
    return inst


def test_server_name_taken_from_the_call_when_present():
    """A non-blank serverName in the call's settings overrides the class default."""
    g = _make({})
    g.beginGlobal()
    assert _instance_on(g, serverName='custom')._vectordb_server_name() == 'custom'
    assert g.serverName == 'defaultname'


def test_a_blank_server_name_is_a_config_error():
    """The schema asks for a name (minLength 1) and has one to default to: a blank is refused, a null is the default."""
    with pytest.raises(ConfigError, match='"serverName" must be at least 1 characters'):
        _make({'serverName': ''}).beginGlobal()
    g = _make({'serverName': None})
    g.beginGlobal()
    assert _instance_on(g)._vectordb_server_name() == 'chroma'


def test_a_non_string_server_name_is_a_config_error():
    """The schema types serverName (string, minLength 1); the base no longer papers over a bad value."""
    g = _make({'serverName': 123})
    with pytest.raises(ConfigError, match='serverName'):
        g.beginGlobal()


# ---------------------------------------------------------------------------
# 3. endGlobal drops every store
# ---------------------------------------------------------------------------


def test_end_global_drops_the_stores():
    """The endGlobal teardown drops the cache; a lane after it says the store is not open."""
    g = _make({})
    g.beginGlobal()
    g.store_for(_call(g))
    assert len(g._stores) == 1

    g.endGlobal()
    assert g._stores is None


# ---------------------------------------------------------------------------
# 4. lane handlers guard a missing store
# ---------------------------------------------------------------------------


class _OneStoreGlobal:
    """A stand-in IGlobal on a connection that may write: one store for every call, or no cache when ``store`` is None."""

    may_write = True

    def __init__(self, store):
        self.store = store
        self._stores = None if store is None else {}

    def store_for(self, settings):
        return self.store


def _instance_with_store(store):
    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = _OneStoreGlobal(store)
    inst._settings = {}
    return inst


def _assert_says_the_store_is_not_open(message: str) -> None:
    """The missing-store refusal says what is wrong and what to check (#2476)."""
    assert message == NO_STORE_MESSAGE
    assert message == 'Vector store connection is unavailable. Check its connection settings and startup errors.'


def test_write_questions_raises_when_store_missing():
    """The writeQuestions lane refuses when the store is absent, saying it is not open."""
    inst = _instance_with_store(None)
    with pytest.raises(Exception) as excinfo:
        inst.writeQuestions(SimpleNamespace())
    _assert_says_the_store_is_not_open(str(excinfo.value))


def test_write_documents_raises_when_store_missing():
    """The writeDocuments lane refuses when the store is absent, saying it is not open."""
    inst = _instance_with_store(None)
    with pytest.raises(Exception) as excinfo:
        inst.writeDocuments([])
    _assert_says_the_store_is_not_open(str(excinfo.value))


def test_render_object_raises_when_store_missing():
    """The renderObject lane refuses when the store is absent, saying it is not open."""
    inst = _instance_with_store(None)
    with pytest.raises(Exception) as excinfo:
        inst.renderObject(SimpleNamespace(hasVectorBatchId=True, vectorBatchId='b', objectId='o'))
    _assert_says_the_store_is_not_open(str(excinfo.value))


def test_render_object_opens_no_store_for_an_object_that_was_not_vectorized():
    """An object without a vector batch goes on to the next renderer; the call's store is never opened."""

    class _NoOpenGlobal(_OneStoreGlobal):
        def store_for(self, settings):
            raise AssertionError('renderObject opened a store for an object it does not render')

    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = _NoOpenGlobal(_FakeStore())
    inst._settings = {}
    inst.renderObject(SimpleNamespace(hasVectorBatchId=False, vectorBatchId=None, objectId='o'))
    inst.renderObject(SimpleNamespace(hasVectorBatchId=True, vectorBatchId='', objectId='o'))


def test_lane_handlers_delegate_to_store_when_present():
    """With a store present, the three lanes delegate to it."""
    store = _FakeStore()
    inst = _instance_with_store(store)
    # The engine opens the object before its lanes write; a filter in the pipe, not its endpoint
    inst.IGlobal.glb = SimpleNamespace(logicalType='store')
    inst.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(logicalType='source'))
    inst.open(None)

    inst.writeQuestions(SimpleNamespace())
    inst.writeDocuments([Doc(page_content='x', metadata=DocMetadata(objectId='o', chunkId=0))])

    kinds = [c[0] for c in store.calls]
    assert kinds == ['search', 'add']


# ---------------------------------------------------------------------------
# 5. The two tool switches: the config's setting where declared, else the class default
# ---------------------------------------------------------------------------


class _ManagedGlobal(_TestableGlobal):
    """A driver whose store is shared or managed: tools and writes are off unless a call opens them."""

    expose_tools = False
    allow_write = False


def test_switches_default_off_on_a_managed_node_and_on_elsewhere():
    """The RocketRide vector definition declares both switches off; chroma lists the shared pair, on by default."""
    managed = _make({}, logical_type='rocketride.rocketride_vector', cls=_ManagedGlobal)
    managed.beginGlobal()
    inst = _instance_on(managed)
    assert (inst._vectordb_expose_tools(), inst._vectordb_allow_write()) == (False, False)

    g = _make({})
    g.beginGlobal()
    inst = _instance_on(g)
    assert (inst._vectordb_expose_tools(), inst._vectordb_allow_write()) == (True, True)


@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
def test_a_managed_driver_is_opened_by_its_config_never_by_a_call(switch):
    """The config opts in with the switch set to true on a driver that defaults to off; a call cannot send it."""
    managed = _make({switch: True}, logical_type='rocketride.rocketride_vector', cls=_ManagedGlobal)
    managed.beginGlobal()
    other = 'allow_write' if switch == 'expose_tools' else 'expose_tools'

    opened = _instance_on(managed)
    assert getattr(opened, f'_vectordb_{switch}')() is True
    assert getattr(opened, f'_vectordb_{other}')() is False
    with pytest.raises(ConfigError):
        _instance_on(_make({}, logical_type='rocketride.rocketride_vector', cls=_ManagedGlobal), **{switch: True})


@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
def test_an_empty_switch_keeps_the_class_default(switch):
    """An empty value names no choice: a managed driver stays off, a driver whose class default is on stays on."""
    managed = _make({switch: ''}, logical_type='rocketride.rocketride_vector', cls=_ManagedGlobal)
    managed.beginGlobal()
    assert getattr(_instance_on(managed), f'_vectordb_{switch}')() is False

    # The same definition (it declares both switches) on a driver whose class default is on
    g = _make({switch: ''}, logical_type='rocketride.rocketride_vector')
    g.beginGlobal()
    assert getattr(_instance_on(g), f'_vectordb_{switch}')() is True


@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
@pytest.mark.parametrize('value', ['true', 'maybe', 1])
def test_a_switch_is_a_boolean_or_a_config_error(switch, value):
    """The schema types the switches: a string or a number is refused, never parsed."""
    managed = _make({switch: value}, logical_type='rocketride.rocketride_vector', cls=_ManagedGlobal)
    with pytest.raises(ConfigError, match=switch):
        managed.beginGlobal()


# The stores a user runs, each in every profile its definition has: they share
# the pair of switches in services.common.vector.json
_USER_STORES = [
    ('rocketride.postgres', {}),
    ('rocketride.qdrant', {}),
    ('rocketride.milvus', {}),
    ('rocketride.chroma', {}),
    ('rocketride.astra_db', {}),
    ('rocketride.mongodb', {}),
    ('rocketride.pinecone', {'profile': 'serverless-dense'}),
    ('rocketride.pinecone', {'profile': 'pod-based'}),
    ('rocketride.weaviate', {'profile': 'local'}),
    ('rocketride.weaviate', {'profile': 'cloud'}),
]
_STORE_IDS = ['-'.join([name.partition('.')[2], *config.values()]) for name, config in _USER_STORES]
_READ_TOOLS = {'search', 'objdir', 'get', 'stats'}
_WRITE_TOOLS = {'upsert', 'delete', 'soft_delete', 'restore'}


def _offered(logical_type, config, **params):
    """The tools a node of ``logical_type`` on ``config`` offers to one call."""
    g = _make(config, logical_type=logical_type)
    g.beginGlobal()
    return set(_instance_on(g, **params)._collect_tool_methods())


@pytest.mark.parametrize(('logical_type', 'profile'), _USER_STORES, ids=_STORE_IDS)
@pytest.mark.parametrize(
    ('switches', 'expected'),
    [
        ({}, _READ_TOOLS | _WRITE_TOOLS),
        ({'expose_tools': True, 'allow_write': True}, _READ_TOOLS | _WRITE_TOOLS),
        ({'allow_write': False}, _READ_TOOLS),
        ({'expose_tools': False}, set()),
        ({'expose_tools': False, 'allow_write': True}, set()),
        ({'expose_tools': False, 'allow_write': False}, set()),
        # An empty value names no choice: the store keeps its default, on
        ({'expose_tools': '', 'allow_write': ''}, _READ_TOOLS | _WRITE_TOOLS),
    ],
    ids=['neither', 'both-on', 'no-writes', 'no-tools', 'no-tools-writes-on', 'both-off', 'both-empty'],
)
def test_every_user_store_obeys_the_two_switches(logical_type, profile, switches, expected):
    """Each store declares both switches, on by default, and offers only the tools its node allows."""
    assert _offered(logical_type, {**profile, **switches}) == expected


@pytest.mark.parametrize(('logical_type', 'profile'), _USER_STORES, ids=_STORE_IDS)
@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
def test_a_call_cannot_set_a_user_stores_switch(logical_type, profile, switch):
    """The switches are the node's: a call that sends one, to turn it on or off, is refused."""
    g = _make({**profile, switch: False}, logical_type=logical_type)
    g.beginGlobal()
    for value in (True, False):
        with pytest.raises(ConfigError, match=switch):
            _instance_on(g, **{switch: value})


@pytest.mark.parametrize(('logical_type', 'profile'), _USER_STORES, ids=_STORE_IDS)
@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
@pytest.mark.parametrize('value', ['false', 'true', '0', 0, 1])
def test_a_user_stores_switch_is_a_boolean_or_a_config_error(logical_type, profile, switch, value):
    """A string or a number is refused when the node starts, so a 'false' is never read as on."""
    g = _make({**profile, switch: value}, logical_type=logical_type)
    with pytest.raises(ConfigError, match=switch):
        g.beginGlobal()


def test_the_lanes_work_with_both_switches_off():
    """The switches gate the tools alone: the questions lane still searches and the documents lane still writes."""
    store = _FakeStore()
    g = _make({'expose_tools': False, 'allow_write': False}, logical_type='rocketride.postgres', store=store)
    g.beginGlobal()
    inst = _instance_on(g)
    inst.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(logicalType='source'))
    inst.open(None)

    inst.writeQuestions(SimpleNamespace())
    inst.writeDocuments([Doc(page_content='x', metadata=DocMetadata(objectId='o', chunkId=0))])

    assert [c[0] for c in store.calls] == ['search', 'add']


@pytest.mark.parametrize('logical_type', ['rocketride.elasticsearch', 'rocketride.opensearch'])
@pytest.mark.parametrize('switch', ['expose_tools', 'allow_write'])
def test_a_switch_the_definition_does_not_declare_is_a_config_error(logical_type, switch):
    """Elasticsearch and OpenSearch carry none of the shared tools and declare no switch: writing one is an unknown key."""
    g = _make({switch: True}, logical_type=logical_type)
    with pytest.raises(ConfigError, match=f'unknown config key "{switch}"'):
        g.beginGlobal()


# ---------------------------------------------------------------------------
# 5. One client per caller: fetched and built in beginGlobal, closed in endGlobal
# ---------------------------------------------------------------------------


class _FakeClient:
    """A driver client that records its own close."""

    def __init__(self, creds):
        self.creds = creds
        self.closed = False

    def close(self):
        self.closed = True


class _ClosingStore(_FakeStore):
    """A store that records its own close, to pin the order endGlobal closes in."""

    def __init__(self, order):
        super().__init__()
        self._order = order
        self.closed = False

    def close(self):
        self.closed = True
        self._order.append('store')


class _ConnectedGlobal(StoreGlobalBase):
    """A converted store node: one client per caller, built from the connection the server serves."""

    serverName = 'qdrant'
    CREDENTIAL_TYPE = 'qdrant'

    # The engine's base makes ``server`` a read-only property built from the
    # control's config; naming it here lets the test put its stand-in there
    server = None

    def __init__(self, store=None):
        self.built = 0
        self.closed_order = []
        self.opened_on = []

    def _build_client(self, creds):
        self.built += 1
        return _FakeClient(creds)

    def _close_client(self, client):
        self.closed_order.append('client')
        client.close()

    def _open_store(self, logical_type, config, bag, client=None):
        self.opened_on.append(client)
        self.opened_with = (logical_type, config, bag)
        return _ClosingStore(self.closed_order)


def _connected(**grant):
    """A converted global whose server serves one qdrant connection."""
    from rocketlib.testing.credentials import StandInServer

    g = _make({}, cls=_ConnectedGlobal)
    g.server = StandInServer({'qdrant': grant or {'url': 'https://q.example:6333', 'apikey': 'k'}})
    return g


class _ScopedGlobal(_ConnectedGlobal):
    """A node whose service scopes the collection its calls name."""

    SCOPED_SETTINGS = ('collection',)


def _scoped(allowed):
    """A global on a connection allowing ``allowed`` for ``collection``, past beginGlobal."""
    from rocketlib.testing.credentials import StandInServer

    g = _make({}, cls=_ScopedGlobal)
    g.server = StandInServer(
        {'qdrant': {'url': 'https://q.example:6333'}},
        scopes={'qdrant': {'collection': allowed}},
        names={'qdrant': 'Docs'},
    )
    g.beginGlobal()
    return g


def test_the_credential_is_fetched_once_and_the_client_built_once_per_caller():
    """The fetch and the build happen once in beginGlobal; every store of that caller is opened on the one client."""
    g = _connected()
    g.beginGlobal()

    first = g.store_for(_call(g, collection='docs'))
    second = g.store_for(_call(g, collection='other'))

    assert g.server.fetches == ['qdrant']
    assert g.built == 1
    assert first is not second
    assert g.opened_on[0] is g.client and g.opened_on[1] is g.client


def test_the_client_is_built_from_the_connections_own_fields():
    """What the connection says reaches the driver's client, and nothing else does."""
    g = _connected(url='https://q.example:6333', apikey='the-key')
    g.beginGlobal()

    assert g.client.creds.fields['url'] == 'https://q.example:6333'
    assert g.client.creds.fields['apikey'] == 'the-key'


def test_a_refused_connection_fails_the_start_with_the_servers_own_reason():
    """A refused fetch is the start's failure, with the server's code: no client, and no store is served."""
    from rocketlib.testing.credentials import CredentialRefused

    g = _connected()
    g.server.refuse('qdrant', 'unavailable', 'the connection is gone, inactive or of another type now')

    with pytest.raises(CredentialRefused) as refusal:
        g.beginGlobal()

    assert refusal.value.code == 'unavailable'
    assert g.client is None and g.built == 0


def test_end_global_closes_the_stores_and_then_the_client():
    """Every store is closed first, then the client they shared: no store outlives its client."""
    g = _connected()
    g.beginGlobal()
    first = g.store_for(_call(g, collection='docs'))
    second = g.store_for(_call(g, collection='other'))
    client = g.client

    g.endGlobal()

    assert first.closed and second.closed and client.closed
    assert g.closed_order == ['store', 'store', 'client']
    assert g.client is None and g._stores is None


def test_a_store_that_will_not_close_does_not_stop_the_rest():
    """One store's failure to close is reported; the others and the client still close."""

    class _Stubborn(_ClosingStore):
        def close(self):
            raise RuntimeError('this store will not close')

    g = _connected()
    g.beginGlobal()
    g._stores['stubborn'] = _Stubborn(g.closed_order)
    good = g.store_for(_call(g, collection='docs'))
    client = g.client

    g.endGlobal()

    assert good.closed and client.closed


def test_a_node_that_names_no_type_fetches_nothing_and_opens_on_no_client():
    """A node whose secret is a configuration field is served as before: no fetch, and no client of the base's."""
    g = _make({'tenant': 't1', 'collection': 'docs'})
    g.beginGlobal()

    g.store_for(_call(g))

    # No client of the base's, and the store was opened on none: nothing was fetched,
    # which is what a node whose secret is a configuration field expects
    assert g.client is None
    assert g.opened_on is None
    assert g.opened is True


# ---------------------------------------------------------------------------
# 6. A call may only name what the caller's connection allows
# ---------------------------------------------------------------------------


def test_a_collection_the_connection_allows_is_served():
    g = _scoped(['docs', 'notes'])

    store = g.store_for(_call(g, collection='docs'))

    assert store is not None and len(g.opened_on) == 1


def test_a_pattern_the_connection_allows_covers_the_collections_under_it():
    """The one rule for every type: a connection allowing logs-* allows logs-2026, and not logbook."""
    g = _scoped(['logs-*'])

    g.store_for(_call(g, collection='logs-2026'))

    with pytest.raises(CredentialRefused):
        g.store_for(_call(g, collection='logbook'))


def test_a_connection_allowing_every_collection_admits_any():
    g = _scoped('*')

    g.store_for(_call(g, collection='anything-at-all'))

    assert len(g.opened_on) == 1


def test_a_collection_the_connection_does_not_allow_is_refused_before_anything_is_sent():
    """No store is opened and nothing is sent: the refusal names the connection and the collection."""
    g = _scoped(['docs'])

    with pytest.raises(CredentialRefused) as refusal:
        g.store_for(_call(g, collection='private'))

    assert refusal.value.code == 'not_allowed'
    assert str(refusal.value) == 'Docs (yours) does not allow private'
    assert g.opened_on == [] and len(g._stores) == 0


def test_a_collection_given_as_a_call_parameter_is_checked_on_that_call():
    """The node's own collection is allowed; a call naming another as its parameter is refused, and only it."""
    g = _scoped(['docs'])

    g.store_for(_call(g, collection='docs'))
    with pytest.raises(CredentialRefused):
        g.store_for(_call(g, collection='other'))

    assert len(g.opened_on) == 1


def test_a_connection_allowing_nothing_admits_nothing():
    """A connection that names no collection allows none, which is what a pipeline's start says of it too."""
    g = _scoped([])

    with pytest.raises(CredentialRefused):
        g.store_for(_call(g, collection='docs'))

    assert g.opened_on == []


def test_a_call_naming_no_collection_uses_the_one_the_connection_allows():
    g = _scoped(['docs'])

    g.store_for(_call(g, collection=''))

    logical_type, config, bag = g.opened_with
    assert config['collection'] == 'docs'


def test_a_node_whose_service_scopes_nothing_is_not_checked():
    """A connection that allows nothing for a setting the node does not scope stops no call."""
    g = _connected()
    g.beginGlobal()

    g.store_for(_call(g, collection='anything'))

    assert len(g.opened_on) == 1


# ---------------------------------------------------------------------------
# 7. What the node itself names is checked when the control starts
# ---------------------------------------------------------------------------


class _ConfigScopedGlobal(_ConnectedGlobal):
    """A node whose service scopes what the node itself names: a tenant and a database."""

    SCOPED_SETTINGS = ('tenant', 'database')


def _config_scoped(tenants, databases, **config):
    """A global whose config names ``config`` (a tenant, a database), on a connection allowing the two lists."""
    from rocketlib.testing.credentials import StandInServer

    g = _make({'collection': 'docs', **config}, cls=_ConfigScopedGlobal)
    g.server = StandInServer(
        {'qdrant': {'url': 'https://q.example:6333'}},
        scopes={'qdrant': {'tenant': tenants, 'database': databases}},
        names={'qdrant': 'Chroma prod'},
    )
    return g


def test_the_tenant_and_database_the_node_names_must_both_be_allowed():
    """Chroma's shape: the connection allows tenants and databases, and the node names one of each."""
    g = _config_scoped(['t1'], ['db1'], tenant='t1', database='db1')

    g.beginGlobal()

    assert g.built == 1


def test_a_tenant_the_connection_does_not_allow_fails_the_start():
    """It is known before any call, so the pipeline does not start rather than failing every call."""
    g = _config_scoped(['t1'], ['db1'], tenant='other', database='db1')

    with pytest.raises(CredentialRefused) as refusal:
        g.beginGlobal()

    assert str(refusal.value) == 'Chroma prod (yours) does not allow other'
    assert g.built == 0 and g.client is None


def test_a_database_the_connection_does_not_allow_fails_the_start():
    g = _config_scoped(['t1'], ['db1'], tenant='t1', database='db2')

    with pytest.raises(CredentialRefused) as refusal:
        g.beginGlobal()

    assert 'does not allow db2' in str(refusal.value)
    assert g.built == 0


def test_a_pattern_the_connection_allows_covers_what_the_node_names():
    """The same one rule as a call's: a connection allowing t* allows the tenant t1."""
    g = _config_scoped(['t*'], ['db*'], tenant='t1', database='db1')

    g.beginGlobal()

    assert g.built == 1


def test_a_node_naming_no_tenant_or_database_uses_the_ones_the_connection_allows():
    """Neither is set: the connection's one tenant and one database are the node's, at start and in every store."""
    g = _config_scoped(['acme'], ['sales'])

    g.beginGlobal()
    g.store_for(_call(g, collection='docs'))

    assert getattr(g, 'scoped', None) == {'tenant': 'acme', 'database': 'sales'}
    logical_type, config, bag = g.opened_with
    assert (config['tenant'], config['database']) == ('acme', 'sales')


def test_a_node_naming_no_database_on_a_connection_allowing_several_is_refused():
    """With several databases allowed there is no one to take: the start is refused, naming the empty setting."""
    g = _config_scoped(['acme'], ['sales', 'logs'], tenant='acme')

    with pytest.raises(CredentialRefused) as refusal:
        g.beginGlobal()

    assert 'allows more than one database: choose one' in str(refusal.value)
    assert g.built == 0


# ---------------------------------------------------------------------------
# 8. A caller whose connection may not write cannot write
# ---------------------------------------------------------------------------


def test_documents_are_not_written_when_the_connection_may_not_write():
    """The data lane's write is refused before the store is touched, naming the connection."""
    store = _FakeStore()
    inst = _TestableInstance.__new__(_TestableInstance)
    inst.IGlobal = SimpleNamespace(
        may_write=False,
        connection=SimpleNamespace(name='Read only'),
        store_for=lambda settings: store,
    )
    inst._settings = {}

    with pytest.raises(CredentialRefused) as refusal:
        inst.writeDocuments([Doc(page_content='x', metadata=DocMetadata(objectId='o', chunkId=0))])

    assert refusal.value.code == 'not_allowed' and 'Read only' in str(refusal.value)
    assert store.calls == []
