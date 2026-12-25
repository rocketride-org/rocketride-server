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

"""Tests for the search_hybrid node: the BM25/RRF engine and IInstance contract.

The build interpreter (``builder nodes:test``) provides ``rocketlib``,
``ai.common.schema`` and ``depends``. The node source is not on the
interpreter's import path by default, so -- like every other node suite
(local_text_output, rerank_cohere, tool_gohighlevel, ...) -- we prepend
``nodes/src/nodes`` and import the ``search_hybrid.*`` package by name. There is
no skip fallback: outside the build interpreter the ``rocketlib`` import fails
and collection errors out, by design.

``rank_bm25`` is a third-party PyPI compute library (resolved at runtime by
``depends()`` on the build interpreter), not a framework module. When the real
package is importable it is used as-is; only when it is absent does this file
install a local, test-scoped stand-in so the engine can be unit-tested in
isolation. The stub deliberately does NOT live in ``nodes/test/mocks/``: that
directory is injected engine-wide via ``RR_MOCK``
(``packages/ai/src/ai/node.py`` prepends it to ``sys.path`` in the node
subprocess), so a ``rank_bm25`` package there would shadow the real library and
make the dynamic services.json test exercise fake BM25 scoring. ``mocks/`` is
reserved for network/API-client SDKs (openai, pinecone, ...) whose remote calls
must be faked; compute libraries are installed for real by ``depends()``. Other
suites that need a stand-in build it inside the test module for the same reason
(see ``nodes/test/agent_crewai/``). It is the only stub installed here --
``rocketlib`` / ``ai.*`` / ``depends`` are provided by the build interpreter
and NOT stubbed.

Usage:
    python -m pytest nodes/test/search_hybrid/ -v
"""

from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Put nodes/src/nodes on sys.path so the search_hybrid package imports by name
# (file-path-based imports bypass interpreter path configuration). The node
# package's IInstance/IGlobal pull in the real rocketlib / ai.* modules from
# the build interpreter.
# ---------------------------------------------------------------------------

_HERE = Path(__file__).resolve().parent
_NODES_SRC = _HERE.parent.parent / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(_NODES_SRC) in sys.path:
    sys.path.remove(str(_NODES_SRC))
sys.path.insert(0, str(_NODES_SRC))


# ---------------------------------------------------------------------------
# rank_bm25 is a PyPI dependency resolved at runtime by `depends()` on the
# build interpreter. If the real package is importable we use it. Only when it
# is absent do we install the minimal stand-in below -- scoped to this test
# module via sys.modules, NOT placed in nodes/test/mocks/, because that
# directory is prepended to sys.path in the engine's node subprocess
# (RR_MOCK, see packages/ai/src/ai/node.py) and would shadow the real
# library during the dynamic services.json test. This is the only stub the
# test installs -- rocketlib / ai.* / depends are provided by the build
# interpreter and are NOT stubbed here.
# ---------------------------------------------------------------------------


class _StubBM25Okapi:
    """Minimal stand-in for ``rank_bm25.BM25Okapi``, used only when the real
    package is not installed.

    Implements the interface ``HybridSearchEngine`` uses (``__init__(corpus)``
    and ``get_scores(query_tokens)``) with a TF-IDF-ish score order good
    enough for ranking assertions. It is a compute-library stand-in defined at
    the point of use, never installed engine-wide.
    """

    def __init__(self, corpus):
        self.corpus = corpus
        self.doc_count = len(corpus)
        self.doc_freqs = {}
        for doc_tokens in corpus:
            for token in set(doc_tokens):
                self.doc_freqs[token] = self.doc_freqs.get(token, 0) + 1

    def get_scores(self, query_tokens):
        scores = []
        for doc_tokens in self.corpus:
            token_counts = {}
            for t in doc_tokens:
                token_counts[t] = token_counts.get(t, 0) + 1
            score = 0.0
            for qt in query_tokens:
                if qt in token_counts:
                    tf = token_counts[qt]
                    df = self.doc_freqs.get(qt, 1)
                    idf = max(0.1, (self.doc_count - df + 0.5) / (df + 0.5))
                    score += tf * idf
            scores.append(score)
        return scores


# Track our stub so the module-scoped teardown below can distinguish a
# stub we installed from a real ``rank_bm25`` that was already present.
_RANK_BM25_STUB_TOKEN = object()


def _build_rank_bm25_stub_module():
    """Build an in-memory ``rank_bm25`` module exposing the stub BM25Okapi."""
    import types

    module = types.ModuleType('rank_bm25')
    module.BM25Okapi = _StubBM25Okapi  # gitleaks:allow -- attribute assignment, not a secret
    module.__rank_bm25_test_stub__ = _RANK_BM25_STUB_TOKEN
    return module


def _install_bm25_stub_for_session():
    """Install the rank_bm25 stub only when the real package is missing.

    Returns ``True`` if this call installed the stub (and therefore owns
    its removal), ``False`` if the real package is importable (already in
    ``sys.modules`` or resolvable on ``sys.path``).
    """
    if 'rank_bm25' in sys.modules:
        return False
    if importlib.util.find_spec('rank_bm25') is not None:
        # Real package installed (e.g. by depends() on the build interpreter):
        # let the engine import it -- never shadow a real library.
        return False
    sys.modules['rank_bm25'] = _build_rank_bm25_stub_module()
    return True


@pytest.fixture(scope='module', autouse=True)
def _rank_bm25_stub_module():
    """Ensure the mock we install gets removed when this module finishes.

    ``hybrid_search.py`` does ``from rank_bm25 import BM25Okapi`` lazily
    inside ``bm25_search``, so the mock must remain installed for the
    duration of the engine tests in this file. Using module scope (rather
    than session scope) means the mock is removed as soon as this test
    file is done, so unrelated test modules later in the same pytest run
    do not see our stand-in.
    """
    owns_stub = _install_bm25_stub_for_session()
    try:
        yield
    finally:
        if owns_stub:
            mod = sys.modules.get('rank_bm25')
            if getattr(mod, '__rank_bm25_test_stub__', None) is _RANK_BM25_STUB_TOKEN:
                sys.modules.pop('rank_bm25', None)


# The engine module needs to be importable at module-load time so individual
# test classes can reference ``HybridSearchEngine`` directly. Install the
# mock eagerly (the module-scoped fixture above guarantees teardown).
_install_bm25_stub_for_session()

from search_hybrid.hybrid_search import HybridSearchEngine  # noqa: E402


# ===========================================================================
# Sample test data
# ===========================================================================

SAMPLE_DOCS = [
    {'id': 'doc1', 'text': 'Machine learning is a subset of artificial intelligence.'},
    {'id': 'doc2', 'text': 'Deep learning uses neural networks with many layers.'},
    {'id': 'doc3', 'text': 'Natural language processing handles text and speech.'},
    {'id': 'doc4', 'text': 'Computer vision analyzes images and video content.'},
    {'id': 'doc5', 'text': 'Reinforcement learning trains agents through rewards.'},
]


# ===========================================================================
# BM25 search
# ===========================================================================


class TestBM25Search:
    def test_keyword_matching(self):
        engine = HybridSearchEngine(alpha=0.5)
        results = engine.bm25_search('machine learning', SAMPLE_DOCS, top_k=5)
        assert len(results) > 0
        assert results[0]['id'] == 'doc1'


# ===========================================================================
# Reciprocal Rank Fusion
# ===========================================================================


class TestReciprocalRankFusion:
    def test_merge_two_ranked_lists(self):
        list1 = [
            {'id': 'a', 'text': 'doc a'},
            {'id': 'b', 'text': 'doc b'},
            {'id': 'c', 'text': 'doc c'},
        ]
        list2 = [
            {'id': 'c', 'text': 'doc c'},
            {'id': 'a', 'text': 'doc a'},
            {'id': 'd', 'text': 'doc d'},
        ]
        results = HybridSearchEngine.reciprocal_rank_fusion(list1, list2, k=60)
        assert len(results) == 4  # a, b, c, d
        for r in results:
            assert 'rrf_score' in r

    def test_rrf_score_accumulation(self):
        list1 = [{'id': 'a', 'text': 'doc a'}, {'id': 'b', 'text': 'doc b'}]
        list2 = [{'id': 'a', 'text': 'doc a'}, {'id': 'c', 'text': 'doc c'}]
        results = HybridSearchEngine.reciprocal_rank_fusion(list1, list2, k=60)
        result_map = {r['id']: r['rrf_score'] for r in results}
        assert result_map['a'] > result_map['b']
        assert result_map['a'] > result_map['c']

    def test_k_parameter_effect(self):
        list1 = [{'id': 'a', 'text': 'doc a'}, {'id': 'b', 'text': 'doc b'}]
        results_small_k = HybridSearchEngine.reciprocal_rank_fusion(list1, k=1)
        results_large_k = HybridSearchEngine.reciprocal_rank_fusion(list1, k=1000)
        small_k_diff = results_small_k[0]['rrf_score'] - results_small_k[1]['rrf_score']
        large_k_diff = results_large_k[0]['rrf_score'] - results_large_k[1]['rrf_score']
        assert small_k_diff > large_k_diff

    def test_alpha_weighted_rrf(self):
        list1 = [{'id': 'a', 'text': 'doc a'}, {'id': 'b', 'text': 'doc b'}]
        list2 = [{'id': 'b', 'text': 'doc b'}, {'id': 'a', 'text': 'doc a'}]
        results_weighted = HybridSearchEngine.reciprocal_rank_fusion(list1, list2, k=60, weights=[0.8, 0.2])
        score_map = {r['id']: r['rrf_score'] for r in results_weighted}
        assert score_map['a'] > score_map['b']

    def test_anonymous_docs_do_not_collide_across_lists(self):
        """Two docs missing `id` and `text` in separate lists must keep separate identities.

        Regression for the fallback id `__unnamed_{rank}` colliding across the
        vector and BM25 result lists at the same rank (CodeRabbit major).
        """
        list1 = [{'something': 'one'}]  # rank 0, no id, no text
        list2 = [{'something': 'two'}]  # rank 0, no id, no text
        results = HybridSearchEngine.reciprocal_rank_fusion(list1, list2, k=60)
        # Both anonymous docs should survive -- no accidental dedup
        assert len(results) == 2
        seen = {tuple(sorted(d.items())) for d in [{'something': 'one'}, {'something': 'two'}]}
        got = {tuple(sorted((k, v) for k, v in r.items() if k != 'rrf_score')) for r in results}
        assert got == seen

    def test_null_ids_fall_back_to_distinct_text(self):
        docs = [{'id': None, 'text': 'alpha'}, {'id': None, 'text': 'beta'}]
        results = HybridSearchEngine.reciprocal_rank_fusion(docs, k=60)
        assert {result['text'] for result in results} == {'alpha', 'beta'}
        assert sorted(result['rrf_score'] for result in results) == [1 / 62, 1 / 61]

    def test_empty_and_null_ids_with_same_text_deduplicate(self):
        empty_id = [{'id': '', 'text': 'same'}]
        null_id = [{'id': None, 'text': 'same'}]
        results = HybridSearchEngine.reciprocal_rank_fusion(empty_id, null_id, k=60)
        assert len(results) == 1
        assert results[0]['rrf_score'] == 2 / 61

    def test_numeric_zero_is_a_valid_deduplication_id(self):
        list1 = [{'id': 0, 'text': 'first'}]
        list2 = [{'id': 0, 'text': 'updated'}]
        results = HybridSearchEngine.reciprocal_rank_fusion(list1, list2, k=60)
        assert len(results) == 1
        assert results[0]['rrf_score'] == 2 / 61

    def test_explicit_id_cannot_collide_with_text_fallback(self):
        explicit = [{'id': 'alpha', 'text': 'first'}]
        fallback = [{'text': 'alpha'}]
        results = HybridSearchEngine.reciprocal_rank_fusion(explicit, fallback, k=60)
        assert len(results) == 2


# ===========================================================================
# Full hybrid search
# ===========================================================================


class TestFullHybridSearch:
    def test_top_k_respected(self):
        engine = HybridSearchEngine(alpha=0.5)
        vector_scores = [0.9, 0.8, 0.7, 0.6, 0.5]
        results = engine.search('learning', SAMPLE_DOCS, vector_scores=vector_scores, top_k=2)
        assert len(results) <= 2


# ===========================================================================
# Missing vector scores (regression: arrival order must not become a ranking)
# ===========================================================================
#
# Regression cover for the defect reported on PR #899: `Doc.score` defaults to
# None, so any upstream node that emits documents without scoring them produced
# an all-zero vector_scores list. Sorting equal keys is stable, so the "vector"
# list was really the documents in arrival order, and RRF then fused that order
# with weight alpha as though it were vector relevance -- a plausible-looking
# ranking that was partly just input order. None now means "no vector evidence"
# and keeps the document out of the vector list entirely.

# Distinct BM25 relevance to 'machine learning', so the keyword ranking is
# strictly ordered and comparisons below are exact rather than tie-dependent.
UNSCORED_DOCS = [
    {'id': 'ml', 'text': 'machine learning machine learning powers modern systems'},
    {'id': 'learn', 'text': 'learning to cook takes practice'},
    {'id': 'harbour', 'text': 'the harbour was grey and cold'},
]
UNSCORED_QUERY = 'machine learning'


def _ids(results):
    return [r['id'] for r in results]


class TestMissingVectorScores:
    """None means 'no vector evidence', which is not the same as a score of 0.0."""

    def test_all_unscored_ranking_is_independent_of_arrival_order(self):
        """The headline defect: with no scores, input order leaked into the ranking.

        Same documents, same query, nothing that could legitimately change the
        ranking -- only the order they arrive in. Before the fix the two orders
        produced different rankings because the all-zero vector list was the
        arrival order wearing a ranking's clothes.
        """
        engine = HybridSearchEngine(alpha=0.5)
        forward = UNSCORED_DOCS
        shuffled = [UNSCORED_DOCS[2], UNSCORED_DOCS[0], UNSCORED_DOCS[1]]

        ranked_forward = _ids(engine.search(UNSCORED_QUERY, forward, [None, None, None], top_k=10))
        ranked_shuffled = _ids(engine.search(UNSCORED_QUERY, shuffled, [None, None, None], top_k=10))

        assert ranked_forward == ranked_shuffled, (
            f'ranking changed with input order: {ranked_forward} vs {ranked_shuffled}'
        )
        # And it is the keyword ranking, not the arrival order.
        assert ranked_forward[0] == 'ml'

    def test_real_zeros_and_nones_are_not_interchangeable(self):
        """Guards against a fix that simply treats every falsy score as missing."""
        engine = HybridSearchEngine(alpha=0.5)
        with_zeros = engine.search(UNSCORED_QUERY, UNSCORED_DOCS, [0.0, 0.0, 0.0], top_k=10)
        with_nones = engine.search(UNSCORED_QUERY, UNSCORED_DOCS, [None, None, None], top_k=10)
        # The zero-scored run fuses two legs and carries RRF scores; the
        # all-missing run falls through to the BM25-only list.
        assert all('rrf_score' in r for r in with_zeros)
        assert not any('rrf_score' in r for r in with_nones)

    def test_mixed_scores_keep_scored_documents_in_the_vector_leg(self):
        """The surviving vector evidence is still used, not thrown away wholesale."""
        engine = HybridSearchEngine(alpha=0.5)
        results = engine.search(UNSCORED_QUERY, UNSCORED_DOCS, [0.9, 0.8, None], top_k=10)
        by_id = {r['id']: r for r in results}
        assert 'vector_score' in by_id['ml']
        assert 'vector_score' in by_id['learn']
        # The unscored document is present but carries no vector score.
        assert 'vector_score' not in by_id['harbour']


# ===========================================================================
# alpha endpoints must not drop documents
# ===========================================================================
#
# Follow-up regression cover. Keeping unscored documents out of the vector leg
# is right, but `alpha == 0.0` / `alpha == 1.0` used to return one leg and
# discard the other outright. At alpha=1.0 that discarded leg was the only one
# the unscored documents were in, so they vanished from the output entirely --
# mis-ranking traded for silent document loss. alpha=0.0 lost the mirror case:
# a document carrying a real vector score whose text tokenizes to nothing is
# absent from the BM25 leg.
#
# The endpoints are now the limits of the fusion weights ([1.0, 0.0] and
# [0.0, 1.0]) rather than a separate code path, so a zero-weighted leg
# contributes 0.0 to a document's score instead of removing it from the result.

# 'gap' carries no keyword overlap with UNSCORED_QUERY but still earns a BM25
# rank (rank_bm25 scores every document in the corpus, including at 0.0); only
# text that tokenizes to nothing is absent from the BM25 leg.
ENDPOINT_DOCS = [
    {'id': 'ml', 'text': 'machine learning machine learning powers modern systems'},
    {'id': 'learn', 'text': 'learning to cook takes practice'},
    {'id': 'harbour', 'text': 'the harbour was grey and cold'},
]

# Same documents, but 'blank' tokenizes to nothing, so BM25 cannot rank it --
# the mirror of an unscored document, for the alpha=0.0 endpoint.
TEXTLESS_DOCS = [
    {'id': 'ml', 'text': 'machine learning machine learning powers modern systems'},
    {'id': 'blank', 'text': '   '},
    {'id': 'harbour', 'text': 'the harbour was grey and cold'},
]


class TestAlphaEndpointsKeepEveryDocument:
    """A zero-weighted leg contributes nothing to the score, not nothing to the result."""

    def test_vector_only_keeps_unscored_documents(self):
        """THE follow-up regression: alpha=1.0 dropped every unscored document.

        Verified counterexample from the audit: two scored documents and one
        unscored one returned ``['ml', 'harbour']`` -- 'learn' was silently gone
        from the output, not merely mis-ranked.
        """
        engine = HybridSearchEngine(alpha=1.0)
        results = engine.search(UNSCORED_QUERY, ENDPOINT_DOCS, [0.9, None, 0.4], top_k=10)

        assert set(_ids(results)) == {'ml', 'learn', 'harbour'}, f'alpha=1.0 dropped documents: {_ids(results)}'
        # The scored documents keep their pure vector ranking (0.9 before 0.4),
        # and the unscored one sorts below both rather than being interleaved.
        assert _ids(results) == ['ml', 'harbour', 'learn']

    def test_vector_only_scored_order_is_exactly_the_vector_ranking(self):
        """Keeping the unscored documents must not perturb the scored ones.

        BM25 ranks 'ml' above 'harbour' too, so use vector scores that invert
        the keyword order: if BM25 had any say, 'ml' would not come last.
        """
        engine = HybridSearchEngine(alpha=1.0)
        results = engine.search(UNSCORED_QUERY, ENDPOINT_DOCS, [0.1, None, 0.8], top_k=10)
        scored = [r['id'] for r in results if 'vector_score' in r]
        assert scored == ['harbour', 'ml'], 'BM25 leaked into the alpha=1.0 ranking'

    def test_bm25_only_keeps_documents_bm25_cannot_rank(self):
        """The alpha=0.0 mirror: a scored document with no BM25-able text.

        'blank' tokenizes to nothing so it never reaches the BM25 leg. Before
        the fix alpha=0.0 returned the BM25 leg alone and 'blank' disappeared,
        even though it carried a perfectly real vector score.
        """
        engine = HybridSearchEngine(alpha=0.0)
        results = engine.search(UNSCORED_QUERY, TEXTLESS_DOCS, [0.9, 0.8, 0.4], top_k=10)

        assert set(_ids(results)) == {'ml', 'blank', 'harbour'}, f'alpha=0.0 dropped documents: {_ids(results)}'
        # BM25 order for the documents BM25 could rank, then the one it could not.
        assert _ids(results) == ['ml', 'harbour', 'blank']

    def test_bm25_only_order_is_exactly_the_bm25_ranking(self):
        """Vector scores must not leak into the alpha=0.0 ranking.

        The vector scores below invert the keyword order; if the vector leg had
        any weight, 'harbour' would outrank 'ml'.
        """
        engine = HybridSearchEngine(alpha=0.0)
        fused = _ids(engine.search(UNSCORED_QUERY, ENDPOINT_DOCS, [0.1, 0.2, 0.9], top_k=10))
        bm25_only = _ids(engine.bm25_search(UNSCORED_QUERY, ENDPOINT_DOCS, top_k=10))
        assert fused == bm25_only

    @pytest.mark.parametrize('alpha', [0.0, 1.0])
    @pytest.mark.parametrize('docs', [ENDPOINT_DOCS, TEXTLESS_DOCS], ids=['all-rankable', 'one-textless'])
    def test_endpoints_return_exactly_the_documents_that_carry_evidence(self, alpha, docs):
        """The invariant behind both fixes, stated once and checked at both ends.

        A document is returned iff it has evidence in at least one leg: a vector
        score, or text BM25 can rank. Which leg carries it, and which ``alpha``
        weights that leg to zero, must not decide whether it appears at all.
        """
        engine = HybridSearchEngine(alpha=alpha)
        scores = [0.9, None, 0.4]
        results = engine.search(UNSCORED_QUERY, docs, scores, top_k=10)

        has_vector = {d['id'] for d, s in zip(docs, scores) if s is not None}
        has_bm25 = set(_ids(engine.bm25_search(UNSCORED_QUERY, docs, top_k=len(docs))))

        assert set(_ids(results)) == has_vector | has_bm25, (
            f'alpha={alpha} scores={scores} changed the document set: {_ids(results)}'
        )

    def test_all_unscored_still_falls_through_to_bm25_alone(self):
        """The degenerate legs keep their short-circuit -- they drop nothing.

        An empty leg holds no document, so returning the other leg unchanged
        cannot lose anything. Pin that this path still emits the raw BM25 list
        (no ``rrf_score``) at the endpoints as well as in the blended range.
        """
        results = HybridSearchEngine(alpha=1.0).search(UNSCORED_QUERY, ENDPOINT_DOCS, [None, None, None], top_k=10)
        assert _ids(results) == _ids(HybridSearchEngine(alpha=1.0).bm25_search(UNSCORED_QUERY, ENDPOINT_DOCS, top_k=10))
        assert not any('rrf_score' in r for r in results)


# ===========================================================================
# Deep-copy / mutation prevention
# ===========================================================================


class TestDeepCopyPrevention:
    def test_hybrid_search_does_not_mutate_input(self):
        engine = HybridSearchEngine(alpha=0.5)
        docs = copy.deepcopy(SAMPLE_DOCS)
        original = copy.deepcopy(docs)
        engine.search('machine learning', docs, vector_scores=[0.9, 0.1, 0.5, 0.3, 0.7], top_k=5)
        assert docs == original

    def test_bm25_result_mutation_does_not_leak_into_input(self):
        """Deep-copy guarantees nested mutation of results cannot affect inputs."""
        engine = HybridSearchEngine(alpha=0.5)
        docs = [{'id': '1', 'text': 'hello world', 'metadata': {'tag': 'orig'}}]
        results = engine.bm25_search('hello', docs, top_k=1)
        results[0]['metadata']['tag'] = 'mutated'
        assert docs[0]['metadata']['tag'] == 'orig'


# ===========================================================================
# IGlobal alpha-clamp warning
# ===========================================================================
#
# The build interpreter provides `rocketlib`, `ai.*`, and `depends`; the
# search_hybrid package imports them for real. Import the node by package name
# (file-path-based imports bypass interpreter path configuration).


class TestIGlobalAlphaClamp:
    """alpha out of range should be clamped AND warned (not silently coerced).

    The schema bounds the knobs before any engine is built: the IGlobal
    out-of-range path is the only check that runs for a stored config.

    Implementation note: the warning is captured by patching the IGlobal
    module's ``warning`` attribute through the module dict directly, rather
    than monkeypatch.setattr -- the build interpreter exposes the IGlobal
    module under a path that monkeypatch resolves to the class object, not
    the module.
    """

    @pytest.mark.parametrize(
        'bad_cfg, fragment',
        [
            ({'balanced': {'alpha': 2.5}}, 'alpha'),
            ({'balanced': {'alpha': -0.1}}, 'alpha'),
            ({'top_k': 0}, 'top_k'),
            ({'rrf_k': -1}, 'rrf_k'),
        ],
    )
    def test_out_of_range_values_are_config_errors(self, bad_cfg, fragment):
        """The schema bounds alpha to [0, 1], top_k to >= 1 and rrf_k to >= 0: resolving names the key."""
        import types

        from rocketlib.config import ConfigError

        ig = IGlobal.__new__(IGlobal)
        ig.glb = types.SimpleNamespace(logicalType='rocketride.search_hybrid', connConfig=bad_cfg)

        # The control's stored values resolve with its config, whichever door reads it first
        with pytest.raises(ConfigError) as exc:
            ig.config
        assert fragment in str(exc.value)

    def test_the_mode_sets_alpha_and_an_override_wins(self):
        """Each search mode carries its own alpha; a value stored under the mode replaces it."""
        import types

        ig = IGlobal.__new__(IGlobal)
        ig.glb = types.SimpleNamespace(logicalType='rocketride.search_hybrid', connConfig={'profile': 'semantic'})
        settings = ig.config.overlay(None)
        assert (settings.alpha, settings.top_k, settings.rrf_k) == (0.8, 10, 60)

        ig = IGlobal.__new__(IGlobal)
        ig.glb = types.SimpleNamespace(
            logicalType='rocketride.search_hybrid',
            connConfig={'profile': 'semantic', 'semantic': {'alpha': 0.6}, 'top_k': 3},
        )
        settings = ig.config.overlay(None)
        assert (settings.alpha, settings.top_k) == (0.6, 3)

        # A call switching the mode gets that mode's alpha, on the same control
        assert ig.config.overlay({'profile': 'keyword'}).alpha == 0.2
        assert ig.config.overlay({'profile': 'balanced', 'balanced.alpha': 0.9}).alpha == 0.9


# ===========================================================================
# IInstance integration (writeQuestions contract)
# ===========================================================================
#
# Restored from the original test/nodes/test_search_hybrid.py
# TestIInstanceIntegration class that was dropped during the relocation to
# nodes/test/search_hybrid/. These tests pin the post-fix IInstance contract:
#
#   - writeAnswers takes a SINGLE Answer (commit c7994358),
#   - hasListener('documents') / hasListener('answers') gate emission,
#   - an empty query short-circuits cleanly,
#   - the structured answer text uses the [Document N] (score: ...) shape.
#
# The build interpreter (`builder nodes:test`) ships rocketlib / ai.* / depends.
# Those are provided modules and are NOT stubbed -- the node package imports
# them for real. We import IInstance / IGlobal and the schema types by package
# name; outside the build interpreter the import fails and collection errors
# out, by design.

from search_hybrid.IGlobal import IGlobal  # noqa: E402
from search_hybrid.IInstance import IInstance  # noqa: E402
from ai.common.schema import Answer, Doc, Question, QuestionText  # noqa: E402


@pytest.fixture
def search_hybrid_pkg():
    """Expose the IInstance class plus the real schema types for the tests.

    Yields a SimpleNamespace exposing the node ``IInstance`` class, the real
    schema types (``Doc``, ``Question``, ``Answer``, ``QuestionText``) and an
    ``make_instance`` helper so each test can build inputs without re-defining
    them. The framework modules (``rocketlib``, ``ai.*``, ``depends``) come from
    the build interpreter and are imported, not stubbed.
    """
    import types

    def make_instance(engine, top_k=10, rrf_k=60, alpha=0.5):
        """Build an IInstance with a mock IGlobal/engine and a mock pipeline.

        The instance reaches the engine through the global's accessor and its
        knobs through ``settings`` (plan 4.1), so the mock answers
        ``search_engine()`` and the settings view is seeded on the instance.
        """
        inst = IInstance.__new__(IInstance)
        iglobal = MagicMock(spec=IGlobal)
        iglobal.engine = engine
        iglobal.search_engine.return_value = engine
        inst.IGlobal = iglobal
        # The settings view is per instance (the base caches it on _settings),
        # so two instances keep their own knobs
        inst._settings = types.SimpleNamespace(top_k=top_k, rrf_k=rrf_k, alpha=alpha)
        mock_instance = MagicMock()
        inst.instance = mock_instance
        return inst, mock_instance

    pkg = types.SimpleNamespace(
        IInstance=IInstance,
        Doc=Doc,
        Question=Question,
        Answer=Answer,
        # `Question.questions` holds QuestionText entries (each exposing `.text`).
        SubQuestion=QuestionText,
        make_instance=make_instance,
    )
    yield pkg


class TestIInstanceIntegration:
    """writeQuestions contract for the search_hybrid IInstance."""

    def test_structured_answer_output(self, search_hybrid_pkg):
        """Answer text should use the structured [Document N] (score: ...) shape.

        CHANGED FROM ORIGINAL: the original asserted ``writeAnswers`` received a
        ``list[Answer]`` and indexed ``answers[0]``. The post-fix contract
        (commit c7994358) is that writeAnswers is invoked with a SINGLE Answer,
        so we now assert on that shape directly. The textual structure
        assertions are preserved verbatim.
        """
        pkg = search_hybrid_pkg
        docs = [
            pkg.Doc(page_content='Machine learning is a subset of AI.', score=0.9, metadata=None),
            pkg.Doc(page_content='Deep learning uses neural networks.', score=0.7, metadata=None),
        ]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='machine learning')],
            documents=docs,
        )

        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)
        mock_instance.hasListener.return_value = True

        inst.writeQuestions(question)

        assert mock_instance.writeAnswers.called
        # writeAnswers takes a single Answer (NOT a list) -- the previously-fixed
        # bug. Pin the new contract so a regression to list-shape is caught.
        call_args, call_kwargs = mock_instance.writeAnswers.call_args
        assert call_kwargs == {}
        assert len(call_args) == 1
        ans = call_args[0]
        assert isinstance(ans, pkg.Answer), f'expected single Answer, got {type(ans).__name__}'
        # The node sets a plain-text answer via ``Answer.setAnswer(...)`` (the
        # real model has no ``getAnswer``); read it back from the ``answer``
        # field, mirroring how the framework persists the response.
        answer_text = ans.answer

        # Structured format -- not raw concatenation
        # "Hybrid rerank", matching the node's display title -- the node
        # re-ranks an existing candidate set, it does not search for one.
        assert 'Hybrid rerank returned' in answer_text
        assert 'results' in answer_text
        assert '[Document 1]' in answer_text
        # Score should contain actual numeric values, not 'N/A'
        assert '(score:' in answer_text
        assert 'N/A' not in answer_text

    def test_listener_gating_documents_only(self, search_hybrid_pkg):
        """Only the listened lane should receive emissions.

        With only `documents` listened, writeDocuments fires and writeAnswers
        does NOT -- pinning the per-lane hasListener gate.
        """
        pkg = search_hybrid_pkg
        docs = [pkg.Doc(page_content='hello world', score=0.5, metadata=None)]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='hello')],
            documents=docs,
        )

        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)
        mock_instance.hasListener.side_effect = lambda lane: lane == 'documents'

        inst.writeQuestions(question)

        assert mock_instance.writeDocuments.called
        assert not mock_instance.writeAnswers.called

    def test_skips_empty_query(self, search_hybrid_pkg):
        """Should skip hybrid search when query text is empty."""
        pkg = search_hybrid_pkg
        docs = [pkg.Doc(page_content='Some doc.', score=0.5, metadata=None)]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='')],
            documents=docs,
        )

        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)

        inst.writeQuestions(question)

        assert not mock_instance.writeDocuments.called
        assert not mock_instance.writeAnswers.called


# ===========================================================================
# IInstance regression: documents that arrive without a score
# ===========================================================================
#
# End-to-end cover for the PR #899 defect, exercised the way it actually
# reached users: `Doc.score` is declared `score: float = Field(None, ...)`, so
# any upstream node that does not score its documents hands this node
# `score=None`. IInstance used to coerce that to 0.0, which made the vector
# "ranking" nothing more than the order the documents arrived in.


class TestIInstanceMissingScores:
    """Unscored documents must not have their arrival order sold as a ranking."""

    # Distinct keyword relevance to the query, so the expected ordering is exact.
    _TEXTS = [
        'machine learning machine learning powers modern systems',
        'learning to cook takes practice',
        'the harbour was grey and cold',
    ]

    @staticmethod
    def _make_doc(pkg, text, score):
        """Build a Doc, leaving `score` unset when there is none.

        ``Doc.score`` is declared ``score: float = Field(None, ...)``: the
        default is None but the annotation is not Optional, so pydantic rejects
        an explicit ``score=None``. An unscored document is therefore one whose
        score was never set -- exactly what an upstream node that does not score
        its output produces.
        """
        if score is None:
            return pkg.Doc(page_content=text, metadata=None)
        return pkg.Doc(page_content=text, score=score, metadata=None)

    def test_warns_once_when_no_document_carries_a_score(self, search_hybrid_pkg, monkeypatch):
        """A missing vector signal is surfaced, not swallowed."""
        import importlib

        pkg = search_hybrid_pkg
        iinstance_mod = importlib.import_module('search_hybrid.IInstance')
        seen: list = []
        monkeypatch.setattr(iinstance_mod, 'warning', lambda msg, *a, **kw: seen.append(msg))

        docs = [self._make_doc(pkg, t, None) for t in self._TEXTS]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='machine learning')],
            documents=docs,
        )
        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)
        mock_instance.hasListener.return_value = False

        inst.writeQuestions(question)
        inst.writeQuestions(question)  # second question, same instance

        assert len(seen) == 1, f'expected exactly one warning, got {seen}'
        assert 'no vector signal' in seen[0]

    def test_warns_when_only_some_documents_carry_a_score(self, search_hybrid_pkg, monkeypatch):
        """Partially-scored input is a pipeline smell worth naming."""
        import importlib

        pkg = search_hybrid_pkg
        iinstance_mod = importlib.import_module('search_hybrid.IInstance')
        seen: list = []
        monkeypatch.setattr(iinstance_mod, 'warning', lambda msg, *a, **kw: seen.append(msg))

        docs = [
            self._make_doc(pkg, self._TEXTS[0], 0.9),
            self._make_doc(pkg, self._TEXTS[1], None),
            self._make_doc(pkg, self._TEXTS[2], 0.4),
        ]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='machine learning')],
            documents=docs,
        )
        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)
        mock_instance.hasListener.return_value = False

        inst.writeQuestions(question)

        assert len(seen) == 1
        assert '1 of 3' in seen[0]

    def test_no_warning_when_every_document_is_scored(self, search_hybrid_pkg, monkeypatch):
        """The healthy path stays quiet."""
        import importlib

        pkg = search_hybrid_pkg
        iinstance_mod = importlib.import_module('search_hybrid.IInstance')
        seen: list = []
        monkeypatch.setattr(iinstance_mod, 'warning', lambda msg, *a, **kw: seen.append(msg))

        docs = [pkg.Doc(page_content=t, score=0.5, metadata=None) for t in self._TEXTS]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='machine learning')],
            documents=docs,
        )
        engine = HybridSearchEngine(alpha=0.5)
        inst, mock_instance = pkg.make_instance(engine=engine)
        mock_instance.hasListener.return_value = False

        inst.writeQuestions(question)

        assert seen == []

    def test_none_is_passed_through_to_the_engine_not_coerced(self, search_hybrid_pkg):
        """Pin the contract at the boundary: IInstance must not send 0.0 for None."""
        pkg = search_hybrid_pkg
        captured: dict = {}

        class _SpyEngine:
            def search(self, query, documents, vector_scores, top_k, rrf_k, alpha):
                captured['vector_scores'] = vector_scores
                return []

        docs = [
            self._make_doc(pkg, self._TEXTS[0], 0.9),
            self._make_doc(pkg, self._TEXTS[1], None),
            self._make_doc(pkg, self._TEXTS[2], 0.0),
        ]
        question = pkg.Question(
            questions=[pkg.SubQuestion(text='machine learning')],
            documents=docs,
        )
        inst, mock_instance = pkg.make_instance(engine=_SpyEngine())
        mock_instance.hasListener.return_value = False

        inst.writeQuestions(question)

        # A real 0.0 stays 0.0; a missing score stays None. The two must not collapse.
        assert captured['vector_scores'] == [0.9, None, 0.0]


# ===========================================================================
# The documents a question holds are ranked
# ===========================================================================


class TestTheQuestionsDocumentsAreRanked:
    """The hybrid rerank ranks every document on the question it receives, as a client sends it."""

    def test_the_documents_a_sent_question_holds_are_ranked_and_emitted(self, search_hybrid_pkg):
        """A question parsed from a client's JSON with two documents: both are ranked and emitted."""
        pkg = search_hybrid_pkg
        question = pkg.Question.model_validate(
            {
                'type': 'keyword',
                'questions': [{'text': 'refund policy'}],
                'documents': [
                    {'page_content': 'shipping takes a week', 'score': 0.4},
                    {'page_content': 'the refund policy allows 30 days', 'score': 0.8},
                ],
            }
        )
        inst, downstream = pkg.make_instance(engine=HybridSearchEngine(alpha=0.5))

        # Only the documents lane is wired
        downstream.hasListener.side_effect = lambda lane: lane == 'documents'

        inst.writeQuestions(question)

        # Both documents were ranked and emitted, the one matching the query first
        downstream.writeDocuments.assert_called_once()
        (emitted,) = downstream.writeDocuments.call_args[0]
        assert [doc.page_content for doc in emitted] == ['the refund policy allows 30 days', 'shipping takes a week']
