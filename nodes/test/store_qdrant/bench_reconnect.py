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
The price of a Qdrant client per request: the node's real instance path against one client held for the run.

Not part of any gate: the file is not named ``test_*.py``, so a run collects
it only when named, and it skips unless ``RR_BENCH=1``. It also needs the
engine half of the credential call (``rocketlib.testing.FakeBinding`` and
``self.server.credentials``), not landed yet; until then it skips with the
reason below.

Each request does what one binding does: a fresh IInstance on a fresh
FakeBinding, its credential answered by FakeCredentials, then one upsert of a
fixed small vector and one semantic search through the instance's own store
(``IInstance._store()``: the fetch, the targets check, a new vendor client and
store), then ``binding.end()``, which closes the client. The baseline does the
same upsert and search on ONE client and store the benchmark builds and holds
for the whole run (never the node): it exists only to show the price.

Two variants of the node path: the collection-facts cache on (the fetch
carries a connection id, so requests after the first skip the collection
probes) and off (no connection id). Reported per variant: p50, p95 and p99
milliseconds per request, and the milliseconds added over the baseline at
each.

How to run, from the repository root, against a local Qdrant (``docker run -p
6333:6333 qdrant/qdrant``) or a Qdrant Cloud cluster::

    $env:RR_BENCH = '1'
    $env:RR_BENCH_QDRANT_URL = 'http://localhost:6333'      # or https://<cluster>:6333
    $env:RR_BENCH_QDRANT_APIKEY = ''                        # the cluster's key, if any
    $env:RR_BENCH_N = '200'                                 # requests per variant
    .\\dist\\server\\engine.exe -m pytest nodes/test/store_qdrant/bench_reconnect.py -s -q

The collection (``RR_BENCH_COLLECTION``, default ``rr_bench_reconnect``) is
created on the first upsert and left in place.
"""

import os
import statistics
import sys
import time
import types
from pathlib import Path
from typing import Callable, Dict, List

import pytest

#: The node's source folder (nodes/src/nodes/store_qdrant)
NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_qdrant'

#: Why the benchmark cannot run yet
NEEDS_SURFACE = 'needs rocketlib credentials()/FakeBinding (credential call engine half, not landed)'

pytestmark = pytest.mark.skipif(os.environ.get('RR_BENCH') != '1', reason='a benchmark: set RR_BENCH=1 to run it')

#: The vector every request writes and searches for (a fixed small one: the price is the connection, not the data)
VECTOR = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
MODEL = 'rr-bench-model'


def _settings() -> Dict[str, object]:
    """The call's settings: the benchmark's collection and a threshold that keeps the one hit."""
    return {'collection': os.environ.get('RR_BENCH_COLLECTION', 'rr_bench_reconnect'), 'score': 0.0}


def _fields() -> Dict[str, str]:
    """The connection's fields, as the fetch's reply carries them."""
    return {
        'url': os.environ.get('RR_BENCH_QDRANT_URL', 'http://localhost:6333'),
        'apikey': os.environ.get('RR_BENCH_QDRANT_APIKEY', ''),
    }


def _work(store) -> None:
    """One request's work: upsert the fixed vector as one chunk, then search for it."""
    from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText

    doc = Doc(
        page_content='rocketride reconnect benchmark',
        metadata=DocMetadata(objectId='rr-bench-object', chunkId=0, nodeId='bench', parent='/bench'),
    )
    doc.embedding = list(VECTOR)
    doc.embedding_model = MODEL
    store.addChunks([doc])
    query = QuestionText(text='reconnect')
    query.embedding = list(VECTOR)
    query.embedding_model = MODEL
    store.searchSemantic(query, DocFilter(limit=1))


def _timed(n: int, request: Callable[[], None]) -> List[float]:
    """Run ``request`` n times; return each one's milliseconds."""
    samples = []
    for _ in range(n):
        start = time.perf_counter()
        request()
        samples.append((time.perf_counter() - start) * 1000.0)
    return samples


def _percentiles(samples: List[float]) -> Dict[str, float]:
    """p50, p95 and p99 of the samples, in milliseconds."""
    cuts = statistics.quantiles(samples, n=100, method='inclusive')
    return {'p50': cuts[49], 'p95': cuts[94], 'p99': cuts[98]}


def _node_request_factory(connection: str):
    """
    Return one request through the node's real instance path, on a fresh instance and binding each time.

    Args:
        connection: The connection id the fetch carries ('' for none: the facts cache off).
    """
    from rocketlib.testing import FakeBinding

    from ai.modules.task.credential_testing import FakeCredentials

    if str(NODE.parents[1]) not in sys.path:
        sys.path.insert(0, str(NODE.parents[1]))
    instance_module = __import__('nodes.store_qdrant.IInstance', fromlist=['IInstance'])
    connection_module = __import__('nodes.store_qdrant.connection', fromlist=['FactsCache'])

    # The control's share, for the whole run: only the facts cache, as the node's IGlobal holds it
    iglobal = types.SimpleNamespace(
        facts=connection_module.FactsCache(),
        config=types.SimpleNamespace(node=types.SimpleNamespace(provider='qdrant')),
    )
    settings = _settings()
    fake = FakeCredentials(
        {'qdrant': _fields()},
        targets={'qdrant': [settings['collection']]},
        connections={'qdrant': connection},
    )

    def request() -> None:
        instance = instance_module.IInstance.__new__(instance_module.IInstance)
        instance.IGlobal = iglobal
        instance.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
        instance._settings = dict(settings)
        binding = FakeBinding.attach(instance)
        with fake:
            _work(instance._store())
        binding.end()

    return request


def _baseline_request_factory():
    """Return one request on ONE client and store the benchmark holds for the run (never the node)."""
    if str(NODE.parents[1]) not in sys.path:
        sys.path.insert(0, str(NODE.parents[1]))
    driver = __import__('nodes.store_qdrant.qdrant', fromlist=['Store'])
    connection_module = __import__('nodes.store_qdrant.connection', fromlist=['client_options'])

    client = driver.QdrantClient(**connection_module.client_options(_fields()))
    store = driver.Store('qdrant', _settings(), {}, client)

    def request() -> None:
        _work(store)

    return request, client


def test_the_price_of_a_client_per_request():
    testing = pytest.importorskip('rocketlib.testing', reason=NEEDS_SURFACE)
    if not hasattr(testing, 'FakeBinding'):
        pytest.skip(NEEDS_SURFACE)
    n = int(os.environ.get('RR_BENCH_N', '200'))

    # Warm the collection once, so neither side pays for its creation
    baseline, client = _baseline_request_factory()
    try:
        baseline()
        results = {'baseline (one held client)': _percentiles(_timed(n, baseline))}
    finally:
        client.close()
    results['node, facts cache on'] = _percentiles(_timed(n, _node_request_factory('rr-bench-connection')))
    results['node, facts cache off'] = _percentiles(_timed(n, _node_request_factory('')))

    base = results['baseline (one held client)']
    print(f'\nQdrant at {_fields()["url"]}, {n} requests per variant (ms per request: one upsert + one search)')
    print(f'{"variant":<28}{"p50":>9}{"p95":>9}{"p99":>9}{"+p50":>9}{"+p95":>9}{"+p99":>9}')
    for name, cuts in results.items():
        added = {key: cuts[key] - base[key] for key in cuts}
        print(
            f'{name:<28}{cuts["p50"]:>9.1f}{cuts["p95"]:>9.1f}{cuts["p99"]:>9.1f}'
            f'{added["p50"]:>9.1f}{added["p95"]:>9.1f}{added["p99"]:>9.1f}'
        )
