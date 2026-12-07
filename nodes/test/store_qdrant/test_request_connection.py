# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The Qdrant node's per-request connection: the client from the fetch, the connection's collection list, the facts cache.

Each request fetches the ``qdrant`` credential inside the instance, refuses a
collection the connection does not list, builds the vendor client as before
the egress proxy and keeps it, with the request's store, in the binding's
store. The pieces that decide (connection.py) run here today with no server,
keyring or engine. The path through ``self.server.credentials`` and
``self.binding`` is the engine half of the credential call, not landed yet:
those tests are written against the fixed names and skipped with the reason
below.
"""

import importlib.util
import ssl
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_qdrant'

#: Why the tests of the fetch-and-keep path are skipped until the engine half lands
NEEDS_SURFACE = 'needs rocketlib credentials()/FakeBinding (credential call engine half, not landed)'


def _load(name: str, path: Path):
    """Load one of the node's modules by its file, under a name of its own (it needs no package)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: The node's pure connection module: no engine import, no relative import
conn = _load('_store_qdrant_connection_under_test', NODE / 'connection.py')


# =============================================================================
# client_options: the vendor client, as before the proxy
# =============================================================================


def test_the_client_is_built_from_the_fields_as_before_the_proxy():
    options = conn.client_options({'url': 'https://c1.cloud.qdrant.io:6333', 'apikey': ' key-1 '})

    assert options == {
        'url': 'https://c1.cloud.qdrant.io:6333',
        'api_key': 'key-1',
        'prefer_grpc': False,
        'timeout': 60,
        # The SDK's own check would send GET / on every request's client; the node checks once per connection
        'check_compatibility': False,
    }


def test_a_keyless_connection_sends_no_key_and_a_url_keeps_no_trailing_slash():
    options = conn.client_options({'url': 'http://localhost:6333/', 'apikey': ''})

    assert options['url'] == 'http://localhost:6333' and options['api_key'] is None
    # No port of the node's own: a URL with none goes to Qdrant's 6333, the SDK's default, as the node always did
    assert 'port' not in options


@pytest.mark.parametrize('fields', [{}, {'url': ''}, {'url': '   '}, {'apikey': 'k'}])
def test_a_connection_with_no_url_is_refused(fields):
    with pytest.raises(ValueError, match='The Qdrant connection has no URL'):
        conn.client_options(fields)


def test_a_private_ca_is_trusted_beside_the_usual_roots():
    certifi = pytest.importorskip('certifi')
    bundle = Path(certifi.where()).read_text(encoding='ascii')
    pem = bundle[bundle.index('-----BEGIN CERTIFICATE-----') : bundle.index('-----END CERTIFICATE-----') + 25]

    options = conn.client_options({'url': 'https://q.internal:6333', 'caCertificate': pem})

    assert isinstance(options['verify'], ssl.SSLContext)
    assert options['verify'].verify_mode == ssl.CERT_REQUIRED and options['verify'].check_hostname
    # The usual roots are still there beside the one CA
    assert len(options['verify'].get_ca_certs()) > 1


def test_a_ca_that_is_not_pem_is_refused_without_quoting_it():
    with pytest.raises(ValueError) as refused:
        conn.client_options({'url': 'https://q.internal:6333', 'caCertificate': 'not-a-cert-SECRETISH'})

    assert str(refused.value) == conn.BAD_CA
    assert 'SECRETISH' not in str(refused.value)


def test_the_options_build_a_real_vendor_client_without_contacting_it():
    qdrant_client = pytest.importorskip('qdrant_client')
    if not isinstance(getattr(qdrant_client, 'QdrantClient', None), type):
        pytest.skip('qdrant_client is a stand-in in this process')

    client = qdrant_client.QdrantClient(**conn.client_options({'url': 'http://127.0.0.1:9', 'apikey': 'k'}))
    client.close()


# =============================================================================
# refuse_unlisted: the connection's collection list, kept by the node
# =============================================================================


def test_a_listed_collection_passes():
    conn.refuse_unlisted('docs', ('invoices', 'docs'))


def test_an_unlisted_collection_is_refused_naming_it_and_the_list():
    with pytest.raises(conn.CollectionNotListed) as refused:
        conn.refuse_unlisted('secrets', ('invoices', 'docs'))

    assert str(refused.value) == (
        'The Qdrant collection "secrets" is not among the collections this connection lists (invoices, docs): '
        "nothing was sent to Qdrant. Add it to the connection's collections, or choose a collection it lists."
    )


def test_a_connection_listing_none_refuses_every_collection():
    with pytest.raises(conn.CollectionNotListed, match=r'\(none\)'):
        conn.refuse_unlisted('docs', ())
    with pytest.raises(conn.CollectionNotListed, match=r'\(none\)'):
        conn.refuse_unlisted('docs', None)


@pytest.mark.parametrize('collection', ['Docs', 'docs ', '', None, ['docs']])
def test_a_name_is_matched_exactly(collection):
    with pytest.raises(conn.CollectionNotListed):
        conn.refuse_unlisted(collection, ('docs',))


# =============================================================================
# facts_key and FactsCache: collection facts on the IGlobal, never a secret
# =============================================================================


def test_the_facts_key_is_the_connection_id_and_the_collection():
    assert conn.facts_key('c-1', 'docs') == ('c-1', 'docs')


@pytest.mark.parametrize('connection', [None, '', 0])
def test_with_no_connection_id_there_is_no_key_and_so_no_cache(connection):
    assert conn.facts_key(connection, 'docs') is None


class _Clock:
    """A clock a test moves by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_facts_are_served_while_fresh_and_dropped_when_stale():
    clock = _Clock()
    cache = conn.FactsCache(ttl=60.0, clock=clock)
    facts = conn.CollectionFacts(384, 'model-a', 'Cosine')

    cache.put(('c-1', 'docs'), facts)
    clock.now += 59.0
    assert cache.get(('c-1', 'docs')) is facts
    clock.now += 1.0
    assert cache.get(('c-1', 'docs')) is None


def test_two_connections_or_two_collections_never_share_an_entry():
    cache = conn.FactsCache()
    cache.put(('c-1', 'docs'), conn.CollectionFacts(384, 'a', 'Cosine'))

    assert cache.get(('c-2', 'docs')) is None
    assert cache.get(('c-1', 'other')) is None


def test_the_cache_is_bounded_oldest_first():
    cache = conn.FactsCache(limit=2)
    for name in ('a', 'b', 'c'):
        cache.put(('c-1', name), conn.CollectionFacts(1, name, 'Cosine'))

    assert cache.get(('c-1', 'a')) is None
    assert cache.get(('c-1', 'b')) is not None and cache.get(('c-1', 'c')) is not None


def test_the_version_is_checked_once_per_connection():
    cache = conn.FactsCache()

    assert cache.claim_version_check('c-1') is True
    assert cache.claim_version_check('c-1') is False
    assert cache.claim_version_check('c-2') is True


def test_a_view_reads_writes_and_forgets_its_one_entry():
    cache = conn.FactsCache()
    view = cache.view(('c-1', 'docs'))

    view.put(vector_size=384, model_name='model-a', distance='Cosine')
    assert view.get() == conn.CollectionFacts(384, 'model-a', 'Cosine')
    assert cache.get(('c-1', 'docs')) == view.get()
    view.forget()
    assert view.get() is None


def test_the_facts_hold_no_field_a_secret_could_ride_in():
    assert [f for f in conn.CollectionFacts.__dataclass_fields__] == ['vector_size', 'model_name', 'distance']


# =============================================================================
# The store reads the facts cache in place of its two probes
# =============================================================================


def _store_module():
    """qdrant.py loaded by its file under a name of its own, as test_mark_deleted loads it."""
    pytest.importorskip('qdrant_client')
    return _load('_qdrant_store_facts_under_test', NODE / 'qdrant.py')


def _store(module, facts):
    """A Store on a stand-in client and the given facts view, past __init__."""
    import threading

    store = object.__new__(module.Store)
    store.client = MagicMock(name='client')
    store.collection = 'docs'
    store.collectionLock = threading.Lock()
    store.vectorSize = 0
    store.modelName = ''
    store.facts = facts
    return store


def test_the_first_check_probes_and_records_and_the_next_request_skips_both_probes():
    module = _store_module()
    base = module.Store.__mro__[1]
    probes = []

    def probe(self):
        probes.append(self)
        self.vectorSize, self.modelName = 384, 'model-a'
        return True

    cache = conn.FactsCache()
    with patch.object(base, '_checkCollectionExists', probe):
        first = _store(module, cache.view(('c-1', 'docs')))
        assert first.doesCollectionExist() is True
        # The next request: a new store on its own client, the same connection and collection
        second = _store(module, cache.view(('c-1', 'docs')))
        assert second.doesCollectionExist() is True

    assert probes == [first]
    assert (second.vectorSize, second.modelName) == (384, 'model-a')
    assert cache.get(('c-1', 'docs')) == conn.CollectionFacts(384, 'model-a', 'Cosine')


def test_a_missing_collection_is_not_recorded_so_the_next_request_probes_again():
    module = _store_module()
    base = module.Store.__mro__[1]
    probes = []

    def probe(self):
        probes.append(self)
        return False

    cache = conn.FactsCache()
    with patch.object(base, '_checkCollectionExists', probe):
        _store(module, cache.view(('c-1', 'docs'))).doesCollectionExist()
        _store(module, cache.view(('c-1', 'docs'))).doesCollectionExist()

    assert len(probes) == 2 and cache.get(('c-1', 'docs')) is None


def test_with_no_facts_view_every_check_probes():
    module = _store_module()
    base = module.Store.__mro__[1]
    probes = []

    def probe(self):
        probes.append(self)
        return True

    with patch.object(base, '_checkCollectionExists', probe):
        store = _store(module, None)
        store.doesCollectionExist()
        store.doesCollectionExist()

    assert len(probes) == 2


# =============================================================================
# The request path: fetch in the instance, keep in the binding (engine half not landed)
# =============================================================================


def _bound_instance(collection='docs', connection='conn-1', targets=('docs',)):
    """
    A Qdrant instance on a FakeBinding, its fetch answered by FakeCredentials, its driver's client stood in.

    Returns:
        ``(instance, binding, fake, driver)``.
    """
    from rocketlib.testing import FakeBinding

    from ai.modules.task.credential_testing import FakeCredentials

    if str(NODE.parents[1]) not in sys.path:
        sys.path.insert(0, str(NODE.parents[1]))
    instance_module = __import__('nodes.store_qdrant.IInstance', fromlist=['IInstance'])
    driver = __import__('nodes.store_qdrant.qdrant', fromlist=['Store'])

    iglobal = types.SimpleNamespace(
        facts=conn.FactsCache(), config=types.SimpleNamespace(node=types.SimpleNamespace(provider='qdrant'))
    )
    instance = instance_module.IInstance.__new__(instance_module.IInstance)
    instance.IGlobal = iglobal
    instance.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    instance._settings = {'collection': collection, 'score': 0.5}
    binding = FakeBinding.attach(instance)
    fake = FakeCredentials(
        {'qdrant': {'url': 'http://127.0.0.1:9', 'apikey': 'key-1'}},
        targets={'qdrant': list(targets)},
        connections={'qdrant': connection} if connection else None,
    )
    return instance, binding, fake, driver


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_a_request_fetches_once_and_keeps_its_client_and_store_only_in_its_binding():
    instance, binding, fake, driver = _bound_instance()
    with fake, patch.object(driver, 'QdrantClient') as client_class:
        first = instance._store()
        second = instance._store()

    assert first is second and binding.get('store') is first
    assert binding.get('client') is client_class.return_value
    client_class.assert_called_once_with(**conn.client_options({'url': 'http://127.0.0.1:9', 'apikey': 'key-1'}))
    assert [call['type'] for call in fake.calls] == ['qdrant']
    assert fake.calls[0]['scopes'] == ['collection']
    # Nothing on the instance holds the client, the store or the credential
    assert all(value not in (first, client_class.return_value) for value in vars(instance).values())


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_an_unlisted_collection_is_refused_before_any_client_is_built():
    instance, binding, fake, driver = _bound_instance(collection='secrets', targets=('docs',))
    with fake, patch.object(driver, 'QdrantClient') as client_class:
        with pytest.raises(Exception, match='"secrets" is not among the collections'):
            instance._store()

    client_class.assert_not_called()
    assert binding.get('client') is None and binding.get('store') is None


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_the_binding_closes_the_client_at_its_end_and_refuses_use_after():
    instance, binding, fake, driver = _bound_instance()
    with fake, patch.object(driver, 'QdrantClient') as client_class:
        instance._store()

    binding.end()

    client_class.return_value.close.assert_called_once_with()
    with pytest.raises(Exception):
        instance._store()


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_the_facts_cache_is_keyed_by_the_connection_id_and_skipped_without_one():
    instance, _, fake, driver = _bound_instance(connection='conn-1')
    with fake, patch.object(driver, 'QdrantClient'):
        store = instance._store()
    assert store.facts is not None

    keyless, _, fake, driver = _bound_instance(connection=None)
    # A FakeCredentials reply always carries a connection; take it out to stand for a fetch with none
    fake._connections = {'qdrant': ''}
    with fake, patch.object(driver, 'QdrantClient'):
        assert keyless._store().facts is None


@pytest.mark.skip(reason=NEEDS_SURFACE)
def test_a_refused_fetch_fails_the_request_with_its_code_and_builds_nothing():
    from rocketlib.testing import FakeBinding

    from ai.modules.task.credential_testing import FakeCredentials

    instance, _, _, driver = _bound_instance()
    FakeBinding.attach(instance)
    with FakeCredentials(refusals={'qdrant': 'keyring_unavailable'}), patch.object(driver, 'QdrantClient') as cls:
        with pytest.raises(Exception) as refused:
            instance._store()
    assert refused.value.code == 'keyring_unavailable'
    cls.assert_not_called()
