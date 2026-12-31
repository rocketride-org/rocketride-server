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

"""The Pinecone store pins its metric: new indexes use cosine, and scores follow the metric of the open index."""

from unittest.mock import MagicMock

import rocketlib
from rocketlib.config import resolveConfig


def _store():
    """A Store on the resolved default config with the caller's Pinecone client stood in; the key and the type of index are the connection's."""
    from nodes.store_pinecone.pinecone import Store

    client = MagicMock(name='Pinecone()')
    config = resolveConfig(rocketlib.getServiceSchema('rocketride.pinecone'), {})
    store = Store('pinecone', config, {}, client, {'credentialMode': 'serverlessAws', 'region': 'us-east-1'})
    return store, client


def test_the_metric_is_cosine():
    store, _ = _store()
    assert store.similarity == 'cosine'


def test_the_index_is_created_with_the_cosine_metric():
    store, client = _store()
    store._doesCollectionExist = lambda: False
    client.list_indexes.return_value = MagicMock(names=lambda: [])

    store._createCollection(vectorSize=5)

    assert client.create_index.call_args.kwargs['metric'] == 'cosine'
    assert client.create_index.call_args.kwargs['dimension'] == 5


def _search(store, client, scores, metric='cosine'):
    """Run a semantic search on an index of the given metric whose query returns one match per score; return the kept scores."""
    store.doesCollectionExist = lambda *args: True
    store._convertFilter = lambda docFilter: {}
    store._convertToDocs = lambda points: points
    client.describe_index.return_value = MagicMock(metric=metric)
    client.Index.return_value.query.return_value = {'matches': [{'score': score, 'metadata': {}} for score in scores]}

    kept = store.searchSemantic(MagicMock(embedding=[0.1]), MagicMock(offset=0, limit=None))
    return [point['score'] for point in kept]


def test_a_zero_score_keeps_every_match_including_negative_ones():
    """0.0 is "All results" in vector.score, and a cosine match score can be negative."""
    store, client = _store()
    store.threshold_search = 0.0

    assert _search(store, client, [0.9, 0.1, -0.3]) == [0.9, 0.1, -0.3]


def test_a_positive_score_drops_matches_below_it():
    store, client = _store()
    store.threshold_search = 0.5

    assert _search(store, client, [0.9, 0.5, 0.1, -0.3]) == [0.9, 0.5]


def test_a_euclidean_index_keeps_the_closest_match_under_the_default_score():
    """Pinecone scores a euclidean index by squared distance; 1 / (1 + d) keeps the closest match and drops the distant one."""
    store, client = _store()
    assert store.threshold_search == 0.7

    kept = _search(store, client, [0.1, 0.9], metric='euclidean')

    assert len(kept) == 1
    assert abs(kept[0] - 1.0 / 1.1) < 1e-9


def test_a_euclidean_index_with_a_zero_score_keeps_every_match_closest_first():
    store, client = _store()
    store.threshold_search = 0.0

    kept = _search(store, client, [0.0, 0.5, 4.0], metric='euclidean')

    assert len(kept) == 3
    assert kept == sorted(kept, reverse=True)
    assert abs(kept[0] - 1.0) < 1e-9


def test_the_index_metric_is_read_once():
    store, client = _store()
    store.threshold_search = 0.0

    _search(store, client, [0.9], metric='euclidean')
    _search(store, client, [0.9], metric='euclidean')

    assert client.describe_index.call_count == 1
    assert store.metric == 'euclidean'


def test_a_keyword_search_is_refused_without_reading_the_index():
    """Pinecone filters have no text match and a query is capped, so a keyword search is refused, not partial."""
    import pytest
    from ai.common.schema import DocFilter, QuestionText

    store, client = _store()
    index = client.Index.return_value

    with pytest.raises(Exception, match='Keyword search is not supported on Pinecone'):
        store.searchKeyword(QuestionText(text='red'), DocFilter())

    index.query.assert_not_called()


def test_a_semantic_search_with_another_model_than_the_collections_is_refused():
    """The semantic search names the question's model to the existence check, which compares it."""
    import pytest
    from ai.common.schema import DocFilter, QuestionText

    store, client = _store()
    index = client.Index.return_value

    def _read_setup_record():
        store.modelName = 'test-model'
        return True

    store._checkCollectionExists = _read_setup_record
    question = QuestionText(text='q', embedding=[0.1, 0.2], embedding_model='other-model')

    with pytest.raises(Exception, match='collection uses test-model but the question was encoded with other-model'):
        store.searchSemantic(question, DocFilter())

    index.query.assert_not_called()
