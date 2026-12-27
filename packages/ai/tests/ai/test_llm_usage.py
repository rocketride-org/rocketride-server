# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The per-model LLM token names' two rules: a bound per table, and the model folded away for a holder who does not own the pipe."""

from ai.llm_usage import (
    CONST_LLM_LABEL_MAX,
    CONST_LLM_MODEL_NAMES_MAX,
    fold_llm_models,
    llm_model_name_within,
    llm_usage_name,
)


def test_a_model_past_the_bound_counts_under_its_providers_overflow():
    table = {f'llm.input:openai:m{i}': 1 for i in range(3)}
    assert llm_model_name_within(table, 'llm.input:openai:m0', 3) == 'llm.input:openai:m0'
    assert llm_model_name_within(table, 'llm.input:openai:new', 3) == 'llm.input:openai:other'
    assert llm_model_name_within(table, 'llm.output:deepseek:x', 3) == 'llm.output:deepseek:other'
    assert llm_model_name_within(table, 'llm.input:openai:new', 4) == 'llm.input:openai:new'


def test_overflow_names_and_other_names_are_not_counted_against_the_bound():
    table = {'llm.input:openai:other': 9, 'pages': 2, 'llm_input_tokens': 5, 'llm.input:openai': 1}
    assert llm_model_name_within(table, 'llm.input:openai:gpt-4o', 1) == 'llm.input:openai:gpt-4o'
    assert llm_model_name_within(table, 'pages_2', 0) == 'pages_2'
    assert llm_model_name_within(table, 'llm.input:openai', 0) == 'llm.input:openai'


def test_the_default_bound():
    assert CONST_LLM_MODEL_NAMES_MAX == 64


def test_folding_sums_the_counts_per_provider_and_drops_every_model_id():
    folded = fold_llm_models(
        {
            'llm.input:openai:gpt-4o': 10,
            'llm.input:openai:ft:gpt-4o:acme::9abc': 5,
            'llm.output:openai:gpt-4o': 2,
            'llm.input:bedrock:arn:aws:bedrock:us-east-1:123456789012:inference-profile/x': 7,
            'pages': 3,
        }
    )
    assert folded == {'llm.input:openai': 15, 'llm.output:openai': 2, 'llm.input:bedrock': 7}
    assert not any('123456789012' in name or 'acme' in name for name in folded)


def test_a_model_or_provider_past_the_length_bound_is_the_providers_overflow():
    """The model is a per-call value of any length: a name's parts take at most CONST_LLM_LABEL_MAX characters."""
    assert CONST_LLM_LABEL_MAX == 112
    fits = 'm' * CONST_LLM_LABEL_MAX
    assert llm_usage_name('llm.input', 'openai', fits) == f'llm.input:openai:{fits}'
    assert llm_usage_name('llm.input', 'openai', fits + 'x') == 'llm.input:openai:other'
    assert llm_usage_name('llm.input', '', '') == 'llm.input:unknown:unknown'
    assert llm_usage_name('llm.input', 'p' * 200, 'gpt-4o') == 'llm.input:other:gpt-4o'
    # A name built elsewhere with a long model is bound the same way when it is booked
    assert llm_model_name_within({}, 'llm.output:deepseek:' + 'x' * 10_000) == 'llm.output:deepseek:other'


def test_the_longest_name_fits_what_the_engine_writes():
    """CodeRabbit (#3781, AaL6B): both parts at the bound still make a name the engine books (its CONST_NAME_MAX)."""
    from ai.web.metrics.metrics import CONST_NAME_MAX

    longest = llm_usage_name('llm.cache_write', 'p' * CONST_LLM_LABEL_MAX, 'm' * CONST_LLM_LABEL_MAX)
    assert longest.endswith('m' * CONST_LLM_LABEL_MAX)
    assert len(longest) <= CONST_NAME_MAX


def test_precomputed_held_avoids_rescanning_and_matches_full_scan():
    from ai.llm_usage import count_llm_model_names, is_llm_model_name

    table = {f'llm.input:openai:m{i}': 1 for i in range(3)}
    table['llm.input:openai:other'] = 9
    table['pages'] = 2
    assert is_llm_model_name('llm.input:openai:m0') is True
    assert is_llm_model_name('llm.input:openai:other') is False
    assert is_llm_model_name('pages') is False
    assert count_llm_model_names(table) == 3
    assert count_llm_model_names(table, limit=2) == 2

    # Explicit held skips scanning the dict (even an empty dict with held=3 overflows)
    assert llm_model_name_within({}, 'llm.input:openai:new', 3, held=3) == 'llm.input:openai:other'
    assert llm_model_name_within({}, 'llm.input:openai:new', 3, held=2) == 'llm.input:openai:new'


def test_overflow_keys_and_oversized_other_labels_are_bounded():
    from ai.modules.task import task_metrics
    from ai.web.metrics.metrics import MetricsManager

    # Oversized provider on an already-:other name must still be bounded to <= 241 chars
    oversized = f'llm.input:{"p" * 5000}:other'
    booked = llm_model_name_within({}, oversized)
    assert booked == 'llm.input:other:other'
    assert len(booked) <= 241

    # Distinct/unknown/oversized kinds fold into llm.other so :other:other keys stay <= 5
    kind_table = {}
    for i in range(200):
        key = llm_model_name_within(kind_table, f'llm.k{i:04d}:other:other')
        kind_table[key] = kind_table.get(key, 0) + 1
    assert kind_table == {'llm.other:other:other': 200}
    assert llm_model_name_within({}, f'llm.{"k" * 500}:openai:gpt-4o') == 'llm.other:openai:gpt-4o'

    # limit=0 routes straight to :other:other; limit=1 allows 1 per-model and 1 per-provider overflow
    assert llm_model_name_within({}, 'llm.input:openai:gpt-4o', limit=0) == 'llm.input:other:other'
    t1 = {'llm.input:openai:m0': 1}
    assert llm_model_name_within(t1, 'llm.input:openai:m1', limit=1) == 'llm.input:openai:other'
    t1['llm.input:openai:other'] = 1
    assert llm_model_name_within(t1, 'llm.input:anthropic:m1', limit=1) == 'llm.input:other:other'

    # Distinct providers past both model cap and per-provider overflow cap fold into llm.<kind>:other:other
    table = {}
    for i in range(300):
        name = llm_usage_name('llm.input', f'prov-{i:04d}', f'model-{i:04d}')
        key = llm_model_name_within(table, name)
        table[key] = table.get(key, 0) + 10
    assert len(table) <= CONST_LLM_MODEL_NAMES_MAX * 2
    assert 'llm.input:other:other' in table
    assert sum(table.values()) == 3000
    assert fold_llm_models({'llm.input:other:other': 42}) == {'llm.input:other': 42}

    # Non-3-part llm.* keys are excluded from TaskMetrics._advisory_counts
    assert task_metrics.TaskMetrics._advisory_counts({'llm.custom_0': 10, 'llm.input:openai:gpt-4o': 5}) == {
        'llm.input:openai:gpt-4o': 5
    }

    # MetricsManager._reset() clears both model and overflow counts
    mgr = MetricsManager()
    for i in range(200):
        mgr._count_engine(llm_usage_name('llm.input', f'prov-{i:04d}', f'model-{i:04d}'), 1)
    assert len(mgr._counters) <= CONST_LLM_MODEL_NAMES_MAX * 2
    mgr._reset()
    mgr._count_engine('llm.input:openai:fresh-model', 7)
    assert mgr._counters == {'llm.input:openai:fresh-model': 7}


def test_oversized_provider_matches_between_usage_name_and_raw_counter_booking():
    """Oversized providers normalize identically via llm_usage_name and raw llm_model_name_within."""
    from ai.llm_usage import CONST_LLM_LABEL_MAX, llm_model_name_within, llm_usage_name

    long_provider = 'p' * (CONST_LLM_LABEL_MAX + 1)
    via_usage = llm_model_name_within({}, llm_usage_name('llm.input', long_provider, 'm1'))
    via_raw = llm_model_name_within({}, f'llm.input:{long_provider}:m1')
    assert via_usage == via_raw == 'llm.input:other:m1'
    # Once per-model slots are full, oversized provider folds to global overflow :other:other
    full_table = {'llm.input:openai:m0': 1}
    assert llm_model_name_within(full_table, f'llm.input:{long_provider}:m1', limit=1) == 'llm.input:other:other'
    assert (
        llm_model_name_within(full_table, llm_usage_name('llm.input', long_provider, 'm1'), limit=1)
        == 'llm.input:other:other'
    )
    # Oversized model with normal provider still uses provider-level overflow
    long_model = 'm' * (CONST_LLM_LABEL_MAX + 1)
    assert llm_usage_name('llm.input', 'openai', long_model) == 'llm.input:openai:other'
    assert llm_model_name_within({}, llm_usage_name('llm.input', 'openai', long_model)) == 'llm.input:openai:other'
