# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the Context Optimizer pipeline node.

Tests cover token counting, budget allocation, truncation, history
summarization, document ranking, the full optimization pipeline, model
limit lookup, edge cases, and IGlobal / IInstance lifecycle.

The build interpreter provides ``rocketlib``, the ``ai`` package and
``depends`` (plus the native ``engLib``) at runtime, so those are imported
directly -- not stubbed. The node source is not on the interpreter's import
path by default, so -- like every other node suite -- we prepend
``nodes/src/nodes`` to import the ``context_optimizer.*`` package by name.
There is no skip fallback for the framework modules: outside the build
interpreter the ``rocketlib`` import fails and collection errors out, by design.

``tiktoken`` / ``json5`` are node-specific third-party deps installed only at
engine runtime (via ``depends``); they are absent from the unit-test
interpreter, so a deterministic test-local stub is injected below ONLY when the
real lib is missing. They are intentionally NOT placed under
``nodes/test/mocks/`` -- the engine loads that dir engine-wide via
RR_MOCK, which would shadow the real libs during the dynamic run.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

_NODES_SRC = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes'
# Front-of-path insertion with prior entries removed first.
while str(_NODES_SRC) in sys.path:
    sys.path.remove(str(_NODES_SRC))
sys.path.insert(0, str(_NODES_SRC))


def _make_tiktoken_stub() -> types.ModuleType:
    """Build a deterministic whitespace-splitting tiktoken stub.

    Used only when real tiktoken is not installed. ``cl100k_base`` is
    approximated by splitting on whitespace -- enough for the budget /
    truncation assertions the suite makes.
    """
    module = types.ModuleType('tiktoken')

    class Encoding:
        def __init__(self, name: str = 'cl100k_base') -> None:
            self.name = name

        def encode(self, text: str):
            return text.split() if text else []

        def decode(self, tokens) -> str:
            return ' '.join(tokens)

    def get_encoding(name: str = 'cl100k_base') -> Encoding:
        return Encoding(name)

    def encoding_for_model(model_name: str) -> Encoding:
        # Mirror tiktoken's model->encoding mapping closely enough for the
        # optimizer's resolution path: gpt-4o / gpt-5 -> o200k_base, everything
        # else -> cl100k_base. The stub tokenizes by whitespace regardless, so
        # the chosen name only exercises the resolution/caching branches.
        name = 'o200k_base' if model_name.startswith(('gpt-4o', 'gpt-5')) else 'cl100k_base'
        return Encoding(name)

    module.Encoding = Encoding
    module.get_encoding = get_encoding
    module.encoding_for_model = encoding_for_model
    return module


def _make_json5_stub() -> types.ModuleType:
    """Build a stdlib-json based json5 stub.

    Used only when real json5 is not installed. ``ai.common.config`` imports
    json5 at module load; the suite only triggers the import, it does not parse
    JSON5-specific syntax.
    """
    import json

    module = types.ModuleType('json5')

    class JSONError(ValueError):
        """Mirror of ``json5.JSONError`` (a ValueError subclass)."""

    def loads(s: str, **_kwargs):
        try:
            return json.loads(s)
        except json.JSONDecodeError as exc:
            raise JSONError(str(exc)) from exc

    def dumps(obj, **_kwargs) -> str:
        return json.dumps(obj)

    def load(fp, **_kwargs):
        try:
            return json.load(fp)
        except json.JSONDecodeError as exc:
            raise JSONError(str(exc)) from exc

    def dump(obj, fp, **_kwargs) -> None:
        json.dump(obj, fp)

    module.JSONError = JSONError
    module.loads = loads
    module.dumps = dumps
    module.load = load
    module.dump = dump
    return module


# tiktoken / json5 are node-specific deps absent from the unit-test interpreter
# (installed only at engine runtime via depends). Inject a test-local stub when
# the real lib is missing; this only touches THIS process, so the engine's
# separate dynamic-test subprocess still uses the real libraries.
_HAS_REAL_TIKTOKEN = importlib.util.find_spec('tiktoken') is not None
if not _HAS_REAL_TIKTOKEN:
    sys.modules['tiktoken'] = _make_tiktoken_stub()

if importlib.util.find_spec('json5') is None:
    sys.modules['json5'] = _make_json5_stub()

from ai.common.schema import Doc, Question, QuestionHistory  # noqa: E402

from context_optimizer.IGlobal import IGlobal  # noqa: E402
from context_optimizer.IInstance import (  # noqa: E402
    IInstance,
    blank_budgeted_fields,
)
from context_optimizer.optimizer import (  # noqa: E402
    DEFAULT_MODEL_NAME,
    ContextOptimizer,
)

import rocketlib  # noqa: E402  -- the engine binding the catalog is read through

from ..framework.controls import bind_call  # noqa: E402


# ===========================================================================
# Engine-registry substitutes
# ===========================================================================
#
# The catalog is read through ``rocketlib.getServiceDefinitions()`` (the
# engine's index of registered services) and ``rocketlib.getServiceSchema``
# (one node's resolved schema). The tests below install substitutes on the
# ``rocketlib`` module and exercise the production
# ``_engine_model_definitions`` path unchanged; ``engine_registry`` uses the
# real engine instead.


def _load_jsonc(path: Path) -> dict:
    """Tolerant loader for the services*.json files (comments, trailing commas).

    Test-local on purpose: production never parses these files itself any
    more -- the engine does, and hands the node the parsed definition.
    """
    text = path.read_text(encoding='utf-8')
    out, i, n = [], 0, len(text)
    in_str = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
            continue
        if text.startswith('//', i):
            i = text.find('\n', i)
            i = n if i < 0 else i
            continue
        if text.startswith('/*', i):
            j = text.find('*/', i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(c)
        i += 1
    return json.loads(re.sub(r',(\s*[}\]])', r'\1', ''.join(out)))


def _schema(profiles) -> dict:
    """A resolved schema in the engine's shape: a ``model`` selector whose branches pin their windows.

    Args:
        profiles: ``[(model id, modelTotalTokens), ...]``.
    """
    return {
        'capabilities': 0,
        'params': [],
        'properties': [
            {
                'name': 'model',
                'path': 'model',
                'type': 'string',
                'default': profiles[0][0] if profiles else '',
                'enum': {
                    model: {
                        'title': model,
                        'properties': [
                            {
                                'name': 'modelTotalTokens',
                                'path': f'{model}.modelTotalTokens',
                                'type': 'constant',
                                'default': window,
                            }
                        ],
                    }
                    for model, window in profiles
                },
            }
        ],
    }


def _install_registry(monkeypatch, index, schemas, *, calls=None, envelope=True):
    """Point ``rocketlib`` at a fake engine registry.

    By default the index is served in the engine's real shape -- the
    ``{"services": {...}, "version": N}`` envelope that
    ``IServices::getServiceSchemas`` builds; ``envelope=False`` serves a bare
    index to exercise the tolerance path. ``schemas`` maps each logical type
    to the resolved schema ``getServiceSchema`` returns for it.
    """

    def get_definitions():
        if calls is not None:
            calls.append(('index',))
        return {'services': index, 'version': 'test'} if envelope else index

    def get_schema(logical_type):
        if calls is not None:
            calls.append(('schema', logical_type))
        return schemas[logical_type]

    monkeypatch.setattr(rocketlib, 'getServiceDefinitions', get_definitions)
    monkeypatch.setattr(rocketlib, 'getServiceSchema', get_schema)


def _definitions(class_types, **nodes):
    """Build a synthetic (index, schemas) pair: name -> [(model, window), ...]."""
    index, schemas = {}, {}
    for name, profiles in nodes.items():
        index[name] = {'classType': list(class_types)}
        schemas[name] = _schema(profiles)
    return index, schemas


def _llm_definitions(**nodes):
    """Chat-LLM definitions (``classType: ["llm"]``)."""
    return _definitions(['llm'], **nodes)


@pytest.fixture
def engine_registry():
    """The real engine registry: the resolved schema of every node the engine loaded."""
    return ContextOptimizer._engine_model_definitions()


@pytest.fixture
def empty_registry(monkeypatch):
    """An engine with no LLM nodes registered (the catalog is empty)."""
    _install_registry(monkeypatch, {}, {})


@pytest.fixture
def default_config() -> dict[str, Any]:
    """Default optimizer configuration."""
    return {
        'model_name': 'gpt-5',
        'max_context_tokens': 0,
        'system_prompt_budget_pct': 10,
        'query_budget_pct': 15,
        'document_budget_pct': 50,
        'history_budget_pct': 25,
    }


@pytest.fixture
def optimizer(default_config) -> ContextOptimizer:
    """Create optimizer with default config."""
    return ContextOptimizer(default_config)


@pytest.fixture
def small_budget_config() -> dict[str, Any]:
    """Config with a very small context window for easy testing."""
    return {
        'model_name': 'custom',
        'max_context_tokens': 100,
        'system_prompt_budget_pct': 10,
        'query_budget_pct': 15,
        'document_budget_pct': 50,
        'history_budget_pct': 25,
    }


@pytest.fixture
def small_optimizer(small_budget_config) -> ContextOptimizer:
    """Create optimizer with small token budget for edge-case testing."""
    return ContextOptimizer(small_budget_config)


# ===========================================================================
# Budget allocation tests
# ===========================================================================


class TestBudgetAllocation:
    """Tests for allocate_budget."""

    def test_over_100_pct_normalizes(self, optimizer):
        """Percentages > 100 should be normalized so total <= budget."""
        budget = optimizer.allocate_budget(1000, {'system_prompt': 50, 'query': 50, 'documents': 50, 'history': 50})
        total = sum(budget.values())
        assert total <= 1000


# ===========================================================================
# History summarization tests
# ===========================================================================


class TestHistorySummarization:
    """Tests for summarize_history."""

    def test_history_fits_no_truncation(self, optimizer):
        messages = [
            {'role': 'user', 'content': 'Hi'},
            {'role': 'assistant', 'content': 'Hello'},
        ]
        result = optimizer.summarize_history(messages, 100000)
        assert len(result) == 2

    def test_budget_below_role_overhead_returns_empty(self, optimizer):
        """Below one message's role overhead, nothing can be returned.

        Every returned message costs ``count_tokens(role) + 4`` before a single
        content token is spent (the accounting ``_message_tokens`` uses). When
        ``max_tokens`` is smaller than that, even an empty-content message
        overshoots, so both the single-message branch and the
        ``budget_for_recent <= 0`` fallback must return ``[]`` rather than a
        message that breaks the documented budget.
        """
        single = [{'role': 'user', 'content': 'hello world from the single message branch'}]
        many = [
            {'role': 'user', 'content': 'hello world from the fallback branch'},
            {'role': 'assistant', 'content': 'a reply that will not fit either'},
            {'role': 'user', 'content': 'and one more turn on top of that'},
        ]
        overhead = optimizer.count_tokens('user') + 4

        for messages in (single, many):
            # Strictly below the overhead: nothing fits, so nothing is returned.
            for budget in range(0, overhead):
                assert optimizer.summarize_history(messages, budget) == []

            # Exactly at the overhead an empty-content message still fits, and
            # it must cost no more than the budget it was given.
            result = optimizer.summarize_history(messages, overhead)
            assert len(result) == 1
            assert result[0]['content'] == ''
            assert optimizer._message_tokens(result[0]) <= overhead

    def test_preserves_first_and_last_with_summary(self, optimizer):
        """With many messages and tight budget, first + placeholder + last should appear."""
        messages = [
            {'role': 'system', 'content': 'Be helpful.'},
        ] + [
            {
                'role': 'user' if i % 2 == 0 else 'assistant',
                'content': f'This is a medium length message number {i} in the conversation.',
            }
            for i in range(10)
        ]
        result = optimizer.summarize_history(messages, 50)
        assert result[0]['content'] == 'Be helpful.'
        # Should have been compressed
        assert len(result) <= len(messages)


# ===========================================================================
# Document ranking tests
# ===========================================================================


class TestDocumentRanking:
    """Tests for rank_documents."""

    def test_ranking_by_relevance(self, optimizer):
        docs = [
            {'content': 'The weather is sunny today.'},
            {'content': 'Python programming language is great.'},
            {'content': 'Python programming with decorators and generators.'},
        ]
        result = optimizer.rank_documents(docs, 'Python programming', 10000)
        # Python docs should come first
        assert 'Python' in result[0]['content']

    def test_budget_limits_documents(self, small_optimizer):
        docs = [
            {'content': 'Document one with some text. ' * 20},
            {'content': 'Document two with some text. ' * 20},
            {'content': 'Document three with some text. ' * 20},
        ]
        result = small_optimizer.rank_documents(docs, 'text', 10)
        assert len(result) < len(docs)

    def test_empty_query_preserves_order(self, optimizer):
        docs = [
            {'content': 'First'},
            {'content': 'Second'},
            {'content': 'Third'},
        ]
        result = optimizer.rank_documents(docs, '', 10000)
        assert result[0]['content'] == 'First'
        assert result[1]['content'] == 'Second'

    def test_scored_budget_picks_top_scoring_subset(self, optimizer):
        """When the budget only fits some docs, the highest-scoring win even if
        they arrive last in the unsorted input.
        """
        # Equal-cost docs (~11 tokens each) so selection is driven purely by
        # score.  A ~25-token budget fits exactly two of the three.  The two
        # highest scorers (mid, high) must be kept; the lowest (low) dropped --
        # even though 'high' arrives last in the unsorted input.
        docs = [
            {'id': 'low', 'content': 'alpha ' * 10, 'score': 0.2},
            {'id': 'mid', 'content': 'alpha ' * 10, 'score': 0.5},
            {'id': 'high', 'content': 'alpha ' * 10, 'score': 0.9},
        ]
        result = optimizer.rank_documents(docs, 'query', 25)
        kept = {d['id'] for d in result}
        assert kept == {'high', 'mid'}

    def test_missing_score_sinks_below_scored(self, optimizer):
        """A doc without a score ranks below every scored doc (missing = -inf)."""
        docs = [
            {'content': 'no score here'},
            {'content': 'scored doc', 'score': 0.3},
        ]
        result = optimizer.rank_documents(docs, 'query', 10000)
        assert result[0]['content'] == 'scored doc'
        assert result[1]['content'] == 'no score here'


# ===========================================================================
# Model limit lookup tests
# ===========================================================================


class TestModelLimits:
    """Tests for context-window resolution: live catalog, fallback table, default."""

    def test_fallback_table_never_disagrees_with_catalog(self, engine_registry):
        """MODEL_LIMITS must not contradict the live llm_* catalog.

        The table is a fallback, so wherever the catalog also publishes an id
        the two have to state the same context window -- otherwise the node
        would report a different budget depending on whether the sibling
        ``llm_*`` nodes happen to be deployed next to it. Ids the catalog does
        not publish (the abbreviated family aliases, and names only available
        under a provider-scoped id) are the table's own business and are not
        checked here.

        If ``tools/sync_models`` moves a window, this test is the signal to
        refresh MODEL_LIMITS (or drop the key and let the catalog answer).
        """
        catalog = ContextOptimizer.model_catalog()
        if not catalog:
            pytest.skip('no llm_* catalog in this build')
        shared = sorted(set(catalog) & set(ContextOptimizer.MODEL_LIMITS))
        assert shared, 'MODEL_LIMITS and the catalog share no model id'
        disagreements = {
            model: (ContextOptimizer.MODEL_LIMITS[model], catalog[model])
            for model in shared
            if ContextOptimizer.MODEL_LIMITS[model] != catalog[model]
        }
        assert not disagreements, (
            f'MODEL_LIMITS is stale against the llm_* catalog (model: table vs catalog): {disagreements}'
        )

    def test_unknown_model_uses_conservative_floor(self, empty_registry):
        """An id nothing knows is budgeted at the smallest known window, never above."""
        config = {'model_name': 'unknown-model-xyz', 'max_context_tokens': 0}
        opt = ContextOptimizer(config)
        assert opt._total_limit == min(ContextOptimizer.MODEL_LIMITS.values())
        assert 'unknown-model-xyz' in opt._warned_unknown_models

    def test_unknown_model_never_exceeds_a_catalogued_window(self, monkeypatch):
        """A small catalogued model drags the unknown-model budget down with it."""
        _install_registry(monkeypatch, *_llm_definitions(llm_tiny=[('tiny-4k', 4096)]))
        opt = ContextOptimizer({'model_name': 'unknown-model-xyz', 'max_context_tokens': 0})
        assert opt._total_limit == 4096
        assert opt.conservative_model_limit() == 4096


class TestModelCatalog:
    """Tests for the live model catalog read through the engine registry."""

    @staticmethod
    def _model_selectors(service: dict):
        """Every ``model`` selector a converted services file declares (its enum keyed by model id)."""
        candidates = list(service.get('propertyDefinitions', {}).items())
        candidates += [(spec.get('name', ''), spec) for spec in service.get('properties', []) if isinstance(spec, dict)]
        for name, field in candidates:
            if isinstance(field, dict) and name.rsplit('.', 1)[-1] == 'model' and isinstance(field.get('enum'), dict):
                yield field

    @classmethod
    def _declared_ids_by_node(cls) -> dict[str, set[str]]:
        """Model ids each converted source-tree ``llm_*`` node declares, read independently.

        Parsed straight from the services files by the test's own loader
        rather than through :meth:`ContextOptimizer._load_model_catalog`, so
        the assertions below are a real check on the loader and not a
        restatement of it. A node in the ``propertyDefinitions`` format
        declares its models as the branches of a ``model`` selector and the
        window as a ``modelTotalTokens`` default; a file still in the old
        format declares nothing the catalog can read.
        """
        declared: dict[str, set[str]] = {}
        for path in sorted(_NODES_SRC.glob('llm_*/services*.json')):
            service = _load_jsonc(path)
            if 'properties' not in service or 'modelTotalTokens' not in path.read_text(encoding='utf-8'):
                continue
            ids = {model for selector in cls._model_selectors(service) for model in selector['enum'] if model}
            if ids:
                declared.setdefault(path.parent.name, set()).update(ids)
        return declared

    def test_catalog_is_discovered(self, engine_registry):
        """Every converted source-tree llm_* node's models reach the catalog via the registry.

        Asserted structurally on purpose: no individual model id is named
        here. The catalog contents are owned by ``tools/sync_models`` and
        move whenever a provider renames or retires a model, so pinning ids
        would make an unrelated model-sync PR red-line this suite. What must
        hold is the shape -- a mapping of ids to positive integer windows --
        and that no converted provider is silently dropped.
        """
        catalog = ContextOptimizer.model_catalog()
        assert isinstance(catalog, dict)
        for model, limit in catalog.items():
            assert isinstance(model, str) and model, f'non-string catalog key: {model!r}'
            assert isinstance(limit, int) and not isinstance(limit, bool) and limit > 0, (
                f'{model} has a non-positive context window: {limit!r}'
            )

        declared = self._declared_ids_by_node()
        assert declared, 'no llm_* node declares its models in the propertyDefinitions format'
        for node, ids in declared.items():
            assert ids & set(catalog), f'no model id from {node} reached the catalog'

    @pytest.mark.parametrize(
        'raw',
        [
            None,
            {'services': 'not-a-dict', 'version': 1},
        ],
    )
    def test_unusable_registry_index_yields_empty_catalog(self, monkeypatch, raw):
        monkeypatch.setattr(rocketlib, 'getServiceDefinitions', lambda: raw)
        monkeypatch.setattr(rocketlib, 'getServiceSchema', lambda lt: pytest.fail('must not be called'))
        assert ContextOptimizer.model_catalog() == {}

    def test_non_llm_windows_are_catalogued_but_never_lower_the_floor(self, monkeypatch):
        """An embedding input limit resolves by id, yet an unknown chat model is not budgeted at it."""
        index, definitions = _definitions(['embedding'], embedding_x=[('text-embed-tiny', 2048)])
        i2, d2 = _llm_definitions(llm_big=[('chat-big', 200000)])
        index.update(i2)
        definitions.update(d2)
        _install_registry(monkeypatch, index, definitions)
        assert ContextOptimizer.model_catalog()['text-embed-tiny'] == 2048
        opt = ContextOptimizer({'model_name': 'unknown-chat', 'max_context_tokens': 0})
        assert opt.conservative_model_limit() == min(ContextOptimizer.MODEL_LIMITS.values())
        assert opt.conservative_model_limit() > 2048

    def test_registry_failures_degrade_to_empty_or_partial(self, monkeypatch):
        """A raising index means no catalog; one raising definition is skipped."""

        def _raise():
            raise RuntimeError('boom')

        monkeypatch.setattr(rocketlib, 'getServiceDefinitions', _raise)
        assert ContextOptimizer.model_catalog() == {}

        index = {'llm_ok': {'classType': ['llm']}, 'llm_broken': {'classType': ['llm']}}

        def get_schema(logical_type):
            if logical_type == 'llm_broken':
                raise RuntimeError('engine says no')
            return _schema([('ok-1', 5000)])

        monkeypatch.setattr(rocketlib, 'getServiceDefinitions', lambda: index)
        monkeypatch.setattr(rocketlib, 'getServiceSchema', get_schema)
        assert ContextOptimizer.model_catalog() == {'ok-1': 5000}

    def test_registry_refresh_is_seen_without_a_restart(self, monkeypatch):
        """No class-level cache: a changed registry is visible to the next optimizer."""
        _install_registry(monkeypatch, *_llm_definitions(llm_v1=[('model-r', 16000)]))
        first = ContextOptimizer({'model_name': 'model-r', 'max_context_tokens': 0})
        assert first._total_limit == 16000

        _install_registry(monkeypatch, *_llm_definitions(llm_v1=[('model-r', 64000)]))
        second = ContextOptimizer({'model_name': 'model-r', 'max_context_tokens': 0})
        assert second._total_limit == 64000
        assert first._total_limit == 16000, 'an existing optimizer keeps the snapshot it budgeted with'

    def test_ambiguous_bare_alias_is_dropped(self, monkeypatch):
        """Two gateways disagreeing about a bare name means no alias at all."""
        _install_registry(
            monkeypatch,
            *_llm_definitions(llm_a_gateway=[('a/model-z', 128000)], llm_b_gateway=[('b/model-z', 1048576)]),
        )
        catalog = ContextOptimizer.model_catalog()
        assert 'model-z' not in catalog
        assert catalog['a/model-z'] == 128000
        assert catalog['b/model-z'] == 1048576

    def test_conflicting_limits_keep_the_smaller(self, monkeypatch):
        """The same id in two definitions resolves to the safer window."""
        _install_registry(monkeypatch, *_llm_definitions(llm_one=[('model-y', 262144)], llm_two=[('model-y', 128000)]))
        assert ContextOptimizer.model_catalog()['model-y'] == 128000

    def test_malformed_definitions_are_ignored(self, monkeypatch):
        """Schemas without a usable model window degrade to the fallback table."""
        index = {
            'llm_broken': {'classType': ['llm']},
            'llm_odd': {'classType': ['llm']},
            'llm_none': {'classType': ['llm']},
        }
        schemas = {
            'llm_broken': 'not a dict',
            'llm_odd': {'capabilities': 0, 'params': [], 'properties': 'not a list'},
            'llm_none': _schema([('m', True)]),
        }
        _install_registry(monkeypatch, index, schemas)
        assert ContextOptimizer.model_catalog() == {}
        opt = ContextOptimizer({'model_name': 'gpt-5.4', 'max_context_tokens': 0})
        assert opt._total_limit == ContextOptimizer.MODEL_LIMITS['gpt-5.4']


class TestEdgeCases:
    """Edge cases: empty inputs, over-budget, single message, etc."""

    def test_very_long_system_prompt(self, small_optimizer):
        """Extremely long system prompt should be truncated gracefully."""
        long_prompt = 'Be helpful. ' * 500
        result = small_optimizer.optimize(question='Hi', system_prompt=long_prompt)
        assert result['metadata']['tokens_used'] <= small_optimizer._total_limit + 10  # small tolerance

    def test_components_truncated_list(self, small_optimizer):
        """components_truncated should list which components were cut."""
        result = small_optimizer.optimize(
            question='A very long question. ' * 100,
            system_prompt='Long system prompt. ' * 100,
            documents=[{'content': 'Long doc. ' * 100}],
            history=[{'role': 'user', 'content': 'Long msg. ' * 100}],
        )
        truncated = result['metadata']['components_truncated']
        assert isinstance(truncated, list)
        # At least some components should be truncated with such a small budget
        assert len(truncated) > 0


# ===========================================================================
# IGlobal / IInstance lifecycle tests (mocked)
# ===========================================================================


def _control(conn_config, monkeypatch):
    """One control on a stored config (the real resolver), its catalog loads counted."""
    loads = []
    real_load = ContextOptimizer.load_catalog.__func__

    def counting_load(cls):
        loads.append(1)
        return real_load(cls)

    monkeypatch.setattr(ContextOptimizer, 'load_catalog', classmethod(counting_load))
    iglobal = IGlobal()
    iglobal.glb = types.SimpleNamespace(logicalType='context_optimizer', id='node_1', connConfig=conn_config)
    iglobal.beginGlobal()
    return iglobal, loads


class TestIGlobalLifecycle:
    """One control: the catalog is loaded once; each call builds its optimizer from its settings."""

    def test_one_control_serves_two_calls_with_their_own_budgets(self, monkeypatch):
        """Two calls with different model, window and budgets share one catalog load."""
        iglobal, loads = _control({}, monkeypatch)
        first = bind_call(IInstance(), iglobal)
        second = bind_call(
            IInstance(),
            iglobal,
            {'mode': 'manual', 'manual.max_context_tokens': 4000, 'document_budget_pct': 70},
        )
        for inst in (first, second):
            inst.beginInstance()

        assert loads == [1]
        assert (first.optimizer.model_name, first.optimizer.max_context_tokens) == ('gpt-5', 0)
        assert first.optimizer.document_budget_pct == 50
        assert (second.optimizer.model_name, second.optimizer.max_context_tokens) == ('custom', 4000)
        assert second.optimizer.document_budget_pct == 70
        assert first.optimizer._catalog is second.optimizer._catalog is iglobal.catalog.windows

    def test_end_global_cleanup(self):
        """EndGlobal should release the catalog."""
        iglobal = IGlobal.__new__(IGlobal)
        iglobal.catalog = MagicMock()

        iglobal.endGlobal()

        assert iglobal.catalog is None


def _write_questions(inst, question) -> None:
    """Call writeQuestions and require it to end in preventDefault().

    The node forwards the question itself, so it must stop the engine's default
    forward; the real preventDefault() raises APERR(Ec.PreventDefault). A normal
    return would mean downstream also receives the untrimmed original.

    Args:
        inst: The IInstance under test.
        question: The Question to write.
    """
    with pytest.raises(rocketlib.APERR) as raised:
        inst.writeQuestions(question)
    assert raised.value.ec == rocketlib.Ec.PreventDefault, f'writeQuestions failed: {raised.value}'


class TestIInstanceLifecycle:
    """Test the IInstance class with a mocked optimizer."""

    def _make_instance(self, optimizer=None):
        inst = IInstance.__new__(IInstance)
        inst.optimizer = optimizer  # built by beginInstance from the call's settings
        inst.instance = MagicMock()
        return inst

    def test_passthrough_when_no_optimizer(self):
        """When optimizer is None, question should pass through unchanged."""
        inst = self._make_instance(optimizer=None)

        q = Question()
        q.addQuestion('Hello?')

        _write_questions(inst, q)

        inst.instance.writeQuestions.assert_called_once()

    def test_deep_copy_preserves_original(self):
        """WriteQuestions should deep-copy the question before modifying."""
        inst = self._make_instance(optimizer=MagicMock())

        # Configure the mock optimizer to return a result
        inst.optimizer.optimize.return_value = {
            'system_prompt': 'opt_sys',
            'question': 'opt_q',
            'documents': [],
            'history': [],
            'metadata': {
                'tokens_used': 10,
                'tokens_saved': 5,
                'components_truncated': [],
                'model': 'gpt-5',
                'total_limit': 128000,
                'budget': {},
            },
        }

        q = Question()
        q.addQuestion('Original question')
        original_text = q.questions[0].text

        _write_questions(inst, q)

        # Original should be unchanged
        assert q.questions[0].text == original_text

    def test_empty_questions_with_optimized_result_logs_debug(self):
        """When question.questions is empty but optimizer returns a question, a debug log should fire."""
        mock_opt = MagicMock()
        mock_opt.optimize.return_value = {
            'system_prompt': 'optimized',
            'question': 'optimized question text',
            'documents': [],
            'history': [],
            'metadata': {
                'tokens_used': 10,
                'tokens_saved': 0,
                'components_truncated': [],
                'model': 'gpt-5',
                'total_limit': 128000,
                'budget': {},
            },
        }
        inst = self._make_instance(optimizer=mock_opt)

        q = Question()
        q.questions = []  # explicitly empty

        with patch('context_optimizer.IInstance.debug') as mock_debug:
            _write_questions(inst, q)

        # A debug log about discarding the orphaned question text should have
        # fired. Assert on the salient signal -- the word "discarding" plus the
        # forwarded text -- rather than the exact sentence, so harmless wording
        # tweaks in IInstance.debug do not break this test.
        logged = ' '.join(str(call.args[0]) for call in mock_debug.call_args_list if call.args)
        assert 'discarding' in logged
        assert 'optimized question text' in logged
        # Question should still be forwarded
        inst.instance.writeQuestions.assert_called_once()


# ===========================================================================
# Input validation tests (issues #4 and #5)
# ===========================================================================


class TestInputValidation:
    """Tests for non-numeric input handling and budget percentage validation."""

    def test_non_numeric_budget_pct(self):
        """Non-numeric budget percentage should default to 0."""
        config = {'model_name': 'gpt-5', 'system_prompt_budget_pct': 'bad'}
        opt = ContextOptimizer(config)
        assert opt.system_prompt_budget_pct == 0.0


# ===========================================================================
# Two-pass optimization tests (issue #6)
# ===========================================================================


class TestTwoPassOptimization:
    """Tests for the two-pass budget redistribution approach."""

    def test_pass1_no_truncation_when_fits(self, optimizer):
        """When all content fits within the total limit, nothing should be truncated."""
        result = optimizer.optimize(
            question='Short question',
            system_prompt='Be helpful.',
            documents=[{'content': 'A small document.'}],
            history=[{'role': 'user', 'content': 'Hi'}],
        )
        assert result['metadata']['tokens_saved'] == 0
        assert result['metadata']['components_truncated'] == []
        assert result['question'] == 'Short question'
        assert result['system_prompt'] == 'Be helpful.'


# ===========================================================================
# Budget-invariant regression tests (CodeRabbit round 1b)
# ===========================================================================


class TestBudgetInvariants:
    """Every component helper must keep its result inside the budget it is given.

    ``optimize()`` allocates a per-component budget and then trusts each helper
    to honour it, so an overshoot here silently blows the model's context
    window. The sweeps below walk every budget from 0 up to the input's full
    cost, which is what makes them meaningful under either tokenizer (the real
    ``tiktoken`` BPE or this suite's whitespace stub).
    """

    # A text whose sentences cost more together than apart under BPE: joining
    # on a single space does not always merge into the following token, so the
    # greedy per-sentence tally in truncate_to_budget can undercount.
    JOIN_SENSITIVE = (
        'Alpha beta gamma. 12345 67890. Delta epsilon. Extra sentence here to force truncation of the tail.'
    )

    def test_truncate_to_budget_never_exceeds_budget(self, optimizer):
        text = self.JOIN_SENSITIVE
        full = optimizer.count_tokens(text)
        assert full > 4, 'sweep needs a multi-token text'
        for max_tokens in range(full + 2):
            result = optimizer.truncate_to_budget(text, max_tokens)
            assert optimizer.count_tokens(result) <= max_tokens, (
                f'truncate_to_budget returned {optimizer.count_tokens(result)} tokens for a '
                f'{max_tokens}-token budget: {result!r}'
            )

    def test_truncate_to_budget_still_prefers_sentence_boundaries(self, optimizer):
        """The re-measure guard must not turn every call into a token-level cut."""
        text = 'First sentence. Second sentence. Third sentence.'
        two = optimizer.count_tokens('First sentence. Second sentence.')
        result = optimizer.truncate_to_budget(text, two)
        assert result == 'First sentence. Second sentence.'

    def test_summarize_history_never_exceeds_budget(self, optimizer):
        """The summary placeholder gains tokens when the omitted count is filled in."""
        messages = [{'role': 'user', 'content': f'message number {i} with some filler words here'} for i in range(12)]
        total = sum(optimizer._message_tokens(m) for m in messages)
        # A message costs its role plus 4 tokens of framing even when empty, so
        # budgets below that floor cannot be met by any non-empty return value.
        floor = optimizer.count_tokens('user') + 4
        for max_tokens in range(floor, total + 2):
            result = optimizer.summarize_history(messages, max_tokens)
            used = sum(optimizer._message_tokens(m) for m in result)
            assert used <= max_tokens, (
                f'summarize_history returned {used} tokens for a {max_tokens}-token budget: {result!r}'
            )


class TestSharedQueryBudget:
    """Tests for truncate_each_to_budget, which keeps one entry per input."""

    def test_empty_input(self, optimizer):
        assert optimizer.truncate_each_to_budget([], 100) == []

    def test_shared_budget_is_respected(self, optimizer):
        texts = ['alpha ' * 30, 'beta ' * 10, 'gamma ' * 20]
        total = sum(optimizer.count_tokens(t) for t in texts)
        for max_tokens in range(total + 2):
            result = optimizer.truncate_each_to_budget(texts, max_tokens)
            assert len(result) == len(texts)
            used = sum(optimizer.count_tokens(t) for t in result)
            assert used <= max_tokens, f'{used} tokens spent against a {max_tokens}-token budget'

    def test_larger_entries_receive_larger_shares(self, optimizer):
        texts = ['alpha ' * 40, 'beta ' * 4]
        result = optimizer.truncate_each_to_budget(texts, 20)
        assert optimizer.count_tokens(result[0]) > optimizer.count_tokens(result[1])


class TestNaNBudgetPercentage:
    """NaN satisfies neither ``< 0`` nor ``> 100``, so it needs its own guard."""

    def test_nan_percentage_does_not_break_allocation(self, default_config):
        """Left unguarded this raises ValueError inside allocate_budget's int()."""
        opt = ContextOptimizer({**default_config, 'document_budget_pct': float('nan')})
        budget = opt.allocate_budget(1000)
        assert budget['documents'] == 0
        assert sum(budget.values()) <= 1000

    def test_infinity_is_still_clamped(self, default_config):
        opt = ContextOptimizer({**default_config, 'document_budget_pct': float('inf')})
        assert opt.document_budget_pct == 100.0
        opt = ContextOptimizer({**default_config, 'document_budget_pct': float('-inf')})
        assert opt.document_budget_pct == 0.0


class TestMultiEntryQuestions:
    """Every QuestionText entry must survive the node.

    Downstream embedding nodes embed each entry (see
    ``embedding_transformer/sentenceTransformer.py``) and the document stores
    read per-entry embedding metadata, so dropping entries here loses both.
    """

    @staticmethod
    def _instance(optimizer):
        inst = IInstance.__new__(IInstance)
        inst.optimizer = optimizer  # built by beginInstance from the call's settings
        inst.instance = MagicMock()
        return inst

    @staticmethod
    def _question(*texts):
        q = Question()
        for text in texts:
            q.addQuestion(text)
        for idx, entry in enumerate(q.questions):
            entry.embedding_model = f'model-{idx}'
            entry.embedding = [float(idx)]
        return q

    def test_all_entries_survive_when_nothing_is_truncated(self, optimizer):
        inst = self._instance(optimizer)
        _write_questions(inst, self._question('First question?', 'Second question?', 'Third question?'))

        forwarded = inst.instance.writeQuestions.call_args.args[0]
        assert [e.text for e in forwarded.questions] == ['First question?', 'Second question?', 'Third question?']
        assert [e.embedding_model for e in forwarded.questions] == ['model-0', 'model-1', 'model-2']
        assert [e.embedding for e in forwarded.questions] == [[0.0], [1.0], [2.0]]

    def test_all_entries_survive_when_the_query_is_truncated(self, small_budget_config):
        opt = ContextOptimizer({**small_budget_config, 'max_context_tokens': 40})
        inst = self._instance(opt)
        texts = ('alpha ' * 200, 'beta ' * 200, 'gamma ' * 200)
        _write_questions(inst, self._question(*texts))

        forwarded = inst.instance.writeQuestions.call_args.args[0]
        assert len(forwarded.questions) == 3, 'no entry may be dropped'
        # Embedding metadata rides along with each surviving entry.
        assert [e.embedding_model for e in forwarded.questions] == ['model-0', 'model-1', 'model-2']
        # The entries together stay inside the shared query budget.
        query_budget = opt.allocate_budget(40)['query']
        used = sum(opt.count_tokens(e.text) for e in forwarded.questions)
        assert used <= query_budget, f'{used} tokens spent against a {query_budget}-token query budget'
        # Something was actually trimmed -- otherwise this asserts nothing.
        assert used < sum(opt.count_tokens(t) for t in texts)

    def test_single_entry_takes_the_optimized_text_directly(self, small_budget_config):
        opt = ContextOptimizer({**small_budget_config, 'max_context_tokens': 40})
        inst = self._instance(opt)
        text = 'alpha ' * 200
        _write_questions(inst, self._question(text))

        forwarded = inst.instance.writeQuestions.call_args.args[0]
        assert len(forwarded.questions) == 1
        assert forwarded.questions[0].text.startswith('alpha')
        assert opt.count_tokens(text) > 40, 'input must exceed the window for this to assert anything'
        assert opt.count_tokens(forwarded.questions[0].text) <= opt.allocate_budget(40)['query']


class TestScopedIdEncoding:
    """A provider-scoped id must pick the tokenizer its bare name would pick.

    ``resolve_model_limit`` already falls back to the bare name, so
    ``openai/gpt-5`` resolves the 400k gpt-5 window. Before this fix
    ``encoding_name_for_model`` did not strip the provider prefix, so the
    override table missed, ``tiktoken.encoding_for_model`` raised KeyError and
    the count silently fell back to cl100k_base -- the gpt-5 window measured
    with the wrong ruler.
    """

    def test_scoped_id_limit_and_encoding_agree(self, tmp_path, monkeypatch):
        """The window and the tokenizer must come from the same model.

        With no LLM nodes registered the catalog is empty, so the limit is reached through
        the MODEL_LIMITS bare-name fallback -- the exact path that used to pair
        the gpt-5 window with the cl100k_base tokenizer.
        """
        _install_registry(monkeypatch, {}, {})  # an engine with no LLM nodes -> empty catalog
        scoped = ContextOptimizer({'model_name': 'openai/gpt-5', 'max_context_tokens': 0})
        bare = ContextOptimizer({'model_name': 'gpt-5', 'max_context_tokens': 0})
        assert scoped._total_limit == bare._total_limit == ContextOptimizer.MODEL_LIMITS['gpt-5']
        assert scoped._resolve_encoding_name() == bare._resolve_encoding_name() == 'o200k_base'

    @pytest.mark.skipif(
        not _HAS_REAL_TIKTOKEN,
        reason='the tiktoken stub splits on whitespace, so no two encodings can disagree',
    )
    def test_scoped_id_token_counts_match_the_bare_id(self, default_config):
        """cl100k_base and o200k_base disagree most on non-ASCII text."""
        text = (
            '\u65e5\u672c\u8a9e\u306e\u30c6\u30ad\u30b9\u30c8\u3092\u305f\u304f\u3055\u3093\u66f8\u304d\u307e\u3059\u3002'
            * 30
        )
        scoped = ContextOptimizer({**default_config, 'model_name': 'openai/gpt-5'})
        bare = ContextOptimizer({**default_config, 'model_name': 'gpt-5'})
        wrong = ContextOptimizer({**default_config, 'model_name': 'gpt-4'})
        assert scoped.count_tokens(text) == bare.count_tokens(text)
        # Guard against a vacuous pass: the two encodings really do differ here.
        assert wrong.count_tokens(text) != bare.count_tokens(text)

    def test_optimize_override_accepts_a_scoped_id(self, default_config):
        opt = ContextOptimizer({**default_config, 'model_name': 'gpt-4'})
        assert opt.optimize(question='Test', model='openai/gpt-5')['metadata']['encoding'] == 'o200k_base'


class TestModelNameValidation:
    """``model_name`` is declared a string, and the optimizer guards it on its own too.

    The resolver types the node config, but ``ContextOptimizer`` is also built
    straight from dicts (callers, these tests), where a ``"model_name": null``
    once reached ``resolve_model_limit`` and raised
    ``AttributeError: 'NoneType' object has no attribute 'rsplit'`` inside
    ``beginGlobal``, taking the whole node down.
    """

    @pytest.mark.parametrize('value', [''])
    def test_invalid_model_name_does_not_raise_without_an_override(self, value):
        """max_context_tokens=0 is what forces the resolve_model_limit call."""
        opt = ContextOptimizer({'model_name': value, 'max_context_tokens': 0})
        assert opt.model_name == DEFAULT_MODEL_NAME
        assert opt.optimize(question='Test')['metadata']['model'] == DEFAULT_MODEL_NAME


# ===========================================================================
# Un-budgeted prompt overhead
# ===========================================================================
#
# ``optimize`` used to total only the four budgeted components, but
# ``Question.getPrompt()`` also renders ``instructions`` (the ``prompt`` node
# appends there), ``examples``, ``context`` (retrieval fills it), ``goals``,
# and a skeleton of ``### ...`` headers / ``Document N) Content:`` prefixes /
# CRLF joins. A question whose four fields fit could therefore be waved
# through pass 1 while the rendered prompt was already over the window -- the
# exact failure this node exists to prevent.


def _overhead_warnings(mock_warning) -> list:
    """Warnings about the un-budgeted sections filling the window."""
    return [c for c in mock_warning.call_args_list if 'does not budget' in str(c)]


class TestUnbudgetedPromptOverhead:
    """The overhead is measured from the real rendering and charged to the window."""

    def test_blanked_copy_keeps_the_markup_and_drops_the_budgeted_content(self):
        q = Question(role='ROLEBODY')
        q.addQuestion('QUESTIONBODY')
        q.addInstruction('Focus', 'INSTRUCTIONBODY')
        q.addExample('EXAMPLEGIVEN', 'EXAMPLERESULT')
        q.addContext('CONTEXTBODY')
        q.addGoal('GOALBODY')
        q.addHistory(QuestionHistory(role='user', content='HISTORYBODY'))
        q.addDocuments(Doc(page_content='DOCUMENTBODY'))

        skeleton = blank_budgeted_fields(q).getPrompt()

        # The four budgeted fields are gone -- the optimizer counts those itself.
        for gone in ('ROLEBODY', 'QUESTIONBODY', 'HISTORYBODY', 'DOCUMENTBODY'):
            assert gone not in skeleton, f'{gone} would be counted twice'
        # Everything the node cannot trim is still there, markup included.
        for kept in (
            'INSTRUCTIONBODY',
            'EXAMPLEGIVEN',
            'EXAMPLERESULT',
            'CONTEXTBODY',
            'GOALBODY',
            '### System Instructions:',
            '### Examples:',
            '### Conversation History:',
            '### Context:',
            '### Documents:',
            '### Ultimate Goal:',
            '### Current Task:',
            'Document 1) Content:',
            'user:',
        ):
            assert kept in skeleton, f'{kept} is part of the rendered prompt and must be counted'

    def test_overhead_counts_towards_the_pass1_verdict(self, small_optimizer):
        body = ' '.join(f'word{i}' for i in range(20))
        assert small_optimizer.count_tokens(body) < 100, 'the body alone must fit the 100-token window'

        fits = small_optimizer.optimize(question=body)
        assert fits['metadata']['components_truncated'] == []
        assert fits['question'] == body

        over = small_optimizer.optimize(question=body, overhead_tokens=95)
        assert over['metadata']['components_truncated'] == ['question']
        assert over['question'] != body

    def test_overhead_alone_over_the_limit_empties_every_component(self, small_budget_config):
        opt = ContextOptimizer(small_budget_config)
        with patch('context_optimizer.optimizer.warning') as mock_warning:
            result = opt.optimize(
                question='question text',
                system_prompt='system text',
                documents=[{'content': 'doc text'}],
                history=[{'role': 'user', 'content': 'history text'}],
                overhead_tokens=120,
            )

        assert result['metadata']['budget'] == {'system_prompt': 0, 'query': 0, 'documents': 0, 'history': 0}
        assert result['system_prompt'] == ''
        assert result['question'] == ''
        assert result['documents'] == []
        assert result['history'] == []
        # Nothing but the overhead is left in the window.
        assert result['metadata']['tokens_used'] == 120
        assert _overhead_warnings(mock_warning)

    def test_the_overhead_warning_fires_once_per_optimizer(self, small_budget_config):
        opt = ContextOptimizer(small_budget_config)
        with patch('context_optimizer.optimizer.warning') as mock_warning:
            for _ in range(3):
                opt.optimize(question='x y z', overhead_tokens=120)
        assert len(_overhead_warnings(mock_warning)) == 1
